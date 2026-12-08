"""Append-only, hash-chained audit log (spec 5.4).

hash = sha512(prev_hash + canonical_json(row)). Appends are serialised by a process lock held
from the first audit write in a session until that session's transaction ends, so the chain
stays linear even with concurrent requests (SQLite serialises writers anyway).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import Any

from sqlalchemy import event, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import get_ctx
from app.core.db import utcnow
from app.platform.models import AuditEvent

GENESIS = "0" * 128
SENSITIVE_KEYS = ("password", "secret", "totp", "account_number", "account_enc", "iban", "token",
                  "receiver_account", "account_full", "report_password")

_locks: dict = {}


def _get_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lk = _locks.get(id(loop))
    if lk is None:
        lk = _locks[id(loop)] = asyncio.Lock()
    return lk


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def mask_sensitive(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(s in kl for s in SENSITIVE_KEYS):
                if v in (None, ""):
                    out[k] = v
                elif kl.endswith("_enc") or any(x in kl for x in ("password", "secret", "totp", "token")):
                    out[k] = "••••"
                else:
                    out[k] = "••••" + str(v)[-4:]
            else:
                out[k] = mask_sensitive(v)
        return out
    if isinstance(obj, list):
        return [mask_sensitive(x) for x in obj]
    return obj


def _plain(obj: Any) -> Any:
    if obj is None:
        return None
    return json.loads(json.dumps(obj, default=str))


def row_payload(e: AuditEvent) -> dict:
    return {
        "seq": e.seq, "id": e.id, "occurred_at": e.occurred_at.isoformat(timespec="microseconds"),
        "actor_id": e.actor_id, "actor_realm": e.actor_realm, "company_id": e.company_id,
        "on_behalf_company_id": e.on_behalf_company_id, "channel": e.channel, "action": e.action,
        "entity_type": e.entity_type, "entity_id": e.entity_id, "summary": e.summary, "link": e.link,
        "before_json": e.before_json, "after_json": e.after_json, "reason": e.reason, "outcome": e.outcome,
        "ip": e.ip, "user_agent": e.user_agent, "correlation_id": e.correlation_id,
    }


def compute_hash(prev_hash: str, e: AuditEvent) -> str:
    return hashlib.sha512((prev_hash + canonical_json(row_payload(e))).encode()).hexdigest()


async def _acquire(session: AsyncSession) -> None:
    if session.info.get("audit_lock_token"):
        return
    # Lock order must be the same everywhere: database write lock first, then the chain lock. Otherwise session A can hold
    # the chain lock and wait for SQLite's write lock while session B holds that write lock and waits for the chain lock
    # (a deadlock that only ends when SQLite's busy timeout fails one of them). On SQLite a no-op UPDATE starts the
    # write transaction, so by the time we take the chain lock no other session can be holding the database write lock.
    if session.sync_session.get_bind().dialect.name == "sqlite":
        await session.execute(text("UPDATE audit_event SET seq = seq WHERE 1 = 0"))
    lock = _get_lock()
    await lock.acquire()
    token = uuid.uuid4().hex
    session.info["audit_lock_token"] = token

    def _release(sess, transaction):  # noqa: ANN001
        if transaction.parent is None and sess.info.get("audit_lock_token") == token:
            sess.info.pop("audit_lock_token", None)
            sess.info.pop("audit_last", None)
            if lock.locked():
                lock.release()

    event.listen(session.sync_session, "after_transaction_end", _release)
    last = (await session.execute(select(AuditEvent.seq, AuditEvent.hash).order_by(AuditEvent.seq.desc()).limit(1))).first()
    session.info["audit_last"] = (last[0], last[1]) if last else (0, GENESIS)


async def record(session: AsyncSession, action: str, *, entity_type: str | None = None, entity_id: str | None = None,
                 before: Any = None, after: Any = None, summary: str = "", link: str | None = None,
                 company_id: str | None = None, reason: str | None = None, outcome: str = "success",
                 actor_id: str | None = None, actor_realm: str | None = None) -> AuditEvent:
    ctx = get_ctx()
    await _acquire(session)
    seq, prev = session.info["audit_last"]
    e = AuditEvent(
        seq=seq + 1, id=str(uuid.uuid4()), occurred_at=utcnow(),
        actor_id=actor_id if actor_id is not None else ctx.actor_id,
        actor_realm=actor_realm if actor_realm is not None else ctx.actor_realm,
        company_id=company_id, on_behalf_company_id=ctx.on_behalf_company_id,
        channel=ctx.channel, action=action, entity_type=entity_type, entity_id=entity_id,
        summary=summary[:300], link=link,
        before_json=_plain(mask_sensitive(before)) if before is not None else None,
        after_json=_plain(mask_sensitive(after)) if after is not None else None,
        reason=reason, outcome=outcome, ip=ctx.ip, user_agent=(ctx.user_agent or "")[:300] or None,
        correlation_id=ctx.correlation_id, prev_hash=prev,
    )
    e.hash = compute_hash(prev, e)
    session.add(e)
    session.info["audit_last"] = (e.seq, e.hash)
    return e


async def verify_chain(session: AsyncSession) -> dict:
    """Walk the whole chain; return the first break (if any)."""
    prev = GENESIS
    expected_seq = None
    checked = 0
    last_seq = 0
    stmt = select(AuditEvent).order_by(AuditEvent.seq).execution_options(yield_per=2000)
    result = await session.stream_scalars(stmt)
    async for e in result:
        if expected_seq is not None and e.seq != expected_seq:
            return {"ok": False, "checked": checked, "broken_at": e.seq, "problem": f"Sequence gap before {e.seq}."}
        if e.prev_hash != prev:
            return {"ok": False, "checked": checked, "broken_at": e.seq, "problem": "Previous hash does not match."}
        if compute_hash(prev, e) != e.hash:
            return {"ok": False, "checked": checked, "broken_at": e.seq, "problem": "Row content does not match its hash."}
        prev = e.hash
        expected_seq = e.seq + 1
        last_seq = e.seq
        checked += 1
    return {"ok": True, "checked": checked, "last_seq": last_seq, "head_hash": prev}


def entity_dict(obj: Any, exclude: tuple[str, ...] = ()) -> dict:
    """Snapshot of a mapped object's columns for before/after audit."""
    out = {}
    for c in obj.__table__.columns:
        if c.key in exclude:
            continue
        out[c.key] = getattr(obj, c.key)
    return _plain(out)
