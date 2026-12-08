"""Mapping runtime pipeline (spec 10.6).

detect -> parse -> transform -> enrich -> validate -> reconcile -> write -> review -> deliver -> close

`process()` is pure and synchronous (no DB): it runs in a worker thread so large files do not block
the event loop. Everything that touches the database lives in the async functions below.
"""
from __future__ import annotations

import asyncio
import json
import uuid
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import adapters
from app.core.config import get_settings
from app.core.context import get_ctx, job_context
from app.core.db import sessionmaker, utcnow
from app.core.errors import AppError, Conflict, NotFound, ValidationFailed
from app.core.security import decrypt
from app.formats import registry, sources
from app.formats.nacha import aba_valid
from app.formats.iso20022 import bic_valid, iban_valid
from app.modules.mapping import expr as X
from app.modules.mapping.models import (DeliveryAttempt, DeliveryRoute, MappingLineage, MappingLookupTable, MappingProfile,
                                        MappingProfileVersion, MappingRun, MappingRunIssue, SftTransfer)
from app.modules.mapping.schemas import ProfileDefinition
from app.modules.mapping.targets import TARGETS
from app.platform import audit, storage
from app.platform.models import Account, Bank, Company, StoredFile

STAGES = ["detect", "parse", "transform", "enrich", "validate", "reconcile", "write", "review", "deliver", "close"]
MAX_ISSUES_STORED = 5000
RETRY_BACKOFF = [timedelta(seconds=30), timedelta(minutes=2), timedelta(minutes=10)]


# ======================================================================= helpers
def set_path(d: dict, path: str, value: Any) -> None:
    parts = path.split(".")
    cur = d
    for p in parts[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[parts[-1]] = value


def get_path(d: dict, path: str) -> Any:
    cur: Any = d
    for p in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def normalize(value: Any, ftype: str) -> Any:
    if isinstance(value, X.Obj):
        return dict(value)
    if isinstance(value, Decimal):
        if ftype == "number" and value == value.to_integral_value():
            return int(value)
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    if ftype == "number" and isinstance(value, str) and value.strip():
        try:
            d = Decimal(value.replace(",", ""))
            return int(d) if d == d.to_integral_value() else float(d)
        except Exception:  # noqa: BLE001
            return value
    if ftype == "date" and isinstance(value, str) and value:
        return value[:10]
    if ftype == "list" and isinstance(value, str):
        return [v.strip() for v in value.split(",") if v.strip()]
    if ftype == "bool" and isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "y", "v", "void")
    return value


def _field_types(target: str) -> dict[str, str]:
    return {f["path"]: f["type"] for f in TARGETS[target]["fields"]}


@dataclass
class Issue:
    row: int | None
    column: str | None
    severity: str
    rule: str
    message: str
    original: str | None = None
    field: str | None = None


@dataclass
class Rec:
    ref: str
    record: dict
    rows: list[int]
    issues: list[Issue] = field(default_factory=list)

    @property
    def status(self) -> str:
        if any(i.severity == "error" for i in self.issues):
            return "rejected"
        return "warning" if self.issues else "accepted"


@dataclass
class ProcessResult:
    headers: list[str] = field(default_factory=list)
    records: list[Rec] = field(default_factory=list)
    file_issues: list[Issue] = field(default_factory=list)
    rows_read: int = 0
    rows_filtered: int = 0
    raw_rows: dict[int, dict] = field(default_factory=dict)
    timings: dict[str, int] = field(default_factory=dict)
    control: dict = field(default_factory=dict)
    fatal: str | None = None
    fatal_line: int | None = None


@dataclass
class EnrichContext:
    accounts: dict[str, dict] = field(default_factory=dict)  # key (mask, last4, nickname, number) -> {id, mask, number}
    default_account: dict | None = None
    run_short: str = ""
    company_id: str | None = None


# ======================================================================= pure processing
def compile_definition(defn: ProfileDefinition):
    compiled = []
    for m in defn.field_mappings:
        if m.expr is not None:
            compiled.append((m.target, X.compile_expr(m.expr), m.expr))
        else:
            const = m.const
            compiled.append((m.target, (lambda env, c=const: c), None))
    return compiled


def default_payment_type(target: str, rec: dict) -> str:
    if target == "nacha":
        return "ach"
    if target == "checkprint":
        return "check"
    if target in ("iso20022.pain001", "iso20022.pacs008"):
        c = rec.get("creditor") or {}
        return "wire_intl" if c.get("bic") or c.get("iban") else "wire_domestic"
    c = rec.get("creditor") or {}
    if (rec.get("check") or {}).get("check_number"):
        return "check"
    if c.get("iban") or c.get("bic"):
        return "wire_intl"
    return "ach"


def enrich(rec: dict, target: str, defn: ProfileDefinition, ref: X.RefData, ectx: EnrichContext, row_no: int) -> list[Issue]:
    issues: list[Issue] = []
    rtype = TARGETS[target]["record_type"]
    for k, v in (defn.defaults or {}).items():
        if get_path(rec, k) in (None, ""):
            set_path(rec, k, v)
    if rtype == "payment":
        rec.setdefault("record_type", "payment")
        if not rec.get("currency"):
            rec["currency"] = "USD"
        if not rec.get("payment_type"):
            rec["payment_type"] = default_payment_type(target, rec)
        pt = rec["payment_type"]
        if pt not in ("ach", "wire_domestic", "wire_intl", "instant", "book", "check", "card"):
            issues.append(Issue(row_no, None, "error", "payment_type", f"Unknown payment type {pt!r}.", str(pt), "payment_type"))
        if pt == "ach":
            a = rec.setdefault("ach", {})
            a.setdefault("sec_code", "CCD")
            a.setdefault("transaction_code", "22")
            if not a.get("sec_code"):
                a["sec_code"] = "CCD"
            if not a.get("transaction_code"):
                a["transaction_code"] = "22"
        if pt in ("wire_domestic", "wire_intl"):
            w = rec.setdefault("wire", {})
            if not w.get("charges"):
                w["charges"] = "SHA"
        if not rec.get("end_to_end_id"):
            rec["end_to_end_id"] = f"{ectx.run_short}-{row_no}"
        c = rec.setdefault("creditor", {})
        for key in ("account", "routing", "bic", "iban"):
            if isinstance(c.get(key), (int, float)):
                c[key] = str(int(c[key]))
            if isinstance(c.get(key), str):
                c[key] = c[key].strip().replace(" ", "") if key in ("routing", "bic", "iban") else c[key].strip()
        if c.get("bic"):
            c["bic"] = c["bic"].upper()
        if c.get("routing") and c["routing"] in ref.routing:
            c.setdefault("bank_name", ref.routing[c["routing"]].get("bank_name"))
        if c.get("bic"):
            info = ref.bic.get(c["bic"]) or ref.bic.get(c["bic"][:8])
            if info:
                c.setdefault("bank_name", info.get("bank_name"))
        _resolve_account(rec, "debtor_account_ref", ectx, issues, row_no)
        if isinstance((rec.get("remittance") or {}).get("invoice_numbers"), str):
            rec["remittance"]["invoice_numbers"] = [x.strip() for x in rec["remittance"]["invoice_numbers"].split(",") if x.strip()]
    elif rtype == "check_issue":
        rec["check_number"] = str(rec.get("check_number") or "").strip().lstrip("#")
        if isinstance(rec.get("void"), str):
            rec["void"] = rec["void"].strip().lower() in ("1", "true", "yes", "y", "v", "void")
        rec["void"] = bool(rec.get("void"))
        _resolve_account(rec, "account", ectx, issues, row_no)
    return issues


