"""Secure file transfer endpoints (spec 9), including chunked upload and API-client tokens."""
from __future__ import annotations

import os

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import get_session, utcnow
from app.core.errors import Conflict, NotFound, Unauthorized, ValidationFailed
from app.core.pagination import ListParams, apply_sort, list_params, paginate
from app.core.security import make_token, verify_password
from app.modules.mapping import engine
from app.modules.mapping.models import MappingProfile, MappingRun, SftMailbox, SftTransfer
from app.modules.sft import service as svc
from app.platform import audit, storage
from app.platform.deps import require, require_any
from app.platform.entitlements import Principal
from app.platform.models import ApiClient, StoredFile, UploadSession

router = APIRouter(prefix="/api/sft", tags=["secure file transfer"])
CHUNK_THRESHOLD = 20 * 1024 * 1024


def mb_dict(m: SftMailbox) -> dict:
    return {"id": m.id, "name": m.name, "direction": m.direction, "allowed_file_types": m.allowed_file_types, "max_size_mb": m.max_size_mb,
            "default_profile_id": m.default_profile_id, "purpose": m.purpose}


@router.get("/mailboxes")
async def mailboxes(principal: Principal = Depends(require_any("sft.file.send", "sft.file.receive", "sft.file.view")),
                    session: AsyncSession = Depends(get_session)):
    rows = (await session.execute(select(SftMailbox).where(SftMailbox.company_id == principal.company_id).order_by(SftMailbox.name))).scalars().all()
    profiles = (await session.execute(select(MappingProfile).where((MappingProfile.company_id == principal.company_id) | MappingProfile.company_id.is_(None),
                                                                   MappingProfile.status == "published"))).scalars().all()
    return {"mailboxes": [mb_dict(m) for m in rows], "profiles": [{"id": p.id, "name": p.name, "target": p.target_format} for p in profiles],
            "chunk_threshold": CHUNK_THRESHOLD}


async def _accept(session: AsyncSession, principal: Principal, mb: SftMailbox, data: bytes, name: str, profile_id: str | None,
                  confirm_duplicate: bool, channel: str) -> dict:
    up = await storage.safe_upload(session, data, name, owner_scope=f"company:{principal.company_id}", company_id=principal.company_id,
                                   allowed_types=mb.allowed_file_types or None, max_size_mb=mb.max_size_mb, kind="upload",
                                   confirm_duplicate=confirm_duplicate)
    if up.file is None:
        await session.commit()
        return {"file_name": name, "outcome": up.outcome, "checks": up.checks, "duplicate_of": up.duplicate_of, "message": up.message}
    t = await svc.receive(session, principal, mb, up.file, {"outcome": up.outcome, "checks": up.checks}, profile_id=profile_id, channel=channel)
    await session.commit()
    if t.mapping_run_id:
        await engine.spawn(engine.execute(t.mapping_run_id))
    return {"file_name": name, "outcome": up.outcome, "checks": up.checks, "transfer_id": t.id, "reference": t.reference,
            "mapping_run_id": t.mapping_run_id, "message": "Received. Mapping has started." if t.mapping_run_id else "Received. Confirm to send."}


@router.post("/send")
async def send(request: Request, mailbox_id: str = Form(...), profile_id: str | None = Form(None), confirm_duplicate: bool = Form(False),
               files: list[UploadFile] = File(...), principal: Principal = Depends(require("sft.file.send")),
               session: AsyncSession = Depends(get_session)):
    mb = await svc.mailbox_for(session, principal.company_id, mailbox_id)
    out = []
    for f in files[:20]:
        data = await f.read()
        out.append(await _accept(session, principal, mb, data, f.filename or "file", profile_id, confirm_duplicate, principal.channel))
    return {"results": out}


class ChunkStartIn(BaseModel):
    mailbox_id: str
    filename: str
    total_size: int


@router.post("/uploads")
async def start_upload(body: ChunkStartIn, principal: Principal = Depends(require("sft.file.send")), session: AsyncSession = Depends(get_session)):
    mb = await svc.mailbox_for(session, principal.company_id, body.mailbox_id)
    if body.total_size > mb.max_size_mb * 1024 * 1024:
        raise ValidationFailed(f"The file is {body.total_size / 1048576:.1f} MB. The limit for this mailbox is {mb.max_size_mb} MB.")
    tmp = get_settings().data_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    us = UploadSession(user_id=principal.id, filename=body.filename, total_size=body.total_size, temp_path="")
    session.add(us)
    await session.flush()
    us.temp_path = str(tmp / f"{us.id}.part")
    open(us.temp_path, "wb").close()
    return {"upload_id": us.id, "received": 0}


