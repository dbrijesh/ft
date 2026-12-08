"""Drive the v2 payables pipeline end to end in tests: dispatch, every batch window by hand, the mock processors,
the wire reply listener and acknowledgement ingest, for a few rounds (returns and settlements arrive a round later)."""
from __future__ import annotations

from app.core.db import sessionmaker


async def settle(rounds: int = 4) -> dict:
    from app.modules.acks.service import ingest_all
    from app.modules.bank_config.service import current_rows
    from app.modules.payables import service as pay
    from app.modules.payments import service as psvc
    from app.platform.calendar import local_today
    from mocks.runner import tick
    out: dict = {"log": []}
    for _ in range(rounds):
        async with sessionmaker()() as s:
            await psvc.release_due(s)  # v1 extras (book, instant)
            out["log"].append(await pay.dispatch_queued(s))
            seen = set()
            for w in await current_rows(s, "windows"):
                if w.processor_code in seen:
                    continue
                seen.add(w.processor_code)
                await pay.run_window(s, w, local_today(), trigger="manual")
            await s.commit()
        async with sessionmaker()() as s:
            out["log"].append(await tick(s))
            await s.commit()
        async with sessionmaker()() as s:
            out["log"].append(await pay.process_wire_replies(s))
            out["log"].append(await ingest_all(s))
            await s.commit()
    from mockcore import core
    out["core"] = await core.process_outbound(min_age_seconds=0, reject_rate=0, return_rate=0)
    return out
