"""Client Telegram : mêmes réponses, mêmes droits et même validation humaine que l'application web.

Le bot ne contient aucune logique métier. Il appelle l'API au nom de l'utilisateur lié, avec un
jeton de 15 minutes, et n'accepte que les conversations privées.
"""

from __future__ import annotations

import base64
import html
import logging
import re
import sys
import uuid
from typing import Any

import httpx
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, InvalidToken
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from maintidoc import use_system_certificates
from maintidoc.config import Settings, get_settings

log = logging.getLogger("maintidoc.telegram")
LIMIT = 3900  # Telegram refuse les messages de plus de 4096 caractères

HELP = """<b>MaintiDoc</b>, votre assistant de maintenance.

Écrivez une question ou envoyez une photo avec une légende.

/historique N611SK : défauts d'un appareil
/tickets : tickets ouverts
/nouveau : nouvelle conversation
/lier 12345678 : lier votre compte
/delier : supprimer la liaison"""

NOT_LINKED = """Votre compte n'est pas lié.
Dans l'application web, ouvrez « Compte », obtenez un code, puis envoyez ici : <code>/lier votre-code</code>"""


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Api:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self.key = settings.require_secret("bot_service_key")
        self.http = httpx.AsyncClient(base_url=settings.api_url, timeout=settings.llm_timeout * 2, transport=transport)

    async def _send(self, method: str, path: str, **options: Any) -> httpx.Response:
        try:
            response = await self.http.request(method, path, **options)
        except httpx.HTTPError as exc:
            raise ApiError(0, "Le serveur MaintiDoc ne répond pas. Réessayez plus tard.") from exc
        if response.is_error:
            try:
                detail = response.json()["detail"]
            except (ValueError, KeyError):
                detail = ""
            raise ApiError(response.status_code, detail if isinstance(detail, str) and detail else "Demande refusée.")
        return response

    async def service(self, path: str, **body: Any) -> dict[str, Any]:
        return (await self._send("POST", path, json=body, headers={"X-Service-Key": self.key})).json()

    async def user(self, chat_id: int, method: str, path: str, **options: Any) -> httpx.Response:
        session = await self.service("/api/telegram/session", chat_id=str(chat_id))
        return await self._send(method, path, headers={"Authorization": f"Bearer {session['token']}"}, **options)


