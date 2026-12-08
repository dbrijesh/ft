"""Operations (bank side, spec 12.3). Every action needs a reason and is audit-logged."""
from __future__ import annotations

from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, File, Form, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session, utcnow
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, csv_response, list_params, paginate
from app.core.security import encrypt
from app.modules.mapping.models import MappingRun, SftTransfer
from app.modules.reporting.models import BaiIngest
from app.platform import audit, scheduler, storage
from app.platform.deps import require
from app.platform.entitlements import Principal
from app.platform.models import (AuditEvent, Company, JobDefinition, JobRun, MfaDevice, StoredFile, UndeliverableAddress, User,
                                 UserSession)

router = APIRouter(prefix="/api/ops", tags=["operations"])


def _reason(r: str) -> str:
    if not r or len(r.strip()) < 3:
        raise ValidationFailed("Give a reason for this action.", field_errors=[{"field": "reason", "message": "A reason is required."}])
    return r.strip()


# ---------------------------------------------------------------- audit
def audit_dict(e: AuditEvent, names: dict | None = None) -> dict:
    return {"seq": e.seq, "id": e.id, "occurred_at": e.occurred_at, "actor_id": e.actor_id, "actor": (names or {}).get(e.actor_id, e.actor_id),
            "actor_realm": e.actor_realm, "company_id": e.company_id, "on_behalf_company_id": e.on_behalf_company_id, "channel": e.channel,
            "action": e.action, "entity_type": e.entity_type, "entity_id": e.entity_id, "summary": e.summary, "link": e.link,
            "before": e.before_json, "after": e.after_json, "reason": e.reason, "outcome": e.outcome, "ip": e.ip,
            "correlation_id": e.correlation_id, "hash": e.hash}


def _audit_stmt(actor: str | None, company_id: str | None, action: str | None, entity_id: str | None, correlation_id: str | None,
                date_from: date | None, date_to: date | None, channel: str | None, outcome: str | None, q: str | None):
    stmt = select(AuditEvent)
    if actor:
        stmt = stmt.where(AuditEvent.actor_id == actor)
    if company_id:
        stmt = stmt.where(or_(AuditEvent.company_id == company_id, AuditEvent.on_behalf_company_id == company_id))
    if action:
        stmt = stmt.where(AuditEvent.action.like(action.replace("*", "%") + ("" if "*" in action else "%")))
    if entity_id:
        stmt = stmt.where(AuditEvent.entity_id == entity_id)
    if correlation_id:
        stmt = stmt.where(AuditEvent.correlation_id == correlation_id)
    if date_from:
        stmt = stmt.where(AuditEvent.occurred_at >= datetime.combine(date_from, datetime.min.time()))
    if date_to:
        stmt = stmt.where(AuditEvent.occurred_at < datetime.combine(date_to + timedelta(days=1), datetime.min.time()))
    if channel:
        stmt = stmt.where(AuditEvent.channel == channel)
    if outcome:
        stmt = stmt.where(AuditEvent.outcome == outcome)
    if q:
        stmt = stmt.where(AuditEvent.summary.ilike(f"%{q}%"))
    return stmt


async def _names(session, ids) -> dict:
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    return {u.id: f"{u.first_name} {u.last_name} ({u.login_id})" for u in (await session.execute(select(User).where(User.id.in_(ids)))).scalars()}