@router.get("/uploads/{uid}")
async def upload_status(uid: str, principal: Principal = Depends(require("sft.file.send")), session: AsyncSession = Depends(get_session)):
    us = await session.get(UploadSession, uid)
    if us is None or us.user_id != principal.id:
        raise NotFound("Upload not found.")
    return {"upload_id": us.id, "received": us.received, "total_size": us.total_size, "status": us.status}


@router.put("/uploads/{uid}")
async def upload_chunk(uid: str, request: Request, offset: int, principal: Principal = Depends(require("sft.file.send")),
                       session: AsyncSession = Depends(get_session)):
    us = await session.get(UploadSession, uid)
    if us is None or us.user_id != principal.id or us.status != "open":
        raise NotFound("Upload not found.")
    if offset != us.received:
        raise Conflict("Chunk out of order.", code="bad_offset", extra={"received": us.received})
    chunk = await request.body()
    if len(chunk) > 8 * 1024 * 1024:
        raise ValidationFailed("Chunks must be 8 MB or smaller.")
    if us.received + len(chunk) > us.total_size:
        raise ValidationFailed("More data than the declared size.")
    with open(us.temp_path, "ab") as fh:
        fh.write(chunk)
    us.received += len(chunk)
    return {"received": us.received, "total_size": us.total_size}


class ChunkFinishIn(BaseModel):
    mailbox_id: str
    profile_id: str | None = None
    confirm_duplicate: bool = False


@router.post("/uploads/{uid}/complete")
async def finish_upload(uid: str, body: ChunkFinishIn, principal: Principal = Depends(require("sft.file.send")),
                        session: AsyncSession = Depends(get_session)):
    us = await session.get(UploadSession, uid)
    if us is None or us.user_id != principal.id:
        raise NotFound("Upload not found.")
    if us.received != us.total_size:
        raise Conflict(f"Upload incomplete: {us.received:,} of {us.total_size:,} bytes received.", extra={"received": us.received})
    mb = await svc.mailbox_for(session, principal.company_id, body.mailbox_id)
    with open(us.temp_path, "rb") as fh:
        data = fh.read()
    us.status = "complete"
    try:
        os.remove(us.temp_path)
    except OSError:
        pass
    return await _accept(session, principal, mb, data, us.filename, body.profile_id, body.confirm_duplicate, principal.channel)


@router.get("/transfers")
async def transfers(direction: str = "inbound", status: str | None = None, q: str | None = None, params: ListParams = Depends(list_params),
                    principal: Principal = Depends(require_any("sft.file.send", "sft.file.view", "sft.file.receive")),
                    session: AsyncSession = Depends(get_session)):
    mbs = {m.id: m for m in (await session.execute(select(SftMailbox).where(SftMailbox.company_id == principal.company_id))).scalars()}
    stmt = select(SftTransfer).where(SftTransfer.company_id == principal.company_id, SftTransfer.direction == direction)
    if status:
        stmt = stmt.where(SftTransfer.status.in_(status.split(",")))
    if q:
        stmt = stmt.where((SftTransfer.file_name.ilike(f"%{q}%")) | (SftTransfer.reference.ilike(f"%{q}%")))
    stmt = apply_sort(stmt, SftTransfer, params.sort, ["created_at", "file_name", "status", "reference"], "-created_at")
    return await paginate(session, stmt, params, lambda t: svc.transfer_dict(t, mbs))


async def _transfer(session, principal, tid) -> SftTransfer:
    t = await session.get(SftTransfer, tid)
    if t is None or t.company_id != principal.company_id:
        raise NotFound("Transfer not found.")
    return t


