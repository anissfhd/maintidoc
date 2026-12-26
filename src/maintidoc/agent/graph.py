"""Agent MaintiDoc : graphe LangGraph à états, avec boucles bornées et validation humaine.

    START → garde → aiguillage ┬→ aide / refus / clarification → END
                               ├→ choix_outil ⇄ modèle (bind_tools)
                               ├→ outils (MCP) → [recherche] → END
                               ├→ recherche → évaluation ⟲ reformulation (bornée)
                               │                └→ rédaction → vérification ⟲ (bornée) → END
                               └→ brouillon → VALIDATION HUMAINE (interrupt) → création (MCP) → END
"""

from __future__ import annotations

import asyncio
import base64
import io
import re
import uuid
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

import numpy as np
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import ToolException
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from PIL import Image

from maintidoc.agent import prompts, routing
from maintidoc.agent.citations import (
    about_other_aircraft,
    cited_numbers,
    drop_unknown,
    keep_cited,
    loses_exception,
    sentences,
    tidy,
    verify,
)
from maintidoc.agent.llm import LLM, LLMUnavailable
from maintidoc.agent.translation import translate_answer
from maintidoc.config import Settings
from maintidoc.ingest.pdf import ocr_image
from maintidoc.mcp_adapter import MCPAdapter, MCPUnavailable
from maintidoc.retrieval.search import SearchEngine
from maintidoc.security.guard import InjectionClassifier, check_question, sanitise_passage
from maintidoc.security.rbac import Permission, allowed_classifications, can


class State(TypedDict, total=False):
    # Entrée, remplacée à chaque tour
    question: str
    user: str
    role: str
    image_b64: str
    # Mémoire de la conversation
    previous_question: str
    equipment_id: str
    pending_ticket: str
    # Travail du tour
    route: str
    want_history: bool
    want_tickets: bool
    ata: str
    keyword: str
    queries: list[str]
    image_note: str
    evidence: list[dict[str, Any]]
    confidence: float
    rewrites: int
    regenerations: int
    data: dict[str, Any]
    answer: str
    status: str
    mode: str
    verification: dict[str, Any]
    draft: dict[str, Any]
    ticket: dict[str, Any]


TURN_RESET: State = {
    "route": "", "want_history": False, "want_tickets": False, "ata": "", "keyword": "", "queries": [],
    "image_note": "", "evidence": [], "confidence": 0.0, "rewrites": 0, "regenerations": 0, "data": {}, "answer": "",
    "status": "", "mode": "", "verification": {}, "draft": {}, "ticket": {},
}  # fmt: skip


@dataclass
class Tools:
    settings: Settings
    search: SearchEngine
    llm: LLM
    mcp: MCPAdapter
    classifier: InjectionClassifier | None = None


def step(name: str, detail: str = "") -> None:
    get_stream_writer()({"type": "etape", "nom": name, "detail": detail})


def decode_image(data: str) -> Image.Image:
    image = Image.open(io.BytesIO(base64.b64decode(data)))
    image.load()
    return image.convert("RGB")


def strong_evidence(evidence: list[dict[str, Any]], with_photo: bool = False) -> list[dict[str, Any]]:
    """Preuves confiées au modèle ; les autres restent affichées, mais l'entraînaient hors sujet.

    Seuil choisi sur l'entraînement : il garde 94 % des bonnes pages et écarte 28 % des autres. Avec une photo,
    le reranker ne voit pas l'image : tout est gardé.
    """
    best = max((e["rerank"] or 0.0 for e in evidence), default=0.0)
    return evidence if with_photo else [e for e in evidence if (e["rerank"] or 0.0) >= 0.2 * best]


def format_evidence(evidence: list[dict[str, Any]], budget: int = 6500) -> str:
    blocks, used = [], 0
    for item in evidence:
        text, _ = sanitise_passage(item["text"])
        text = text[: max(300, budget - used)]
        used += len(text)
        title = item["title"].split(" : ")[0]
        blocks.append(f'<preuve numero="{item["number"]}" source="{title}, page {item["page"]}">\n{text}\n</preuve>')
        if used >= budget:
            break
    return "\n".join(blocks)