@router.get("/audit")
async def audit_search(actor: str | None = None, company_id: str | None = None, action: str | None = None, entity_id: str | None = None,
                       correlation_id: str | None = None, date_from: date | None = None, date_to: date | None = None, channel: str | None = None,
                       outcome: str | None = None, q: str | None = None, params: ListParams = Depends(list_params),
                       principal: Principal = Depends(require("ops.audit.view")), session: AsyncSession = Depends(get_session)):
    stmt = _audit_stmt(actor, company_id, action, entity_id, correlation_id, date_from, date_to, channel, outcome, q)
    stmt = apply_sort(stmt, AuditEvent, params.sort, ["seq", "occurred_at", "action"], "-seq")
    if params.export == "csv":
        if not principal.has("ops.audit.export"):
            raise ValidationFailed("You do not have access to export audit events.")
        rows = (await session.execute(stmt.limit(100_000))).scalars().all()
        names = await _names(session, [r.actor_id for r in rows])
        await audit.record(session, "audit.export", summary=f"Exported {len(rows)} audit events")
        return csv_response([audit_dict(r, names) for r in rows], "audit.csv",
                            ["seq", "occurred_at", "actor", "actor_realm", "company_id", "channel", "action", "entity_type", "entity_id", "summary",
                             "reason", "outcome", "correlation_id", "hash"])
    res = await paginate(session, stmt, params, lambda e: e)
    names = await _names(session, [e.actor_id for e in res["items"]])
    res["items"] = [audit_dict(e, names) for e in res["items"]]
    return res


class AuditExportIn(BaseModel):
    month: str | None = None  # YYYY-MM; default is the previous month


@router.post("/audit/monthly-export")
async def audit_monthly_export(body: AuditExportIn, principal: Principal = Depends(require("ops.audit.export")),
                               session: AsyncSession = Depends(get_session)):
    from app.modules.operations.service import monthly_audit_export
    start = None
    if body.month:
        try:
            start = date.fromisoformat(body.month + "-01")
        except ValueError:
            raise ValidationFailed("Month is YYYY-MM.", field_errors=[{"field": "month", "message": "Use YYYY-MM."}]) from None
    return {"message": await monthly_audit_export(session, start)}


@router.post("/audit/verify")
async def audit_verify(principal: Principal = Depends(require("ops.audit.view")), session: AsyncSession = Depends(get_session)):
    res = await audit.verify_chain(session)
    await audit.record(session, "audit.verify", outcome="success" if res["ok"] else "failure",
                       summary="Audit chain verified" if res["ok"] else f"Audit chain broken at {res.get('broken_at')}", after=res)
    return res


@router.get("/channel-audit")
async def channel_audit(days: int = 14, principal: Principal = Depends(require("ops.audit.view")), session: AsyncSession = Depends(get_session)):
    since = utcnow() - timedelta(days=days)
    day = func.date(AuditEvent.occurred_at)
    rows = (await session.execute(select(day, AuditEvent.channel, func.count()).where(AuditEvent.occurred_at >= since)
                                  .group_by(day, AuditEvent.channel).order_by(day))).all()
    by_day: dict = {}
    for d, ch, n in rows:
        by_day.setdefault(str(d), {"date": str(d), "web": 0, "api": 0, "job": 0})[ch] = n
    fails = (await session.execute(select(day, func.count()).where(AuditEvent.occurred_at >= since, AuditEvent.action == "auth.login",
                                                                   AuditEvent.outcome == "failure").group_by(day).order_by(day))).all()
    fl = {str(d): n for d, n in fails}
    series = sorted(by_day.values(), key=lambda x: x["date"])
    for s in series:
        s["failed_logins"] = fl.get(s["date"], 0)
    avg = (sum(fl.values()) / max(len(series), 1)) if series else 0
    spikes = [s["date"] for s in series if s["failed_logins"] > max(5, avg * 3)]
    totals = (await session.execute(select(AuditEvent.channel, func.count()).where(AuditEvent.occurred_at >= since).group_by(AuditEvent.channel))).all()
    return {"series": series, "totals": {c: n for c, n in totals}, "failed_login_spikes": spikes}


