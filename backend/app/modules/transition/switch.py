"""Easy switch: moving to TreasuryHub for people who are not technical. No software to install. The customer shows one file they send today,
reads in plain words what was understood, does a practice run that sends nothing, and tells the bank when they are ready.
The AI (when a key is set) only explains; rule-based wording is used otherwise. Column choices are notes to the bank, not mapping changes."""
from __future__ import annotations

import re
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, File, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Conflict, ValidationFailed
from app.formats import sources
from app.modules.ai.service import LLMClient, mask_text, suggest_mappings
from app.modules.transition import service as svc
from app.modules.transition.models import STAGE_LABELS, MigrationCase
from app.platform import audit, notifications, storage
from app.platform.deps import require_any
from app.platform.entitlements import Principal
from app.platform.models import Company

router = APIRouter(prefix="/api/switch", tags=["transition"])

HOW = {"upload_by_hand": "We upload a file by hand on a website today",
       "erp_file": "Our accounting or payables system creates a file",
       "typed": "We type payments into a bank website today",
       "not_sure": "I am not sure"}
# the fields a person recognises, in plain words
KEY_FIELDS = [("creditor.name", "Who gets paid", True), ("amount_minor", "Amount", True), ("requested_date", "Payment date", True),
              ("creditor.account", "Payee account number", True), ("creditor.routing", "Payee bank routing number", True),
              ("payment_type", "How it is paid (ACH, wire, check)", False), ("remittance.invoice_numbers", "Invoice numbers", False),
              ("debtor_account_ref", "Your account the money comes from", False), ("currency", "Currency", False)]
_COL = re.compile(r"col\('((?:[^'\\]|\\.)*)'\)")
ANY = ("ip.file.upload", "ip.file.view", "admin.company.view")


async def _case(session: AsyncSession, principal: Principal) -> MigrationCase | None:
    return (await session.execute(select(MigrationCase).where(MigrationCase.company_id == principal.company_id,
                                                              MigrationCase.stage != "legacy_decommissioned"))).scalars().first()


async def _need_case(session: AsyncSession, principal: Principal) -> MigrationCase:
    c = await _case(session, principal)
    if c is None:
        raise Conflict("Your company is not moving to TreasuryHub right now.")
    return c


def _confidence_word(x: float) -> str:
    return "Sure" if x >= 0.9 else "Probably" if x >= 0.75 else "Please check"


def _put(c: MigrationCase, key: str, value) -> None:
    c.checklist_json = {**(c.checklist_json or {}), key: value}


async def _tell_bank(session: AsyncSession, c: MigrationCase, principal: Principal, title: str, body: str) -> int:
    comp = await session.get(Company, c.company_id)
    n = 0
    if c.owner_id:
        await notifications.notify(session, c.owner_id, "message", f"{comp.display_name if comp else 'A customer'}: {title}", body, link=f"/transition/{c.id}")
        n = 1
    return n


def _steps(c: MigrationCase, runs: list[dict]) -> list[dict]:
    ck = c.checklist_json or {}
    ok_runs = [r for r in runs if r["verdict"] != "error" and (r.get("accepted") or 0) > 0]
    return [
        {"key": "how", "title": "Tell us how you send payments today", "done": bool(ck.get("how_we_send")),
         "detail": HOW.get(ck.get("how_we_send", ""), "")},
        {"key": "file", "title": "Show us a file you send today", "done": bool(ck.get("customer_file")),
         "detail": (ck.get("customer_file") or {}).get("name", "")},
        {"key": "check", "title": "Check that we read it correctly", "done": bool((ck.get("customer_mapping") or {}).get("confirmed_at")),
         "detail": "You confirmed the columns." if (ck.get("customer_mapping") or {}).get("confirmed_at") else ""},
        {"key": "practice", "title": "Do a practice run", "done": bool(ok_runs), "detail": f"{len(ok_runs)} practice run(s) worked" if ok_runs else ""},
        {"key": "ready", "title": "Tell your bank you are ready", "done": bool(ck.get("customer_ready")),
         "detail": "Your bank has been told." if ck.get("customer_ready") else ""},
    ]


