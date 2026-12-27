"""A genuine MCP client used by the Genie orchestrator.

Genie does not call the commerce services directly: it connects to the Twiggy MCP
server over the Streamable HTTP transport and calls the same nine tools an
external assistant would call. In production the transport is HTTP to the
deployed /mcp endpoint; in-process ASGI transport is used by default so the
backend does not have to call its own public URL.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ..config import settings

logger = logging.getLogger("twiggy.mcp_client")


class ToolCallFailed(Exception):
    """The MCP server returned an error result for a tool call."""


class McpToolClient:
    def __init__(self, token: str, *, url: str | None = None, in_process: bool = True):
        self.token = token
        self.url = url or settings.mcp_self_url
        self.in_process = in_process
        self._http: httpx2.AsyncClient | None = None
        self._streams = None
        self._session: ClientSession | None = None
        self._tools: list[dict[str, Any]] | None = None

    async def __aenter__(self) -> "McpToolClient":
        await self.connect()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()

    async def connect(self) -> None:
        headers = {"Authorization": f"Bearer {self.token}"}
        if self.in_process:
            from ..main import app  # local import: avoids an import cycle

            self._http = httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app), base_url="http://twiggy.internal", headers=headers
            )
        else:
            self._http = httpx2.AsyncClient(headers=headers, timeout=60.0)
        self._ctx = streamable_http_client(self.url, http_client=self._http)
        self._streams = await self._ctx.__aenter__()
        read_stream, write_stream = self._streams[0], self._streams[1]
        self._session_ctx = ClientSession(read_stream, write_stream)
        self._session = await self._session_ctx.__aenter__()
        await self._session.initialize()

    async def close(self) -> None:
        for closer in (getattr(self, "_session_ctx", None), getattr(self, "_ctx", None)):
            if closer is not None:
                try:
                    await closer.__aexit__(None, None, None)
                except Exception:  # pragma: no cover - best effort shutdown
                    logger.debug("error while closing MCP client", exc_info=True)
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    async def list_tools(self) -> list[dict[str, Any]]:
        """Tools in OpenAI function-calling shape (name, description, input_schema)."""
        if self._tools is None:
            result = await self._session.list_tools()
            self._tools = [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "input_schema": t.input_schema or {"type": "object", "properties": {}},
                }
                for t in result.tools
            ]
        return self._tools

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        result = await self._session.call_tool(name, arguments or {})
        payload: Any = None
        structured = getattr(result, "structured_content", None)
        if structured is None:
            structured = getattr(result, "structuredContent", None)
        if structured:
            payload = structured
        if payload is None:
            texts = [getattr(c, "text", "") for c in (result.content or [])]
            joined = "\n".join(t for t in texts if t)
            try:
                payload = json.loads(joined) if joined else {}
            except json.JSONDecodeError:
                payload = {"text": joined}
        is_error = getattr(result, "is_error", None)
        if is_error is None:
            is_error = getattr(result, "isError", False)
        if is_error:
            message = payload.get("error") if isinstance(payload, dict) else None
            message = message or (payload.get("text") if isinstance(payload, dict) else None) or str(payload)
            raise ToolCallFailed(str(message))
        return payload if isinstance(payload, dict) else {"result": payload}