def _resolve_account(rec: dict, key: str, ectx: EnrichContext, issues: list[Issue], row_no: int) -> None:
    v = str(rec.get(key) or "").strip()
    hit = None
    if v:
        hit = ectx.accounts.get(v) or ectx.accounts.get(v.lower()) or (ectx.accounts.get(v[-4:]) if len(v) >= 4 else None)
        if hit is None and ectx.accounts:
            issues.append(Issue(row_no, None, "error", "account", f"Account {v!r} is not one of your company's accounts.", v, key))
    elif ectx.default_account:
        hit = ectx.default_account
    if hit:
        rec[key] = hit["number"]
        rec[f"{key}_id" if key != "debtor_account_ref" else "debtor_account_id"] = hit["id"]
        rec[f"{key}_mask"] = hit["mask"]


def run_validations(rec: Rec, target: str, defn: ProfileDefinition, ref: X.RefData, seen: dict[str, dict]) -> None:
    r = rec.record
    row = rec.rows[0] if rec.rows else None
    for v in defn.validations:
        if v.when:
            env = X.Env(row={}, raw=[], ref=ref, vars=_flat_vars(r))
            try:
                if not X._truthy(X.evaluate(v.when, env)):
                    continue
            except X.ExprError:
                continue
        fields = v.fields or ([v.field] if v.field else [])
        sev = v.severity
        if v.rule == "required":
            for f in fields:
                val = get_path(r, f)
                if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and not val):
                    rec.issues.append(Issue(row, f, sev, "required", v.message or f"{_label(target, f)} is required.", None, f))
        elif v.rule == "routing_valid":
            for f in fields:
                val = str(get_path(r, f) or "")
                if not aba_valid(val):
                    rec.issues.append(Issue(row, f, sev, "routing_valid", v.message or f"Routing number {val or '(blank)'} fails the ABA checksum.", val, f))
                elif ref.routing and val not in ref.routing:
                    rec.issues.append(Issue(row, f, "warning", "routing_valid", f"Routing number {val} is not in the routing directory.", val, f))
        elif v.rule == "range":
            for f in fields:
                val = get_path(r, f)
                try:
                    n = float(val)
                except (TypeError, ValueError):
                    rec.issues.append(Issue(row, f, sev, "range", f"{_label(target, f)} is not a number.", str(val), f))
                    continue
                if v.min is not None and n < v.min:
                    rec.issues.append(Issue(row, f, sev, "range", v.message or f"{_label(target, f)} must be at least {v.min:g}.", str(val), f))
                if v.max is not None and n > v.max:
                    rec.issues.append(Issue(row, f, sev, "range", v.message or f"{_label(target, f)} must be at most {v.max:g}.", str(val), f))
        elif v.rule == "business_day":
            for f in fields:
                val = get_path(r, f)
                try:
                    d = date.fromisoformat(str(val)[:10])
                except ValueError:
                    rec.issues.append(Issue(row, f, sev, "business_day", f"{_label(target, f)} is not a valid date.", str(val), f))
                    continue
                if d.weekday() >= 5 or d in ref.holidays:
                    rec.issues.append(Issue(row, f, sev, "business_day", v.message or f"{d:%a %d %b %Y} is not a business day.", str(val), f))
        elif v.rule == "not_past":
            for f in fields:
                val = get_path(r, f)
                try:
                    if date.fromisoformat(str(val)[:10]) < ref.today:
                        rec.issues.append(Issue(row, f, sev, "not_past", v.message or f"{_label(target, f)} is in the past.", str(val), f))
                except ValueError:
                    pass
        elif v.rule == "unique":
            key = "|".join(str(get_path(r, f)) for f in fields)
            bucket = seen.setdefault("|".join(fields), {})
            if key in bucket:
                rec.issues.append(Issue(row, fields[0] if fields else None, sev, "unique",
                                        v.message or f"Duplicate {', '.join(_label(target, f) for f in fields)} (first seen on row {bucket[key]}).", key, fields[0] if fields else None))
            else:
                bucket[key] = row
        elif v.rule == "regex":
            for f in fields:
                val = str(get_path(r, f) or "")
                if not re.fullmatch(v.pattern or ".*", val):
                    rec.issues.append(Issue(row, f, sev, "regex", v.message or f"{_label(target, f)} has the wrong format.", val, f))
        elif v.rule == "in":
            for f in fields:
                val = get_path(r, f)
                if val not in v.values:
                    rec.issues.append(Issue(row, f, sev, "in", v.message or f"{_label(target, f)} must be one of {', '.join(map(str, v.values))}.", str(val), f))
        elif v.rule == "iban_valid":
            for f in fields:
                val = get_path(r, f)
                if val and not iban_valid(str(val)):
                    rec.issues.append(Issue(row, f, sev, "iban_valid", v.message or "The IBAN check digits are wrong.", str(val), f))
        elif v.rule == "bic_valid":
            for f in fields:
                val = get_path(r, f)
                if val and not bic_valid(str(val).upper()):
                    rec.issues.append(Issue(row, f, sev, "bic_valid", v.message or f"{val} is not a valid BIC.", str(val), f))
        elif v.rule == "max_length":
            for f in fields:
                val = str(get_path(r, f) or "")
                if v.length and len(val) > v.length:
                    rec.issues.append(Issue(row, f, sev, "max_length", v.message or f"{_label(target, f)} is longer than {v.length} characters.", val, f))
    for sev, f, msg in registry.writer_checks(target, r):
        if not any(i.field == f and i.severity == "error" for i in rec.issues):
            rec.issues.append(Issue(row, f, sev, "format", msg, str(get_path(r, f) or ""), f))


def _flat_vars(r: dict) -> dict:
    out = dict(r)
    def walk(d, prefix):
        for k, v in d.items():
            if isinstance(v, dict):
                walk(v, f"{prefix}{k}.")
            out[f"{prefix}{k}".replace(".", "_")] = v
    walk(r, "")
    return out


def _label(target: str, path: str) -> str:
    for f in TARGETS[target]["fields"]:
        if f["path"] == path:
            return f["label"]
    return path


