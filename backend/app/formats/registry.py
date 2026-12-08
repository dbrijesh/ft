"""Target writer registry: canonical records -> output files. Every target reads the canonical shape."""
from __future__ import annotations

import json
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime

from app.formats import bai2, fixedwidth, iso20022, nacha


@dataclass
class WriteContext:
    run_id: str
    profile_version: int | None
    bank: dict  # name, routing_number, immediate_origin, immediate_destination, bic, short_name
    company: dict  # name, code, ach_company_id
    file_seq: int = 0  # for NACHA file id modifier
    layouts: dict = field(default_factory=dict)
    created: datetime | None = None
    grouping: list[str] = field(default_factory=list)


@dataclass
class OutputFile:
    name: str
    data: bytes
    format: str
    file_ref: str
    record_refs: list[tuple[str, int]]  # (output record ref, index into input records)
    errors: list[str] = field(default_factory=list)


def _get(rec: dict, path: str):
    cur = rec
    for p in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def writer_checks(target: str, rec: dict) -> list[tuple[str, str, str]]:
    """Format-level rules (spec 10.6 stage 5). Returns (severity, field, message)."""
    out: list[tuple[str, str, str]] = []
    c = rec.get("creditor") or {}
    if target in ("nacha",) or (target == "canonical_payment" and rec.get("payment_type") == "ach"):
        if not nacha.aba_valid(c.get("routing")):
            out.append(("error", "creditor.routing", "ACH needs a valid 9-digit routing number."))
        acct = str(c.get("account") or "")
        if not acct:
            out.append(("error", "creditor.account", "ACH needs the payee account number."))
        elif len(acct) > 17:
            out.append(("error", "creditor.account", "ACH account numbers can be at most 17 characters."))
        if len(str(c.get("name") or "")) > 22:
            out.append(("warning", "creditor.name", "Name is longer than 22 characters and will be shortened in the NACHA file."))
        if int(rec.get("amount_minor") or 0) > 99_999_999_99:
            out.append(("error", "amount_minor", "ACH entries are limited to 99,999,999.99."))
        sec = (rec.get("ach") or {}).get("sec_code") or "CCD"
        if sec not in nacha.SEC_CODES:
            out.append(("error", "ach.sec_code", f"SEC code {sec} is not supported."))
    if target in ("iso20022.pain001", "iso20022.pacs008") or (target == "canonical_payment" and rec.get("payment_type") in ("wire_domestic", "wire_intl", "instant")):
        if c.get("bic") and not iso20022.bic_valid(str(c["bic"]).upper()):
            out.append(("error", "creditor.bic", f"{c['bic']} is not a valid BIC."))
        if c.get("iban") and not iso20022.iban_valid(str(c["iban"])):
            out.append(("error", "creditor.iban", "The IBAN check digits are wrong."))
        if rec.get("payment_type") == "wire_intl" and not (c.get("bic")):
            out.append(("error", "creditor.bic", "International wires need the beneficiary bank BIC."))
        if rec.get("payment_type") in ("wire_domestic", "instant") and not nacha.aba_valid(c.get("routing")):
            out.append(("error", "creditor.routing", "Domestic wires need a valid routing number."))
        if not (c.get("iban") or c.get("account")):
            out.append(("error", "creditor.account", "The payee account or IBAN is missing."))
        if len(str(rec.get("end_to_end_id") or "")) > 35:
            out.append(("error", "end_to_end_id", "End-to-end ID can be at most 35 characters."))
    if target == "checkprint" or (target == "canonical_payment" and rec.get("payment_type") == "check"):
        if not str((rec.get("check") or {}).get("check_number") or "").isdigit():
            out.append(("error", "check.check_number", "Check number must be digits."))
    if target == "positivepay.issue":
        if not str(rec.get("check_number") or "").isdigit():
            out.append(("error", "check_number", "Check number must be digits."))
        if len(str(rec.get("check_number") or "")) > 10:
            out.append(("error", "check_number", "Check number can be at most 10 digits."))
    return out


def _group(records: list[dict], keys: list[str]) -> "OrderedDict[tuple, list[int]]":
    g: OrderedDict[tuple, list[int]] = OrderedDict()
    for i, r in enumerate(records):
        g.setdefault(tuple(str(_get(r, k) or "") for k in keys), []).append(i)
    return g


def _short(run_id: str) -> str:
    return run_id.replace("-", "")[:8].upper()


