"""Mock core banking / payment-system backend (spec 11).

- Watches outbound folders; parses NACHA and ISO 20022 files; posts acknowledgements (accept or reject).
- Generates ACH returns and NOCs for a configurable share of entries (and always for receivers named *RETURN*).
- Produces prior-day and intraday BAI2 files for all accounts, consistent with released payments.
- Presents checks against issued positive-pay items with a configurable mismatch rate.

It talks to TreasuryHub only through the /internal HTTP endpoints (in-process via ASGI transport).
"""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import sessionmaker, utcnow
from app.core.security import decrypt
from app.formats import bai2, iso20022, nacha

ACK_SUFFIX = ".mock"


def _dir(*parts) -> Path:
    p = get_settings().data_dir.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


def _state_path() -> Path:
    return _dir("mockcore") / "state.json"


def load_state() -> dict:
    p = _state_path()
    return json.loads(p.read_text()) if p.exists() else {"ledger": {}, "returned": [], "presented": [], "bai_days": []}


def save_state(st: dict) -> None:
    _state_path().write_text(json.dumps(st, default=str))


async def _post(path: str, body: dict) -> httpx.Response:
    from app.internal.router import internal_key
    from app.main import app
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://mockcore") as c:
        return await c.post(path, json=body, headers={"X-Internal-Key": internal_key()})


# ------------------------------------------------------------------ outbound files -> acks / returns
async def process_outbound(min_age_seconds: int | None = None, reject_rate: float | None = None, return_rate: float | None = None) -> list[dict]:
    s = get_settings()
    min_age = s.mockcore_ack_delay_seconds if min_age_seconds is None else min_age_seconds
    rej = s.mockcore_reject_rate if reject_rate is None else reject_rate
    ret = s.mockcore_return_rate if return_rate is None else return_rate
    out = []
    root = _dir("outbound")
    for done in sorted(root.rglob("*.done")):
        marker = done.with_name(done.name + ACK_SUFFIX)
        if marker.exists():
            continue
        if (datetime.now().timestamp() - done.stat().st_mtime) < min_age:
            continue
        meta = json.loads(done.read_text() or "{}")
        data_path = done.with_name(done.name[:-5])
        if not data_path.exists():
            continue
        data = data_path.read_bytes()
        file_ref = meta.get("file_ref")
        result = {"file": data_path.name, "file_ref": file_ref, "status": "accepted", "reason": "", "returns": []}
        entries = []
        try:
            if data[:1] == b"1" and meta.get("format", "").startswith("nacha"):
                parsed = nacha.parse(data)
                entries = [e for b in parsed["batches"] for e in b["entries"]]
            elif data.lstrip()[:5] == b"<?xml":
                kind = "pacs008" if b"FIToFICstmrCdtTrf" in data else ("pain001" if b"CstmrCdtTrfInitn" in data else None)
                if kind:
                    errs = iso20022.validate(data, kind)
                    if errs:
                        raise ValueError("; ".join(errs[:2]))
                if b"REJECT" in data.upper():
                    raise ValueError("Beneficiary bank refused the payment (test rule)")
        except Exception as e:  # noqa: BLE001
            result.update(status="rejected", reason=str(e)[:200])
        if result["status"] == "accepted" and any("REJECT" in (e.get("name") or "").upper() for e in entries):
            result.update(status="rejected", reason="Entry for a receiver flagged REJECT (test rule)")
        if result["status"] == "accepted" and rej and random.random() < rej:
            result.update(status="rejected", reason="Random rejection (mock core reject rate)")
        if file_ref:
            await _post("/internal/acks", {"file_ref": file_ref, "status": result["status"], "reason": result["reason"]})
            if result["status"] == "accepted" and meta.get("format", "") in ("nacha", "iso20022.pacs008", "canonical_payment", "checkprint"):
                await _post("/internal/acks", {"file_ref": file_ref, "status": "settled"})
        if result["status"] == "accepted":
            for e in entries:
                forced = "RETURN" in (e.get("name") or "").upper()
                if forced or (ret and random.random() < ret):
                    code = "R01" if forced else random.choice(["R01", "R03", "R04"])
                    await _post("/internal/returns", {"trace": e["trace"], "code": code})
                    result["returns"].append({"trace": e["trace"], "code": code})
                elif "NOC" in (e.get("name") or "").upper():
                    await _post("/internal/returns", {"trace": e["trace"], "code": "C01", "kind": "noc", "corrected": "Corrected account number"})
        marker.write_text(json.dumps(result))
        out.append(result)
    return out


