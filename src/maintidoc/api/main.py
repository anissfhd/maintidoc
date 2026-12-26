"""API FastAPI et application web de MaintiDoc."""

import asyncio
import base64
import binascii
import hmac
import io
import json
import logging
import re
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

import pymupdf
from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from langchain_core.tools import ToolException
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from PIL import Image, UnidentifiedImageError
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from maintidoc import __version__, use_system_certificates
from maintidoc.agent.graph import Tools
from maintidoc.agent.llm import LLM
from maintidoc.api.service import ApprovalConflict, Conversations, Forbidden, sse
from maintidoc.config import Settings, get_settings
from maintidoc.ingest.pipeline import ingest_pdf
from maintidoc.mcp_adapter import MCPAdapter, MCPUnavailable
from maintidoc.retrieval.models import ModelHub
from maintidoc.retrieval.search import SearchEngine
from maintidoc.retrieval.store import VectorStore
from maintidoc.security.auth import Identity, InvalidToken, create_token, read_token
from maintidoc.security.guard import InjectionClassifier
from maintidoc.security.rbac import (
    Classification,
    Permission,
    Role,
    allowed_classifications,
    can,
    can_approve,
)
from maintidoc.store import AppStore

log = logging.getLogger("maintidoc.api")
WEB = Path(__file__).parent / "web"
MAX_IMAGE_BYTES = 6_000_000
MAX_PDF_BYTES = 80_000_000
Image.MAX_IMAGE_PIXELS = 40_000_000


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=1, max_length=200)


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    thread_id: str = Field(default="", max_length=64, pattern=r"^[\w-]*$")
    image_b64: str = Field(default="", max_length=MAX_IMAGE_BYTES * 4 // 3 + 4)


class Decision(BaseModel):
    decision: Literal["valider", "rejeter"]
    title: str = Field(default="", max_length=140)
    description: str = Field(default="", max_length=4000)
    priority: Literal["", "basse", "normale", "haute", "critique"] = ""
    comment: str = Field(default="", max_length=500)


class ClassificationChange(BaseModel):
    classification: Classification


class UserChange(BaseModel):
    role: Role | None = None
    active: bool | None = None


class ChatId(BaseModel):
    chat_id: str = Field(pattern=r"^-?\d{1,20}$")


class LinkRequest(ChatId):
    code: str = Field(pattern=r"^\d{8}$")


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window: float = 60.0) -> None:
        moment, hits = time.monotonic(), self._hits[key]
        while hits and moment - hits[0] > window:
            hits.popleft()
        if len(hits) >= limit:
            raise HTTPException(429, "Trop de demandes : patientez une minute.")
        hits.append(moment)


@lru_cache(maxsize=48)
def _page_image(path: str, digest: str, page: int, dpi: int) -> bytes:
    with pymupdf.open(path) as document:
        if not 1 <= page <= len(document):
            raise IndexError
        return document[page - 1].get_pixmap(dpi=dpi, alpha=False).tobytes("jpg", jpg_quality=80)