def write_nacha(records: list[dict], ctx: WriteContext) -> list[OutputFile]:
    b = ctx.bank
    groups = _group(records, ["ach.sec_code", "requested_date", "debtor_account_ref", "ach.entry_description"])
    batches = []
    idx_by_ref: list[tuple[int, int]] = []
    for (sec, d, _acct, desc), idxs in groups.items():
        batch = nacha.Batch(sec_code=sec or "CCD", entry_description=desc or "PAYMENTS",
                            effective_date=date.fromisoformat(d), company_name=ctx.company.get("name", ""),
                            company_id=ctx.company.get("ach_company_id") or "1000000000")
        for i in idxs:
            r = records[i]
            c = r.get("creditor") or {}
            a = r.get("ach") or {}
            addenda = a.get("addenda")
            if not addenda and (r.get("remittance") or {}).get("invoice_numbers"):
                addenda = "INV " + ",".join(map(str, r["remittance"]["invoice_numbers"]))
            batch.entries.append(nacha.Entry(
                transaction_code=a.get("transaction_code") or "22", routing=c.get("routing") or "", account=str(c.get("account") or ""),
                amount=int(r["amount_minor"]), individual_id=a.get("individual_id") or (r.get("end_to_end_id") or "")[:15],
                name=c.get("name") or "", addenda=addenda, source_ref=str(i)))
        batches.append(batch)
    nctx = nacha.Context(immediate_destination=b["immediate_destination"], immediate_origin=b["immediate_origin"],
                         destination_name=b.get("short_name", "") + " OPS", origin_name=ctx.company.get("name", "") or b["name"],
                         odfi_routing=b["routing_number"], file_id_modifier=nacha.file_id_modifier(ctx.file_seq),
                         reference_code=_short(ctx.run_id), created=ctx.created, company_name=ctx.company.get("name", ""),
                         company_id=ctx.company.get("ach_company_id") or "1000000000")
    data, traces = nacha.write(batches, nctx)
    errors = []
    try:
        nacha.parse(data)
    except nacha.NachaError as e:
        errors.append(str(e))
    refs = [(f"trace {t['trace']}", int(t["source_ref"])) for t in traces]
    name = f"ACH_{ctx.company.get('code', 'CO')}_{(ctx.created or datetime.now()):%Y%m%d}_{_short(ctx.run_id)}.ach"
    return [OutputFile(name, data, "nacha", f"{_short(ctx.run_id)}{nctx.file_id_modifier}", refs, errors)]


def _iso(records: list[dict], ctx: WriteContext, kind: str) -> list[OutputFile]:
    msg_id = f"TH{_short(ctx.run_id)}V{ctx.profile_version or 0}-{(ctx.created or datetime.now()):%H%M%S}"
    ictx = iso20022.Context(msg_id=msg_id, initiating_party=ctx.company.get("name") or "TREASURYHUB CLIENT",
                            debtor_name=ctx.company.get("name") or "CLIENT", debtor_agent_bic=ctx.bank["bic"],
                            debtor_agent_aba=ctx.bank["routing_number"], created=ctx.created)
    data = iso20022.write_pain001(records, ictx) if kind == "pain001" else iso20022.write_pacs008(records, ictx)
    errors = iso20022.validate(data, kind)
    refs = [(f"E2E {r.get('end_to_end_id')}", i) for i, r in enumerate(records)]
    name = f"{'PAIN001' if kind == 'pain001' else 'PACS008'}_{ctx.company.get('code', 'CO')}_{msg_id}.xml"
    return [OutputFile(name, data, f"iso20022.{kind}", msg_id, refs, errors)]


def write_positivepay(records: list[dict], ctx: WriteContext) -> list[OutputFile]:
    layout = ctx.layouts.get("positivepay") or fixedwidth.DEFAULT_POSITIVE_PAY_LAYOUT
    data = fixedwidth.write(records, layout, {"bank_id": ctx.bank["routing_number"], "company_code": ctx.company.get("code", ""),
                                              "file_date": (ctx.created or datetime.now()).date()})
    refs = [(f"check {r.get('check_number')}", i) for i, r in enumerate(records)]
    ref = f"PP{_short(ctx.run_id)}"
    return [OutputFile(f"POSPAY_{ctx.company.get('code', 'CO')}_{ref}.txt", data, "positivepay.issue", ref, refs)]


