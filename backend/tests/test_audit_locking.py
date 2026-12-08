"""Regression: the audit chain lock and SQLite's write lock must always be taken in the same order.

Before the fix, session A could hold the chain lock while waiting for SQLite's write lock, and session B could hold the
write lock while waiting for the chain lock. Both waited until SQLite's 30 s busy timeout failed one of them (seen as
sign-ins hanging while the mock core acknowledged files)."""
import asyncio

from sqlalchemy import update

from app.core.db import sessionmaker
from app.platform import audit
from app.platform.models import User


async def test_audit_and_write_lock_do_not_deadlock(app):
    async def a():
        async with sessionmaker()() as s:
            await audit.record(s, "test.lock.a", summary="A records first, writes later")
            await asyncio.sleep(0.2)
            await s.execute(update(User).where(User.login_id == "acme.reporter").values(phone_ext="11"))
            await s.commit()

    async def b():
        await asyncio.sleep(0.05)
        async with sessionmaker()() as s:
            await s.execute(update(User).where(User.login_id == "acme.files").values(phone_ext="22"))
            await audit.record(s, "test.lock.b", summary="B writes first, records later")
            await s.commit()

    await asyncio.wait_for(asyncio.gather(a(), b()), timeout=10)
    async with sessionmaker()() as s:
        assert (await audit.verify_chain(s))["ok"]