def create_app(
    settings: Settings | None = None, *, mcp: MCPAdapter | None = None, llm: LLM | None = None,
    models: ModelHub | None = None,
) -> FastAPI:  # fmt: skip
    use_system_certificates()
    settings = settings or get_settings()
    jwt_secret, bot_key = settings.require_secret("jwt_secret"), settings.require_secret("bot_service_key")
    settings.require_secret("approval_secret")
    store, limiter = AppStore(settings.app_db), RateLimiter()
    mcp = mcp or MCPAdapter(settings.mcp_url, settings.require_secret("mcp_service_token"))
    llm = llm or LLM(settings)
    models = models or ModelHub(settings.models_dir, settings.onnx_threads, settings.reranker)
    context: dict[str, Any] = {}
    ingestion = asyncio.Lock()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        vectors = VectorStore(settings)
        context["vectors"] = vectors
        tools = Tools(
            settings, SearchEngine(settings, vectors, models), llm, mcp,
            InjectionClassifier.load(settings.models_dir / "garde/classifieur.json"),
        )  # fmt: skip
        async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as saver:
            context["conversations"] = Conversations(settings, store, tools, saver)
            yield
        vectors.close()

    app = FastAPI(title="MaintiDoc", version=__version__, lifespan=lifespan, docs_url="/api/docs", redoc_url=None)

    # --- Sécurité transversale -------------------------------------------------------
    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if not request.url.path.startswith("/api/docs"):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; "
                "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
            )
        return response

    @app.exception_handler(MCPUnavailable)
    async def mcp_down(_: Request, exc: MCPUnavailable):
        return JSONResponse({"detail": "La base de maintenance (serveur MCP) est injoignable."}, 503)

    @app.exception_handler(ToolException)
    async def tool_error(_: Request, exc: ToolException):
        return JSONResponse({"detail": str(exc)}, 404)

    bearer = HTTPBearer(auto_error=False)

    def current(credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Identity:
        if credentials is None:
            raise HTTPException(401, "Connexion requise")
        try:
            identity = read_token(credentials.credentials, jwt_secret)
        except InvalidToken as exc:
            raise HTTPException(401, "Session expirée ou invalide") from exc
        # Le rôle est relu en base : une révocation prend effet immédiatement.
        user = store.user(identity.username)
        if not user or not user["active"]:
            raise HTTPException(401, "Compte désactivé")
        return Identity(user["username"], user["role"], identity.channel)

    User = Annotated[Identity, Depends(current)]

    def require(permission: Permission):
        def check(user: User) -> Identity:
            if not can(user.role, permission):
                store.log(user.username, "acces", "refuse", permission=permission.value)
                raise HTTPException(403, "Votre rôle ne permet pas cette action")
            return user

        return Depends(check)

    def bot(x_service_key: Annotated[str, Header()] = "") -> None:
        if not hmac.compare_digest(x_service_key.encode(), bot_key.encode()):
            raise HTTPException(401, "Clé de service invalide")

    def conversations() -> Conversations:
        return context["conversations"]

    # --- Session -----------------------------------------------------------------------
    @app.post("/api/login")
    def login(body: Login, request: Request) -> dict[str, Any]:
        limiter.check(f"login:{request.client.host if request.client else '-'}", 10)
        user = store.authenticate(body.username, body.password)
        if user is None:
            store.log(body.username.lower()[:60], "connexion", "echec")
            raise HTTPException(401, "Identifiant ou mot de passe incorrect")
        store.log(user["username"], "connexion")
        token = create_token(Identity(user["username"], user["role"]), jwt_secret, settings.token_minutes)
        return {"token": token, "user": _profile(user)}

    def _profile(user: dict[str, Any]) -> dict[str, Any]:
        return {
            "username": user["username"], "name": user["name"], "role": user["role"],
            "permissions": sorted(p.value for p in Permission if can(user["role"], p)),
            "classifications": allowed_classifications(user["role"]),
        }  # fmt: skip

    @app.get("/api/me")
    def me(user: User) -> dict[str, Any]:
        return _profile(store.user(user.username))

    # --- Conversation --------------------------------------------------------------------
    def _checked_image(data: str) -> str:
        if not data:
            return ""
        try:
            raw = base64.b64decode(data, validate=True)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in ("JPEG", "PNG", "WEBP"):
                    raise HTTPException(415, "Formats acceptés : JPEG, PNG et WebP")
                image = image.convert("RGB")
                image.thumbnail((1600, 1600))
                buffer = io.BytesIO()
                image.save(buffer, "JPEG", quality=85)  # réencodage : supprime aussi les métadonnées EXIF
        except (binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
            raise HTTPException(422, "Image illisible") from exc
        return base64.b64encode(buffer.getvalue()).decode()

    async def _turn(user: Identity, body: Question):
        thread_id = body.thread_id or uuid.uuid4().hex
        try:
            async for event in conversations().ask(user, thread_id, body.question.strip(), _checked_image(body.image_b64)):
                yield event
        except (Forbidden, HTTPException) as exc:
            yield {"type": "erreur", "texte": getattr(exc, "detail", None) or str(exc)}
        except Exception:
            log.exception("échec d'un tour")
            store.log(user.username, "question", "erreur")
            yield {"type": "erreur", "texte": "Une erreur interne est survenue. Réessayez."}

    @app.post("/api/chat")
    async def chat(body: Question, user: Annotated[Identity, require(Permission.ASK)]) -> StreamingResponse:
        limiter.check(f"chat:{user.username}", settings.rate_limit_per_minute)

        async def stream():
            async for event in _turn(user, body):
                yield sse(event)

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    @app.post("/api/ask")
    async def ask(body: Question, user: Annotated[Identity, require(Permission.ASK)]) -> dict[str, Any]:
        """Version sans flux, utilisée par le bot Telegram."""
        limiter.check(f"chat:{user.username}", settings.rate_limit_per_minute)
        last: dict[str, Any] = {}
        async for event in _turn(user, body):
            last = event
        if last.get("type") == "erreur":
            raise HTTPException(500, last["texte"])
        return last

    # --- Validations humaines ----------------------------------------------------------------
    @app.get("/api/approvals")
    def approvals(user: Annotated[Identity, require(Permission.PREPARE_TICKET)], pending: bool = True):
        everyone = can(user.role, Permission.APPROVE_CRITICAL)
        rows = store.approvals(None if everyone else user.username, pending)
        return [{**r, "can_approve": can_approve(user.role, r["priority"])} for r in rows]

    @app.post("/api/approvals/{approval_id}")
    async def decide(
        approval_id: str, body: Decision, user: Annotated[Identity, require(Permission.APPROVE_TICKET)]
    ) -> dict[str, Any]:
        changes = {"title": body.title.strip(), "description": body.description.strip(), "priority": body.priority}
        try:
            return await conversations().decide(user, approval_id, body.decision, changes, body.comment)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Forbidden as exc:
            raise HTTPException(403, str(exc)) from exc
        except ApprovalConflict as exc:
            raise HTTPException(409, str(exc)) from exc

    # --- Maintenance (toujours par MCP) ---------------------------------------------------------
    @app.get("/api/equipment")
    async def equipment(_: Annotated[Identity, require(Permission.READ_HISTORY)], q: str = "", limit: int = 30):
        return await mcp.call("search_equipment", query=q[:40], limit=max(1, min(limit, 100)))

    @app.get("/api/equipment/{equipment_id}")
    async def equipment_detail(
        equipment_id: str, _: Annotated[Identity, require(Permission.READ_HISTORY)], ata: str = "", keyword: str = ""
    ):
        key = equipment_id[:20]
        history, tickets = await asyncio.gather(
            mcp.call("get_equipment_history", equipment_id=key, limit=40, ata=ata[:4], keyword=keyword[:40]),
            mcp.call("get_open_tickets", equipment_id=key, limit=50),
        )
        return {**history, "tickets": tickets["tickets"]}

    @app.get("/api/tickets")
    async def tickets(_: Annotated[Identity, require(Permission.READ_TICKETS)], limit: int = 60):
        return await mcp.call("get_open_tickets", limit=max(1, min(limit, 100)))

    @app.get("/api/tickets/{ticket_id}")
    async def ticket(ticket_id: str, _: Annotated[Identity, require(Permission.READ_TICKETS)]):
        return await mcp.call("get_ticket", ticket_id=ticket_id[:60])

    # --- Documents ---------------------------------------------------------------------------------
    def _document(doc_id: str, user: Identity) -> dict[str, Any]:
        document = store.document(doc_id)
        # Même réponse pour « absent » et « interdit » : l'existence d'un document restreint ne fuit pas.
        if document is None or document["classification"] not in allowed_classifications(user.role):
            raise HTTPException(404, "Document introuvable")
        return document

    @app.get("/api/documents")
    def documents(user: User) -> list[dict[str, Any]]:
        hidden = ("path",)
        rows = store.documents(allowed_classifications(user.role))
        return [{k: v for k, v in r.items() if k not in hidden} for r in rows]

    @app.get("/api/documents/{doc_id}/pages/{page}")
    def page_image(doc_id: str, page: int, user: User, dpi: int = 90) -> Response:
        document = _document(doc_id, user)
        try:
            data = _page_image(document["path"], document["sha256"], page, max(50, min(dpi, 160)))
        except IndexError as exc:
            raise HTTPException(404, "Page introuvable") from exc
        return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})

    @app.get("/api/figures/{doc_id}/{name}")
    def figure(doc_id: str, name: str, user: User) -> FileResponse:
        _document(doc_id, user)
        path = settings.figures_dir / doc_id / name
        if not re.fullmatch(r"p\d{4}_\d+\.jpg", name) or not path.exists():
            raise HTTPException(404, "Figure introuvable")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})

    @app.post("/api/documents", status_code=201)
    async def upload(
        user: Annotated[Identity, require(Permission.MANAGE_DOCUMENTS)],
        file: Annotated[UploadFile, File()],
        title: Annotated[str, Form(min_length=3, max_length=160)],
        classification: Annotated[Classification, Form()] = Classification.INTERNE,
    ) -> dict[str, Any]:
        data = await file.read(MAX_PDF_BYTES + 1)
        if len(data) > MAX_PDF_BYTES:
            raise HTTPException(413, "PDF trop volumineux (80 Mo au maximum)")
        try:
            with pymupdf.open(stream=data, filetype="pdf") as document:
                if document.needs_pass or not len(document):
                    raise ValueError
        except Exception as exc:
            raise HTTPException(422, "Le fichier n'est pas un PDF lisible") from exc
        stem = re.sub(r"[^\w-]+", "_", Path(file.filename or "manuel").stem)[:60].strip("_") or "manuel"
        doc_id = f"DEPOT_{stem}"
        path = settings.data_dir / "depots" / f"{doc_id}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        async with ingestion:
            report = await asyncio.to_thread(
                ingest_pdf, path, doc_id=doc_id, title=title, classification=classification.value,
                source=f"Dépôt de {user.username}", licence="Non précisée", settings=settings, store=store,
                vectors=context["vectors"], models=models,
            )  # fmt: skip
        store.log(user.username, "depot_document", document=doc_id, passages_suspects=report.suspicious)
        return report.__dict__

    @app.patch("/api/documents/{doc_id}")
    def classify(doc_id: str, body: ClassificationChange, user: Annotated[Identity, require(Permission.MANAGE_DOCUMENTS)]):
        _document(doc_id, user)
        # Base d'abord : elle protège les pages, et la recherche suit.
        store.set_classification(doc_id, body.classification)
        context["vectors"].set_classification(doc_id, body.classification)
        store.log(user.username, "classification", document=doc_id, niveau=body.classification.value)
        return {"id": doc_id, "classification": body.classification}

    @app.delete("/api/documents/{doc_id}", status_code=204)
    def remove(doc_id: str, user: Annotated[Identity, require(Permission.MANAGE_DOCUMENTS)]) -> None:
        document = _document(doc_id, user)
        context["vectors"].delete_document(doc_id)
        store.delete_document(doc_id)
        if doc_id.startswith("DEPOT_"):
            Path(document["path"]).unlink(missing_ok=True)
        store.log(user.username, "suppression_document", document=doc_id)

    # --- Administration ---------------------------------------------------------------------------------
    @app.get("/api/users")
    def users(_: Annotated[Identity, require(Permission.MANAGE_USERS)]):
        return store.users()

    @app.patch("/api/users/{username}")
    def change_user(username: str, body: UserChange, user: Annotated[Identity, require(Permission.MANAGE_USERS)]):
        if username == user.username:
            raise HTTPException(409, "Vous ne pouvez pas modifier votre propre compte")
        if not store.set_user_state(username, role=body.role, active=body.active):
            raise HTTPException(404, "Compte introuvable")
        store.log(user.username, "compte", compte=username, role=body.role, actif=body.active)
        return store.user(username)

    @app.get("/api/audit")
    def audit(_: Annotated[Identity, require(Permission.READ_AUDIT)], limit: int = 100):
        return {"intact": store.audit_is_intact(), "events": store.audit(max(1, min(limit, 500)))}

    @app.get("/api/evaluation")
    def evaluation(_: Annotated[Identity, require(Permission.READ_AUDIT)]) -> dict[str, Any]:
        folder = settings.data_dir / "evaluation"
        return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.json"))}

    @app.get("/api/status")
    async def status(_: User) -> dict[str, Any]:
        try:
            maintenance = await mcp.read_resource("maintidoc://statistiques")
        except MCPUnavailable:
            maintenance = None
        index = await asyncio.to_thread(context["vectors"].count)
        return {
            "version": __version__, "index": index, "maintenance": maintenance,
            "modele": llm.name, "modele_pret": await llm.ready(), "reranker": settings.reranker,
            "qdrant": "embarqué" if context["vectors"].embedded else "serveur",
        }  # fmt: skip

    # --- Telegram -----------------------------------------------------------------------------------------
    @app.post("/api/telegram/code")
    def telegram_code(user: User) -> dict[str, Any]:
        limiter.check(f"code:{user.username}", 5)
        return {"code": store.telegram_code(user.username), "minutes": 10}

    @app.post("/api/telegram/link", dependencies=[Depends(bot)])
    def telegram_link(body: LinkRequest) -> dict[str, str]:
        limiter.check(f"link:{body.chat_id}", 5)
        username = store.link_telegram(body.chat_id, body.code)
        if username is None:
            raise HTTPException(404, "Code incorrect ou expiré")
        store.log(username, "liaison_telegram")
        return {"username": username}

    @app.post("/api/telegram/unlink", dependencies=[Depends(bot)])
    def telegram_unlink(body: ChatId) -> dict[str, bool]:
        return {"removed": store.unlink_telegram(body.chat_id)}

    @app.post("/api/telegram/session", dependencies=[Depends(bot)])
    def telegram_session(body: ChatId) -> dict[str, Any]:
        """Échange un compte Telegram lié contre un jeton court, avec les droits de l'utilisateur."""
        user = store.telegram_user(body.chat_id)
        if user is None:
            raise HTTPException(404, "Compte non lié")
        token = create_token(Identity(user["username"], user["role"], "telegram"), jwt_secret, 15)
        return {"token": token, "user": _profile(user)}

    # --- Exploitation ----------------------------------------------------------------------------------------
    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/metrics")
    def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
    return app
