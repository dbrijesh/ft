"""Processing windows and calendar (spec 5.7): one place that answers
is this a business day, the next business day, the next window for a processor, and whether a date is within
the future-dating limit."""
from __future__ import annotations

from datetime import date, timedelta

from app.platform.calendar import (add_business_days, holiday_set, is_business_day, local_now, local_today,  # noqa: F401
                                   next_business_day, prev_business_day)

FUTURE_DATING_DAYS = 33


def within_future_limit(d: date, today: date | None = None, limit_days: int = FUTURE_DATING_DAYS) -> tuple[bool, str | None]:
    today = today or local_today()
    if d < today:
        return False, "The value date is in the past."
    if d > today + timedelta(days=limit_days):
        return False, f"The value date is more than {limit_days} days ahead."
    return True, None


async def next_window(session, processor_code: str):
    from app.modules.payables.service import next_window as _nw
    return await _nw(session, processor_code)
