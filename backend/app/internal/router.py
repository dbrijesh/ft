"""Internal endpoints used by the mock core (and, in a real deployment, middleware):
acknowledgements, ACH returns / NOCs, and check presentments. Protected by an internal key."""
from __future__ import annotations

import csv
import io

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.context import get_ctx
from app.core.db import get_session, utcnow
from app.core.errors import NotFound, Unauthorized
from app.core.security import decrypt, hmac_sign
from app.modules.mapping.models import DeliveryAttempt, MappingRun
from app.platform import audit
from app.platform.models import Account

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)


def internal_key() -> str:
    return hmac_sign(get_settings().secret_key, b"treasuryhub-internal")


async def check_key(x_internal_key: str = Header("")) -> None:
    if x_internal_key != internal_key():
        raise Unauthorized("Internal key required.", code="internal_only")
    get_ctx().channel = "job"


class AckIn(BaseModel):
    file_ref: str
    status: str  # accepted | rejected | settled
    reason: str = ""


async def apply_ack(session: AsyncSession, file_ref: str, status: str, reason: str = "") -> MappingRun:
    att = (await session.execute(select(DeliveryAttempt).where(DeliveryAttempt.file_ref == file_ref, DeliveryAttempt.status.in_(("delivered", "acknowledged")))
                                 .order_by(DeliveryAttempt.at.desc()))).scalars().first()
    if att is None:
        raise NotFound(f"No delivered file with reference {file_ref}.")
    run = await session.get(MappingRun, att.run_id)
    if status in ("accepted", "settled"):
        att.status = "acknowledged"
    elif status == "rejected":
        att.status = "rejected"
    await audit.record(session, f"backend.ack.{status}", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                       outcome="failure" if status == "rejected" else "success",
                       summary=f"Payment system {status} {file_ref}" + (f": {reason}" if reason else ""), link=f"/mapping/runs/{run.id}")
    if run.purpose == "release":
        from app.modules.payments.service import on_ack
        await on_ack(session, run, status, reason)
    elif status in ("accepted", "rejected"):
        from app.modules.sft.service import mark_acknowledged
        await mark_acknowledged(session, run.id, status == "accepted", reason)
    if status == "rejected":
        from app.platform.notifications import notify, notify_ops
        if run.triggered_by:
            await notify(session, run.triggered_by, "alert", "File rejected by the bank", f"{run.input_name}: {reason}", f"/mapping/runs/{run.id}")
        await notify_ops(session, "File rejected by backend", f"{run.input_name} ({file_ref}): {reason}", f"/ops/file-loads?run={run.id}")
    return run


@router.post("/acks", dependencies=[Depends(check_key)])
async def ack(body: AckIn, session: AsyncSession = Depends(get_session)):
    run = await apply_ack(session, body.file_ref, body.status, body.reason)
    return {"run_id": run.id}


class ReturnIn(BaseModel):
    trace: str
    code: str
    kind: str = "return"  # return | noc
    corrected: str | None = None


@router.post("/returns", dependencies=[Depends(check_key)])
async def ach_return(body: ReturnIn, session: AsyncSession = Depends(get_session)):
    from app.modules.payments.service import apply_return
    p = await apply_return(session, body.trace, body.code, body.kind, body.corrected)
    return {"payment_id": p.id if p else None, "status": p.status if p else None}


class PresentIn(BaseModel):
    account_number: str
    check_number: str
    amount_minor: int
    payee: str | None = None


async def _account(session, number: str) -> Account:
    for a in (await session.execute(select(Account))).scalars():
        if decrypt(a.account_number_enc) == number:
            return a
    raise NotFound("Account not found.")


@router.post("/presentments", dependencies=[Depends(check_key)])
async def presentment(body: PresentIn, session: AsyncSession = Depends(get_session)):
    from app.modules.positivepay.service import present
    a = await _account(session, body.account_number)
    ex = await present(session, account_id=a.id, check_number=body.check_number, amount=body.amount_minor, payee=body.payee)
    return {"exception_id": ex.id if ex else None, "reason": ex.reason if ex else None}


async def load_csv_events(session: AsyncSession, kind: str, data: bytes) -> int:
    """Operations upload of returns (trace,code[,kind,corrected]) or presentments (account,check,amount,payee)."""
    from app.modules.payments.service import apply_return
    from app.modules.positivepay.service import present
    rows = list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))
    n = 0
    for r in rows:
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items() if k}
        if kind == "returns":
            if await apply_return(session, r.get("trace", ""), r.get("code", "R01"), r.get("kind") or "return", r.get("corrected") or None):
                n += 1
        else:
            try:
                a = await _account(session, r.get("account", ""))
            except NotFound:
                continue
            amt = int(round(float(r.get("amount", "0").replace(",", "").replace("$", "")) * 100))
            await present(session, account_id=a.id, check_number=r.get("check", r.get("check_number", "")), amount=amt, payee=r.get("payee") or None)
            n += 1
    return n
