"""Runs every mock once (`mocks.tick` job, every few seconds in dev) and answers transport tests."""
from __future__ import annotations

import time

from sqlalchemy.ext.asyncio import AsyncSession

from mocks import base, processors


async def load_settings(session: AsyncSession) -> None:
    from app.modules.bank_config.service import get_setting
    base.set_settings(await get_setting(session, "mocks") or {})


async def tick(session: AsyncSession) -> str:
    await load_settings(session)
    n = processors.ach_tick() + processors.check_tick() + processors.card_tick()
    w = await processors.wire_tick(session)
    return f"Mocks: {n} file action(s), {w} wire action(s)."


NODE_TICKS = {base.NODES["ach"]: processors.ach_tick, base.NODES["check"]: processors.check_tick, base.NODES["card"]: processors.card_tick}


async def send_test(session: AsyncSession, transport) -> dict:
    """Send a small test file or message over the transport and wait for the mock's answer."""
    from app import transports
    from app.platform.messaging import transport as mq
    started = time.perf_counter()
    cfg = transport.config_json or {}
    name = f"TEST_{base.stamp()}.txt"
    if transport.kind == "mq":
        corr = f"test-{base.stamp()}"
        await mq.put(session, cfg.get("request_queue", "wires.request"), f"PING|{corr}", correlation_id=corr,
                     reply_to=cfg.get("reply_queue", "wires.reply"), msg_type="PING")
        await processors.wire_tick(session)
        msg = await mq.get(session, cfg.get("reply_queue", "wires.reply") + ".test")
        ok = msg is not None and msg.payload.startswith("PONG")
        if msg is not None:
            await mq.complete(session, msg)
        return {"ok": ok, "detail": "The wire host answered PONG." if ok else "No answer from the wire host.",
                "ms": int((time.perf_counter() - started) * 1000)}
    # the test file is never PGP encrypted: it proves the path, not the keys
    plain = type("T", (), {**{k: getattr(transport, k) for k in ("code", "kind", "config_json", "enabled")}, "pgp_key_code": "", "sign": False})()
    res = await transports.send(session, plain, name, f"TreasuryHub transport test {base.stamp()}\r\n".encode(), {"test": True})
    if not res.ok:
        return {"ok": False, "detail": res.detail, "ms": int((time.perf_counter() - started) * 1000)}
    if transport.kind == "connect_direct":
        node = cfg.get("node") or transport.code
        tick = NODE_TICKS.get(node)
        if tick is None:
            return {"ok": True, "detail": f"Delivered to node {node} (no mock answers on this node).", "ms": int((time.perf_counter() - started) * 1000)}
        saved = dict(base._settings_cache)
        base.set_settings({**saved, "delay_seconds": 0})
        try:
            tick()
        finally:
            base.set_settings(saved)
        reply = base.outbox(node) / f"{name}.ok"
        ok = reply.exists()
        if ok:
            reply.unlink()
            meta = reply.with_name(reply.name + ".meta.json")
            if meta.exists():
                meta.unlink()
        return {"ok": ok, "detail": f"Node {node} answered the test file." if ok else f"Node {node} did not answer.",
                "ms": int((time.perf_counter() - started) * 1000)}
    return {"ok": True, "detail": f"Delivered to {res.location} and read back.", "ms": int((time.perf_counter() - started) * 1000)}