def transform_row(row: sources.Row, compiled, ftypes: dict, ref: X.RefData, meta: sources.ParseResult,
                  seqs: dict, column_map: dict[str, str]) -> tuple[dict, list[Issue]]:
    canon: dict = {}
    issues: list[Issue] = []
    env = X.Env(row=row.values, raw=row.raw, ref=ref, header_rows=meta.header_rows, footer_rows=meta.footer_rows, seqs=seqs)
    for target, f, src in compiled:
        env.last_column = None
        try:
            val = f(env)
            set_path(canon, target, normalize(val, ftypes.get(target, "any")))
        except X.ExprError as e:
            col = e.column or env.last_column or column_map.get(target)
            orig = row.values.get(col) if col else None
            issues.append(Issue(row.no, col, "error", "expression", f"{_label_any(target)}: {e}", None if orig is None else str(orig), target))
        except Exception as e:  # noqa: BLE001
            issues.append(Issue(row.no, column_map.get(target), "error", "expression", f"{_label_any(target)}: {e}", None, target))
    return canon, issues


def _label_any(path: str) -> str:
    for t in TARGETS.values():
        for f in t["fields"]:
            if f["path"] == path:
                return f["label"]
    return path


def process(data: bytes, defn: ProfileDefinition, ref: X.RefData, ectx: EnrichContext,
            control_input: dict | None = None, only_rows: dict[int, dict] | None = None) -> ProcessResult:
    """Stages 2-6. `only_rows` re-processes specific rows (inline fix) using supplied raw values."""
    res = ProcessResult()
    t0 = time.perf_counter()
    src = defn.source.model_dump()
    src["fixed_width_columns"] = [c.model_dump() for c in defn.source.fixed_width_columns]
    target = defn.target
    ftypes = _field_types(target)
    compiled = compile_definition(defn)
    column_map = {m.target: (X.referenced_columns(m.expr)[0] if m.expr and X.referenced_columns(m.expr) else None)
                  for m in defn.field_mappings}
    row_filter = X.compile_expr(defn.source.row_filter) if defn.source.row_filter else None
    seqs: dict = {}
    meta = sources.ParseResult([], [], [])
    rows_iter = None
    try:
        if only_rows is not None:
            rows_iter = (sources.Row(no, vals, list(vals.values())) for no, vals in sorted(only_rows.items()))
        else:
            rows_iter, meta = sources.read(data, src)
        t_parse = 0.0
        t_transform = 0.0
        recs: list[Rec] = []
        raw_all: dict[int, dict] = {}
        while True:
            tp = time.perf_counter()
            try:
                row = next(rows_iter)
            except StopIteration:
                t_parse += time.perf_counter() - tp
                break
            t_parse += time.perf_counter() - tp
            tt = time.perf_counter()
            res.rows_read += 1
            if row_filter is not None:
                try:
                    keep = X._truthy(row_filter(X.Env(row=row.values, raw=row.raw, ref=ref)))
                except X.ExprError as e:
                    keep = True
                    res.file_issues.append(Issue(row.no, None, "warning", "row_filter", f"Row filter could not be applied: {e}"))
                if not keep:
                    res.rows_filtered += 1
                    continue
            canon, issues = transform_row(row, compiled, ftypes, ref, meta, seqs, column_map)
            rec = Rec(ref=f"R{row.no}", record=canon, rows=[row.no], issues=issues)
            recs.append(rec)
            raw_all[row.no] = dict(row.values)  # kept until we know which rows end up rejected
            t_transform += time.perf_counter() - tt
        res.headers = meta.headers
        res.timings["parse"] = int(t_parse * 1000)
        # aggregate (e.g. sum invoices into one payment per payee)
        if defn.aggregate and only_rows is None:
            grouped: dict[tuple, list[Rec]] = {}
            for r in recs:
                key = tuple(str(get_path(r.record, k) or "") for k in defn.aggregate.by)
                grouped.setdefault(key, []).append(r)
            agg: list[Rec] = []
            for key, members in grouped.items():
                base = json.loads(json.dumps(members[0].record, default=str))
                env = X.Env(row={}, raw=[], ref=ref, group=[m.record for m in members])
                issues = [i for m in members for i in m.issues]
                for path, ex in defn.aggregate.fields.items():
                    try:
                        set_path(base, path, normalize(X.evaluate(ex, env), ftypes.get(path, "any")))
                    except X.ExprError as e:
                        issues.append(Issue(members[0].rows[0], None, "error", "aggregate", f"{_label_any(path)}: {e}", None, path))
                rows = [n for m in members for n in m.rows]
                agg.append(Rec(ref=f"G{len(agg) + 1}", record=base, rows=rows, issues=issues))
            recs = agg
        res.timings["transform"] = int(t_transform * 1000)
        # enrich
        te = time.perf_counter()
        for r in recs:
            r.issues.extend(enrich(r.record, target, defn, ref, ectx, r.rows[0]))
            r.record["source"] = {"rows": r.rows}
        res.timings["enrich"] = int((time.perf_counter() - te) * 1000)
        # validate
        tv = time.perf_counter()
        seen: dict = {}
        for r in recs:
            run_validations(r, target, defn, ref, seen)
        res.timings["validate"] = int((time.perf_counter() - tv) * 1000)
        res.records = recs
        # reconcile
        tr = time.perf_counter()
        if only_rows is None:
            res.control = reconcile(defn, meta, res, ref, control_input or {})
        res.timings["reconcile"] = int((time.perf_counter() - tr) * 1000)
        for r in recs:
            if r.status == "rejected":
                for n in r.rows:
                    if n not in res.raw_rows:
                        res.raw_rows[n] = raw_all.get(n, {})
    except sources.SourceError as e:
        res.fatal = str(e)
        res.fatal_line = e.line
    except X.ExprSyntaxError as e:
        res.fatal = f"The profile has an expression error: {e}"
    res.timings["total"] = int((time.perf_counter() - t0) * 1000)
    return res


def reconcile(defn: ProfileDefinition, meta: sources.ParseResult, res: ProcessResult, ref: X.RefData, control_input: dict) -> dict:
    out: dict = {"record_count": len(res.records), "rows_read": res.rows_read,
                 "amount_total_minor": sum(int(get_path(r.record, "amount_minor") or 0) for r in res.records
                                           if isinstance(get_path(r.record, "amount_minor"), (int, float)))}
    expected_count = expected_amount = None
    ct = defn.control_totals
    env = X.Env(row={}, raw=[], ref=ref, header_rows=meta.header_rows, footer_rows=meta.footer_rows)
    try:
        if ct and ct.expect_count_from:
            expected_count = int(X._num(X.evaluate(ct.expect_count_from, env)))
        if ct and ct.expect_amount_from:
            amt = X._num(X.evaluate(ct.expect_amount_from, env))
            expected_amount = int((amt * 100) if ct.amount_is_major_units else amt)
    except X.ExprError as e:
        res.file_issues.append(Issue(None, None, "error", "control_total", f"Could not read the control totals from the file: {e}"))
    if control_input.get("count") not in (None, ""):
        expected_count = int(control_input["count"])
    if control_input.get("amount_minor") not in (None, ""):
        expected_amount = int(control_input["amount_minor"])
    out["expected_count"] = expected_count
    out["expected_amount_minor"] = expected_amount
    count_basis = res.rows_read - res.rows_filtered
    out["count_ok"] = expected_count is None or expected_count in (count_basis, res.rows_read)
    out["amount_ok"] = expected_amount is None or expected_amount == out["amount_total_minor"]
    if not out["count_ok"]:
        res.file_issues.append(Issue(None, None, "error", "control_total",
                                     f"The file says it has {expected_count} records but {count_basis} were read."))
    if not out["amount_ok"]:
        res.file_issues.append(Issue(None, None, "error", "control_total",
                                     f"The file total is {expected_amount / 100:,.2f} but the records add up to {out['amount_total_minor'] / 100:,.2f}."))
    return out