def write_checkprint(records: list[dict], ctx: WriteContext) -> list[OutputFile]:
    layout = ctx.layouts.get("checkprint") or fixedwidth.DEFAULT_CHECK_PRINT_LAYOUT
    flat = []
    for r in records:
        c = r.get("creditor") or {}
        addr = c.get("address") or {}
        flat.append({"check_number": (r.get("check") or {}).get("check_number"), "issue_date": r.get("requested_date"),
                     "amount_minor": r.get("amount_minor"), "account": r.get("debtor_account_ref", "")[-12:].replace("•", ""),
                     "payee": c.get("name"), "line1": addr.get("line1"), "city": addr.get("city"), "state": addr.get("state"),
                     "postal": addr.get("postal"), "memo": (r.get("check") or {}).get("memo")})
    data = fixedwidth.write(flat, layout, {"company_code": ctx.company.get("code", ""), "file_date": (ctx.created or datetime.now()).date()})
    ref = f"CK{_short(ctx.run_id)}"
    return [OutputFile(f"CHECKPRINT_{ctx.company.get('code', 'CO')}_{ref}.txt", data, "checkprint", ref,
                       [(f"check {(r.get('check') or {}).get('check_number')}", i) for i, r in enumerate(records)])]


def write_canonical(records: list[dict], ctx: WriteContext, kind: str = "canonical_payment") -> list[OutputFile]:
    ref = f"CJ{_short(ctx.run_id)}"
    body = {"file_ref": ref, "run_id": ctx.run_id, "profile_version": ctx.profile_version,
            "created": (ctx.created or datetime.now()).isoformat(), "record_count": len(records),
            "control_total_minor": sum(int(r.get("amount_minor") or 0) for r in records), "records": records}
    data = json.dumps(body, indent=2, default=str).encode()
    return [OutputFile(f"{kind.upper()}_{ctx.company.get('code', 'CO')}_{ref}.json", data, kind, ref,
                       [(f"record {i + 1}", i) for i in range(len(records))])]


def write_bai2(records: list[dict], ctx: WriteContext) -> list[OutputFile]:
    accounts: OrderedDict[str, bai2.AccountBlock] = OrderedDict()
    as_of = date.today()
    for r in records:
        acct = str(r.get("account"))
        blk = accounts.setdefault(acct, bai2.AccountBlock(acct, r.get("currency", "USD")))
        code = str(r.get("type_code"))
        if r.get("as_of_date"):
            as_of = date.fromisoformat(str(r["as_of_date"])[:10])
        if int(code) < 100:
            blk.summaries[code] = int(r.get("amount_minor") or 0)
        else:
            blk.transactions.append(bai2.Txn(code, int(r.get("amount_minor") or 0), r.get("bank_ref", ""), r.get("customer_ref", ""), r.get("text", "")))
    f = bai2.Bai2File(sender=ctx.bank["routing_number"], receiver=ctx.company.get("code", "CLIENT"), created=ctx.created or datetime.now(),
                      file_id=_short(ctx.run_id), as_of_date=as_of, accounts=list(accounts.values()))
    data = bai2.write(f)
    errors = []
    try:
        bai2.parse(data)
    except bai2.Bai2Error as e:
        errors.append(str(e))
    return [OutputFile(f"BAI2_{ctx.company.get('code', 'CO')}_{_short(ctx.run_id)}.bai", data, "bai2", _short(ctx.run_id),
                       [(f"item {i + 1}", i) for i in range(len(records))], errors)]


WRITERS = {
    "nacha": write_nacha,
    "iso20022.pain001": lambda r, c: _iso(r, c, "pain001"),
    "iso20022.pacs008": lambda r, c: _iso(r, c, "pacs008"),
    "positivepay.issue": write_positivepay,
    "checkprint": write_checkprint,
    "canonical_payment": lambda r, c: write_canonical(r, c, "canonical_payment"),
    "canonical_document": lambda r, c: write_canonical(r, c, "canonical_document"),
    "bai2": write_bai2,
}


def write_target(target: str, records: list[dict], ctx: WriteContext) -> list[OutputFile]:
    """Group per the profile grouping rule and write one file per group (writers batch internally)."""
    if not records:
        return []
    if ctx.grouping and target not in ("nacha", "iso20022.pain001"):
        out = []
        for n, (_, idxs) in enumerate(_group(records, ctx.grouping).items(), start=1):
            files = WRITERS[target]([records[i] for i in idxs], ctx)
            for f in files:
                f.record_refs = [(ref, idxs[j]) for ref, j in f.record_refs]
                f.file_ref = f"{f.file_ref}-{n}"
                stem, dot, ext = f.name.rpartition(".")
                f.name = f"{stem}-{n}.{ext}" if dot else f"{f.name}-{n}"
            out.extend(files)
        return out
    return WRITERS[target](records, ctx)