def build_graph(tools: Tools, checkpointer=None):
    settings, engine, llm, mcp = tools.settings, tools.search, tools.llm, tools.mcp
    pivot = settings.llm_provider == "ollama"  # petit modèle local : il rédige en anglais, puis on traduit

    # --- Contrôle et aiguillage ----------------------------------------------------
    async def garde(state: State) -> Command[Literal["aiguillage", "refus"]]:
        step("Contrôle de sécurité")
        vector = None
        if tools.classifier:
            vector = (await asyncio.to_thread(engine.models.text.queries, [state["question"]]))[0]
        result = check_question(state["question"], vector, tools.classifier)
        if result.blocked:
            return Command(goto="refus", update={**TURN_RESET, "verification": {"motifs": result.reasons}})
        return Command(goto="aiguillage", update=dict(TURN_RESET))

    def refus(_: State) -> State:
        return {"answer": prompts.REFUSAL, "status": "refus", "route": "refus"}

    def aiguillage(
        state: State,
    ) -> Command[Literal["aide", "clarification", "choix_outil", "outils", "recherche", "brouillon"]]:
        question, role = state["question"], state["role"]
        pending = state.get("pending_ticket", "")
        choice = routing.route(question, bool(state.get("image_b64")))
        if pending and choice.name in ("choisir", "clarifier") and routing.find_equipment(question):
            choice = routing.Route("ticket", routing.find_equipment(question))
            question = f"{pending} ({choice.equipment_id})"
        # « Quels sont ses tickets ? » : on reprend l'appareil du tour précédent.
        equipment = choice.equipment_id
        refers_back = re.search(r"\b(son|sa|ses|cet|ce|cette|lui|celui-ci)\b", routing.plain(question))
        if not equipment and refers_back:
            equipment = state.get("equipment_id", "")
            if choice.name == "clarifier" and choice.want_history and equipment:
                choice = routing.Route("donnees", equipment, want_history=True)
        update: State = {
            "route": choice.name, "equipment_id": equipment or state.get("equipment_id", ""), "question": question,
            "want_history": choice.want_history, "want_tickets": choice.want_tickets, "ata": choice.ata,
            "keyword": choice.keyword, "pending_ticket": "", "data": {"equipment_id": equipment},
        }  # fmt: skip
        step("Aiguillage", choice.name)
        if choice.name == "ticket" and not can(role, Permission.PREPARE_TICKET):
            update |= {"answer": "Votre rôle ne permet pas de préparer un ticket.", "status": "interdit"}
            return Command(goto="clarification", update=update)
        if choice.name == "ticket" and not equipment:
            update |= {"answer": prompts.CLARIFY_EQUIPMENT, "status": "clarification", "pending_ticket": question}
            return Command(goto="clarification", update=update)
        if choice.name == "clarifier":
            text = prompts.CLARIFY_EQUIPMENT if choice.want_history else prompts.CLARIFY
            previous = state.get("previous_question", "")
            if not choice.want_history and previous and len(question) > 3:
                return Command(goto="recherche", update={**update, "route": "manuel"})
            return Command(goto="clarification", update={**update, "answer": text, "status": "clarification"})
        target = {
            "aide": "aide", "ticket": "brouillon", "choisir": "choix_outil", "donnees": "outils", "mixte": "outils",
        }.get(choice.name, "recherche")  # fmt: skip
        return Command(goto=target, update=update)

    def aide(_: State) -> State:
        return {"answer": prompts.HELP, "status": "ok"}

    def clarification(state: State) -> State:
        return {"answer": state["answer"], "status": state["status"]}

    async def choix_outil(state: State) -> Command[Literal["outils", "recherche"]]:
        """Demande ambiguë sur un appareil : le modèle choisit parmi les outils MCP de lecture."""
        step("Choix de l'outil par le modèle")
        try:
            offered = [
                t for t in await mcp.tools() if t.name in ("get_equipment_history", "get_open_tickets")
            ]
            calls = await llm.choose_tool(
                [
                    SystemMessage(prompts.PLANNER.format(equipment_id=state["equipment_id"])),
                    HumanMessage(state["question"]),
                ],
                offered,
            )
            names = {c["name"] for c in calls}
        except (LLMUnavailable, MCPUnavailable):
            names = {"get_equipment_history"}
        if not names:
            return Command(goto="recherche", update={"route": "manuel"})
        update = {
            "route": "donnees",
            "want_history": "get_equipment_history" in names,
            "want_tickets": "get_open_tickets" in names,
        }
        return Command(goto="outils", update=update)

    # --- Données de maintenance (MCP) ------------------------------------------------
    async def outils(state: State) -> Command[Literal["recherche", "__end__"]]:
        equipment, data, parts = state["data"].get("equipment_id", ""), dict(state["data"]), []
        try:
            if state["want_history"]:
                step("Outil MCP", "get_equipment_history")
                filters = {"ata": state["ata"], "keyword": state["keyword"]}
                history = await mcp.call("get_equipment_history", equipment_id=equipment, limit=6, **filters)
                data["history"] = history
                parts.append(describe_history(history, state["keyword"]))
            if state["want_tickets"]:
                step("Outil MCP", "get_open_tickets")
                found = await mcp.call("get_open_tickets", equipment_id=equipment, limit=8)
                data["tickets"] = found
                parts.append(describe_tickets(found, equipment))
        except ToolException as exc:
            return Command(goto=END, update={"answer": f"{exc}.", "status": "introuvable", "data": data})
        except MCPUnavailable:
            text = "La base de maintenance est momentanément indisponible. Réessayez dans un instant."
            return Command(goto=END, update={"answer": text, "status": "indisponible", "data": data})
        update: State = {"answer": "\n\n".join(parts), "status": "ok", "mode": "donnees", "data": data}
        return Command(goto="recherche" if state["route"] == "mixte" else END, update=update)

    # --- Recherche documentaire -------------------------------------------------------
    async def recherche(state: State) -> State:
        question, queries = state["question"], list(state.get("queries") or [])
        update: State = {}
        image = decode_image(state["image_b64"]) if state.get("image_b64") else None
        if not queries:
            search_text = routing.EQUIPMENT.sub("", question).strip()
            if len(re.findall(r"\w{3,}", question)) < 4 and state.get("previous_question") and image is None:
                search_text = f"{state['previous_question']} {search_text}"  # « et pour le titane ? »
            step("Traduction de la question")
            queries = [await asyncio.to_thread(engine.models.translator.english, search_text)]
            update["previous_question"] = search_text
            if image is not None:
                step("Lecture de l'image")
                note = await _read_image(state["image_b64"], image)
                update["image_note"] = note
                queries += [note] if note else []
        step("Recherche hybride", "texte + image" if image is not None else "dense + lexicale + visuelle")
        result = await asyncio.to_thread(
            engine.search, queries, allowed_classifications(state["role"]), image=image
        )
        update |= {
            "queries": queries, "evidence": [e.as_dict() for e in result.evidence], "confidence": result.confidence,
        }  # fmt: skip
        return update

    async def _read_image(image_b64: str, image: Image.Image) -> str:
        text = " ".join((await asyncio.to_thread(ocr_image, image)).split())[:200]
        if llm.can_see and await llm.ready():
            small = image.copy()
            small.thumbnail((448, 448))
            buffer = io.BytesIO()
            small.save(buffer, "JPEG", quality=85)
            try:
                seen = await llm.describe(prompts.DESCRIBE, base64.b64encode(buffer.getvalue()).decode())
                text = f"{' '.join(seen.split())[:300]} {text}".strip()
            except LLMUnavailable:
                pass
        return sanitise_passage(text)[0]

    def apres_recherche(state: State) -> Literal["reformulation", "redaction", "abstention"]:
        """Évalue les preuves : suffisantes, à reformuler, ou absentes."""
        if state["evidence"] and state["confidence"] >= settings.min_rerank_score:
            return "redaction"
        if state["rewrites"] < settings.max_rewrites and llm.model is not None:
            return "reformulation"
        if state["evidence"] and (state["confidence"] >= settings.min_rerank_score / 4 or state.get("image_b64")):
            return "redaction"
        return "abstention"

    async def reformulation(state: State) -> State:
        """Le modèle propose les termes qu'emploierait le manuel : « tapis isolant » devient « insulating matting »."""
        step("Reformulation")
        queries = list(state["queries"])
        try:
            other = await llm.ask([HumanMessage(prompts.REWRITE.format(question=queries[0]))])
            other = " ".join(other.split())[:300].strip('"')
            if other:
                queries.insert(1, other)
        except LLMUnavailable:
            pass
        return {"queries": queries, "rewrites": state["rewrites"] + 1}

    def abstention(state: State) -> State:
        prefix = f"{state['answer']}\n\n" if state["route"] == "mixte" and state["answer"] else ""
        return {"answer": prefix + prompts.ABSTAIN, "status": "abstention", "evidence": []}

    # --- Rédaction et vérification ------------------------------------------------------
    async def redaction(state: State) -> State:
        get_stream_writer()({"type": "preuves", "preuves": state["evidence"]})  # à lire pendant la rédaction
        step("Rédaction", llm.name)
        proofs = format_evidence(strong_evidence(state["evidence"], bool(state.get("image_b64"))))
        if pivot:
            system, retry = prompts.SYSTEM_ENGLISH, prompts.RETRY_ENGLISH
            prompt = prompts.ANSWER_ENGLISH.format(evidence=proofs, question=state["queries"][0])
        else:
            system, retry = prompts.SYSTEM, prompts.RETRY
            prompt = prompts.ANSWER.format(evidence=proofs, question=state["question"])
        if state.get("image_note"):
            prompt += f"\nImage : {state['image_note']}"
        if issues := state.get("verification", {}).get("issues"):
            prompt += retry.format(issues=" ; ".join(issues[:3]))
        parts: list[str] = []
        try:
            async for part in llm.stream([SystemMessage(system), HumanMessage(prompt)]):
                parts.append(part)  # rien n'est affiché avant la vérification
        except LLMUnavailable:
            return {"data": {**state["data"], "text": ""}, "mode": "extractif"}
        text = re.sub(r"<think>.*?(</think>|$)", "", "".join(parts), flags=re.DOTALL).strip()
        text = tidy(text)
        return {"data": {**state["data"], "text": text}, "mode": "genere"}

    async def verification(state: State) -> Command[Literal["redaction", "abstention", "__end__"]]:
        step("Vérification des citations")
        evidence, text = state["evidence"], state["data"].get("text", "")
        prefix = f"{state['answer']}\n\n" if state["route"] == "mixte" else ""
        if re.search(r"INFORMATION ABSENTE|NOT FOUND", text.upper()) and len(text) < 120:
            return Command(goto="abstention")
        removed = 0
        if state["mode"] == "genere":
            text, removed = await asyncio.to_thread(_keep_supported, state["question"], text, evidence)
            check = verify(text, evidence)
            report = {"valid": check.valid, "coverage": check.coverage, "issues": check.issues, "cited": check.cited,
                      "retirees": removed}  # fmt: skip
            if check.valid:
                text, report = await _in_french(text, report)
                return Command(goto=END, update=_final(prefix + text, "ok", "genere", report))
            if text and state["regenerations"] < settings.max_regenerations:
                update = {"regenerations": state["regenerations"] + 1, "verification": report}
                return Command(goto="redaction", update=update)
            unsafe = any(i.startswith("valeur") for i in check.issues) or not check.cited
            if not unsafe:
                clean = drop_unknown(text, {e["number"] for e in evidence})
                clean, report = await _in_french(clean, report)
                return Command(goto=END, update=_final(prefix + clean, "a_verifier", "genere", report))
        # Pas de modèle, ou une réponse deux fois refusée : on cite les manuels mot pour mot.
        solid = strong_evidence(evidence, bool(state.get("image_b64")))
        same = [e for e in solid if not about_other_aircraft(state["question"], [f"{e['section']}\n{e['text']}"])]
        quotes = await asyncio.to_thread(_extract, state["queries"], same or solid)
        report = {"valid": True, "coverage": 1.0, "issues": [], "cited": [n for n, _ in quotes]}
        text = "\n".join(["Extraits exacts des manuels, en anglais :", *(f"- « {q} » [{n}]" for n, q in quotes)])
        return Command(goto=END, update=_final(prefix + text, "ok", "extractif", report))

    async def _in_french(text: str, report: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        """La version anglaise, contrôlée, fait foi : elle est rendue avec la traduction."""
        if not pivot:
            return text, report
        step("Traduction contrôlée")
        try:
            french, kept = await translate_answer(text, lambda prompt: llm.ask([HumanMessage(prompt)]))
        except LLMUnavailable:
            return text, report
        return french, {**report, "original": text, "non_traduites": kept}

    def _final(answer: str, status: str, mode: str, report: dict[str, Any]) -> State:
        return {"answer": answer, "status": status, "mode": mode, "verification": report, "image_b64": ""}

    def _keep_supported(question: str, text: str, evidence: list[dict[str, Any]]) -> tuple[str, int]:
        """Retire les phrases sans source, puis celles dont la page citée ne parle pas."""
        passages = {e["number"]: e["text"] for e in evidence}
        headed = {e["number"]: f"{e['section']}\n{e['text']}" for e in evidence}
        text, removed = keep_cited(text)
        for sentence in sentences(text):
            sources = [passages[n] for n in cited_numbers(sentence) if n in passages]
            if not sources:
                continue  # l'absence de citation est traitée par verify()
            claim = engine.models.translator.english(drop_unknown(sentence, set()).strip(" -*•"))
            weak = engine.models.reranker.scores(claim, sources).max() < settings.min_support_score
            elsewhere = about_other_aircraft(question, [headed[n] for n in cited_numbers(sentence) if n in headed])
            if weak or elsewhere or loses_exception(claim, sources):
                text, removed = text.replace(sentence, "", 1), removed + 1
        # Un retrait peut laisser une introduction sans suite : un second passage la supprime.
        return keep_cited(tidy(text))[0], removed

    def _extract(queries: list[str], evidence: list[dict[str, Any]]) -> list[tuple[int, str]]:
        """Phrases les plus proches de la question, sans aucune réécriture."""
        options = {
            " ".join(s.split())[:320]: item["number"] for item in evidence[:4] for s in sentences(item["text"]) if len(s) > 40
        }
        if not options:
            return [(e["number"], " ".join(e["text"].split())[:280]) for e in evidence[:3]]
        texts = list(options)
        close = np.argsort(-(engine.models.text.passages(texts) @ engine.models.text.queries([queries[0]])[0]))[:10]
        scores = engine.models.reranker.scores(queries[0], [texts[i] for i in close])
        return [(options[texts[close[i]]], texts[close[i]]) for i in np.argsort(-scores)[:3]]

    # --- Ticket et validation humaine ------------------------------------------------------
    async def brouillon(state: State) -> Command[Literal["validation_humaine", "clarification"]]:
        equipment = state["data"]["equipment_id"]
        step("Préparation du ticket", equipment)
        try:
            found = await mcp.call("get_open_tickets", equipment_id=equipment, limit=3)
        except ToolException as exc:
            update = {"answer": f"{exc}. Vérifiez l'immatriculation.", "status": "clarification",
                      "pending_ticket": state["question"]}  # fmt: skip
            return Command(goto="clarification", update=update)
        except MCPUnavailable:
            text = "La base de maintenance est momentanément indisponible. Réessayez dans un instant."
            return Command(goto="clarification", update={"answer": text, "status": "indisponible"})
        title = routing.ticket_title(state["question"])
        draft = {
            "equipment_id": equipment, "title": title,
            "description": f"{title}.\nDemande d'origine : « {state['question']} »", "priority": routing.guess_priority(state["question"]),
            "idempotency_key": uuid.uuid4().hex,
        }  # fmt: skip
        return Command(goto="validation_humaine", update={"draft": draft, "data": {**state["data"], "tickets": found}})

    def validation_humaine(state: State) -> Command[Literal["creation", "__end__"]]:
        """Le graphe s'arrête ici, état sauvegardé, tant qu'une personne n'a pas décidé."""
        decision = interrupt({"draft": state["draft"], "similar": state["data"]["tickets"]["tickets"]})
        if decision["decision"] != "valider":
            text = "Ticket abandonné : rien n'a été créé."
            return Command(goto=END, update={"answer": text, "status": "ticket_rejete"})
        update = {"draft": decision["draft"], "data": {**state["data"], "approval_token": decision["approval_token"]}}
        return Command(goto="creation", update=update)

    async def creation(state: State) -> Command[Literal["validation_humaine", "__end__"]]:
        step("Outil MCP", "create_ticket")
        data = {k: v for k, v in state["data"].items() if k != "approval_token"}
        try:
            ticket = await mcp.call(
                "create_ticket", **state["draft"], created_by=state["user"], approval_token=state["data"]["approval_token"]
            )
        except (ToolException, MCPUnavailable) as exc:
            # Retour à la validation : la clé d'idempotence empêche tout doublon au prochain essai.
            return Command(goto="validation_humaine", update={"data": {**data, "error": str(exc)}})
        text = f"Ticket {ticket['id']} créé pour {ticket['equipment_id']}, priorité {ticket['priority']}."
        return Command(goto=END, update={"answer": text, "status": "ticket_cree", "ticket": ticket, "data": data})

    graph = StateGraph(State)
    for node in (garde, refus, aiguillage, aide, clarification, choix_outil, outils, recherche, reformulation,
                 abstention, redaction, verification, brouillon, validation_humaine, creation):  # fmt: skip
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "garde")
    graph.add_conditional_edges("recherche", apres_recherche)
    graph.add_edge("reformulation", "recherche")
    graph.add_edge("redaction", "verification")
    for last in ("refus", "aide", "clarification", "abstention"):
        graph.add_edge(last, END)
    return graph.compile(checkpointer=checkpointer)