@router.get("/transfers/{tid}")
async def transfer(tid: str, principal: Principal = Depends(require_any("sft.file.send", "sft.file.view", "sft.file.receive")),
                   session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    run = await session.get(MappingRun, t.mapping_run_id) if t.mapping_run_id else None
    mbs = {t.mailbox_id: await session.get(SftMailbox, t.mailbox_id)}
    d = svc.transfer_dict(t, mbs, run)
    if run:
        prof = await session.get(MappingProfile, run.profile_id) if run.profile_id else None
        d["run"] = engine.serialize_run(run, prof)
    return d


@router.post("/transfers/{tid}/confirm")
async def confirm(tid: str, principal: Principal = Depends(require("sft.file.send")), session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    status = await svc.confirm(session, principal, t)
    return {"status": status, "reference": t.reference, "receipt": t.receipt_json,
            "message": f"Sent. Your receipt reference is {t.reference}."}


class ChooseProfileIn(BaseModel):
    profile_id: str


@router.post("/transfers/{tid}/profile")
async def choose_profile(tid: str, body: ChooseProfileIn, principal: Principal = Depends(require("sft.file.send")),
                         session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    old = await session.get(MappingRun, t.mapping_run_id) if t.mapping_run_id else None
    f = await session.get(StoredFile, t.stored_file_id)
    run = await engine.create_run(session, company_id=t.company_id, file=f, profile_id=body.profile_id, purpose=old.purpose if old else "sft",
                                  triggered_by=principal.id, rerun_of=old.id if old else None)
    if old:
        old.status = "cancelled"
    t.mapping_run_id = run.id
    t.mapping_profile_id = body.profile_id
    t.status, t.status_reason = "scanned", None
    await session.commit()
    await engine.spawn(engine.execute(run.id))
    return {"mapping_run_id": run.id}


@router.post("/transfers/{tid}/cancel")
async def cancel(tid: str, principal: Principal = Depends(require("sft.file.send")), session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    await svc.cancel(session, principal, t)
    return {"ok": True, "message": f"{t.file_name} cancelled. It will not be sent."}


@router.get("/transfers/{tid}/receipt")
async def receipt(tid: str, principal: Principal = Depends(require_any("sft.file.send", "sft.file.view")), session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    r = t.receipt_json or {}
    lines = ["TreasuryHub file transfer receipt", "", f"Reference:      {t.reference}", f"File name:      {t.file_name}",
             f"SHA-512:        {r.get('sha512')}", f"Size:           {r.get('size'):,} bytes" if r.get("size") else "Size:",
             f"Records:        {r.get('record_count') if r.get('record_count') is not None else 'n/a'}",
             f"Control total:  {r['control_total_minor'] / 100:,.2f}" if r.get("control_total_minor") is not None else "Control total:  n/a",
             f"Received (UTC): {r.get('received_at')}", f"Status:         {t.status}"]
    return Response("\n".join(lines) + "\n", media_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="receipt_{t.reference}.txt"'})


@router.post("/transfers/{tid}/download")
async def download(tid: str, principal: Principal = Depends(require("sft.file.receive")), session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    if t.direction != "outbound":
        raise NotFound("Transfer not found.")
    if t.expires_at and t.expires_at < utcnow():
        t.status = "expired"
        raise Conflict("This file has expired and is no longer available.", code="expired")
    f = await session.get(StoredFile, t.stored_file_id)
    data = storage.read_file(f)
    if t.status == "new":
        t.status = "downloaded"
    t.downloaded_at = utcnow()
    await audit.record(session, "sft.download", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                       summary=f"Downloaded {t.file_name}")
    await session.commit()
    return Response(data, media_type=f.mime or "application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


@router.post("/transfers/{tid}/acknowledge")
async def acknowledge(tid: str, principal: Principal = Depends(require("sft.file.receive")), session: AsyncSession = Depends(get_session)):
    t = await _transfer(session, principal, tid)
    if t.direction != "outbound":
        raise NotFound("Transfer not found.")
    t.acknowledged_at = utcnow()
    t.status = "acknowledged"
    await audit.record(session, "sft.acknowledge", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                       summary=f"Acknowledged {t.file_name}")
    return {"ok": True}


# ---------------------------------------------------------------- API client credentials (spec 9.4)
token_router = APIRouter(prefix="/api/oauth", tags=["api access"])


class TokenIn(BaseModel):
    grant_type: str = "client_credentials"
    client_id: str
    client_secret: str


@token_router.post("/token")
async def token(body: TokenIn, session: AsyncSession = Depends(get_session)):
    if body.grant_type != "client_credentials":
        raise ValidationFailed("Only client_credentials is supported.")
    c = (await session.execute(select(ApiClient).where(ApiClient.client_id == body.client_id))).scalars().first()
    if c is None or c.status != "active" or not verify_password(body.client_secret, c.secret_hash):
        await audit.record(session, "api.token.fail", outcome="failure", summary=f"Bad API client credentials for {body.client_id[:12]}")
        await session.commit()
        raise Unauthorized("The client ID or secret is not right.", code="bad_client")
    c.last_used_at = utcnow()
    await audit.record(session, "api.token", entity_type="api_client", entity_id=c.id, company_id=c.company_id, actor_id=c.user_id,
                       summary=f"API client {c.name} obtained a token")
    return {"access_token": make_token({"typ": "api", "cid": c.id}, 30), "token_type": "Bearer", "expires_in": 1800, "scope": " ".join(c.scopes)}
