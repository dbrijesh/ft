"""Background jobs. APScheduler drives a 5-second tick inside the API process; job definitions and
runs live in tables so a separate worker can take over later (spec 3.1)."""
from __future__ import annotations

import asyncio
import logging
import traceback
from datetime import UTC, datetime
from typing import Awaitable, Callable

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.context import job_context
from app.core.db import sessionmaker, utcnow
from app.platform import audit
from app.platform.models import JobDefinition, JobRun

log = logging.getLogger("treasuryhub.jobs")
JobFn = Callable[[AsyncSession], Awaitable[str | dict | None]]
_jobs: dict[str, JobFn] = {}
_scheduler: AsyncIOScheduler | None = None
_running: set[str] = set()


def job(code: str):
    def deco(fn: JobFn) -> JobFn:
        _jobs[code] = fn
        return fn
    return deco


def registered() -> dict[str, JobFn]:
    return dict(_jobs)


def next_fire(defn: JobDefinition, after: datetime | None = None) -> datetime | None:
    now = after or utcnow()
    if defn.cron:
        trig = CronTrigger.from_crontab(defn.cron, timezone="UTC")
        nxt = trig.get_next_fire_time(None, now.replace(tzinfo=UTC))
        return nxt.replace(tzinfo=None) if nxt else None
    if defn.interval_seconds:
        from datetime import timedelta
        return now + timedelta(seconds=defn.interval_seconds)
    return None


async def run_job(code: str, trigger: str = "schedule", reason: str | None = None, actor_id: str | None = None) -> JobRun:
    fn = _jobs[code]
    with job_context(code) as ctx:
        if actor_id:
            ctx.actor_id = actor_id
            ctx.actor_realm = "bank"
        async with sessionmaker()() as s:
            run = JobRun(job_code=code, trigger=trigger, status="running", started_at=utcnow(),
                         correlation_id=ctx.correlation_id, reason=reason)
            s.add(run)
            await s.commit()
            run_id = run.id
        status, err, excerpt = "completed", None, ""
        try:
            async with sessionmaker()() as s:
                out = await fn(s)
                await s.commit()
            excerpt = out if isinstance(out, str) else (str(out) if out is not None else "Done.")
        except Exception as e:  # noqa: BLE001
            status, err = "failed", f"{type(e).__name__}: {e}"
            excerpt = traceback.format_exc()[-1500:]
            log.exception("job %s failed", code)
        async with sessionmaker()() as s:
            run = await s.get(JobRun, run_id)
            run.status = status
            run.error = err
            run.log_excerpt = excerpt[:4000]
            run.finished_at = utcnow()
            defn = (await s.execute(select(JobDefinition).where(JobDefinition.code == code))).scalars().first()
            if defn:
                defn.last_status = status
                defn.last_run_at = run.finished_at
                defn.next_run_at = next_fire(defn)
            if trigger == "manual" or status == "failed":
                await audit.record(s, "job.run", entity_type="job_run", entity_id=run_id,
                                   summary=f"Job {code} {status} ({trigger})", reason=reason,
                                   outcome="success" if status == "completed" else "failure")
            await s.commit()
            return run


async def tick() -> None:
    now = utcnow()
    async with sessionmaker()() as s:
        due = (await s.execute(select(JobDefinition).where(JobDefinition.paused.is_(False),
                                                           JobDefinition.next_run_at <= now))).scalars().all()
        for d in due:
            d.next_run_at = next_fire(d, now)  # claim
        await s.commit()
        codes = [d.code for d in due]
    for code in codes:
        if code in _jobs and code not in _running:
            _running.add(code)
            try:
                await run_job(code)
            finally:
                _running.discard(code)


async def ensure_definitions(defs: list[dict]) -> None:
    async with sessionmaker()() as s:
        for d in defs:
            row = (await s.execute(select(JobDefinition).where(JobDefinition.code == d["code"]))).scalars().first()
            if row is None:
                row = JobDefinition(**d)
                s.add(row)
            if row.next_run_at is None:
                row.next_run_at = next_fire(row)
        await s.commit()


def start() -> None:
    global _scheduler
    if _scheduler is not None:
        return
    _scheduler = AsyncIOScheduler(timezone="UTC")
    _scheduler.add_job(tick, "interval", seconds=5, max_instances=1, coalesce=True, id="tick")
    _scheduler.start()


def stop() -> None:
    global _scheduler
    if _scheduler is not None:
        _scheduler.shutdown(wait=False)
        _scheduler = None
