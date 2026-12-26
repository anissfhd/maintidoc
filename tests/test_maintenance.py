"""Base de maintenance, serveur MCP, authentification et création de tickets."""

import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from langchain_core.tools import ToolException

from maintidoc.maintenance.db import normalise_equipment_id
from maintidoc.mcp_adapter import MCPAdapter, MCPUnavailable
from maintidoc.mcp_server import build_app
from maintidoc.security.approvals import sign_approval

DRAFT = {"equipment_id": "N611SK", "title": "Fuite hydraulique", "description": "Fuite au train avant",
         "priority": "haute", "idempotency_key": "cle-de-test-1"}  # fmt: skip


@pytest.mark.parametrize("raw", ["n611sk", "N-611SK", "611SK", " N 611SK "])
def test_immatriculation(raw):
    assert normalise_equipment_id(raw) == "N611SK"


async def test_historique_et_tickets(mcp):
    history = await mcp.call("get_equipment_history", equipment_id="N611SK", limit=5)
    assert history["total"] == 25 and len(history["events"]) == 5
    dates = [e["date"] for e in history["events"]]
    assert dates == sorted(dates, reverse=True)
    tickets = await mcp.call("get_open_tickets", equipment_id="N323CM")
    assert tickets["total"] == 4 and tickets["tickets"][0]["priority"] == "haute"
    assert (await mcp.read_resource("maintidoc://statistiques"))["equipements"] == 2


async def test_erreur_metier_lisible(mcp):
    with pytest.raises(ToolException, match="Équipement inconnu : N99999"):
        await mcp.call("get_equipment_history", equipment_id="N99999")


async def test_le_modele_ne_voit_aucun_outil_d_ecriture(mcp):
    names = {t.name for t in await mcp.tools()}
    assert "create_ticket" not in names and "get_equipment_history" in names
    assert "create_ticket" in {t.name for t in await mcp.tools(read_only=False)}


async def test_creation_exige_une_validation(mcp, settings):
    secret = settings.approval_secret.get_secret_value()
    with pytest.raises(ToolException):
        await mcp.call("create_ticket", **DRAFT, created_by="ana", approval_token="faux")
    token = sign_approval(DRAFT, "ana", "technicien", secret)
    with pytest.raises(ToolException, match="diffère"):
        await mcp.call("create_ticket", **{**DRAFT, "priority": "basse"}, created_by="ana", approval_token=token)
    critical = {**DRAFT, "priority": "critique"}
    with pytest.raises(ToolException, match="superviseur"):
        await mcp.call("create_ticket", **critical, created_by="ana",
                       approval_token=sign_approval(critical, "ana", "technicien", secret))  # fmt: skip


async def test_idempotence_meme_en_parallele(mcp, settings):
    token = sign_approval(DRAFT, "ana", "technicien", settings.approval_secret.get_secret_value())
    results = await asyncio.gather(
        *(mcp.call("create_ticket", **DRAFT, created_by="ana", approval_token=token) for _ in range(5))
    )
    assert len({r["id"] for r in results}) == 1
    assert sum(r["created"] for r in results) == 1
    assert (await mcp.call("get_open_tickets", equipment_id="N611SK"))["total"] == 1
    detail = await mcp.call("get_ticket", ticket_id=results[0]["id"])
    assert detail["approved_by"] == "ana" and detail["events"]


@pytest.fixture
def http_server(settings, maintenance):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        settings.mcp_port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(build_app(settings, maintenance), port=settings.mcp_port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    limit = time.time() + 15
    while not server.started and time.time() < limit:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{settings.mcp_port}"
    server.should_exit = True
    thread.join(10)


async def test_transport_http_protege(http_server, settings):
    good = MCPAdapter(f"{http_server}/mcp", settings.mcp_service_token.get_secret_value())
    assert (await good.call("get_equipment_history", equipment_id="N611SK"))["total"] == 25
    with pytest.raises(ToolException, match="inconnu"):
        await good.call("get_equipment_history", equipment_id="N99999")
    with pytest.raises(MCPUnavailable):
        await MCPAdapter(f"{http_server}/mcp", "mauvais", timeout=10).call("get_open_tickets")
    async with httpx.AsyncClient() as client:
        # Seul l'en-tête est lu : certains antivirus tronquent le corps des réponses de /mcp.
        async with client.stream("POST", f"{http_server}/mcp", json={}) as refused:
            assert refused.status_code == 401
        assert (await client.get(f"{http_server}/health")).json()["status"] == "ok"


async def test_serveur_arrete():
    with pytest.raises(MCPUnavailable):
        await MCPAdapter("http://127.0.0.1:9/mcp", "x", timeout=10).call("get_open_tickets")
