"""Accès au modèle de langage : Ollama en local, Groq à distance, ou aucun modèle."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage

from maintidoc.config import ConfigurationError, Settings

log = logging.getLogger("maintidoc.llm")
_THINK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL)


class LLMUnavailable(RuntimeError):
    pass


def build_chat_model(settings: Settings) -> BaseChatModel | None:
    if settings.llm_provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=settings.ollama_model, base_url=settings.ollama_url, temperature=0.1, top_p=0.9, top_k=20,
            num_ctx=settings.llm_context, num_predict=settings.llm_max_tokens, seed=42, keep_alive="10m",
            repeat_penalty=1.15,  # un modèle de 2B se répète facilement
        )  # fmt: skip
    if settings.llm_provider == "groq":
        from langchain_groq import ChatGroq

        if not settings.groq_api_key.get_secret_value():
            raise ConfigurationError("MAINTIDOC_GROQ_API_KEY est vide alors que le fournisseur est « groq »")
        return ChatGroq(
            model=settings.groq_model, api_key=settings.groq_api_key, temperature=0.1,
            max_tokens=settings.llm_max_tokens,
        )  # fmt: skip
    return None


class LLM:
    """Un seul appel à la fois : sur CPU, deux générations simultanées se ralentissent mutuellement."""

    def __init__(self, settings: Settings, model: BaseChatModel | None = None):
        self.settings = settings
        self.model = model if model is not None else build_chat_model(settings)
        self._slot = asyncio.Semaphore(1 if settings.llm_provider == "ollama" else 4)

    @property
    def name(self) -> str:
        return {"ollama": self.settings.ollama_model, "groq": self.settings.groq_model}.get(
            self.settings.llm_provider, "extractif"
        )

    @property
    def can_see(self) -> bool:
        return self.settings.llm_provider == "ollama" and "vl" in self.settings.ollama_model.lower()

    async def ready(self) -> bool:
        if self.model is None:
            return False
        if self.settings.llm_provider != "ollama":
            return True
        try:
            async with httpx.AsyncClient(timeout=4) as client:
                tags = (await client.get(f"{self.settings.ollama_url}/api/tags")).json()["models"]
            return any(self.settings.ollama_model == t["name"] for t in tags)
        except (httpx.HTTPError, KeyError, ValueError):
            return False

    async def stream(self, messages: Sequence[BaseMessage]) -> AsyncIterator[str]:
        if self.model is None:
            raise LLMUnavailable("aucun modèle configuré")
        try:
            async with self._slot, asyncio.timeout(self.settings.llm_timeout):
                async for chunk in self.model.astream(list(messages)):
                    if isinstance(chunk.content, str) and chunk.content:
                        yield chunk.content
        except Exception as exc:
            log.warning("modèle indisponible : %s", type(exc).__name__)
            raise LLMUnavailable(type(exc).__name__) from exc

    async def ask(self, messages: Sequence[BaseMessage]) -> str:
        return _THINK.sub("", "".join([part async for part in self.stream(messages)])).strip()

    async def choose_tool(self, messages: Sequence[BaseMessage], tools: list[Any]) -> list[dict[str, Any]]:
        """Le modèle choisit un outil (bind_tools) ; l'exécution reste à la charge du graphe."""
        if self.model is None:
            raise LLMUnavailable("aucun modèle configuré")
        try:
            async with self._slot, asyncio.timeout(self.settings.llm_timeout):
                reply = await self.model.bind_tools(tools).ainvoke(list(messages))
        except Exception as exc:
            raise LLMUnavailable(type(exc).__name__) from exc
        return reply.tool_calls

    async def describe(self, prompt: str, image_b64: str) -> str:
        picture = {"type": "image_url", "image_url": f"data:image/jpeg;base64,{image_b64}"}
        return await self.ask([HumanMessage(content=[{"type": "text", "text": prompt}, picture])])
