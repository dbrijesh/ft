"""Effective-dated, dual-controlled bank configuration (spec 4.7, 12.4).

A change is proposed as a ConfigChangeRequest, approved by a second bank user, then applied as a new
row with effective_from; the row it replaces gets effective_to. Reads ask "as of when". Restoring a
version proposes a change back to that version's values.
"""
from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.modules.bank_config import models as M
from app.platform import approvals, audit
from app.platform.calendar import current_filter
from app.platform.models import AlertDefinition, Company

F = dict  # field spec: {"name", "label", "type": text|bool|int|date|time|json|list|select, "options"?, "required"?}

TABLES: dict[str, dict] = {
    "routing": {"model": M.RoutingDirectory, "label": "Routing directory (ABA)", "key": "aba", "fields": [
        F(name="aba", label="ABA", type="text", required=True, pattern=r"^\d{9}$"), F(name="bank_name", label="Bank name", type="text", required=True),
        F(name="city", label="City", type="text"), F(name="state", label="State", type="text"),
        F(name="fedwire_enabled", label="Fedwire", type="bool"), F(name="ach_enabled", label="ACH", type="bool"),
        F(name="rtp_enabled", label="RTP", type="bool"), F(name="fednow_enabled", label="FedNow", type="bool")], "bulk": True},
    "bic": {"model": M.BicDirectory, "label": "BIC directory", "key": "bic", "fields": [
        F(name="bic", label="BIC", type="text", required=True, pattern=r"^[A-Z0-9]{8}([A-Z0-9]{3})?$"),
        F(name="bank_name", label="Bank name", type="text", required=True), F(name="country", label="Country", type="text", required=True)], "bulk": True},
    "segments": {"model": M.MarketSegment, "label": "Market segments", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True), F(name="name", label="Name", type="text", required=True)]},
    "services": {"model": M.Service, "label": "Services", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True), F(name="name", label="Name", type="text", required=True),
        F(name="description", label="Description", type="text"),
        F(name="status", label="Status", type="select", options=["active", "retired"]),
        F(name="maintenance", label="In maintenance", type="bool"), F(name="maintenance_message", label="Maintenance banner", type="text"),
        F(name="maintenance_from", label="Maintenance from", type="datetime"), F(name="maintenance_to", label="Maintenance to", type="datetime")]},
    "packages": {"model": M.ServicePackage, "label": "Service packages", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True), F(name="name", label="Name", type="text", required=True),
        F(name="service_codes", label="Services", type="list")]},
    "account_types": {"model": M.AccountType, "label": "Account types", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True), F(name="name", label="Name", type="text", required=True),
        F(name="permission_flags_json", label="Permission flags", type="flags",
          options=["ach_credit", "ach_debit", "wire_out", "transfer_credit", "transfer_debit"])]},
    "bai_codes": {"model": M.BaiTypeCode, "label": "BAI type codes", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^\d{3}$"), F(name="description", label="Description", type="text", required=True),
        F(name="category", label="Category", type="select", options=["status", "credit", "debit"]),
        F(name="level", label="Level", type="select", options=["summary", "detail", "status"])]},
    "holidays": {"model": M.HolidayCalendar, "label": "Holiday calendar", "key": "date", "fields": [
        F(name="date", label="Date", type="date", required=True), F(name="name", label="Name", type="text", required=True),
        F(name="applies_to", label="Applies to", type="select", options=["fed", "bank"])]},
    "cutoffs": {"model": M.CutoffTime, "label": "Cut-off times", "key": "service", "fields": [
        F(name="service", label="Service", type="text", required=True), F(name="time", label="Time (HH:MM)", type="time", required=True),
        F(name="timezone", label="Time zone", type="text")]},
    "channels": {"model": M.DeliveryChannel, "label": "Delivery channels", "key": "code", "fields": [
        F(name="code", label="Code", type="text", required=True), F(name="name", label="Name", type="text", required=True),
        F(name="enabled", label="Enabled", type="bool")]},
    "settings": {"model": M.BankSetting, "label": "Bank settings", "key": "key", "fields": [
        F(name="key", label="Key", type="text", required=True), F(name="value_json", label="Value", type="json", required=True),
        F(name="description", label="Description", type="text")]},
    "vault": {"model": M.FileVaultSetting, "label": "File vault retention", "key": "file_kind", "fields": [
        F(name="file_kind", label="File kind", type="text", required=True), F(name="retention_days", label="Retention (days)", type="int", required=True),
        F(name="quota_mb", label="Quota (MB)", type="int")]},
    # ---- v2: integrated payables configuration
    "transports": {"model": M.Transport, "label": "Transports", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[a-z0-9_]+$"), F(name="name", label="Name", type="text", required=True),
        F(name="kind", label="Kind", type="select", options=["connect_direct", "mq", "sftp", "folder", "webhook"], required=True),
        F(name="config_json", label="Settings", type="json"),
        F(name="pgp_key_code", label="Encrypt to PGP key", type="select", ref="pgp_keys", optional=True),
        F(name="sign", label="Sign with the bank key", type="bool"), F(name="enabled", label="Enabled", type="bool")]},
    "processors": {"model": M.Processor, "label": "Processors and routing", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[a-z0-9_]+$"), F(name="name", label="Name", type="text", required=True),
        F(name="payment_types", label="Payment types", type="flags", options=["ach", "check", "wire_domestic", "wire_intl", "card_visa", "card_bora", "settlement"]),
        F(name="system_of_record", label="System of record", type="bool"),
        F(name="inbound_format", label="Format it accepts", type="select", required=True,
          options=["nacha", "check_issue", "x12_820", "bora_csv", "hif_wire", "pdh_csv"]),
        F(name="ack_formats", label="Acknowledgement formats", type="list"),
        F(name="transport_code", label="Transport", type="select", ref="transports", required=True),
        F(name="mode", label="Mode", type="select", options=["batch", "realtime", "on_receipt"], required=True),
        F(name="layout_code", label="Fixed layout", type="select", ref="fixed_layouts", optional=True),
        F(name="enabled", label="Enabled", type="bool")]},
    "windows": {"model": M.ProcessingWindow, "label": "Processing windows", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[a-z0-9_]+$"),
        F(name="processor_code", label="Processor", type="select", ref="processors", required=True),
        F(name="cutoff_local_time", label="Cut-off (HH:MM)", type="time", required=True),
        F(name="processing_time", label="Processing", type="text"),
        F(name="business_days_only", label="Business days only", type="bool"),
        F(name="send_null_file_if_empty", label="Send a NULL file when empty", type="bool")]},
    "vendor_profiles": {"model": M.VendorProfile, "label": "Vendor profiles", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[A-Za-z0-9_.-]+$"),
        F(name="profile_name", label="Profile name", type="text", required=True, pattern=r"^[A-Za-z0-9_-]+$"),
        F(name="processor_code", label="Processor", type="select", ref="processors", required=True),
        F(name="company_id", label="Company", type="select", ref="companies", optional=True),
        F(name="filename_pay_pattern", label="Payment filename pattern", type="text", required=True),
        F(name="filename_ack_pattern", label="Acknowledgement filename pattern", type="text", required=True),
        F(name="record_indicator_rule", label="Record indicator rule", type="text"),
        F(name="pgp_key_code", label="PGP key", type="select", ref="pgp_keys", optional=True),
        F(name="requires_null_file", label="Requires a NULL file for empty windows", type="bool")]},
    "fixed_layouts": {"model": M.FixedLayout, "label": "Fixed layouts", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[a-z0-9_]+$"), F(name="name", label="Name", type="text", required=True),
        F(name="record_length", label="Record length (0 = variable)", type="int"),
        F(name="record_types_json", label="Record types", type="json", required=True)]},
    "pgp_keys": {"model": M.PgpKey, "label": "PGP keys", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[A-Za-z0-9_.-]+$"), F(name="name", label="Name", type="text", required=True),
        F(name="owner", label="Owner", type="select", options=["bank", "processor", "company"], required=True),
        F(name="owner_ref", label="Processor code or company", type="text"),
        F(name="public_key", label="Public key (ASCII armored)", type="textarea", required=True),
        F(name="fingerprint", label="Fingerprint", type="text", readonly=True),
        F(name="expires_at", label="Expires", type="date"),
        F(name="status", label="Status", type="select", options=["active", "revoked"])]},
    "card_programs": {"model": M.CardProgramTemplate, "label": "Card program templates", "key": "code", "group": "payables", "fields": [
        F(name="code", label="Code", type="text", required=True, pattern=r"^[a-z0-9_]+$"), F(name="name", label="Name", type="text", required=True),
        F(name="network", label="Network", type="select", options=["visa", "bora"], required=True),
        F(name="record_indicator_values", label="Record indicator values", type="list"),
        F(name="requires_alias_account", label="Requires an alias account number", type="bool")]},
}