# ======================================================================= async orchestration
def runs_dir() -> Path:
    p = get_settings().data_dir / "runs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def save_records(run_id: str, recs: list[Rec], raw_rows: dict[int, dict]) -> None:
    payload = {"records": [{"ref": r.ref, "status": r.status, "record": r.record, "rows": r.rows,
                            "issues": [i.__dict__ for i in r.issues]} for r in recs],
               "raw_rows": {str(k): v for k, v in raw_rows.items()}}
    (runs_dir() / f"{run_id}.json").write_text(json.dumps(payload, default=str))


def load_records(run_id: str) -> dict:
    p = runs_dir() / f"{run_id}.json"
    if not p.exists():
        return {"records": [], "raw_rows": {}}
    return json.loads(p.read_text())


async def load_refdata(session: AsyncSession, company_id: str | None) -> X.RefData:
    from app.modules.bank_config.models import BicDirectory, RoutingDirectory
    from app.modules.payments.models import Beneficiary, CompanyMap
    from app.platform.calendar import current_filter, holiday_set
    ref = X.RefData()
    lts = (await session.execute(select(MappingLookupTable).where(or_(MappingLookupTable.company_id == company_id,
                                                                      MappingLookupTable.company_id.is_(None))))).scalars().all()
    for t in sorted(lts, key=lambda x: x.company_id is not None):  # company tables override bank-wide
        ref.lookups[t.name] = {str(r.get("key")).strip(): r.get("value") for r in t.rows_json}
    if company_id:
        maps = (await session.execute(select(CompanyMap, Beneficiary).join(Beneficiary, Beneficiary.id == CompanyMap.internal_company_id)
                                      .where(CompanyMap.company_id == company_id))).all()
        for m, b in maps:
            ref.company_maps[m.external_company_id.strip().upper()] = {
                "beneficiary_id": b.id, "name": b.name, "account": decrypt(b.account_enc), "routing": b.routing_or_bic if b.routing_or_bic.isdigit() else "",
                "bic": b.routing_or_bic if not b.routing_or_bic.isdigit() else "", "iban": decrypt(b.iban_enc) if b.iban_enc else "",
                "bank_name": b.bank_name, "country": b.country}
    for r in (await session.execute(select(RoutingDirectory).where(current_filter(RoutingDirectory)))).scalars():
        ref.routing[r.aba] = {"bank_name": r.bank_name, "city": r.city, "state": r.state, "ach": r.ach_enabled,
                              "fedwire": r.fedwire_enabled, "rtp": r.rtp_enabled, "fednow": r.fednow_enabled}
    for b in (await session.execute(select(BicDirectory).where(current_filter(BicDirectory)))).scalars():
        ref.bic[b.bic] = {"bank_name": b.bank_name, "country": b.country}
    ref.holidays = await holiday_set(session)
    return ref


async def load_enrich_context(session: AsyncSession, company_id: str | None, run_id: str, default_account_id: str | None) -> EnrichContext:
    ectx = EnrichContext(run_short=run_id.replace("-", "")[:8].upper(), company_id=company_id)
    if company_id:
        for a in (await session.execute(select(Account).where(Account.company_id == company_id))).scalars():
            num = decrypt(a.account_number_enc)
            info = {"id": a.id, "mask": a.account_mask, "number": num}
            for k in (num, a.account_mask, a.account_mask.replace("•", ""), num[-4:], a.nickname, a.nickname.lower(), a.id):
                ectx.accounts.setdefault(k, info)
            if default_account_id == a.id:
                ectx.default_account = info
    return ectx


async def write_context(session: AsyncSession, run: MappingRun, version_no: int | None, grouping: list[str]) -> registry.WriteContext:
    from app.modules.bank_config.service import get_setting
    bank = (await session.execute(select(Bank))).scalars().first()
    comp = await session.get(Company, run.company_id) if run.company_id else None
    today_count = (await session.execute(select(MappingRun.id).where(MappingRun.created_at >= datetime.combine(date.today(), datetime.min.time()),
                                                                    MappingRun.status.in_(("completed", "review", "delivering")))))
    layouts = {"positivepay": await get_setting(session, "positive_pay_layout"), "checkprint": await get_setting(session, "check_print_layout")}
    return registry.WriteContext(
        run_id=run.id, profile_version=version_no,
        bank={"name": bank.name, "short_name": bank.short_name, "routing_number": bank.routing_number,
              "immediate_origin": bank.immediate_origin, "immediate_destination": bank.immediate_destination, "bic": bank.bic},
        company={"name": comp.display_name if comp else bank.name, "code": comp.company_code if comp else "BANK",
                 "ach_company_id": comp.ach_company_id if comp else None},
        file_seq=len(today_count.all()), layouts={k: v for k, v in layouts.items() if v}, grouping=grouping)


def _stage(run: MappingRun, stage: str, status: str, ms: int | None = None, note: str | None = None) -> None:
    stages = [dict(s) for s in (run.stages_json or [])]
    for s in stages:
        if s["stage"] == stage:
            s.update({"status": status, "ms": ms if ms is not None else s.get("ms"), "note": note or s.get("note")})
            break
    else:
        stages.append({"stage": stage, "status": status, "ms": ms, "note": note})
    run.stages_json = stages
    run.stage = stage


async def get_definition(session: AsyncSession, run: MappingRun) -> tuple[ProfileDefinition, MappingProfileVersion | None]:
    v = await session.get(MappingProfileVersion, run.profile_version_id)
    if v is None:
        raise NotFound("The mapping profile version for this run no longer exists.")
    return ProfileDefinition.model_validate(v.definition_json), v