def _run_row(r: dict) -> dict:
    return {"id": r["id"], "input_name": r["input_name"], "verdict": r["verdict"], "created_at": r.get("created_at"),
            "accepted": (r.get("stats") or {}).get("accepted"), "rejected": (r.get("stats") or {}).get("rejected"), "error": r.get("error")}


@router.get("")
async def state(principal: Principal = Depends(require_any(*ANY)), session: AsyncSession = Depends(get_session)):
    c = await _case(session, principal)
    if c is None:
        return {"in_transition": False}
    comp = await session.get(Company, c.company_id)
    runs = [_run_row(svc.run_public(r)) for r in (await svc.latest_runs(session, c))[:5] if r.source in ("api", "web")]
    ck = c.checklist_json or {}
    return {"in_transition": True, "company": comp.display_name if comp else "", "stage_label": STAGE_LABELS[c.stage], "target_cutover_date": c.target_cutover_date,
            "ai": LLMClient().enabled, "how_options": [{"code": k, "label": v} for k, v in HOW.items()], "how": ck.get("how_we_send"),
            "steps": _steps(c, runs), "file": ck.get("customer_file"), "mapping": ck.get("customer_mapping"), "ready": ck.get("customer_ready"),
            "questions": ck.get("customer_questions", [])[-5:], "practice_runs": runs, "route": c.route,
            "can_upload": "ip.file.upload" in principal.permissions}


class HowIn(BaseModel):
    choice: str


@router.put("/how")
async def set_how(body: HowIn, principal: Principal = Depends(require_any(*ANY)), session: AsyncSession = Depends(get_session)):
    c = await _need_case(session, principal)
    if body.choice not in HOW:
        raise ValidationFailed("Choose one of the options.")
    _put(c, "how_we_send", body.choice)
    await audit.record(session, "transition.switch.how", entity_type="migration_case", entity_id=c.id, company_id=c.company_id,
                       summary=f"Customer says: {HOW[body.choice]}")
    return {"ok": True}


async def _read_upload(file: UploadFile) -> tuple[bytes, str]:
    data = await file.read()
    if not data:
        raise ValidationFailed("That file is empty.")
    if len(data) > 25 * 1024 * 1024:
        raise ValidationFailed("Files must be 25 MB or smaller for this check.")
    status, detail = storage.scan(data)
    if status != "clean":
        raise ValidationFailed(f"The file was blocked. {detail}")
    return data, file.filename or "payments.csv"


def _amount(v) -> float | None:
    try:
        return float(re.sub(r"[^0-9.\-]", "", str(v)) or "x")
    except ValueError:
        return None


def _rule_summary(found: dict) -> str:
    miss = [f["label"].lower() for f in found["fields"] if f["required"] and not f["column"]]
    text = f"We read {found['rows']} payments and found {found['recognised']} of the details we need."
    if miss:
        text += f" We could not find: {', '.join(miss)}. Choose the right column below, or tell your bank."
    else:
        text += " Check that each column below is the right one, then confirm."
    return text


async def _explain(prompt_facts: dict, fallback: str) -> tuple[str, str]:
    client = LLMClient()
    if not client.enabled:
        return fallback, "rules"
    out = await client.complete("switch_explain", "You help a non-technical accounts payable clerk move their bank payment files to a new platform. "
                                "Explain the facts in at most three short plain sentences (under 450 characters in total): what worked, what needs fixing, and what to do next. "
                                "No jargon, no markdown, sentence case, no exclamation marks, no emoji. Use only the facts given. This is practice only: nothing has been sent to the bank. Never tell them to send, upload or submit anything. If everything is fine the next step is to tell their bank they are ready; if there are problems the next step is to fix the file and practise again.",
                                mask_text(str(prompt_facts))[:6000], json_mode=False)
    text = (out or "").replace("**", "").strip()
    if len(text) > 700:  # keep whole sentences
        cut = text[:700]
        text = cut[: cut.rfind(". ") + 1] if ". " in cut else cut.rstrip() + "..."
    return (text or fallback), ("ai" if text else "rules")