def _model(table_key: str):
    if table_key not in TABLES:
        raise NotFound("Unknown configuration table.")
    return TABLES[table_key]["model"]


def _coerce(table_key: str, values: dict) -> dict:
    out: dict[str, Any] = {}
    errs = []
    for f in TABLES[table_key]["fields"]:
        n = f["name"]
        if n not in values:
            continue
        v = values[n]
        t = f["type"]
        try:
            if t == "bool":
                v = bool(v) if not isinstance(v, str) else v.lower() in ("1", "true", "yes")
            elif t == "int":
                v = int(v)
            elif t == "date":
                v = date.fromisoformat(str(v)[:10])
            elif t == "datetime":
                v = datetime.fromisoformat(str(v)) if v else None
            elif t == "time":
                if not __import__("re").fullmatch(r"\d{2}:\d{2}", str(v)):
                    raise ValueError("Use HH:MM.")
            elif t == "list":
                v = v if isinstance(v, list) else [x.strip() for x in str(v).split(",") if x.strip()]
            elif t in ("json", "flags"):
                if isinstance(v, str):
                    import json
                    v = json.loads(v)
            elif t == "textarea":
                v = "" if v is None else str(v).strip()
            elif t == "select" and f.get("optional") and v in (None, ""):
                v = ""
            elif t == "text":
                v = "" if v is None else str(v).strip()
                if f.get("pattern") and v and not __import__("re").fullmatch(f["pattern"], v):
                    raise ValueError("Wrong format.")
        except (ValueError, TypeError) as e:
            errs.append({"field": n, "message": f"{f['label']}: {e}"})
            continue
        out[n] = v
    if table_key == "pgp_keys" and out.get("public_key"):
        from app.platform import pgp
        try:
            out["fingerprint"] = pgp.fingerprint_of(out["public_key"])
        except pgp.PgpError as e:
            errs.append({"field": "public_key", "message": str(e)})
    if table_key == "vendor_profiles":
        from app.modules.payables.filenames import pattern_problems
        for fld in ("filename_pay_pattern", "filename_ack_pattern"):
            if out.get(fld):
                for msg in pattern_problems(out[fld]):
                    errs.append({"field": fld, "message": msg})
    for f in TABLES[table_key]["fields"]:
        if f.get("required") and (f["name"] not in out or out[f["name"]] in ("", None)):
            errs.append({"field": f["name"], "message": f"{f['label']} is required."})
    if errs:
        raise ValidationFailed("Some fields need attention.", field_errors=errs)
    return out


