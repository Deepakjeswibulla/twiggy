"""Chat endpoints: streaming (SSE) and a synchronous variant used by evals."""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..agent.orchestrator import GenieOrchestrator
from ..db import SessionLocal, get_db
from ..deps import authenticate_token, get_current_user
from ..models import Conversation, Message, User
from ..schemas import ChatRequest

router = APIRouter(prefix="/api", tags=["chat"])
logger = logging.getLogger("twiggy.chat")


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return authorization.split(" ", 1)[1].strip()


def _get_or_create_conversation(db: Session, user: User, conversation_id: int | None) -> Conversation:
    if conversation_id is not None:
        conv = db.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user.id:
            raise HTTPException(status_code=404, detail="conversation not found")
        return conv
    conv = Conversation(user_id=user.id, title="New chat", state="{}")
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return conv


@router.post("/chat")
async def chat(
    body: ChatRequest,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    """Stream a Genie turn as Server-Sent Events.

    Event shapes: trace | token | cart | preview | deals | order | error | done.
    """
    token = _bearer(authorization)
    user = authenticate_token(db, token)
    if user is None:
        raise HTTPException(status_code=401, detail="Invalid or expired token")
    conversation = _get_or_create_conversation(db, user, body.conversation_id)
    conversation_id = conversation.id
    user_id = user.id
    message = body.message.strip()
    if not message:
        raise HTTPException(status_code=422, detail="message must not be empty")

    async def event_stream():
        from ..db import SessionLocal as _Session

        local_db = _Session()
        try:
            local_user = local_db.get(User, user_id)
            conv = local_db.get(Conversation, conversation_id)
            queue: list[dict] = []

            async def emit(event: dict) -> None:
                queue.append(event)

            orchestrator = GenieOrchestrator(local_db, local_user, token, conv, emit)

            import asyncio

            task = asyncio.create_task(orchestrator.run(message))
            sent = 0
            while True:
                while sent < len(queue):
                    event = queue[sent]
                    sent += 1
                    yield f"data: {json.dumps(event, default=str)}\n\n"
                if task.done():
                    break
                await asyncio.sleep(0.02)
            while sent < len(queue):
                yield f"data: {json.dumps(queue[sent], default=str)}\n\n"
                sent += 1
            try:
                result = task.result()
                yield f"data: {json.dumps({'type': 'result', 'reply': result['reply'], 'mode': result['mode'], 'latency_ms': result['latency_ms']}, default=str)}\n\n"
            except Exception as exc:  # noqa: BLE001
                logger.exception("chat turn failed")
                yield f"data: {json.dumps({'type': 'error', 'message': str(exc)[:300]})}\n\n"
        finally:
            local_db.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@router.post("/chat/sync")
def chat_sync(body: ChatRequest, authorization: str | None = Header(default=None)):
    """Non-streaming turn: returns the reply, the tool trace and the final state.

    Used by the evaluation harness and simple clients.
    """
    import asyncio

    token = _bearer(authorization)
    db = SessionLocal()
    try:
        user = authenticate_token(db, token)
        if user is None:
            raise HTTPException(status_code=401, detail="Invalid or expired token")
        conversation = _get_or_create_conversation(db, user, body.conversation_id)
        events: list[dict] = []

        async def emit(event: dict) -> None:
            events.append(event)

        orchestrator = GenieOrchestrator(db, user, token, conversation, emit)
        result = asyncio.run(orchestrator.run(body.message.strip()))
        return {
            "conversation_id": conversation.id,
            "reply": result["reply"],
            "intent": result.get("intent"),
            "mode": result["mode"],
            "latency_ms": result["latency_ms"],
            "usage": result["usage"],
            "events": events,
            "trace": [e for e in events if e.get("type") == "trace"],
        }
    finally:
        db.close()


@router.get("/conversations")
def list_conversations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Conversation)
        .filter(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc())
        .limit(50)
        .all()
    )
    out = []
    for c in rows:
        last = (
            db.query(Message)
            .filter(Message.conversation_id == c.id)
            .order_by(Message.id.desc())
            .first()
        )
        count = db.query(Message).filter(Message.conversation_id == c.id).count()
        out.append(
            {
                "id": c.id,
                "title": c.title,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                "created_at": c.created_at.isoformat() if c.created_at else None,
                "message_count": count,
                "last_message": (last.content[:80] if last and last.content else ""),
            }
        )
    return {"conversations": out}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user.id:
        raise HTTPException(status_code=404, detail="conversation not found")
    messages = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.id)
        .all()
    )
    return {
        "id": conv.id,
        "title": conv.title,
        "messages": [
            {
                "id": m.id,
                "role": m.role,
                "content": m.content,
                "trace": json.loads(m.trace or "[]"),
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            for m in messages
        ],
    }
