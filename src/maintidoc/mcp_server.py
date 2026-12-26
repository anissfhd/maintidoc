"""Serveur MCP de maintenance (SDK officiel mcp 2.x, classe MCPServer, transport Streamable HTTP).

Il expose des outils, des ressources et des prompts sur http://<hôte>:<port>/mcp.
"""

from __future__ import annotations

import functools
import hmac
import logging
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse

from maintidoc.config import Settings, get_settings
from maintidoc.maintenance.ata import ATA_CHAPTERS
from maintidoc.maintenance.db import MaintenanceDB, normalise_equipment_id
from maintidoc.security.approvals import verify_approval

log = logging.getLogger("maintidoc.mcp")

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False)

EquipmentId = Annotated[str, Field(description="Immatriculation de l'appareil, par exemple N611SK", max_length=20)]


def explain_errors(function):
    """Transmet au client les erreurs métier ; les autres restent masquées par le SDK."""

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (LookupError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    return wrapper


def build_server(settings: Settings, db: MaintenanceDB | None = None) -> MCPServer:
    db = db or MaintenanceDB(settings.maintenance_db)
    approval_secret = settings.require_secret("approval_secret")
    server = MCPServer(
        name="maintidoc-maintenance",
        title="MaintiDoc : maintenance",
        instructions=(
            "Historique d'équipements et tickets de maintenance. La création d'un ticket exige un jeton de "
            "validation humaine : préparez un brouillon et faites-le valider."
        ),
        version="1.0.0",
    )

    # --- Outils -----------------------------------------------------------------
    @server.tool(annotations=READ_ONLY)
    @explain_errors
    def get_equipment_history(
        equipment_id: EquipmentId,
        limit: Annotated[int, Field(ge=1, le=50, description="Nombre maximal d'événements")] = 8,
        ata: Annotated[str, Field(description="Chapitre ATA, par exemple 32", max_length=4)] = "",
        keyword: Annotated[str, Field(description="Mot-clé en anglais, par exemple CORROSION", max_length=40)] = "",
    ) -> dict[str, Any]:
        """Historique réel de maintenance d'un appareil : défauts constatés et actions réalisées."""
        return db.history(equipment_id, limit, ata, keyword)

    @server.tool(annotations=READ_ONLY)
    @explain_errors
    def get_open_tickets(
        equipment_id: Annotated[str, Field(description="Immatriculation, ou vide pour tous", max_length=20)] = "",
        limit: Annotated[int, Field(ge=1, le=100)] = 10,
    ) -> dict[str, Any]:
        """Tickets de maintenance ouverts, pour un appareil ou pour toute la flotte."""
        return db.open_tickets(equipment_id, limit)

    @server.tool(annotations=READ_ONLY)
    @explain_errors
    def get_ticket(ticket_id: Annotated[str, Field(max_length=60)]) -> dict[str, Any]:
        """Détail et journal d'un ticket."""
        return db.ticket(ticket_id)

    @server.tool(annotations=READ_ONLY)
    @explain_errors
    def search_equipment(
        query: Annotated[str, Field(description="Immatriculation, constructeur ou modèle", max_length=40)] = "",
        limit: Annotated[int, Field(ge=1, le=100)] = 20,
    ) -> list[dict[str, Any]]:
        """Recherche un appareil dans la flotte."""
        return db.search_equipment(query, limit)

    @server.tool(annotations=WRITE)
    @explain_errors
    def create_ticket(
        equipment_id: EquipmentId,
        title: Annotated[str, Field(min_length=3, max_length=140)],
        description: Annotated[str, Field(min_length=5, max_length=4000)],
        priority: Literal["basse", "normale", "haute", "critique"],
        idempotency_key: Annotated[str, Field(min_length=8, max_length=80)],
        created_by: Annotated[str, Field(max_length=60)],
        approval_token: Annotated[str, Field(description="Preuve signée de la validation humaine")],
    ) -> dict[str, Any]:
        """Crée un ticket APRÈS validation humaine. Rejouer la même clé ne crée pas de doublon."""
        draft = {
            "equipment_id": equipment_id,
            "title": title,
            "description": description,
            "priority": priority,
            "idempotency_key": idempotency_key,
        }
        proof = verify_approval(approval_token, draft, approval_secret)
        if priority == "critique" and proof["role"] not in ("superviseur", "admin"):
            raise ValueError("Un ticket critique doit être validé par un superviseur")
        ticket = db.create_ticket(**draft, created_by=created_by, approved_by=proof["approver"])
        log.info("ticket=%s nouveau=%s valide_par=%s", ticket["id"], ticket["created"], proof["approver"])
        return ticket

    # --- Ressources --------------------------------------------------------------
    @server.resource("maintidoc://nomenclature/ata", mime_type="application/json")
    def ata_nomenclature() -> dict[str, str]:
        """Chapitres ATA et leur intitulé."""
        return ATA_CHAPTERS

    @server.resource("maintidoc://equipement/{equipment_id}", mime_type="application/json")
    def equipment_card(equipment_id: str) -> dict[str, Any]:
        """Fiche d'un appareil."""
        return db.equipment(equipment_id)

    @server.resource("maintidoc://statistiques", mime_type="application/json")
    def statistics() -> dict[str, int]:
        """Volumes de la base de maintenance."""
        return db.stats()

    # --- Prompts -----------------------------------------------------------------
    @server.prompt(title="Diagnostic d'un appareil")
    def diagnostic(equipment_id: str, symptom: str) -> str:
        """Guide de diagnostic fondé sur l'historique et les manuels."""
        return (
            f"Appareil {normalise_equipment_id(equipment_id)}. Symptôme : {symptom}.\n"
            "1. Consulte get_equipment_history et get_open_tickets.\n"
            "2. Cherche la procédure dans les manuels et cite la page.\n"
            "3. Sépare les faits, les hypothèses et les vérifications à faire.\n"
            "4. Propose un brouillon de ticket seulement si une intervention est nécessaire."
        )

    @server.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", **db.stats()})

    return server


class ServiceTokenMiddleware:
    """Refuse toute requête MCP sans le jeton de service partagé avec l'API."""

    def __init__(self, app, token: str):
        self.app, self.expected = app, f"Bearer {token}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/health":
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, self.expected):
                await PlainTextResponse("Jeton de service invalide", status_code=401)(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(settings: Settings | None = None, db: MaintenanceDB | None = None):
    settings = settings or get_settings()
    server = build_server(settings, db)
    port = settings.mcp_port
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"127.0.0.1:{port}", f"localhost:{port}", f"mcp:{port}"],
        allowed_origins=[f"http://127.0.0.1:{port}", f"http://localhost:{port}"],
    )
    # Sans état : chaque appel est indépendant, il n'y a ni session à garder ni session à fermer.
    app = server.streamable_http_app(transport_security=security, host=settings.mcp_host, stateless_http=True)
    app.add_middleware(ServiceTokenMiddleware, token=settings.require_secret("mcp_service_token"))
    return app


def main() -> None:
    import uvicorn

    settings = get_settings()
    uvicorn.run(build_app(settings), host=settings.mcp_host, port=settings.mcp_port, log_level="info")
