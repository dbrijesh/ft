"""Business-day calendar and cut-offs, read from effective-dated bank configuration."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow


def current_filter(model, as_of: datetime | None = None):
    as_of = as_of or utcnow()
    return and_(model.effective_from <= as_of, or_(model.effective_to.is_(None), model.effective_to > as_of),
                model.deleted.is_(False))


async def holiday_set(session: AsyncSession, as_of: datetime | None = None) -> set[date]:
    from app.modules.bank_config.models import HolidayCalendar
    rows = (await session.execute(select(HolidayCalendar.date).where(current_filter(HolidayCalendar, as_of)))).scalars().all()
    return set(rows)


def is_business_day(d: date, holidays: set[date]) -> bool:
    return d.weekday() < 5 and d not in holidays


def next_business_day(d: date, holidays: set[date], include_today: bool = False) -> date:
    x = d if include_today else d + timedelta(days=1)
    while not is_business_day(x, holidays):
        x += timedelta(days=1)
    return x


def add_business_days(d: date, n: int, holidays: set[date]) -> date:
    x = d
    for _ in range(n):
        x = next_business_day(x, holidays)
    return x


def prev_business_day(d: date, holidays: set[date]) -> date:
    x = d - timedelta(days=1)
    while not is_business_day(x, holidays):
        x -= timedelta(days=1)
    return x


async def cutoff_for(session: AsyncSession, service: str) -> tuple[time, str] | None:
    from app.modules.bank_config.models import CutoffTime
    row = (await session.execute(select(CutoffTime).where(current_filter(CutoffTime), CutoffTime.service == service))).scalars().first()
    if not row:
        return None
    hh, mm = row.time.split(":")
    return time(int(hh), int(mm)), row.timezone


async def is_after_cutoff(session: AsyncSession, service: str, now: datetime | None = None) -> bool:
    c = await cutoff_for(session, service)
    if not c:
        return False
    t, tz = c
    local_now = (now or datetime.now(ZoneInfo("UTC"))).astimezone(ZoneInfo(tz))
    return local_now.time() >= t


async def cutoff_datetime_utc(session: AsyncSession, service: str, d: date) -> datetime | None:
    c = await cutoff_for(session, service)
    if not c:
        return None
    t, tz = c
    local = datetime.combine(d, t, tzinfo=ZoneInfo(tz))
    return local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def local_today(tz: str = "America/New_York") -> date:
    return datetime.now(ZoneInfo(tz)).date()


def local_now(tz: str = "America/New_York") -> datetime:
    """The bank's local wall-clock time (naive), used for cut-offs, windows and wire hours."""
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo(tz)).replace(tzinfo=None)
