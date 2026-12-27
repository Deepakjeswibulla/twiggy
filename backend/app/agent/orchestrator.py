"""Genie orchestrator: one conversation turn -> a stream of UI events.

Pipeline (identical shape in both modes):

    user message
      -> intent engine (Sarvam structured JSON  |  deterministic rules)
      -> validated IntentResult
      -> executor (MCP tools only)
      -> natural-language reply + UI events

Sarvam and the deterministic fallback share the intent schema, the executor, the
safety engine, the catalog/cart/order services and the MCP tools. The model never
writes to the database; it only chooses an intent and its parameters.
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any

from sqlalchemy.orm import Session

from ..config import settings
from ..models import Conversation, LlmUsage, Message, utcnow
from .executor import GenieExecutor
from .intent_engine import (
    ConversationContext,
    IntentResult,
    deterministic_interpret,
    get_lexicon,
    interpret_with_sarvam,
)
from .llm import SarvamClient
from .mcp_client import McpToolClient

logger = logging.getLogger("twiggy.agent")


class GenieOrchestrator:
    def __init__(self, db: Session, user, token: str, conversation: Conversation, emit):
        self.db = db
        self.user = user
        self.token = token
        self.conversation = conversation
        self.emit = emit
        self.trace: list[dict[str, Any]] = []
        self.usage: dict[str, int] = {}
        self.mode = "live-sarvam" if settings.llm_enabled else "deterministic"

    # ---------------------------------------------------------------------- turn
    async def run(self, message: str) -> dict[str, Any]:
        started = time.time()
        state = _load_state(self.conversation)
        ctx = ConversationContext.from_state(state)
        _drop_expired_confirmation(ctx)
        profile = _profile_dict(self.user)
        self._save_message("user", message)

        client = McpToolClient(self.token)
        try:
            await client.connect()
        except Exception as exc:  # pragma: no cover - transport failure
            logger.exception("MCP client connection failed")
            await self.emit({"type": "error", "message": "I couldn't reach the commerce tools. Please try again."})
            raise RuntimeError(f"MCP connection failed: {exc}") from exc

        try:
            # the cart snapshot is part of the conversational context
            try:
                cart = await client.call_tool("view_cart", {})
                ctx.cart_items = cart.get("items", [])
            except Exception:  # noqa: BLE001 - context refresh is best effort
                logger.debug("cart context refresh failed", exc_info=True)

            intent = await self._interpret(message, ctx, profile)
            await self.emit(
                {
                    "type": "intent",
                    "intent": intent.intent.value,
                    "action": intent.action,
                    "dish_query": intent.dish_query,
                    "filters": intent.filters.model_dump(exclude_none=True),
                    "needs_clarification": intent.needs_clarification,
                    "source": intent.source,
                }
            )
            executor = GenieExecutor(client, ctx, profile, self._emit_with_trace)
            reply = await executor.run(intent)
        finally:
            await client.close()

        await self.emit({"type": "done", "conversation_id": self.conversation.id, "mode": self.mode})
        self._save_message("assistant", reply, trace=self.trace)
        self.conversation.state = json.dumps(ctx.to_state(state), default=str)
        self.conversation.updated_at = utcnow()
        if not self.conversation.title or self.conversation.title == "New chat":
            self.conversation.title = message[:80]
        self.db.commit()
        if self.usage:
            self._record_usage()
        return {
            "reply": reply,
            "mode": self.mode,
            "intent": intent.model_dump(mode="json"),
            "usage": self.usage,
            "latency_ms": int((time.time() - started) * 1000),
            "state": ctx.model_dump(),
        }

    async def _interpret(self, message: str, ctx: ConversationContext, profile: dict) -> IntentResult:
        lex = get_lexicon(self.db)
        if settings.llm_enabled:
            llm = SarvamClient()
            intent = await interpret_with_sarvam(message, ctx, lex, profile, llm, usage=self.usage)
            if intent.source != "sarvam":
                logger.info("sarvam interpretation fell back to deterministic: %s", intent.notes[-1:])
            return intent
        return deterministic_interpret(message, ctx, lex, profile)

    # ------------------------------------------------------------------ tracing
    async def _emit_with_trace(self, event: dict) -> None:
        if event.get("type") == "trace" and event.get("status") == "done":
            self.trace.append({"label": event.get("label"), "status": "done", "detail": event.get("detail")})
        await self.emit(event)

    # -------------------------------------------------------------------- state
    def _record_usage(self) -> None:
        prompt_tokens = self.usage.get("prompt_tokens", 0)
        completion_tokens = self.usage.get("completion_tokens", 0)
        self.db.add(
            LlmUsage(
                user_id=self.user.id,
                conversation_id=self.conversation.id,
                model=settings.sarvam_chat_model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=self.usage.get("total_tokens", prompt_tokens + completion_tokens),
                cost_inr=0.0,
                mode=self.mode,
            )
        )
        self.db.commit()

    def _save_message(self, role: str, content: str, trace: list | None = None) -> Message:
        row = Message(
            conversation_id=self.conversation.id,
            role=role,
            content=content,
            trace=json.dumps(trace or []),
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row


def _drop_expired_confirmation(ctx: ConversationContext) -> None:
    """A resumed conversation must not resurrect an expired preview."""
    pending = ctx.pending_confirmation or {}
    expires = pending.get("expires_at")
    if not expires:
        return
    try:
        from datetime import datetime, timezone

        when = datetime.fromisoformat(str(expires).replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        if when <= datetime.now(timezone.utc):
            ctx.pending_confirmation = None
    except Exception:  # noqa: BLE001
        ctx.pending_confirmation = None


def _load_state(conversation: Conversation) -> dict[str, Any]:
    try:
        state = json.loads(conversation.state or "{}")
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def _profile_dict(user) -> dict[str, Any]:
    profile = user.profile
    try:
        allergens = json.loads(profile.allergens or "[]") if profile else []
    except Exception:
        allergens = []
    return {
        "diet": profile.diet if profile else "nonveg",
        "allergens": allergens,
        "city": profile.city if profile else "Bengaluru",
        "budget": profile.budget if profile else None,
        "address": profile.address if profile else "",
    }