async def detect(session: AsyncSession, run: MappingRun, data: bytes) -> list[dict]:
    """Return matching published profiles for this file (fingerprint: headers, file name, column count)."""
    profiles = (await session.execute(select(MappingProfile).where(
        MappingProfile.status == "published",
        or_(MappingProfile.company_id == run.company_id, MappingProfile.company_id.is_(None))))).scalars().all()
    matches = []
    sniffed = None
    for p in profiles:
        v = await session.get(MappingProfileVersion, p.current_version_id)
        if v is None:
            continue
        d = ProfileDefinition.model_validate(v.definition_json)
        fp = d.fingerprint
        if not (fp.required_headers or fp.filename_pattern or fp.column_count):
            continue
        ok = True
        if fp.filename_pattern:
            try:
                ok = bool(re.search(fp.filename_pattern, run.input_name))
            except re.error:
                ok = False
        if ok and (fp.required_headers or fp.column_count):
            if sniffed is None:
                sniffed = {}
            key = d.source.kind + (d.source.sheet or "") + (d.source.record_path or "")
            if key not in sniffed:
                try:
                    src = d.source.model_dump()
                    src["fixed_width_columns"] = [c.model_dump() for c in d.source.fixed_width_columns]
                    it, meta = sources.read(data, src)
                    next(it, None)
                    sniffed[key] = meta.headers
                except Exception:  # noqa: BLE001
                    sniffed[key] = []
            headers = sniffed[key]
            norm = {h.strip().lower() for h in headers}
            if fp.required_headers and not all(h.strip().lower() in norm for h in fp.required_headers):
                ok = False
            if fp.column_count and len(headers) != fp.column_count:
                ok = False
        if ok:
            score = len(fp.required_headers) + (1 if fp.filename_pattern else 0) + (1 if fp.column_count else 0) + (100 if p.company_id else 0)
            matches.append({"profile_id": p.id, "name": p.name, "target": p.target_format, "version_id": v.id, "score": score})
    return sorted(matches, key=lambda m: -m["score"])


def best_match(matches: list[dict]) -> dict | None:
    """The most specific fingerprint wins (the company's own profile first, then more required headers); a tie stays ambiguous."""
    if not matches:
        return None
    top = [m for m in matches if m["score"] == matches[0]["score"]]
    return top[0] if len(top) == 1 else None


async def create_run(session: AsyncSession, *, company_id: str | None, file: StoredFile, profile_id: str | None,
                     purpose: str, triggered_by: str | None, control_input: dict | None = None, test_run: bool = False,
                     version_id: str | None = None, rerun_of: str | None = None) -> MappingRun:
    run = MappingRun(company_id=company_id, input_file_id=file.id, input_name=file.original_name, status="queued",
                     purpose=purpose, test_run=test_run, control_input_json=control_input or {}, rerun_of=rerun_of,
                     correlation_id=get_ctx().correlation_id, triggered_by=triggered_by,
                     stages_json=[{"stage": s, "status": "pending", "ms": None, "note": None} for s in STAGES])
    if profile_id:
        p = await session.get(MappingProfile, profile_id)
        if p is None:
            raise NotFound("That mapping profile does not exist.")
        if p.status == "retired":
            repl = await session.get(MappingProfile, p.replacement_profile_id) if p.replacement_profile_id else None
            raise Conflict(f"The profile {p.name!r} is retired." + (f" Use {repl.name!r} instead." if repl else " Choose another profile."),
                           code="profile_retired")
        run.profile_id = p.id
        run.profile_version_id = version_id or p.current_version_id or (p.draft_version_id if test_run else None)
        if run.profile_version_id is None:
            raise Conflict(f"The profile {p.name!r} has no published version yet.", code="profile_unpublished")
    session.add(run)
    await session.flush()
    await audit.record(session, "mapping.run.create", entity_type="mapping_run", entity_id=run.id,
                       summary=f"Mapping run for {file.original_name}" + (" (test)" if test_run else ""),
                       company_id=company_id, link=f"/mapping/runs/{run.id}")
    return run


async def execute(run_id: str, *, auto_deliver: bool = False, default_account_id: str | None = None) -> None:
    """Stages 1-8 (and 9-10 when auto_deliver). Uses its own sessions; safe to run as a background task."""
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        if run is None:
            return
        ctx = get_ctx()
        if run.correlation_id:
            ctx.correlation_id = run.correlation_id
        run.status = "running"
        run.started_at = utcnow()
        f = await s.get(StoredFile, run.input_file_id)
        data = storage.read_file(f)
        # 1. detect
        t = time.perf_counter()
        _stage(run, "detect", "running")
        if run.profile_version_id is None:
            matches = await detect(s, run, data)
            best = best_match(matches)
            if best is not None:
                run.profile_id = best["profile_id"]
                run.profile_version_id = best["version_id"]
                note = f"Matched profile {best['name']}" + (f" (most specific of {len(matches)})" if len(matches) > 1 else "")
                _stage(run, "detect", "done", int((time.perf_counter() - t) * 1000), note)
            elif len(matches) > 1:
                run.status = "ambiguous"
                run.candidates_json = matches
                _stage(run, "detect", "waiting", int((time.perf_counter() - t) * 1000), f"{len(matches)} profiles match. Choose one.")
                await s.commit()
                await _sync_transfer(run.id)
                return
            else:
                run.status = "needs_profile"
                _stage(run, "detect", "waiting", int((time.perf_counter() - t) * 1000), "No profile matches this file.")
                await s.commit()
                await _sync_transfer(run.id)
                return
        else:
            _stage(run, "detect", "done", int((time.perf_counter() - t) * 1000), "Profile chosen")
        defn, version = await get_definition(s, run)
        ref = await load_refdata(s, run.company_id)
        ectx = await load_enrich_context(s, run.company_id, run.id, default_account_id)
        control_input = dict(run.control_input_json or {})
        await s.commit()
    # 2-6 in a worker thread
    res: ProcessResult = await asyncio.to_thread(process, data, defn, ref, ectx, control_input)
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        for st in ("parse", "transform", "enrich", "validate", "reconcile"):
            _stage(run, st, "failed" if res.fatal and st == "parse" else ("skipped" if res.fatal else "done"), res.timings.get(st))
        await s.execute(delete(MappingRunIssue).where(MappingRunIssue.run_id == run.id))
        if res.fatal:
            run.status = "failed"
            run.error = res.fatal
            run.finished_at = utcnow()
            s.add(MappingRunIssue(run_id=run.id, source_row=res.fatal_line, severity="error", rule="parse", message=res.fatal))
            run.stats_json = {"rows_read": res.rows_read, "error": res.fatal}
            await audit.record(s, "mapping.run.fail", entity_type="mapping_run", entity_id=run.id, outcome="failure",
                               summary=f"Mapping failed for {run.input_name}: {res.fatal}", company_id=run.company_id,
                               link=f"/mapping/runs/{run.id}")
            await _alert_failure(s, run)
            await s.commit()
            await _sync_transfer(run.id)
            return
        save_records(run.id, res.records, res.raw_rows)
        _store_issues(s, run.id, res)
        await _write_outputs(s, run, defn, version, res.records, res.file_issues, res)
        await s.commit()
    await _sync_transfer(run_id)
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        if run.status == "review" and auto_deliver and not run.test_run and run.purpose in ("sft", "ops", "positivepay"):
            if not (run.stats_json or {}).get("needs_review"):
                await s.commit()
                await deliver_run(run_id)
                return
        await s.commit()