def row_values(table_key: str, row) -> dict:
    out = {}
    for f in TABLES[table_key]["fields"]:
        v = getattr(row, f["name"])
        out[f["name"]] = v.isoformat() if isinstance(v, (date, datetime)) else v
    return out


def key_of(table_key: str, values: dict) -> str:
    v = values[TABLES[table_key]["key"]]
    return v.isoformat() if isinstance(v, (date, datetime)) else str(v)


def serialize_row(table_key: str, row) -> dict:
    return {"id": row.id, "config_key": row.config_key, "effective_from": row.effective_from, "effective_to": row.effective_to,
            "deleted": row.deleted, "change_note": row.change_note, "values": row_values(table_key, row), "created_by": row.created_by,
            "created_at": row.created_at}


async def current_rows(session: AsyncSession, table_key: str, as_of: datetime | None = None, q: str | None = None) -> list:
    model = _model(table_key)
    stmt = select(model).where(current_filter(model, as_of))
    if q:
        like = f"%{q}%"
        conds = [getattr(model, f["name"]).ilike(like) for f in TABLES[table_key]["fields"] if f["type"] == "text"]
        stmt = stmt.where(or_(*conds))
    return (await session.execute(stmt.order_by(model.config_key))).scalars().all()


async def scheduled_rows(session: AsyncSession, table_key: str) -> list:
    model = _model(table_key)
    return (await session.execute(select(model).where(model.effective_from > utcnow()).order_by(model.effective_from))).scalars().all()