# --- Mise en forme déterministe des données ---------------------------------------------------
def describe_history(history: dict[str, Any], keyword: str = "") -> str:
    item = history["equipment"]
    title = f"**{item['id']}** ({item['make']} {item['model']}, {item['total_time'] or '?'} h de vol)"
    if not history["total"]:
        return f"{title} : aucun rapport ne correspond à ce filtre."
    chapters = ", ".join(f"{c['name'].lower()} ({c['n']})" for c in history["chapters"][:4])
    lines = [f"{title} : {history['total']} rapports{' filtrés' if keyword else ''}. Principaux systèmes : {chapters}."]
    lines.append("Derniers rapports FAA (texte d'origine) :")
    for e in history["events"]:
        text = e["description"][:190] + ("…" if len(e["description"]) > 190 else "")
        lines.append(f"- {e['date']}, {e['ata_name']} (ATA {e['ata']}) : {text}")
    return "\n".join(lines)


def describe_tickets(found: dict[str, Any], equipment: str) -> str:
    scope = f"pour {equipment}" if equipment else "dans la flotte"
    if not found["total"]:
        return f"Aucun ticket ouvert {scope}."
    lines = [f"{found['total']} ticket(s) ouvert(s) {scope} :"]
    for t in found["tickets"]:
        lines.append(f"- **{t['id']}**, {t['equipment_id']}, priorité {t['priority']} : {t['title']}")
    return "\n".join(lines)