@router.post("/read-file")
async def read_file_(file: UploadFile = File(...), principal: Principal = Depends(require_any("ip.file.upload")),
                     session: AsyncSession = Depends(get_session)):
    """Reads a file the customer sends today and says, in plain words, which column is which. Nothing is sent or changed."""
    c = await _need_case(session, principal)
    data, name = await _read_upload(file)
    try:
        res = sources.sniff(name, data)
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"We could not read that file: {e}")
    if res.get("error") or not res.get("headers"):
        raise ValidationFailed(res.get("error") or "We could not find any columns in that file. Is it a CSV, Excel or text file?")
    # AI calls come first: they log through their own connection, which must not wait on a write lock held by this request
    sug = await suggest_mappings("canonical_payment", res["headers"], res["columns"], [r["values"] for r in res["rows"]], True)
    by_target = {s["target"]: s for s in sug["suggestions"]}
    first = (res["rows"] or [{"values": {}}])[0]["values"]
    fields = []
    for path, label, required in KEY_FIELDS:
        s = by_target.get(path)
        m = _COL.search(s["expr"]) if s else None
        col = m.group(1).replace("\\'", "'") if m else None
        fields.append({"field": path, "label": label, "required": required, "column": col, "confidence": _confidence_word(s["confidence"]) if s and col else None,
                       "example": str(first.get(col, ""))[:40] if col else ""})
    amt_col = next((f["column"] for f in fields if f["field"] == "amount_minor"), None)
    amounts = [a for a in (_amount(r["values"].get(amt_col)) for r in res["rows"]) if a is not None] if amt_col else []
    used = {f["column"] for f in fields if f["column"]}
    found = {"file_id": None, "name": name, "rows": len(res["rows"]), "columns": res["headers"], "fields": fields,
             "recognised": sum(1 for f in fields if f["column"] and f["required"]), "required_total": sum(1 for f in fields if f["required"]),
             "other_columns": [h for h in res["headers"] if h not in used], "total_amount": round(sum(amounts), 2) if amounts else None, "ai_used": sug["ai_used"]}
    explanation, src = await _explain({"rows": found["rows"], "fields": [{k: f[k] for k in ("label", "column", "confidence", "required")} for f in fields]}, _rule_summary(found))
    found["explanation"], found["explanation_source"] = explanation, src
    stored = await storage.store_bytes(session, data, name, owner_scope=f"company:{principal.company_id}", company_id=principal.company_id, kind="upload")
    found["file_id"] = stored.id
    _put(c, "customer_file", {"file_id": stored.id, "name": name, "rows": found["rows"], "read_at": datetime.now(timezone.utc).isoformat()})
    _put(c, "customer_mapping", {"fields": {f["field"]: f["column"] for f in fields}, "confirmed_at": None})
    await audit.record(session, "transition.switch.read_file", entity_type="migration_case", entity_id=c.id, company_id=c.company_id,
                       summary=f"Customer showed a file for the move: {name} ({found['rows']} payments)")
    return found


class ConfirmIn(BaseModel):
    choices: dict[str, str | None]
    note: str = Field(default="", max_length=500)


