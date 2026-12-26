"""Bot Telegram de bout en bout : vraie bibliothèque, vraie API MaintiDoc, serveur Telegram simulé."""

import json
import re

import httpx
import pytest
from pydantic import SecretStr
from telegram import Update
from telegram.request import BaseRequest

from maintidoc.api.main import create_app
from maintidoc.telegram_bot import Api, build_application, split_message, to_html

from .conftest import MANUAL, PASSWORD, FakeModels

CHAT = 4242


class FakeTelegram(BaseRequest):
    """Remplace le réseau : enregistre les appels du bot et répond comme l'API Telegram."""

    def __init__(self):
        self.calls = []

    read_timeout = 5.0

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    async def do_request(self, url, method, request_data=None, **_):
        name = url.rsplit("/", 1)[-1]
        data = dict(request_data.parameters) if request_data else {}
        self.calls.append((name, data))
        result: object = True
        if name == "getMe":
            result = {"id": 1, "is_bot": True, "first_name": "MaintiDoc", "username": "maintidoc_bot"}
        elif name in ("sendMessage", "sendPhoto", "editMessageReplyMarkup"):
            result = {"message_id": len(self.calls), "date": 0, "chat": {"id": CHAT, "type": "private"}, "text": "-"}
        return 200, json.dumps({"ok": True, "result": result}).encode()

    def texts(self):
        return [d["text"] for n, d in self.calls if n == "sendMessage"]


@pytest.fixture
async def bot(settings, store, mcp, scripted):
    settings.telegram_bot_token = SecretStr("1:jeton-de-test")
    api_app = create_app(settings, mcp=mcp, llm=scripted("Le tapis protège contre un choc accidentel [1]."), models=FakeModels())
    async with api_app.router.lifespan_context(api_app):
        api = Api(settings, transport=httpx.ASGITransport(api_app))
        network = FakeTelegram()
        app = build_application(settings, api)
        app.bot._request = (network, network)
        await app.initialize()

        async def send(text=None, chat_type="private", press=None):
            chat = {"id": CHAT, "type": chat_type, "title": "x"}
            person = {"id": CHAT, "is_bot": False, "first_name": "Ana"}
            message = {"message_id": 1, "date": 0, "chat": chat, "from": person, "text": text or "-"}
            if text and text.startswith("/"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
            raw = {"update_id": 1, "message": message}
            if press:
                raw = {"update_id": 1, "callback_query": {"id": "1", "from": person, "chat_instance": "1",
                                                          "data": press, "message": message}}  # fmt: skip
            before = len(network.calls)
            await app.process_update(Update.de_json(raw, app.bot))
            return network.calls[before:]

        send.network, send.api, send.store = network, api, store
        yield send
        await app.shutdown()


async def link(bot, username):
    code = bot.store.telegram_code(username)
    await bot(f"/lier {code}")
    assert "lié" in bot.network.texts()[-1]
    return code


async def test_compte_obligatoire(bot):
    await bot("Historique de N611SK")
    assert "pas lié" in bot.network.texts()[-1]
    await bot("/lier 00000000")
    assert "incorrect" in bot.network.texts()[-1]
    code = await link(bot, "technicien")
    await bot("/delier")
    await bot(f"/lier {code}")  # un code ne sert qu'une fois
    assert "incorrect" in bot.network.texts()[-1]


async def test_historique(bot):
    await link(bot, "technicien")
    calls = await bot("/historique N611SK corrosion")
    assert [n for n, _ in calls][:2] == ["sendChatAction", "sendMessage"]
    assert "<b>N611SK</b>" in bot.network.texts()[-1]


async def test_reponse_avec_page_du_manuel(bot):
    login = await bot.api.http.post("/api/login", json={"username": "admin", "password": PASSWORD})
    with MANUAL.open("rb") as handle:
        await bot.api.http.post(
            "/api/documents", files={"file": ("tapis.pdf", handle, "application/pdf")},
            data={"title": "Tapis isolants", "classification": "interne"},
            headers={"Authorization": f"Bearer {login.json()['token']}"},
        )  # fmt: skip
    await link(bot, "technicien")
    calls = await bot("Insulating matting high voltage protection")
    assert "<b>Sources</b>" in bot.network.texts()[-1] and "page" in bot.network.texts()[-1]
    assert calls[-1][0] == "sendPhoto"


async def test_validation_par_bouton(bot):
    await link(bot, "technicien")
    calls = await bot("Crée un ticket pour N611SK : fuite hydraulique")
    draft = calls[-1][1]
    assert "Ticket à valider" in draft["text"]
    press = re.search(r"ok:[0-9a-f]{32}", str(draft["reply_markup"])).group()
    await bot(press=press)
    assert "créé pour N611SK" in bot.network.texts()[-1]
    await bot(press=press)
    assert "déjà été traitée" in bot.network.texts()[-1]


async def test_ticket_critique_refuse_au_technicien(bot):
    await link(bot, "technicien")
    calls = await bot("Crée un ticket critique pour N611SK : fumée")
    press = re.search(r"ok:[0-9a-f]{32}", str(calls[-1][1]["reply_markup"])).group()
    await bot(press=press)
    assert "superviseur" in bot.network.texts()[-1]


async def test_groupes_ignores(bot):
    await link(bot, "technicien")
    assert await bot("Historique de N611SK", chat_type="group") == []


async def test_cle_de_service_exigee(bot):
    reply = await bot.api.http.post("/api/telegram/session", json={"chat_id": "1"}, headers={"X-Service-Key": "faux"})
    assert reply.status_code == 401


def test_mise_en_forme():
    assert to_html("**gras** <script>") == "<b>gras</b> &lt;script&gt;"
    parts = split_message("\n".join(["ligne"] * 2000), 500)
    assert all(len(p) <= 500 for p in parts) and sum(p.count("ligne") for p in parts) == 2000