# ---------------------------------------------------------------- file load events
@router.get("/file-loads")
async def file_loads(kind: str = "runs", status: str | None = None, company_id: str | None = None, q: str | None = None,
                     params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.fileload.view")),
                     session: AsyncSession = Depends(get_session)):
    companies = {c.id: c.display_name for c in (await session.execute(select(Company))).scalars()}
    if kind == "bai":
        stmt = select(BaiIngest)
        if status:
            stmt = stmt.where(BaiIngest.status == status)
        stmt = apply_sort(stmt, BaiIngest, params.sort, ["created_at", "status"], "-created_at")
        return await paginate(session, stmt, params, lambda b: {
            "id": b.id, "file_name": b.file_name, "kind": b.kind, "status": b.status, "as_of_date": b.as_of_date, "accounts": b.account_count,
            "transactions": b.transaction_count, "error": b.error, "started_at": b.started_at, "finished_at": b.finished_at,
            "correlation_id": b.correlation_id})
    if kind == "transfers":
        stmt = select(SftTransfer)
        if status:
            stmt = stmt.where(SftTransfer.status.in_(status.split(",")))
        if company_id:
            stmt = stmt.where(SftTransfer.company_id == company_id)
        if q:
            stmt = stmt.where(or_(SftTransfer.file_name.ilike(f"%{q}%"), SftTransfer.reference.ilike(f"%{q}%")))
        stmt = apply_sort(stmt, SftTransfer, params.sort, ["created_at", "status", "file_name"], "-created_at")
        return await paginate(session, stmt, params, lambda t: {
            "id": t.id, "reference": t.reference, "file_name": t.file_name, "direction": t.direction, "status": t.status,
            "status_reason": t.status_reason, "company": companies.get(t.company_id), "mapping_run_id": t.mapping_run_id,
            "created_at": t.created_at, "correlation_id": t.correlation_id})
    stmt = select(MappingRun).where(MappingRun.purpose != "test")
    if status:
        stmt = stmt.where(MappingRun.status.in_(status.split(",")))
    if company_id:
        stmt = stmt.where(MappingRun.company_id == company_id)
    if q:
        stmt = stmt.where(or_(MappingRun.input_name.ilike(f"%{q}%"), MappingRun.correlation_id == q, MappingRun.id == q))
    stmt = apply_sort(stmt, MappingRun, params.sort, ["created_at", "status", "input_name"], "-created_at")
    from app.modules.mapping.engine import serialize_run
    return await paginate(session, stmt, params, lambda r: {**serialize_run(r), "company": companies.get(r.company_id)})


class ReasonIn(BaseModel):
    reason: str = ""


@router.post("/bai/{bid}/reprocess")
async def bai_reprocess(bid: str, body: ReasonIn, principal: Principal = Depends(require("ops.fileload.reprocess")),
                        session: AsyncSession = Depends(get_session)):
    from app.modules.reporting.service import ingest_bai
    reason = _reason(body.reason)
    b = await session.get(BaiIngest, bid)
    if b is None:
        raise NotFound("Load not found.")
    f = await session.get(StoredFile, b.stored_file_id)
    await audit.record(session, "ops.bai.reprocess", entity_type="bai_ingest", entity_id=b.id, reason=reason, summary=f"Reprocessing {b.file_name}")
    new = await ingest_bai(session, f, b.kind)
    return {"id": new.id, "status": new.status, "message": f"{b.file_name}: {new.status}."}


@router.post("/upload")
async def ops_upload(file: UploadFile = File(...), kind: str = Form("bai"), reason: str = Form(""), confirm_duplicate: bool = Form(False),
                     principal: Principal = Depends(require("ops.fileload.upload")), session: AsyncSession = Depends(get_session)):
    reason = _reason(reason)
    data = await file.read()
    allowed = {"bai": ["bai", "bai2", "txt"], "presentment": ["csv", "txt"], "returns": ["csv", "txt"]}.get(kind)
    if allowed is None:
        raise ValidationFailed("Unknown file kind.")
    up = await storage.safe_upload(session, data, file.filename or "upload", owner_scope="bank", company_id=None, allowed_types=allowed,
                                   max_size_mb=200, kind="bai" if kind == "bai" else "upload", confirm_duplicate=confirm_duplicate)
    if up.file is None:
        await session.commit()
        return {"outcome": up.outcome, "checks": up.checks, "message": up.message}
    await audit.record(session, "ops.upload", entity_type="stored_file", entity_id=up.file.id, reason=reason,
                       summary=f"Operations uploaded {up.file.original_name} ({kind})")
    if kind == "bai":
        from app.modules.reporting.service import ingest_bai
        ing = await ingest_bai(session, up.file, "intraday" if "intraday" in (file.filename or "").lower() else None)
        return {"outcome": up.outcome, "checks": up.checks, "status": ing.status, "message": f"BAI2 file {ing.status}." + (f" {ing.error}" if ing.error else "")}
    from app.internal.router import load_csv_events
    n = await load_csv_events(session, kind, data)
    return {"outcome": up.outcome, "checks": up.checks, "status": "loaded", "message": f"Applied {n} {kind} record(s)."}