def to_html(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", html.escape(text, quote=False))


def split_message(text: str, limit: int = LIMIT) -> list[str]:
    """Coupe entre deux lignes : une balise HTML n'est jamais ouverte dans un message et fermée dans l'autre."""
    parts, current = [], ""
    for line in text.split("\n"):
        line = line if len(line) <= limit else html.escape(html.unescape(re.sub(r"</?b>", "", line))[: limit // 2]) + "…"
        if current and len(current) + len(line) + 1 > limit:
            parts.append(current)
            current = ""
        current = f"{current}\n{line}" if current else line
    return [*parts, current] if current.strip() else parts


def sources_text(answer: dict[str, Any]) -> str:
    cited = set((answer.get("verification") or {}).get("cited") or [])
    lines = [
        f"[{p['number']}] {html.escape(p['title'], quote=False)}, page {p['page']}"
        for p in answer.get("preuves", [])
        if p["number"] in cited
    ]
    return "\n\n<b>Sources</b>\n" + "\n".join(lines) if lines else ""


def draft_text(draft: dict[str, str]) -> str:
    clean = {k: html.escape(str(v), quote=False) for k, v in draft.items()}
    return (
        f"<b>Ticket à valider</b>\nAppareil : {clean['equipment_id']}\nTitre : {clean['title']}\n"
        f"Priorité : {clean['priority']}\nDescription : {clean['description'][:1500]}\n\n"
        "Rien n'est créé sans votre validation."
    )


class MaintiDocBot:
    def __init__(self, api: Api):
        self.api = api

    def register(self, app: Application) -> None:
        private = filters.ChatType.PRIVATE
        for names, handler in {
            ("start", "aide", "help"): self.start, ("lier",): self.link, ("delier",): self.unlink,
            ("nouveau",): self.new, ("historique",): self.history, ("tickets",): self.tickets,
        }.items():  # fmt: skip
            app.add_handler(CommandHandler(list(names), handler, filters=private))
        app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, self.text))
        app.add_handler(MessageHandler(private & (filters.PHOTO | filters.Document.IMAGE), self.photo))
        app.add_handler(CallbackQueryHandler(self.decide, pattern=r"^(ok|no):[0-9a-f]{32}$"))
        app.add_error_handler(self.failed)

    # --- Commandes -------------------------------------------------------------------
    async def start(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(HELP, parse_mode=ParseMode.HTML)

    async def link(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        code = "".join(context.args or [])
        if not re.fullmatch(r"\d{8}", code):
            await update.effective_message.reply_text("Envoyez /lier suivi du code à 8 chiffres.")
            return
        result = await self.api.service("/api/telegram/link", chat_id=str(update.effective_chat.id), code=code)
        await update.effective_message.reply_text(f"Compte « {result['username']} » lié. Posez votre question.")

    async def unlink(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        result = await self.api.service("/api/telegram/unlink", chat_id=str(update.effective_chat.id))
        await update.effective_message.reply_text(
            "Liaison supprimée." if result["removed"] else "Aucun compte n'était lié."
        )

    async def new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        context.chat_data.pop("thread", None)
        await update.effective_message.reply_text("Nouvelle conversation. Quelle est votre question ?")

    async def history(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not context.args:
            await update.effective_message.reply_text("Indiquez l'immatriculation, par exemple /historique N611SK")
            return
        await self._ask(update, context, f"Historique de {context.args[0][:12]} {' '.join(context.args[1:])[:60]}".strip())

    async def tickets(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._ask(update, context, "Quels sont les tickets ouverts dans la flotte ?")

    # --- Questions ----------------------------------------------------------------------
    async def text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await self._ask(update, context, update.effective_message.text[:2000])

    async def photo(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        message = update.effective_message
        item = message.photo[-1] if message.photo else message.document
        if (item.file_size or 0) > 6_000_000:
            await message.reply_text("Photo trop volumineuse : 6 Mo au maximum.")
            return
        data = await (await item.get_file()).download_as_bytearray()
        question = message.caption or "Que montre cette image et que dit le manuel à ce sujet ?"
        await self._ask(update, context, question[:2000], base64.b64encode(bytes(data)).decode())

    async def _ask(self, update: Update, context: ContextTypes.DEFAULT_TYPE, question: str, image: str = "") -> None:
        chat, message = update.effective_chat, update.effective_message
        thread = context.chat_data.setdefault("thread", uuid.uuid4().hex)
        await chat.send_action(ChatAction.TYPING)
        waiting = await message.reply_text("Recherche en cours…")
        try:
            body = {"question": question, "thread_id": thread, "image_b64": image}
            answer = (await self.api.user(chat.id, "POST", "/api/ask", json=body)).json()
        finally:
            await self._remove(waiting)
        if validation := answer.get("validation"):
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("Valider et créer", callback_data=f"ok:{validation['id']}"),
                InlineKeyboardButton("Rejeter", callback_data=f"no:{validation['id']}"),
            ]])  # fmt: skip
            await message.reply_text(draft_text(validation["draft"]), parse_mode=ParseMode.HTML, reply_markup=keyboard)
            return
        warning = "\n\n⚠️ Citations incomplètes : vérifiez dans le manuel." if answer["statut"] == "a_verifier" else ""
        for part in split_message(to_html(answer["texte"]) + warning + sources_text(answer)):
            await message.reply_text(part, parse_mode=ParseMode.HTML)
        await self._send_page(chat, answer)

    async def _send_page(self, chat, answer: dict[str, Any]) -> None:
        """Joint la première page citée : la preuve se lit directement dans la conversation."""
        cited = (answer.get("verification") or {}).get("cited") or []
        proof = next((p for p in answer.get("preuves", []) if cited and p["number"] == cited[0]), None)
        if proof is None:
            return
        try:
            path = f"/api/documents/{proof['doc_id']}/pages/{proof['page']}?dpi=110"
            page = await self.api.user(chat.id, "GET", path)
            await chat.send_photo(page.content, caption=f"{proof['title'][:180]}, page {proof['page']}")
        except (ApiError, BadRequest):
            log.info("page non jointe")

    # --- Validation humaine ---------------------------------------------------------------
    async def decide(self, update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        action, approval_id = query.data.split(":")
        decision = "valider" if action == "ok" else "rejeter"
        await query.answer()
        try:
            path = f"/api/approvals/{approval_id}"
            result = (await self.api.user(query.message.chat.id, "POST", path, json={"decision": decision})).json()
        except ApiError as exc:
            await query.message.reply_text(str(exc))
            return
        if result.get("validation"):
            await query.message.reply_text(f"Ticket non créé : {result['validation']['error']} Réessayez.")
            return
        await query.edit_message_reply_markup(None)
        await query.message.reply_text(result["texte"])

    @staticmethod
    async def _remove(message) -> None:
        try:
            await message.delete()
        except BadRequest:
            pass

    async def failed(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        error = context.error
        if isinstance(error, ApiError):
            unlinked = error.status == 404 and "lié" in str(error)
            text = NOT_LINKED if unlinked else html.escape(str(error), quote=False)
        else:
            log.error("erreur : %s", type(error).__name__)
            text = "Une erreur est survenue. Réessayez."
        if isinstance(update, Update) and update.effective_message:
            await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def _commands(app: Application) -> None:
    await app.bot.set_my_commands([
        BotCommand("historique", "Défauts d'un appareil"), BotCommand("tickets", "Tickets ouverts"),
        BotCommand("nouveau", "Nouvelle conversation"), BotCommand("lier", "Lier votre compte"),
        BotCommand("delier", "Supprimer la liaison"), BotCommand("aide", "Aide"),
    ])  # fmt: skip


def build_application(settings: Settings, api: Api | None = None) -> Application:
    app = (
        Application.builder()
        .token(settings.telegram_bot_token.get_secret_value())
        .base_url(settings.telegram_base_url)
        .base_file_url(settings.telegram_file_url)
        .concurrent_updates(8)
        .post_init(_commands)
        .build()
    )
    MaintiDocBot(api or Api(settings)).register(app)
    return app


def main() -> None:
    use_system_certificates()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    # httpx journalise les URL, et celles de Telegram contiennent le jeton du bot.
    for name in ("httpx", "httpcore", "telegram"):
        logging.getLogger(name).setLevel(logging.WARNING)
    settings = get_settings()
    if not settings.telegram_bot_token.get_secret_value():
        sys.exit("MAINTIDOC_TELEGRAM_BOT_TOKEN est vide. Créez un bot avec @BotFather, puis copiez son jeton dans .env.")
    try:
        build_application(settings).run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
    except InvalidToken:
        sys.exit("Telegram refuse ce jeton. Vérifiez MAINTIDOC_TELEGRAM_BOT_TOKEN dans .env.")
