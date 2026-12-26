"""Outils de test : vraies données (extrait FAA, manuel TO 00-25-232), modèles remplacés par des doublures."""

from __future__ import annotations

import re
import shutil
import zlib
from pathlib import Path

import numpy as np
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult

from maintidoc.agent.llm import LLM
from maintidoc.config import Settings
from maintidoc.maintenance.db import MaintenanceDB
from maintidoc.mcp_adapter import MCPAdapter
from maintidoc.mcp_server import build_server
from maintidoc.store import AppStore

DATA = Path(__file__).parent / "donnees"
MANUAL = DATA / "TO_00-25-232.pdf"
PASSWORD = "mot-de-passe-de-test"


def bag(text: str, size: int) -> np.ndarray:
    """Plongement par sac de mots haché : deux textes qui partagent des mots se ressemblent."""
    vector = np.full(size, 1e-6, dtype=np.float32)
    for word in re.findall(r"\w{3,}", text.lower()):
        vector[zlib.crc32(word[:6].encode()) % size] += 1
    return vector / np.linalg.norm(vector)


class FakeModels:
    """Même interface que ModelHub, sans fichier de modèle."""

    class text:  # noqa: N801
        @staticmethod
        def passages(texts):
            return np.array([bag(t, 384) for t in texts])

        queries = passages

    class clip_text:  # noqa: N801
        @staticmethod
        def embed(texts):
            return np.array([bag(t, 512) for t in texts])

    class clip_image:  # noqa: N801
        @staticmethod
        def embed(images):
            return np.array([bag(f"image {i.size}", 512) for i in images])

    class reranker:  # noqa: N801
        @staticmethod
        def scores(query, passages):
            return np.array([float(bag(query, 384) @ bag(p, 384)) for p in passages], dtype=np.float32)

    class translator:  # noqa: N801
        @staticmethod
        def english(text):
            return text


class ScriptedChat(BaseChatModel):
    """Modèle de langage scénarisé : rend les réponses dans l'ordre et garde les messages reçus."""

    replies: list
    seen: list = []

    @property
    def _llm_type(self) -> str:
        return "scenario"

    def _next(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0) if self.replies else "INFORMATION ABSENTE"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        reply = self._next(messages)
        message = reply if isinstance(reply, AIMessage) else AIMessage(reply)
        return ChatResult(generations=[ChatGeneration(message=message)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        reply = self._next(messages)
        if isinstance(reply, Exception):
            raise reply
        for word in re.findall(r"\S+\s*", reply):
            yield ChatGenerationChunk(message=AIMessageChunk(word))

    def bind_tools(self, tools, **kwargs):
        return self


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None, data_dir=tmp_path, jwt_secret="j" * 40, approval_secret="a" * 40,
        mcp_service_token="m" * 40, bot_service_key="b" * 40, llm_provider="extractif", rate_limit_per_minute=100,
        min_support_score=0.0,  # la doublure du reranker ne comprend pas le français
    )  # fmt: skip


@pytest.fixture(scope="session")
def maintenance_file(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("maintenance") / "maintenance.db"
    MaintenanceDB(path).import_sdr(DATA / "sdr_extrait.csv")
    return path


@pytest.fixture
def maintenance(settings, maintenance_file) -> MaintenanceDB:
    shutil.copy(maintenance_file, settings.maintenance_db)
    return MaintenanceDB(settings.maintenance_db)


@pytest.fixture
def mcp(settings, maintenance) -> MCPAdapter:
    return MCPAdapter("", "", server=build_server(settings, maintenance))


@pytest.fixture
def store(settings) -> AppStore:
    store = AppStore(settings.app_db)
    for role in ("lecteur", "technicien", "superviseur", "admin"):
        store.add_user(role, PASSWORD, role, role.capitalize())
    return store


@pytest.fixture
def scripted(settings):
    def build(*replies) -> LLM:
        return LLM(settings, ScriptedChat(replies=list(replies), seen=[]))

    return build