# ------------------------------------------------------------------ BAI2 generation
async def generate_bai(day: date | None = None, intraday: bool = False, seed: int | None = None, ingest: bool = False) -> Path | None:
    """Write a BAI2 file for every account into data/inbound/bai (picked up by the ingest job)."""
    from app.modules.payments.models import Payment
    from app.modules.reporting.models import BalanceSnapshot
    from app.platform.calendar import holiday_set, local_today, prev_business_day
    from app.platform.models import Account, Bank
    rnd = random.Random(seed)
    st = load_state()
    async with sessionmaker()() as s:
        hol = await holiday_set(s)
        day = day or (local_today() if intraday else prev_business_day(local_today(), hol))
        key = f"{day.isoformat()}:{'i' if intraday else 'p'}"
        if key in st["bai_days"] and seed is None:
            return None
        bank = (await s.execute(select(Bank))).scalars().first()
        accts = (await s.execute(select(Account).where(Account.status == "active"))).scalars().all()
        pays = (await s.execute(select(Payment).where(Payment.value_date == day,
                                                      Payment.status.in_(("sent", "acknowledged", "completed", "queued"))))).scalars().all()
        by_acct: dict[str, list] = {}
        for p in pays:
            by_acct.setdefault(p.from_account_id, []).append(p)
            if p.type == "book" and p.to_account_id:
                by_acct.setdefault(p.to_account_id, []).append(("in", p))
        f = bai2.Bai2File(sender=bank.routing_number if bank else "500000005", receiver="TREASURYHUB", created=datetime.now(),
                          file_id=datetime.now().strftime("%m%d%H%M"), as_of_date=day, as_of_modifier="3" if intraday else "2",
                          as_of_time=datetime.now().strftime("%H%M") if intraday else "")
        for a in accts:
            number = decrypt(a.account_number_enc)
            ledger = st["ledger"].get(number)
            if ledger is None:
                last = (await s.execute(select(BalanceSnapshot.amount).where(BalanceSnapshot.account_id == a.id, BalanceSnapshot.type == "ledger")
                                        .order_by(BalanceSnapshot.as_of_date.desc()).limit(1))).scalars().first()
                ledger = last if last is not None else rnd.randint(50_000_00, 5_000_000_00)
            blk = bai2.AccountBlock(number, a.currency)
            opening = ledger
            for item in by_acct.get(a.id, []):
                if isinstance(item, tuple):
                    p = item[1]
                    blk.transactions.append(bai2.Txn("275", p.amount, p.reference[:16], p.reference, f"BOOK TRANSFER IN {p.reference}"))
                    ledger += p.amount
                    continue
                p = item
                code = {"ach": "455", "wire_domestic": "495", "wire_intl": "495", "instant": "495", "book": "475", "check": "475", "card": "455"}.get(p.type, "455")
                if p.type == "check":
                    continue  # checks debit when presented
                blk.transactions.append(bai2.Txn(code, p.amount, p.reference[:16], p.reference,
                                                 f"{p.type.upper().replace('_', ' ')} {(p.beneficiary_json or {}).get('name', '')}"[:80]))
                ledger -= p.amount
            for i in range(rnd.randint(1, 4)):
                amt = rnd.randint(500_00, 250_000_00)
                code = rnd.choice(["165", "175", "195", "301"])
                desc = {"165": "ACH CREDIT RECEIVED", "175": "CHECK DEPOSIT", "195": "INCOMING WIRE", "301": "COMMERCIAL DEPOSIT"}[code]
                blk.transactions.append(bai2.Txn(code, amt, f"B{day:%m%d}{rnd.randint(10000, 99999)}", "", f"{desc} {rnd.choice(['NORTHWIND', 'CONTOSO', 'FABRIKAM', 'TAILSPIN', 'LITWARE'])}"))
                ledger += amt
            if rnd.random() < 0.6:
                amt = rnd.randint(100_00, 40_000_00)
                blk.transactions.append(bai2.Txn("475", amt, f"C{rnd.randint(100000, 999999)}", str(rnd.randint(1000, 9999)), "CHECK PAID"))
                ledger -= amt
            float_amt = rnd.randint(0, 20_000_00)
            blk.summaries = {"010": opening, "015": ledger, "045": ledger - float_amt, "901": ledger - float_amt // 2}
            f.accounts.append(blk)
            if not intraday:
                st["ledger"][number] = ledger
        data = bai2.write(f)
    name = f"{'intraday' if intraday else 'prior'}_{day:%Y%m%d}_{datetime.now():%H%M%S}.bai"
    path = _dir("inbound", "bai") / name
    path.write_bytes(data)
    st["bai_days"].append(key)
    save_state(st)
    if ingest:
        from app.modules.reporting.service import scan_inbound_bai
        async with sessionmaker()() as s:
            await scan_inbound_bai(s)
            await s.commit()
    return path


# ------------------------------------------------------------------ check presentments
async def present_checks(mismatch_rate: float = 0.2, min_age_days: int = 0, seed: int | None = None) -> list[dict]:
    from app.modules.positivepay.models import CheckIssue
    from app.platform.models import Account
    rnd = random.Random(seed)
    st = load_state()
    out = []
    async with sessionmaker()() as s:
        issues = (await s.execute(select(CheckIssue).where(CheckIssue.status == "issued",
                                                           CheckIssue.issue_date <= date.today() - timedelta(days=min_age_days)))).scalars().all()
        todo = []
        for i in issues:
            if i.id in st["presented"]:
                continue
            a = await s.get(Account, i.account_id)
            todo.append((i.id, decrypt(a.account_number_enc), i.check_number, i.amount, i.payee))
    for iid, number, chk, amount, payee in todo:
        amt = amount
        r = rnd.random()
        if r < mismatch_rate:
            amt = amount + rnd.choice([100, 1000, 9000, 50000])
        res = await _post("/internal/presentments", {"account_number": number, "check_number": chk, "amount_minor": amt, "payee": payee})
        st["presented"].append(iid)
        out.append({"check": chk, "amount_minor": amt, "result": res.json() if res.status_code < 300 else res.text})
    save_state(st)
    return out


async def present_unissued(account_number: str, check_number: str, amount_minor: int) -> dict:
    res = await _post("/internal/presentments", {"account_number": account_number, "check_number": check_number, "amount_minor": amount_minor})
    return res.json()


async def tick() -> str:
    """One pass of the mock core (scheduled every few seconds in dev)."""
    acks = await process_outbound()
    msg = [f"{len(acks)} file(s) acknowledged"]
    now = datetime.now()
    if now.hour >= 5:
        p = await generate_bai()
        if p:
            msg.append(f"wrote {p.name}")
    return "; ".join(msg)