# ---------------------------------------------------------------- jobs
@router.get("/jobs")
async def jobs(principal: Principal = Depends(require("ops.jobs.view")), session: AsyncSession = Depends(get_session)):
    defs = (await session.execute(select(JobDefinition).order_by(JobDefinition.name))).scalars().all()
    return [{"code": d.code, "name": d.name, "description": d.description, "cron": d.cron, "interval_seconds": d.interval_seconds, "paused": d.paused,
             "next_run_at": d.next_run_at, "last_status": d.last_status, "last_run_at": d.last_run_at} for d in defs]


@router.get("/jobs/{code}/runs")
async def job_runs(code: str, params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.jobs.view")),
                   session: AsyncSession = Depends(get_session)):
    stmt = select(JobRun).where(JobRun.job_code == code).order_by(JobRun.started_at.desc())
    return await paginate(session, stmt, params, lambda r: {"id": r.id, "trigger": r.trigger, "status": r.status, "started_at": r.started_at,
                                                            "finished_at": r.finished_at, "log": r.log_excerpt, "error": r.error, "reason": r.reason,
                                                            "correlation_id": r.correlation_id})


@router.post("/jobs/{code}/run")
async def job_run_now(code: str, body: ReasonIn, principal: Principal = Depends(require("ops.jobs.run")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    d = (await session.execute(select(JobDefinition).where(JobDefinition.code == code))).scalars().first()
    if d is None or code not in scheduler.registered():
        raise NotFound("Job not found.")
    await session.commit()
    run = await scheduler.run_job(code, trigger="manual", reason=reason, actor_id=principal.id)
    return {"status": run.status, "log": run.log_excerpt, "error": run.error, "message": f"{d.name}: {run.status}."}


@router.post("/jobs/{code}/pause")
async def job_pause(code: str, body: ReasonIn, principal: Principal = Depends(require("ops.jobs.run")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    d = (await session.execute(select(JobDefinition).where(JobDefinition.code == code))).scalars().first()
    if d is None:
        raise NotFound("Job not found.")
    d.paused = not d.paused
    if not d.paused:
        d.next_run_at = scheduler.next_fire(d)
    await audit.record(session, "ops.job.pause" if d.paused else "ops.job.resume", entity_type="job_definition", entity_id=d.id, reason=reason,
                       summary=f"{'Paused' if d.paused else 'Resumed'} {d.name}")
    return {"paused": d.paused}


# ---------------------------------------------------------------- tokens
@router.get("/tokens")
async def tokens(q: str | None = None, params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.token.manage")),
                 session: AsyncSession = Depends(get_session)):
    stmt = select(MfaDevice, User).outerjoin(User, User.id == MfaDevice.user_id)
    if q:
        stmt = stmt.where(or_(MfaDevice.serial.ilike(f"%{q}%"), User.login_id.ilike(f"%{q}%"), User.last_name.ilike(f"%{q}%")))
    stmt = stmt.order_by(MfaDevice.created_at.desc())
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    rows = (await session.execute(stmt.limit(params.page_size).offset((params.page - 1) * params.page_size))).all()
    return {"items": [{"id": d.id, "type": d.type, "serial": d.serial, "status": d.status, "assigned_at": d.assigned_at, "last_used_at": d.last_used_at,
                       "user": {"id": u.id, "login_id": u.login_id, "name": f"{u.first_name} {u.last_name}"} if u else None} for d, u in rows],
            "total": total, "page": params.page, "page_size": params.page_size}


class TokenIn(BaseModel):
    serial: str = Field(min_length=4, max_length=40)
    reason: str = ""


@router.post("/tokens")
async def add_token(body: TokenIn, principal: Principal = Depends(require("ops.token.manage")), session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    if (await session.execute(select(MfaDevice).where(MfaDevice.serial == body.serial))).scalars().first():
        raise Conflict("A token with that serial already exists.")
    d = MfaDevice(type="hardware", serial=body.serial, status="unassigned")
    session.add(d)
    await session.flush()
    await audit.record(session, "ops.token.add", entity_type="mfa_device", entity_id=d.id, reason=reason, summary=f"Added hardware token {d.serial}")
    return {"id": d.id}


class TokenActionIn(BaseModel):
    action: str  # assign|reset|lock|unlock
    login_id: str | None = None
    reason: str = ""


@router.post("/tokens/{did}")
async def token_action(did: str, body: TokenActionIn, principal: Principal = Depends(require("ops.token.manage")),
                       session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    d = await session.get(MfaDevice, did)
    if d is None:
        raise NotFound("Token not found.")
    before = {"status": d.status, "user_id": d.user_id}
    if body.action == "assign":
        u = (await session.execute(select(User).where(User.login_id == (body.login_id or "")))).scalars().first()
        if u is None:
            raise ValidationFailed("No user with that login ID.", field_errors=[{"field": "login_id", "message": "Not found."}])
        d.user_id, d.status, d.assigned_at = u.id, "active", utcnow()
    elif body.action == "reset":
        d.status = "unassigned" if d.type == "hardware" else "reset"
        d.user_id = None if d.type == "hardware" else d.user_id
    elif body.action == "lock":
        d.status = "locked"
    elif body.action == "unlock":
        d.status = "active" if d.user_id else "unassigned"
    else:
        raise ValidationFailed("Unknown action.")
    await audit.record(session, f"ops.token.{body.action}", entity_type="mfa_device", entity_id=d.id, reason=reason, before=before,
                       after={"status": d.status, "user_id": d.user_id}, summary=f"Token {d.serial or d.type}: {body.action}")
    return {"status": d.status}


# ---------------------------------------------------------------- undeliverable
@router.get("/undeliverable")
async def undeliverable(q: str | None = None, params: ListParams = Depends(list_params), principal: Principal = Depends(require("ops.undeliverable.manage")),
                        session: AsyncSession = Depends(get_session)):
    stmt = select(UndeliverableAddress).where(UndeliverableAddress.suppressed.is_(True))
    if q:
        stmt = stmt.where(UndeliverableAddress.address.ilike(f"%{q}%"))
    stmt = apply_sort(stmt, UndeliverableAddress, params.sort, ["last_seen", "address", "channel"], "-last_seen")
    return await paginate(session, stmt, params, lambda u: {"id": u.id, "address": u.address, "channel": u.channel, "reason": u.reason,
                                                            "first_seen": u.first_seen, "last_seen": u.last_seen, "user_id": u.user_id})


@router.post("/undeliverable/{uid}/clear")
async def clear_undeliverable(uid: str, body: ReasonIn, principal: Principal = Depends(require("ops.undeliverable.manage")),
                              session: AsyncSession = Depends(get_session)):
    reason = _reason(body.reason)
    u = await session.get(UndeliverableAddress, uid)
    if u is None:
        raise NotFound("Address not found.")
    u.suppressed = False
    await audit.record(session, "ops.undeliverable.clear", entity_type="undeliverable_address", entity_id=u.id, reason=reason,
                       summary=f"Cleared suppression for {u.address}")
    return {"ok": True, "message": f"{u.address} will receive messages again."}


# ---------------------------------------------------------------- sessions (security officer)
@router.get("/sessions")
async def sessions(principal: Principal = Depends(require("ops.token.manage")), session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(UserSession, User).join(User, User.id == UserSession.user_id).where(UserSession.revoked_at.is_(None))
                                  .order_by(UserSession.last_seen_at.desc()).limit(200))).all()
    return [{"id": s.id, "user": u.login_id, "realm": u.realm, "last_seen_at": s.last_seen_at, "created_at": s.created_at} for s, u in rows]