@router.post("/confirm-columns")
async def confirm_columns(body: ConfirmIn, principal: Principal = Depends(require_any("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    c = await _need_case(session, principal)
    cf = (c.checklist_json or {}).get("customer_file")
    if not cf:
        raise Conflict("Show us a file first.")
    allowed = {k for k, _, _ in KEY_FIELDS}
    choices = {k: (v or None) for k, v in body.choices.items() if k in allowed}
    missing = [lab for k, lab, req in KEY_FIELDS if req and not choices.get(k)]
    _put(c, "customer_mapping", {"fields": choices, "confirmed_at": datetime.now(timezone.utc).isoformat(), "note": body.note.strip(), "confirmed_by": principal.id})
    await audit.record(session, "transition.switch.confirm_columns", entity_type="migration_case", entity_id=c.id, company_id=c.company_id,
                       summary="Customer confirmed which column is which" + (f"; still missing: {', '.join(missing)}" if missing else ""))
    await _tell_bank(session, c, principal, "confirmed their columns", ("Missing: " + ", ".join(missing)) if missing else "All required details were matched.")
    return {"ok": True, "missing": missing}


@router.post("/practice")
async def practice(file: UploadFile | None = File(None), principal: Principal = Depends(require_any("ip.file.upload")),
                   session: AsyncSession = Depends(get_session)):
    """A practice run: the file goes through your company's mapping up to the point where the bank file would be built. Nothing is sent."""
    c = await _need_case(session, principal)
    if file is not None and file.filename:
        data, name = await _read_upload(file)
    else:
        cf = (c.checklist_json or {}).get("customer_file")
        if not cf:
            raise Conflict("Show us a file first, or choose a file for the practice run.")
        from app.platform.models import StoredFile
        f = await session.get(StoredFile, cf["file_id"])
        data, name = storage.read_file(f), cf["name"]
    r = await svc.shadow_run(session, c, input_name=name, data=data, source="api", actor_id=principal.id)
    stats = (r.diff_json or {}).get("stats") or {}
    issues = stats.get("issues", [])
    fallback = (r.error or "") if r.error else (
        f"We read {stats.get('rows', 0)} payments. {stats.get('accepted', 0)} are ready to send"
        + (f" and {stats.get('rejected', 0)} need a fix." if stats.get("rejected") else ". Nothing needs fixing.") + " Nothing was sent to the bank.")
    await audit.record(session, "transition.switch.practice", entity_type="shadow_run", entity_id=r.id, company_id=c.company_id,
                       summary=f"Customer practice run of {name}: {stats.get('accepted', 0)} ready, {stats.get('rejected', 0)} to fix")
    await session.commit()  # release the write lock before the AI call, which logs through its own connection
    explanation, src = await _explain({"records_read": stats.get("rows"), "ready": stats.get("accepted"), "need_fixing": stats.get("rejected"),
                                       "problems": issues[:10], "error": r.error}, fallback)
    return {"run_id": r.id, "file": name, "read": stats.get("rows"), "ready": stats.get("accepted"), "need_fixing": stats.get("rejected"), "error": r.error,
            "problems": [{"row": i["row"], "field": i["field"], "message": i["message"]} for i in issues], "explanation": explanation,
            "explanation_source": src, "nothing_sent": True}


class ContactIn(BaseModel):
    kind: str = "question"  # question | ready
    message: str = Field(default="", max_length=800)


@router.post("/contact")
async def contact(body: ContactIn, principal: Principal = Depends(require_any(*ANY)), session: AsyncSession = Depends(get_session)):
    c = await _need_case(session, principal)
    if body.kind not in ("question", "ready"):
        raise ValidationFailed("Unknown request.")
    if body.kind == "question" and len(body.message.strip()) < 3:
        raise ValidationFailed("Write your question first.")
    entry = {"at": datetime.now(timezone.utc).isoformat(), "by": principal.id, "message": body.message.strip()}
    if body.kind == "ready":
        if not (c.checklist_json or {}).get("customer_file"):
            raise Conflict("Show us a file first, so your bank has something to check.")
        _put(c, "customer_ready", entry)
        title, summary = "says they are ready to switch", "Customer told the bank they are ready to switch"
    else:
        _put(c, "customer_questions", [*(c.checklist_json or {}).get("customer_questions", []), entry][-20:])
        title, summary = "has a question about the move", "Customer asked the bank a question about the move"
    told = await _tell_bank(session, c, principal, title, body.message.strip() or "No message.")
    await audit.record(session, f"transition.switch.{body.kind}", entity_type="migration_case", entity_id=c.id, company_id=c.company_id, summary=summary)
    return {"ok": True, "told_bank": bool(told), "message": "Your bank has been told." if told else "Saved. Your bank will see it on your move."}