async def history(session: AsyncSession, table_key: str, config_key: str) -> list:
    model = _model(table_key)
    return (await session.execute(select(model).where(model.config_key == config_key).order_by(model.effective_from.desc()))).scalars().all()


async def get_setting(session: AsyncSession, key: str, as_of: datetime | None = None) -> Any:
    row = (await session.execute(select(M.BankSetting).where(current_filter(M.BankSetting, as_of), M.BankSetting.key == key))).scalars().first()
    if row is None:
        return None
    v = row.value_json
    return v.get("value", v) if isinstance(v, dict) and set(v.keys()) == {"value"} else v


async def dependents(session: AsyncSession, table_key: str, config_key: str, op: str, values: dict) -> list[str]:
    """What would break if this change went through."""
    out: list[str] = []
    disabling = (values.get("enabled") is False) or (table_key == "pgp_keys" and values.get("status") == "revoked")
    if table_key in PAYABLES_DEPS and (op == "delete" or disabling):
        return await _payables_dependents(session, table_key, config_key)
    retiring = op == "delete" or (table_key == "services" and values.get("status") == "retired")
    if not retiring:
        return out
    active_companies = (await session.execute(select(Company).where(Company.status == "active"))).scalars().all()
    if table_key == "services":
        pkgs = await current_rows(session, "packages")
        for p in pkgs:
            if config_key in (p.service_codes or []):
                users = [c for c in active_companies if c.service_package_id == p.config_key]
                if users:
                    out.append(f"Service package {p.name} ({len(users)} active compan{'y' if len(users) == 1 else 'ies'}: "
                               f"{', '.join(c.display_name for c in users[:5])}{'…' if len(users) > 5 else ''})")
        from app.platform.models import CompanyService
        n = (await session.execute(select(CompanyService).where(CompanyService.service_code == config_key, CompanyService.enabled.is_(True)))).scalars().all()
        if n and not out:
            out.append(f"{len(n)} compan{'y has' if len(n) == 1 else 'ies have'} this service enabled")
    elif table_key == "packages":
        users = [c for c in active_companies if c.service_package_id == config_key]
        if users:
            out.append(f"{len(users)} active compan{'y uses' if len(users) == 1 else 'ies use'} this package: {', '.join(c.display_name for c in users[:5])}")
    elif table_key == "account_types":
        from app.platform.models import Account
        n = (await session.execute(select(Account).where(Account.account_type_code == config_key, Account.status == "active"))).scalars().all()
        if n:
            out.append(f"{len(n)} active account(s) use this account type")
    elif table_key == "segments":
        seg_ids = {c.market_segment_id for c in active_companies}
        if config_key in seg_ids:
            out.append("Active companies are assigned to this market segment")
    return out


PAYABLES_DEPS = {
    # table -> list of (dependent table, field that references it, label)
    "transports": [("processors", "transport_code", "Processor")],
    "processors": [("windows", "processor_code", "Processing window"), ("vendor_profiles", "processor_code", "Vendor profile")],
    "fixed_layouts": [("processors", "layout_code", "Processor")],
    "pgp_keys": [("transports", "pgp_key_code", "Transport"), ("vendor_profiles", "pgp_key_code", "Vendor profile")],
    "vendor_profiles": [],
    "windows": [],
    "card_programs": [],
}


