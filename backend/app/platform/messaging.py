"""MessageTransport (spec 3): named queues with MQ semantics, backed by SQLite.

put(queue, payload, correlation_id, reply_to) -> message id
get(queue) claims the oldest ready message (at most one consumer gets it)
complete(msg) marks it done; fail(msg, error) counts a backout and, after BACKOUT_THRESHOLD failures,
moves it to "<queue>.backout" and raises an operations alert. Backout messages can be replayed.

A real MQ connector implements the same five calls.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Protocol

from sqlalchemy import JSON, DateTime, Integer, String, Text, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.context import get_ctx
from app.core.db import Entity, utcnow

BACKOUT_THRESHOLD = 3


class MqMessage(Entity):
    __tablename__ = "mq_message"
    queue: Mapped[str] = mapped_column(String(80), index=True)
    msg_id: Mapped[str] = mapped_column(String(36), index=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    reply_to: Mapped[str | None] = mapped_column(String(80), nullable=True)
    msg_type: Mapped[str] = mapped_column(String(20), default="")  # FTREQ | FTRINF | FTRREP | ...
    payload: Mapped[str] = mapped_column(Text)
    headers_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(12), default="ready", index=True)  # ready | taken | done | backout
    backout_count: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    put_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    taken_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    origin_queue: Mapped[str | None] = mapped_column(String(80), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)  # request correlation id for end-to-end tracing


class MessageTransport(Protocol):
    async def put(self, session: AsyncSession, queue: str, payload: str, *, correlation_id: str | None = None,
                  reply_to: str | None = None, msg_type: str = "", headers: dict | None = None) -> str: ...
    async def get(self, session: AsyncSession, queue: str) -> MqMessage | None: ...
    async def complete(self, session: AsyncSession, msg: MqMessage) -> None: ...
    async def fail(self, session: AsyncSession, msg: MqMessage, error: str) -> bool: ...
    async def replay(self, session: AsyncSession, msg_id: str) -> MqMessage: ...


class SqliteQueue:
    async def put(self, session: AsyncSession, queue: str, payload: str, *, correlation_id: str | None = None,
                  reply_to: str | None = None, msg_type: str = "", headers: dict | None = None) -> str:
        mid = str(uuid.uuid4())
        session.add(MqMessage(queue=queue, msg_id=mid, correlation_id=correlation_id, reply_to=reply_to, msg_type=msg_type,
                              payload=payload, headers_json=headers or {}, trace_id=get_ctx().correlation_id))
        await session.flush()
        return mid

    async def get(self, session: AsyncSession, queue: str) -> MqMessage | None:
        row = (await session.execute(select(MqMessage).where(MqMessage.queue == queue, MqMessage.status == "ready")
                                     .order_by(MqMessage.put_at, MqMessage.created_at).limit(1))).scalars().first()
        if row is None:
            return None
        res = await session.execute(update(MqMessage).where(MqMessage.id == row.id, MqMessage.status == "ready")
                                    .values(status="taken", taken_at=utcnow()))
        if res.rowcount != 1:
            return None
        await session.refresh(row)
        return row

    async def complete(self, session: AsyncSession, msg: MqMessage) -> None:
        msg.status = "done"
        msg.done_at = utcnow()

    async def fail(self, session: AsyncSession, msg: MqMessage, error: str) -> bool:
        """Count a failed attempt. Returns True when the message moved to the backout queue."""
        msg.backout_count += 1
        msg.last_error = error[:2000]
        if msg.backout_count >= BACKOUT_THRESHOLD:
            msg.origin_queue = msg.queue
            msg.queue = f"{msg.queue}.backout"
            msg.status = "backout"
            from app.platform.notifications import notify_ops
            await notify_ops(session, "Message moved to backout queue",
                             f"{msg.msg_type or 'Message'} {msg.msg_id[:8]} on {msg.origin_queue} failed {msg.backout_count} times: {error[:200]}",
                             "/ops/messages")
            return True
        msg.status = "ready"
        return False

    async def replay(self, session: AsyncSession, msg_id: str) -> MqMessage:
        from app.core.errors import Conflict, NotFound
        msg = (await session.execute(select(MqMessage).where(or_(MqMessage.id == msg_id, MqMessage.msg_id == msg_id)))).scalars().first()
        if msg is None:
            raise NotFound("Message not found.")
        if msg.status != "backout":
            raise Conflict("Only messages on a backout queue can be replayed.")
        msg.queue = msg.origin_queue or msg.queue.removesuffix(".backout")
        msg.status = "ready"
        msg.backout_count = 0
        msg.put_at = utcnow()
        return msg


transport: MessageTransport = SqliteQueue()


async def queue_stats(session: AsyncSession) -> list[dict]:
    rows = (await session.execute(select(MqMessage.queue, MqMessage.status, func.count(), func.min(MqMessage.put_at))
                                  .group_by(MqMessage.queue, MqMessage.status))).all()
    out: dict[str, dict] = {}
    now = utcnow()
    for q, st, n, oldest in rows:
        d = out.setdefault(q, {"queue": q, "depth": 0, "in_flight": 0, "done": 0, "backout": 0, "oldest_age_seconds": None})
        if st == "ready":
            d["depth"] += n
            d["oldest_age_seconds"] = int((now - oldest).total_seconds()) if oldest else None
        elif st == "taken":
            d["in_flight"] += n
        elif st == "done":
            d["done"] += n
        elif st == "backout":
            d["backout"] += n
            d["depth"] += n
            d["oldest_age_seconds"] = int((now - oldest).total_seconds()) if oldest else None
    return sorted(out.values(), key=lambda d: d["queue"])


def serialize(m: MqMessage, with_payload: bool = False) -> dict:
    d = {"id": m.id, "msg_id": m.msg_id, "queue": m.queue, "type": m.msg_type, "correlation_id": m.correlation_id, "reply_to": m.reply_to,
         "status": m.status, "backout_count": m.backout_count, "last_error": m.last_error, "put_at": m.put_at, "taken_at": m.taken_at,
         "done_at": m.done_at, "origin_queue": m.origin_queue, "trace_id": m.trace_id, "headers": m.headers_json}
    if with_payload:
        d["payload"] = m.payload
    return d
