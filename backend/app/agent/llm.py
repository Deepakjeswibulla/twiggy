"""Sarvam chat-completions client (OpenAI-compatible /v2/chat/completions).

- Native tool calling with JSON-schema-validated arguments.
- Streaming (SSE) with incremental text tokens and tool-call delta assembly.
- Retries with backoff on 429/5xx/timeouts; usage and cost accounting.
"""
from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import httpx2

from ..config import settings

logger = logging.getLogger("twiggy.sarvam")


class SarvamError(Exception):
    def __init__(self, message: str, *, status: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass
class LlmResponse:
    content: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)  # {id, name, arguments}
    finish_reason: str | None = None
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""


class SarvamClient:
    """Thin async client around Sarvam's chat-completions endpoint."""

    def __init__(self, api_key: str | None = None, model: str | None = None):
        self.api_key = api_key or settings.sarvam_api_key
        self.model = model or settings.sarvam_chat_model
        self.url = settings.sarvam_base_url.rstrip("/") + settings.sarvam_chat_path

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _headers(self) -> dict[str, str]:
        return {
            "api-subscription-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float = 0.2,
        max_tokens: int = 1024,
        stream: bool = True,
        on_text: Any = None,
    ) -> LlmResponse:
        """One completion. `on_text(delta)` is awaited for each streamed token chunk."""
        body: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if tools:
            body["tools"] = tools
            if tool_choice:
                body["tool_choice"] = tool_choice

        last_error: Exception | None = None
        for attempt in range(settings.sarvam_max_retries + 1):
            try:
                if stream:
                    return await self._stream_request(body, on_text)
                return await self._request(body)
            except SarvamError as exc:
                last_error = exc
                if not exc.retryable or attempt == settings.sarvam_max_retries:
                    raise
                await asyncio.sleep(1.5 * (attempt + 1))
            except (httpx2.TimeoutException, httpx2.TransportError) as exc:
                last_error = exc
                if attempt == settings.sarvam_max_retries:
                    raise SarvamError(f"Sarvam request failed: {exc}") from exc
                await asyncio.sleep(1.5 * (attempt + 1))
        raise SarvamError(f"Sarvam request failed: {last_error}")

    async def _request(self, body: dict[str, Any]) -> LlmResponse:
        async with httpx2.AsyncClient(timeout=settings.sarvam_timeout_seconds) as client:
            resp = await client.post(self.url, headers=self._headers(), json=body)
        if resp.status_code >= 400:
            raise SarvamError(
                f"Sarvam HTTP {resp.status_code}: {resp.text[:300]}",
                status=resp.status_code,
                retryable=resp.status_code in (429, 500, 502, 503, 504),
            )
        data = resp.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        tool_calls = []
        for tc in message.get("tool_calls") or []:
            fn = tc.get("function") or {}
            tool_calls.append(
                {"id": tc.get("id", ""), "name": fn.get("name", ""), "arguments": fn.get("arguments", "{}")}
            )
        return LlmResponse(
            content=message.get("content") or "",
            tool_calls=tool_calls,
            finish_reason=choice.get("finish_reason"),
            usage=data.get("usage") or {},
            model=data.get("model", self.model),
        )

    async def _stream_request(self, body: dict[str, Any], on_text: Any = None) -> LlmResponse:
        content_parts: list[str] = []
        calls: dict[int, dict[str, str]] = {}
        finish_reason = None
        usage: dict[str, int] = {}
        model = self.model
        async with httpx2.AsyncClient(timeout=settings.sarvam_timeout_seconds) as client:
            async with client.stream("POST", self.url, headers=self._headers(), json=body) as resp:
                if resp.status_code >= 400:
                    text = (await resp.aread()).decode(errors="ignore")
                    raise SarvamError(
                        f"Sarvam HTTP {resp.status_code}: {text[:300]}",
                        status=resp.status_code,
                        retryable=resp.status_code in (429, 500, 502, 503, 504),
                    )
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    model = chunk.get("model", model)
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    for choice in chunk.get("choices") or []:
                        delta = choice.get("delta") or {}
                        if delta.get("content"):
                            content_parts.append(delta["content"])
                            if on_text is not None:
                                await on_text(delta["content"])
                        for tc in delta.get("tool_calls") or []:
                            idx = tc.get("index", 0)
                            slot = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] += fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                        if choice.get("finish_reason"):
                            finish_reason = choice["finish_reason"]
        tool_calls = [calls[i] for i in sorted(calls)]
        return LlmResponse(
            content="".join(content_parts),
            tool_calls=tool_calls,
            finish_reason=finish_reason,
            usage=usage,
            model=model,
        )


def validate_tool_arguments(schema: dict[str, Any], arguments: str | dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Parse + validate model-generated arguments against the tool's JSON schema.

    Returns (arguments, error). Nothing from the model is trusted: unknown keys are
    dropped, types are coerced by pydantic, and a validation error means the call is
    not executed.
    """
    from pydantic import ValidationError, create_model

    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments or "{}")
        except json.JSONDecodeError as exc:
            return {}, f"arguments are not valid JSON: {exc}"
    else:
        parsed = arguments or {}
    if not isinstance(parsed, dict):
        return {}, "arguments must be a JSON object"

    properties = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    fields: dict[str, Any] = {}
    type_map = {"string": str, "integer": int, "number": float, "boolean": bool, "object": dict, "array": list}
    for key, prop in properties.items():
        py_type = type_map.get((prop or {}).get("type", "string"), Any)
        default = ... if key in required else None
        fields[key] = (py_type | None if key not in required else py_type, default)
    try:
        model = create_model("ToolArgs", **fields)
        validated = model(**{k: v for k, v in parsed.items() if k in properties})
    except ValidationError as exc:
        return {}, f"invalid arguments: {exc.errors()[:3]}"
    except Exception as exc:  # noqa: BLE001
        return {}, f"could not validate arguments: {exc}"
    cleaned = {k: v for k, v in validated.model_dump().items() if v is not None}
    missing = required - set(cleaned)
    if missing:
        return {}, f"missing required arguments: {sorted(missing)}"
    return cleaned, None