def _store_issues(s: AsyncSession, run_id: str, res: ProcessResult) -> None:
    n = 0
    for i in res.file_issues:
        s.add(MappingRunIssue(run_id=run_id, source_row=i.row, source_column=i.column, severity=i.severity, rule=i.rule,
                              message=i.message, original_value=i.original))
        n += 1
    for r in res.records:
        for i in r.issues:
            if n >= MAX_ISSUES_STORED:
                return
            s.add(MappingRunIssue(run_id=run_id, source_row=i.row, source_column=i.column, severity=i.severity, rule=i.rule,
                                  message=i.message, original_value=i.original))
            n += 1


async def _write_outputs(s: AsyncSession, run: MappingRun, defn: ProfileDefinition, version: MappingProfileVersion | None,
                         recs: list[Rec], file_issues: list[Issue], res: ProcessResult | None) -> None:
    t = time.perf_counter()
    accepted = [r for r in recs if r.status != "rejected"]
    rejected = [r for r in recs if r.status == "rejected"]
    file_errors = [i for i in file_issues if i.severity == "error"]
    stats = dict(run.stats_json or {})
    if res is not None:
        stats.update({"rows_read": res.rows_read, "rows_filtered": res.rows_filtered, "control": res.control, "timings": res.timings,
                      "headers": res.headers})
    totals: dict[str, dict] = {}
    for r in accepted:
        key = f"{r.record.get('payment_type') or TARGETS[defn.target]['record_type']}|{r.record.get('currency') or 'USD'}"
        b = totals.setdefault(key, {"type": key.split("|")[0], "currency": key.split("|")[1], "count": 0, "amount_minor": 0})
        b["count"] += 1
        amt = r.record.get("amount_minor")
        b["amount_minor"] += int(amt) if isinstance(amt, (int, float)) else 0
    stats.update({"records_out": len(recs), "accepted": len(accepted), "rejected": len(rejected),
                  "warnings": sum(1 for r in recs if r.status == "warning"),
                  "issues": sum(len(r.issues) for r in recs) + len(file_issues), "totals": list(totals.values()),
                  "accepted_amount_minor": sum(b["amount_minor"] for b in totals.values()),
                  "error_policy": defn.error_policy, "target": defn.target})
    # old outputs are replaced (inline fixes re-write)
    await s.execute(delete(MappingLineage).where(MappingLineage.run_id == run.id))
    run.output_file_ids = []
    stop = None
    if defn.error_policy == "reject_file" and (rejected or file_errors):
        stop = "The file was rejected because it has errors and the profile's error policy is 'reject the whole file'."
    if not accepted and not stop:
        stop = "No records passed validation, so no output was written."
    if stop:
        run.status = "failed" if defn.error_policy == "reject_file" or not recs else "review"
        run.error = stop
        stats["needs_review"] = True
        _stage(run, "write", "skipped", int((time.perf_counter() - t) * 1000), stop)
        _stage(run, "review", "waiting" if run.status == "review" else "skipped")
        run.stats_json = stats
        if run.status == "failed":
            run.finished_at = utcnow()
            await audit.record(s, "mapping.run.fail", entity_type="mapping_run", entity_id=run.id, outcome="failure",
                               summary=f"Mapping rejected {run.input_name}: {stop}", company_id=run.company_id, link=f"/mapping/runs/{run.id}")
            await _alert_failure(s, run)
        return
    wctx = await write_context(s, run, version.version_no if version else None, defn.grouping.by)
    try:
        outs = registry.write_target(defn.target, [r.record for r in accepted], wctx)
    except Exception as e:  # noqa: BLE001
        run.status = "failed"
        run.error = f"The {defn.target} writer could not build the file: {e}"
        _stage(run, "write", "failed", int((time.perf_counter() - t) * 1000), run.error)
        run.stats_json = stats
        run.finished_at = utcnow()
        await _alert_failure(s, run)
        return
    fmt_errors = [e for o in outs for e in o.errors]
    if fmt_errors:
        run.status = "failed"
        run.error = "Format validation failed: " + "; ".join(fmt_errors[:5])
        _stage(run, "write", "failed", int((time.perf_counter() - t) * 1000), run.error)
        stats["format_errors"] = fmt_errors[:50]
        run.stats_json = stats
        run.finished_at = utcnow()
        await _alert_failure(s, run)
        return
    file_ids = []
    outputs_meta = []
    lineage_rows = []
    for o in outs:
        sf = await storage.store_bytes(s, o.data, o.name, owner_scope=f"company:{run.company_id}" if run.company_id else "bank",
                                       company_id=run.company_id, kind="output")
        file_ids.append(sf.id)
        outputs_meta.append({"file_id": sf.id, "name": o.name, "format": o.format, "file_ref": o.file_ref, "size": len(o.data),
                             "records": len(o.record_refs)})
        for ref_s, idx in o.record_refs:
            lineage_rows.append({"run_id": run.id, "output_record_ref": f"{o.name} · {ref_s}"[:80],
                                 "source_row_numbers": accepted[idx].rows})
    if lineage_rows:
        await s.execute(MappingLineage.__table__.insert(), [
            {"id": str(uuid.uuid4()), "created_at": utcnow(), "updated_at": utcnow(), "version": 1, **r} for r in lineage_rows])
    run.output_file_ids = file_ids
    stats["outputs"] = outputs_meta
    needs_review = bool(rejected) or bool(file_errors)
    stats["needs_review"] = needs_review and defn.error_policy == "hold_for_review" or bool(file_errors)
    run.stats_json = stats
    run.status = "review"
    run.error = None
    _stage(run, "write", "done", int((time.perf_counter() - t) * 1000), f"{len(outs)} file(s) written")
    _stage(run, "review", "waiting", None, "Waiting for confirmation" if not run.test_run else "Test run: nothing will be sent")
    await audit.record(s, "mapping.run.write", entity_type="mapping_run", entity_id=run.id,
                       summary=f"Mapped {run.input_name}: {len(accepted)} accepted, {len(rejected)} rejected",
                       company_id=run.company_id, link=f"/mapping/runs/{run.id}",
                       after={"accepted": len(accepted), "rejected": len(rejected), "outputs": [o["name"] for o in outputs_meta]})


async def _alert_failure(s: AsyncSession, run: MappingRun) -> None:
    from app.platform.notifications import fire_alert, notify, notify_ops
    if run.purpose == "release":
        from app.modules.payments.service import on_release_failed
        await on_release_failed(s, run)
    if run.triggered_by:
        await notify(s, run.triggered_by, "action", "A file needs attention", f"{run.input_name}: {run.error or 'mapping failed'}",
                     f"/mapping/runs/{run.id}")
    if run.company_id:
        await fire_alert(s, "file_failed", company_id=run.company_id, context={"file": run.input_name, "reason": run.error or ""},
                         link=f"/mapping/runs/{run.id}")
    if run.purpose != "test":
        await notify_ops(s, "File run failed", f"{run.input_name}: {run.error or 'mapping failed'}", f"/ops/file-loads?run={run.id}")