async def _payables_dependents(session: AsyncSession, table_key: str, config_key: str) -> list[str]:
    out = []
    for dep_table, field_name, label in PAYABLES_DEPS.get(table_key, []):
        for r in await current_rows(session, dep_table):
            if getattr(r, field_name) == config_key and getattr(r, "enabled", True) is not False:
                out.append(f"{label} {r.config_key} uses it")
    if table_key == "processors":
        from app.modules.payables.models import OutboundFile
        n = (await session.execute(select(OutboundFile).where(OutboundFile.processor_code == config_key,
                                                              OutboundFile.status.in_(("built", "sending", "sent"))))).scalars().all()
        if n:
            out.append(f"{len(n)} outbound file(s) for this processor are still in flight")
    if table_key == "card_programs":
        from app.modules.payables.models import CardProgram
        n = (await session.execute(select(CardProgram).where(CardProgram.template_code == config_key, CardProgram.status == "active"))).scalars().all()
        if n:
            out.append(f"{len(n)} active compan{'y uses' if len(n) == 1 else 'ies use'} this card program")
    return out


async def table_spec(session: AsyncSession, table_key: str) -> list[dict]:
    """Field specs with reference options filled in from the current rows of the referenced table."""
    fields = []
    for f in TABLES[table_key]["fields"]:
        f = dict(f)
        if f.get("ref") == "companies":
            rows = (await session.execute(select(Company).where(Company.status == "active").order_by(Company.display_name))).scalars().all()
            f["options"] = [c.id for c in rows]
            f["option_labels"] = {c.id: c.display_name for c in rows}
        elif f.get("ref"):
            rows = await current_rows(session, f["ref"])
            f["options"] = [r.config_key for r in rows]
            f["option_labels"] = {r.config_key: f"{getattr(r, 'name', r.config_key)} ({r.config_key})" for r in rows}
        fields.append(f)
    return fields


async def propose(session: AsyncSession, principal, table_key: str, op: str, values: dict, effective_from: datetime | None,
                  note: str = "", restore_row_id: str | None = None, config_key: str | None = None) -> M.ConfigChangeRequest:
    model = _model(table_key)
    eff = effective_from or utcnow()
    before = None
    if op == "restore":
        old = await session.get(model, restore_row_id)
        if old is None:
            raise NotFound("That version does not exist.")
        values = row_values(table_key, old)
        config_key = old.config_key
        op = "update"
    if op in ("create", "update"):
        coerced = _coerce(table_key, values)
        config_key = key_of(table_key, coerced)
    else:
        coerced = {}
        if not config_key:
            raise ValidationFailed("Say which row to delete.")
    current = (await session.execute(select(model).where(current_filter(model), model.config_key == config_key))).scalars().first()
    if op == "create" and current is not None:
        raise Conflict(f"{TABLES[table_key]['label']}: {config_key} already exists. Edit it instead.", code="config_exists")
    if op in ("update", "delete") and current is None and op == "delete":
        raise NotFound("That row does not exist.")
    if current is not None:
        before = row_values(table_key, current)
    deps = await dependents(session, table_key, config_key, op, coerced)
    if deps:
        raise Conflict("This change would break things that depend on it.", code="dependency_blocked", extra={"dependents": deps})
    pending = (await session.execute(select(M.ConfigChangeRequest).where(M.ConfigChangeRequest.table_key == table_key,
                                                                         M.ConfigChangeRequest.config_key == config_key,
                                                                         M.ConfigChangeRequest.status == "pending_approval"))).scalars().first()
    if pending:
        raise Conflict("Another change to this row is already waiting for approval.", code="change_pending")
    jsonable = {k: (v.isoformat() if isinstance(v, (date, datetime)) else v) for k, v in coerced.items()}
    cr = M.ConfigChangeRequest(table_key=table_key, config_key=config_key, op=op, values_json=jsonable, before_json=before,
                               effective_from=eff, note=note, restore_of_row_id=restore_row_id, status="draft")
    session.add(cr)
    await session.flush()
    label = TABLES[table_key]["label"]
    when = "now" if eff <= utcnow() else f"from {eff:%d %b %Y %H:%M}"
    summary = f"{label}: {op} {config_key} ({when})"
    await audit.record(session, "config.propose", entity_type="config_change_request", entity_id=cr.id,
                       before=before, after=jsonable, summary=summary, reason=note or None, link="/config/changes")
    await approvals.submit(session, principal=principal, maker_id=principal.id, action_type="bank.config.change", entity=cr,
                           entity_type="config_change_request", payload={"table": table_key, "op": op, "key": config_key,
                                                                         "values": jsonable, "before": before,
                                                                         "effective_from": eff.isoformat()},
                           summary=summary, link="/config/changes", company_id=None)
    return cr


