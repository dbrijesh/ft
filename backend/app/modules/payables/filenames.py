"""Outbound and acknowledgement filenames from vendor profile patterns (spec 8.4).

Tokens: {profile_name} {yyyyMMdd} {yyMMdd} {HHmmssSSS} {HHmmss} {HHmm} {seq}
Before a file is sent, its name is checked against every name sent in the last 400 days; a collision
adds a sequence suffix (_2, _3, ...) and is logged.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow

TOKENS = {"profile_name", "yyyyMMdd", "yyMMdd", "HHmmssSSS", "HHmmss", "HHmm", "seq"}
UNIQUE_DAYS = 400


def pattern_problems(pattern: str) -> list[str]:
    out = []
    for t in re.findall(r"\{([^}]*)\}", pattern):
        if t not in TOKENS:
            out.append(f"Unknown token {{{t}}}. Use {', '.join('{' + x + '}' for x in sorted(TOKENS))}.")
    if "{profile_name}" not in pattern:
        out.append("The pattern must include {profile_name} so each file maps back to one customer.")
    if not any(t in pattern for t in ("{HHmmssSSS}", "{HHmmss}", "{seq}")):
        out.append("The pattern needs a time or sequence token so names do not repeat.")
    if re.search(r"[\\/:*?\"<>|\s]", re.sub(r"\{[^}]*\}", "", pattern)):
        out.append("Filenames cannot contain spaces or any of \\ / : * ? \" < > |.")
    return out


def render(pattern: str, profile_name: str, when: datetime | None = None, seq: int = 1) -> str:
    when = when or datetime.now()
    vals = {"profile_name": profile_name, "yyyyMMdd": when.strftime("%Y%m%d"), "yyMMdd": when.strftime("%y%m%d"),
            "HHmmssSSS": when.strftime("%H%M%S") + f"{when.microsecond // 1000:03d}", "HHmmss": when.strftime("%H%M%S"),
            "HHmm": when.strftime("%H%M"), "seq": f"{seq:04d}"}
    return re.sub(r"\{([^}]*)\}", lambda m: vals.get(m.group(1), m.group(0)), pattern)


async def names_in_use(session: AsyncSession, candidates: list[str]) -> set[str]:
    from app.modules.acks.models import CustomerAckDelivery
    from app.modules.payables.models import OutboundFile
    since = utcnow() - timedelta(days=UNIQUE_DAYS)
    a = (await session.execute(select(OutboundFile.filename).where(OutboundFile.filename.in_(candidates),
                                                                   OutboundFile.created_at >= since))).scalars().all()
    b = (await session.execute(select(CustomerAckDelivery.filename).where(CustomerAckDelivery.filename.in_(candidates),
                                                                         CustomerAckDelivery.created_at >= since))).scalars().all()
    return set(a) | set(b)


async def unique_name(session: AsyncSession, name: str, reserved: set[str] | None = None) -> tuple[str, bool]:
    """Return a name not used in the last 400 days (nor in `reserved`), and whether a suffix was needed."""
    reserved = reserved if reserved is not None else set()
    cands = [name] + [f"{name}_{i}" for i in range(2, 50)]
    used = await names_in_use(session, cands) | reserved
    for c in cands:
        if c not in used:
            reserved.add(c)
            if c != name:
                from app.platform import audit
                await audit.record(session, "payables.filename.collision", entity_type="outbound_file", summary=f"Filename {name} was used before; sent as {c}")
            return c, c != name
    raise RuntimeError("No free filename")


def preview(pattern: str, profile_name: str) -> list[str]:
    now = datetime.now()
    return [render(pattern, profile_name, now), render(pattern, profile_name, now + timedelta(seconds=1, milliseconds=7), seq=2)]