async def _sync_transfer(run_id: str) -> None:
    """Mirror a run's progress onto its SFT transfer status."""
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        t = (await s.execute(select(SftTransfer).where(SftTransfer.mapping_run_id == run_id))).scalars().first()
        if t is None or run is None:
            return
        before = t.status
        if run.status == "failed":
            t.status, t.status_reason = "failed", run.error
        elif run.status in ("needs_profile", "ambiguous"):
            t.status_reason = "Choose a mapping profile for this file." if run.status == "ambiguous" else "No mapping profile matches this file."
        elif run.status == "review" and t.status in ("received", "scanned"):
            t.status = "validated" if not (run.stats_json or {}).get("rejected") else "mapped"
        elif run.status == "completed" and t.status not in ("acknowledged",):
            t.status = "delivered"
            t.delivered_at = t.delivered_at or utcnow()
        stats = run.stats_json or {}
        t.receipt_json = {**(t.receipt_json or {}), "record_count": stats.get("accepted"),
                          "control_total_minor": stats.get("accepted_amount_minor"),
                          "outputs": [o.get("name") for o in stats.get("outputs", [])]}
        if before != t.status:
            await audit.record(s, "sft.transfer.status", entity_type="sft_transfer", entity_id=t.id, company_id=t.company_id,
                               before={"status": before}, after={"status": t.status}, summary=f"{t.file_name}: {before} → {t.status}",
                               link=f"/sft/transfers/{t.id}")
        await s.commit()


async def route_for(s: AsyncSession, target: str, route_id: str | None) -> DeliveryRoute | None:
    if route_id:
        r = await s.get(DeliveryRoute, route_id)
        if r and r.enabled:
            return r
    return (await s.execute(select(DeliveryRoute).where(DeliveryRoute.target_format == target, DeliveryRoute.enabled.is_(True))
                            .order_by(DeliveryRoute.created_at))).scalars().first()


async def deliver_run(run_id: str, actor_id: str | None = None) -> MappingRun:
    """Stages 9-10: route and deliver every output file, then close."""
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        if run is None:
            raise NotFound("Run not found.")
        if run.status not in ("review", "delivering"):
            raise Conflict("This run is not waiting to be sent.", code="run_not_reviewable")
        if run.test_run:
            raise Conflict("Test runs are never delivered.", code="test_run")
        run.status = "delivering"
        _stage(run, "review", "done", None, "Confirmed")
        _stage(run, "deliver", "running")
        await s.commit()
    await attempt_deliveries(run_id)
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        await s.commit()
        return run


async def attempt_deliveries(run_id: str) -> None:
    async with sessionmaker()() as s:
        run = await s.get(MappingRun, run_id)
        if run.profile_version_id:
            defn, _ = await get_definition(s, run)
            target, route_id = defn.target, defn.routing.route_id
        else:
            target, route_id = (run.stats_json or {}).get("target"), None
        route = await route_for(s, target, route_id)
        outputs = (run.stats_json or {}).get("outputs", [])
        if route is None:
            run.status = "failed"
            run.error = f"No delivery route is configured for {target}."
            _stage(run, "deliver", "failed", None, run.error)
            await _alert_failure(s, run)
            await s.commit()
            await _sync_transfer(run_id)
            return
        all_ok = True
        any_permanent = False
        t = time.perf_counter()
        for o in outputs:
            prior = (await s.execute(select(DeliveryAttempt).where(DeliveryAttempt.run_id == run.id, DeliveryAttempt.output_file_id == o["file_id"])
                                     .order_by(DeliveryAttempt.attempt_no.desc()))).scalars().first()
            if prior and prior.status in ("delivered", "acknowledged", "rejected"):
                continue
            n = (prior.attempt_no + 1) if prior else 1
            f = await s.get(StoredFile, o["file_id"])
            data = storage.read_file(f)
            meta = {"file_ref": o["file_ref"], "format": o["format"], "run_id": run.id, "company_id": run.company_id,
                    "correlation_id": run.correlation_id, "name": o["name"]}
            res = await asyncio.to_thread(adapters.deliver, route.adapter, route.config_json or {}, o["name"], data, meta)
            status = "delivered" if res.ok else ("failed" if res.permanent or n >= 3 else "retrying")
            s.add(DeliveryAttempt(run_id=run.id, route_id=route.id, output_file_id=o["file_id"], file_ref=o["file_ref"], status=status,
                                  attempt_no=n, response=res.response, correlation_id=run.correlation_id,
                                  next_retry_at=utcnow() + RETRY_BACKOFF[min(n, 3) - 1] if status == "retrying" else None))
            await audit.record(s, "mapping.deliver", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                               outcome="success" if res.ok else "failure",
                               summary=f"Delivery {'succeeded' if res.ok else 'failed'} for {o['name']} via {route.name} (attempt {n})",
                               after={"route": route.name, "response": res.response}, link=f"/mapping/runs/{run.id}")
            if not res.ok:
                all_ok = False
                any_permanent = any_permanent or status == "failed"
        ms = int((time.perf_counter() - t) * 1000)
        if all_ok:
            run.status = "completed"
            run.finished_at = utcnow()
            _stage(run, "deliver", "done", ms, f"Delivered via {route.name}")
            _stage(run, "close", "done", 0, "Closed")
            await audit.record(s, "mapping.run.complete", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                               summary=f"Delivered {run.input_name}", link=f"/mapping/runs/{run.id}")
            await _on_delivered(s, run)
        elif any_permanent:
            run.status = "failed"
            run.error = "Delivery failed after 3 attempts. Operations can reprocess it from File load events."
            run.finished_at = utcnow()
            _stage(run, "deliver", "failed", ms, run.error)
            await _alert_failure(s, run)
        else:
            _stage(run, "deliver", "retrying", ms, "Delivery failed; retrying with backoff")
        await s.commit()
    await _sync_transfer(run_id)


async def _on_delivered(s: AsyncSession, run: MappingRun) -> None:
    from app.platform.notifications import notify
    if run.triggered_by and run.purpose in ("sft", "positivepay"):
        await notify(s, run.triggered_by, "message", "File delivered", f"{run.input_name} was mapped and delivered to the bank.",
                     f"/mapping/runs/{run.id}")
    if run.purpose == "positivepay":
        from app.modules.positivepay.service import issues_from_run
        await issues_from_run(s, run)
    if run.purpose == "release":
        from app.modules.payments.service import on_release_delivered
        await on_release_delivered(s, run)


async def retry_due_deliveries(s: AsyncSession) -> str:
    due = (await s.execute(select(DeliveryAttempt.run_id).where(DeliveryAttempt.status == "retrying",
                                                                DeliveryAttempt.next_retry_at <= utcnow()).distinct())).scalars().all()
    for run_id in due:
        await s.execute(DeliveryAttempt.__table__.update().where(DeliveryAttempt.run_id == run_id, DeliveryAttempt.status == "retrying")
                        .values(status="superseded"))
    await s.commit()
    for run_id in due:
        await attempt_deliveries(run_id)
    return f"Retried {len(due)} run(s)."