async def apply_change(session: AsyncSession, cr: M.ConfigChangeRequest) -> None:
    model = _model(cr.table_key)
    deps = await dependents(session, cr.table_key, cr.config_key, cr.op, cr.values_json)
    if deps:
        cr.status = "void"
        raise Conflict("The change can no longer be applied because things now depend on it.", code="dependency_blocked",
                       extra={"dependents": deps})
    eff = cr.effective_from if cr.effective_from > utcnow() else utcnow()
    rows = (await session.execute(select(model).where(model.config_key == cr.config_key).order_by(model.effective_from))).scalars().all()
    prev = None
    nxt = None
    for r in rows:
        if r.effective_from <= eff and (r.effective_to is None or r.effective_to > eff):
            prev = r
        if r.effective_from > eff and (nxt is None or r.effective_from < nxt.effective_from):
            nxt = r
    values = _coerce(cr.table_key, cr.values_json) if cr.op != "delete" else (row_values(cr.table_key, prev) if prev else {})
    if cr.op == "delete":
        values = _coerce(cr.table_key, values) if values else {}
    new = model(config_key=cr.config_key, effective_from=eff, effective_to=nxt.effective_from if nxt else None,
                deleted=cr.op == "delete", change_note=cr.note, **values)
    if prev is not None:
        prev.effective_to = eff
    session.add(new)
    await session.flush()
    cr.status = "applied"
    cr.applied_row_id = new.id
    await audit.record(session, "config.apply", entity_type=cr.table_key, entity_id=new.id, before=cr.before_json,
                       after=cr.values_json, summary=f"{TABLES[cr.table_key]['label']}: {cr.op} {cr.config_key} applied, effective {eff:%d %b %Y %H:%M}",
                       link=f"/config/{cr.table_key}")


async def _on_approved(session, req, entity: M.ConfigChangeRequest):
    await apply_change(session, entity)


async def _on_rejected(session, req, entity: M.ConfigChangeRequest):
    entity.status = "rejected"


async def _on_void(session, req, entity: M.ConfigChangeRequest):
    if entity.status == "pending_approval":
        entity.status = "void"


approvals.register("bank.config.change", approvals.ActionHandler(entity_model=M.ConfigChangeRequest, on_approved=_on_approved,
                                                                on_rejected=_on_rejected, on_void=_on_void))


async def maintenance_banners(session: AsyncSession) -> list[dict]:
    now = utcnow()
    out = []
    for s in await current_rows(session, "services"):
        if s.maintenance and (s.maintenance_from is None or s.maintenance_from <= now) and (s.maintenance_to is None or s.maintenance_to > now):
            out.append({"service": s.code, "name": s.name, "message": s.maintenance_message or f"{s.name} is in maintenance.",
                        "until": s.maintenance_to})
        elif s.maintenance and s.maintenance_from and s.maintenance_from > now:
            out.append({"service": s.code, "name": s.name, "scheduled": True, "from": s.maintenance_from, "until": s.maintenance_to,
                        "message": f"Planned maintenance for {s.name} from {s.maintenance_from:%d %b %H:%M}. {s.maintenance_message}"})
    return out


async def service_in_maintenance(session: AsyncSession, code: str) -> str | None:
    for b in await maintenance_banners(session):
        if b["service"] == code and not b.get("scheduled"):
            return b["message"]
    return None
