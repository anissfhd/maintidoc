"""Pont entre MCP 2.x et LangChain.

langchain-mcp-adapters impose mcp<2 ; ce module convertit donc lui-même les outils MCP en outils
LangChain. Les outils d'écriture sont exclus de ceux que le modèle peut appeler.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx2
from langchain_core.tools import StructuredTool, ToolException
from mcp import Client


class BearerAuth(httpx2.Auth):
    def __init__(self, token: str):
        self._header = f"Bearer {token}"

    def auth_flow(self, request):
        request.headers["Authorization"] = self._header
        yield request


class MCPUnavailable(RuntimeError):
    pass


class MCPAdapter:
    """Ouvre une connexion par appel : l'API survit ainsi à un redémarrage du serveur MCP."""

    def __init__(self, url: str, token: str, timeout: float = 30.0, server: Any = None):
        self.url, self.token, self.timeout = url, token, timeout
        self.server = server  # connexion en mémoire, pour les tests

    def _client(self) -> Client:
        if self.server is not None:
            return Client(self.server)
        # « legacy » : poignée de main initialize et réponses en flux. Certains antivirus (constaté avec
        # Avast) inspectent /mcp et tronquent les réponses JSON simples du mode 2026-07-28 ; les flux passent.
        return Client(self.url, auth=BearerAuth(self.token), read_timeout_seconds=self.timeout, mode="legacy")

    async def _with_client(self, action):
        try:
            async with asyncio.timeout(self.timeout):
                async with self._client() as client:
                    return await action(client)
        except ToolException:
            raise
        except Exception as exc:
            tool_error = _find(exc, ToolException)
            if tool_error:
                raise tool_error from None
            raise MCPUnavailable(f"Serveur MCP injoignable ({type(exc).__name__})") from exc

    async def call(self, name: str, **arguments: Any) -> Any:
        async def action(client: Client):
            result = await client.call_tool(name, arguments)
            text = "\n".join(b.text for b in result.content if getattr(b, "type", "") == "text")
            if result.is_error:
                raise ToolException(text or f"Échec de l'outil {name}")
            data = result.structured_content
            if isinstance(data, dict) and set(data) == {"result"}:
                data = data["result"]
            return data if data is not None else json.loads(text)

        return await self._with_client(action)

    async def read_resource(self, uri: str) -> Any:
        async def action(client: Client):
            result = await client.read_resource(uri)
            return json.loads(result.contents[0].text)

        return await self._with_client(action)

    async def tools(self, read_only: bool = True) -> list[StructuredTool]:
        listed = (await self._with_client(lambda client: client.list_tools())).tools
        return [
            self._convert(tool)
            for tool in listed
            if not read_only or (tool.annotations and tool.annotations.read_only_hint)
        ]

    def _convert(self, tool) -> StructuredTool:
        async def run(**arguments: Any) -> str:
            return json.dumps(await self.call(tool.name, **arguments), ensure_ascii=False)

        return StructuredTool.from_function(
            coroutine=run,
            name=tool.name,
            description=tool.description or tool.name,
            args_schema=tool.input_schema,
            handle_tool_error=True,
        )


def _find(exc: BaseException, kind: type) -> BaseException | None:
    if isinstance(exc, kind):
        return exc
    for inner in getattr(exc, "exceptions", ()):
        if found := _find(inner, kind):
            return found
    return None