async def fix_rows(session: AsyncSession, run: MappingRun, fixes: list[dict]) -> dict:
    """Inline fix: edit source values of rejected rows, re-validate those rows only, move passing rows to accepted."""
    if run.status != "review":
        raise Conflict("Rows can only be fixed while the run is waiting for review.", code="run_not_reviewable")
    defn, version = await get_definition(session, run)
    if defn.aggregate:
        raise ValidationFailed("Rows in aggregated profiles cannot be fixed inline. Fix the source file and upload it again.")
    stored = load_records(run.id)
    raw_rows = {int(k): v for k, v in stored["raw_rows"].items()}
    only = {}
    for fx in fixes:
        n = int(fx["row"])
        if n not in raw_rows:
            raise ValidationFailed(f"Row {n} is not a rejected row of this run.")
        only[n] = {**raw_rows[n], **fx["values"]}
    ref = await load_refdata(session, run.company_id)
    ectx = await load_enrich_context(session, run.company_id, run.id, None)
    res = process(b"", defn, ref, ectx, only_rows=only)
    recs = [Rec(r["ref"], r["record"], r["rows"], [Issue(**i) for i in r["issues"]]) for r in stored["records"]]
    # uniqueness against the rest of the file
    by_row = {r.rows[0]: r for r in recs}
    results = []
    for nr in res.records:
        row_no = nr.rows[0]
        seen: dict = {}
        others = [r for r in recs if r.rows[0] != row_no and r.status != "rejected"]
        for v in defn.validations:
            if v.rule == "unique":
                flds = v.fields or ([v.field] if v.field else [])
                bucket = seen.setdefault("|".join(flds), {})
                for o in others:
                    bucket["|".join(str(get_path(o.record, f)) for f in flds)] = o.rows[0]
        nr.issues = [i for i in nr.issues if i.rule != "unique"]
        dup_defn = defn.model_copy(update={"validations": [v for v in defn.validations if v.rule == "unique"]})
        run_validations(nr, defn.target, dup_defn, ref, seen)
        nr.issues = _dedupe(nr.issues)
        old = by_row.get(row_no)
        nr.ref = old.ref if old else nr.ref
        by_row[row_no] = nr
        raw_rows[row_no] = only[row_no]
        results.append({"row": row_no, "status": nr.status, "issues": [i.message for i in nr.issues]})
    new_recs = [by_row[r.rows[0]] for r in recs]
    save_records(run.id, new_recs, raw_rows)
    await session.execute(delete(MappingRunIssue).where(MappingRunIssue.run_id == run.id, MappingRunIssue.source_row.in_(list(only.keys()))))
    for nr in res.records:
        for i in nr.issues:
            session.add(MappingRunIssue(run_id=run.id, source_row=i.row, source_column=i.column, severity=i.severity, rule=i.rule,
                                        message=i.message, original_value=i.original))
    file_issues = [Issue(i.source_row, i.source_column, i.severity, i.rule, i.message, i.original_value)
                   for i in (await session.execute(select(MappingRunIssue).where(MappingRunIssue.run_id == run.id,
                                                                                 MappingRunIssue.rule == "control_total"))).scalars()]
    await _write_outputs(session, run, defn, version, new_recs, file_issues, None)
    await audit.record(session, "mapping.run.fix", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                       summary=f"Fixed {len(fixes)} row(s) inline on {run.input_name}", after={"rows": results},
                       link=f"/mapping/runs/{run.id}")
    return {"results": results}


def _dedupe(issues: list[Issue]) -> list[Issue]:
    seen = set()
    out = []
    for i in issues:
        k = (i.rule, i.field, i.message)
        if k not in seen:
            seen.add(k)
            out.append(i)
    return out


async def drop_rows(session: AsyncSession, run: MappingRun, rows: list[int]) -> None:
    stored = load_records(run.id)
    defn, version = await get_definition(session, run)
    keep = []
    for r in stored["records"]:
        if r["rows"][0] in rows and r["status"] == "rejected":
            continue
        keep.append(r)
    recs = [Rec(r["ref"], r["record"], r["rows"], [Issue(**i) for i in r["issues"]]) for r in keep]
    save_records(run.id, recs, {int(k): v for k, v in stored["raw_rows"].items() if int(k) not in rows})
    await session.execute(delete(MappingRunIssue).where(MappingRunIssue.run_id == run.id, MappingRunIssue.source_row.in_(rows)))
    stats = dict(run.stats_json or {})
    stats["dropped"] = stats.get("dropped", 0) + len(rows)
    run.stats_json = stats
    await _write_outputs(session, run, defn, version, recs, [], None)
    await audit.record(session, "mapping.run.drop_rows", entity_type="mapping_run", entity_id=run.id, company_id=run.company_id,
                       summary=f"Dropped {len(rows)} rejected row(s) from {run.input_name}", link=f"/mapping/runs/{run.id}")


async def rerun(session: AsyncSession, original: MappingRun, *, version_id: str | None, triggered_by: str,
                purpose: str | None = None) -> MappingRun:
    f = await session.get(StoredFile, original.input_file_id)
    if version_id is None and original.profile_id:
        p = await session.get(MappingProfile, original.profile_id)
        version_id = p.current_version_id if p else original.profile_version_id
    run = await create_run(session, company_id=original.company_id, file=f, profile_id=original.profile_id,
                           purpose=purpose or original.purpose, triggered_by=triggered_by, control_input=original.control_input_json,
                           version_id=version_id, rerun_of=original.id)
    t = (await session.execute(select(SftTransfer).where(SftTransfer.mapping_run_id == original.id))).scalars().first()
    if t:
        t.mapping_run_id = run.id
        t.status = "scanned"
        t.status_reason = f"Reprocessed as run {run.id[:8]}"
    return run


async def spawn(coro) -> None:
    """Run in the background (or inline in test mode so tests are deterministic).
    Callers must commit their own session first (the audit chain lock is per transaction)."""
    if get_settings().env == "test":
        await coro
        return
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


_tasks: set = set()


def serialize_run(run: MappingRun, profile: MappingProfile | None = None) -> dict:
    return {"id": run.id, "status": run.status, "stage": run.stage, "stages": run.stages_json, "stats": run.stats_json,
            "input_file_id": run.input_file_id, "input_name": run.input_name, "output_file_ids": run.output_file_ids,
            "profile_id": run.profile_id, "profile_name": profile.name if profile else None,
            "profile_version_id": run.profile_version_id, "purpose": run.purpose, "test_run": run.test_run,
            "candidates": run.candidates_json, "rerun_of": run.rerun_of, "error": run.error, "company_id": run.company_id,
            "started_at": run.started_at, "finished_at": run.finished_at, "created_at": run.created_at,
            "correlation_id": run.correlation_id}
