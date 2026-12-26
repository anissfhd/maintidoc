"""Exécution d'un tour de conversation et reprise après validation humaine."""

from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from typing import Any

from langgraph.types import Command
from prometheus_client import Counter, Histogram

from maintidoc.agent.graph import Tools, build_graph
from maintidoc.config import Settings
from maintidoc.security.approvals import sign_approval
from maintidoc.security.auth import Identity
from maintidoc.security.rbac import can_approve
from maintidoc.store import AppStore, fingerprint

TURNS = Counter("maintidoc_tours_total", "Tours de conversation", ["route", "statut", "mode", "canal"])
LATENCY = Histogram(
    "maintidoc_tour_secondes", "Durée d'un tour", ["route"], buckets=(0.5, 1, 2, 5, 10, 20, 40, 60, 90, 120, 240)
)
BLOCKED = Counter("maintidoc_injections_bloquees_total", "Questions bloquées par le garde-fou")
DECISIONS = Counter("maintidoc_validations_total", "Décisions humaines", ["decision"])


class ApprovalConflict(Exception):
    pass


class Forbidden(Exception):
    pass


class Conversations:
    def __init__(self, settings: Settings, store: AppStore, tools: Tools, checkpointer):
        self.settings, self.store = settings, store
        self.graph = build_graph(tools, checkpointer)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def ask(
        self, identity: Identity, thread_id: str, question: str, image_b64: str = ""
    ) -> AsyncIterator[dict[str, Any]]:
        if not self.store.claim_thread(thread_id, identity.username):
            raise Forbidden("Cette conversation appartient à un autre utilisateur")
        entry = {"question": question, "user": identity.username, "role": identity.role, "image_b64": image_b64}
        started = time.perf_counter()
        async with self._locks[thread_id]:
            async for event in self._run(entry, thread_id):
                if event["type"] == "reponse":
                    self._record(identity, question, event, time.perf_counter() - started)
                yield event

    async def _run(self, entry: Any, thread_id: str, checkpoint_id: str = "") -> AsyncIterator[dict[str, Any]]:
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 25}
        if checkpoint_id:
            config["configurable"] |= {"checkpoint_id": checkpoint_id, "checkpoint_ns": ""}
        async for event in self.graph.astream(entry, config, stream_mode="custom"):
            yield event
        snapshot = await self.graph.aget_state({"configurable": {"thread_id": thread_id}})
        state = snapshot.values
        waiting = [i.value for task in snapshot.tasks for i in task.interrupts]
        if waiting:
            draft = waiting[0]["draft"]
            approval_id = self.store.add_approval(
                thread_id, state["user"], draft, snapshot.config["configurable"]["checkpoint_id"]
            )
            yield {
                "type": "reponse", "statut": "validation_requise", "route": state["route"], "mode": "ticket",
                "texte": "Voici le ticket préparé. Vérifiez-le : rien n'est créé sans votre validation.",
                "validation": {"id": approval_id, "draft": draft, "similar": waiting[0]["similar"],
                               "error": state["data"].get("error", "")},
                "preuves": [], "thread_id": thread_id,
            }  # fmt: skip
            return
        yield {
            "type": "reponse", "statut": state["status"], "route": state["route"], "mode": state.get("mode", ""),
            "texte": state["answer"], "preuves": state.get("evidence", []), "verification": state["verification"],
            "ticket": state.get("ticket") or None, "donnees": _light(state.get("data", {})), "thread_id": thread_id,
            "confiance": round(state.get("confidence", 0.0), 3),
        }  # fmt: skip

    async def decide(
        self, identity: Identity, approval_id: str, decision: str, changes: dict[str, str], comment: str = ""
    ) -> dict[str, Any]:
        """Enregistre la décision, signe la preuve puis reprend le graphe là où il s'était arrêté."""
        approval = self.store.approval(approval_id)
        if approval is None:
            raise LookupError("Validation inconnue")
        draft = {**approval["draft"], **{k: v for k, v in changes.items() if v}}
        # La priorité la plus forte, avant ou après modification, détermine le droit de valider.
        roles_ok = can_approve(identity.role, approval["priority"]) and can_approve(identity.role, draft["priority"])
        own = approval["requester"] == identity.username
        if decision == "valider" and not roles_ok:
            self.store.log(identity.username, "validation", "refusee", brouillon=approval_id, motif="role")
            raise Forbidden("Un ticket critique doit être validé par un superviseur")
        if not own and not can_approve(identity.role, "critique"):
            raise Forbidden("Seul un superviseur peut traiter la demande d'une autre personne")
        status = "validee" if decision == "valider" else "rejetee"
        if not self.store.take_approval(approval_id, identity.username, status, comment):
            raise ApprovalConflict("Cette demande a déjà été traitée")
        resume: dict[str, Any] = {"decision": decision, "draft": draft}
        if decision == "valider":
            secret = self.settings.require_secret("approval_secret")
            resume["approval_token"] = sign_approval(draft, identity.username, identity.role, secret)
        thread_id, final = approval["thread_id"], {}
        try:
            async with self._locks[thread_id]:
                async for event in self._run(Command(resume=resume), thread_id, approval["checkpoint_id"]):
                    if event["type"] == "reponse":
                        final = event
        except BaseException:
            self.store.reopen_approval(approval_id)
            raise
        if final.get("validation"):  # la création a échoué : la demande redevient en attente
            self.store.reopen_approval(approval_id)
            self.store.log(identity.username, "creation_ticket", "echec", brouillon=approval_id)
            return final
        ticket = final.get("ticket") or {}
        self.store.finish_approval(approval_id, draft, ticket.get("id"))
        DECISIONS.labels(status).inc()
        self.store.log(
            identity.username, "validation", status, brouillon=approval_id, ticket=ticket.get("id"),
            demandeur=approval["requester"], priorite=draft["priority"], canal=identity.channel,
        )  # fmt: skip
        return final

    def _record(self, identity: Identity, question: str, event: dict[str, Any], seconds: float) -> None:
        """Journal minimal : une empreinte de la question, jamais son texte."""
        TURNS.labels(event["route"], event["statut"], event["mode"] or "-", identity.channel).inc()
        LATENCY.labels(event["route"]).observe(seconds)
        if event["statut"] == "refus":
            BLOCKED.inc()
        self.store.log(
            identity.username, "question", event["statut"], empreinte=fingerprint(question), route=event["route"],
            mode=event["mode"], secondes=round(seconds, 1), canal=identity.channel,
            pages=[f"{e['doc_id']}:{e['page']}" for e in event["preuves"]],
        )  # fmt: skip


def _light(data: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in data.items() if k in ("history", "tickets")}


def sse(event: dict[str, Any]) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
