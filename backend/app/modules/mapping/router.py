"""Mapping studio and run endpoints (spec 10)."""
from __future__ import annotations

import difflib
import json

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session, utcnow
from app.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from app.core.pagination import ListParams, apply_sort, list_params, paginate
from app.formats import sources
from app.modules.mapping import engine
from app.modules.mapping import expr as X
from app.modules.mapping.models import (DeliveryAttempt, DeliveryRoute, MappingLineage, MappingLookupTable, MappingProfile,
                                        MappingProfileVersion, MappingRun, MappingRunIssue)
from app.modules.mapping.schemas import LookupTableIn, ProfileCreate, ProfileDefinition, ProfileUpdate, RowFix, SuggestRequest
from app.modules.mapping.targets import TARGETS, target_schema
from app.platform import approvals, audit, storage
from app.platform.deps import current_principal, require, require_any
from app.platform.entitlements import Principal
from app.platform.models import StoredFile

router = APIRouter(prefix="/api/mapping", tags=["mapping"])


def _scope_ok(principal: Principal, company_id: str | None) -> bool:
    if principal.realm == "bank":
        return True
    return company_id in (None, principal.company_id)


def _can_edit(principal: Principal, p: MappingProfile) -> None:
    if p.company_id is None and principal.realm != "bank":
        raise Forbidden("Bank-wide profiles can only be changed by the bank.")
    if p.company_id and p.company_id != principal.company_id and principal.realm != "bank":
        raise NotFound("Profile not found.")


async def _profile(session, principal, pid) -> MappingProfile:
    p = await session.get(MappingProfile, pid)
    if p is None or not _scope_ok(principal, p.company_id):
        raise NotFound("Profile not found.")
    return p


def profile_dict(p: MappingProfile) -> dict:
    return {"id": p.id, "name": p.name, "description": p.description, "source_kind": p.source_kind, "target_format": p.target_format,
            "target_label": TARGETS.get(p.target_format, {}).get("label"), "status": p.status, "current_version_id": p.current_version_id,
            "draft_version_id": p.draft_version_id, "replacement_profile_id": p.replacement_profile_id, "bank_wide": p.company_id is None,
            "company_id": p.company_id, "updated_at": p.updated_at, "version": p.version, "sample_file_id": p.sample_file_id}


def version_dict(v: MappingProfileVersion) -> dict:
    return {"id": v.id, "version_no": v.version_no, "status": v.status, "definition": v.definition_json, "published_at": v.published_at,
            "change_note": v.change_note, "created_at": v.created_at, "created_by": v.created_by, "has_canvas": bool(v.canvas_json)}


# ---------------------------------------------------------------- reference
@router.get("/targets")
async def targets(principal: Principal = Depends(require("mapping.profile.view"))):
    return [target_schema(t) for t in TARGETS]


@router.get("/functions")
async def functions(principal: Principal = Depends(require("mapping.profile.view"))):
    return X.function_catalog()


class CheckIn(BaseModel):
    expr: str
    expected: str = "any"
    headers: list[str] = []


@router.post("/check-expr")
async def check_expr(body: CheckIn, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    tables = {t.name for t in (await session.execute(select(MappingLookupTable))).scalars() if _scope_ok(principal, t.company_id)}
    issues = X.type_check(body.expr, expected=body.expected, headers=body.headers or None, lookup_tables=tables)
    return {"ok": not any(i.severity == "error" for i in issues), "issues": [i.__dict__ for i in issues]}


class EvalIn(BaseModel):
    expr: str
    row: dict


@router.post("/eval-expr")
async def eval_expr(body: EvalIn, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    ref = await engine.load_refdata(session, principal.company_id if principal.realm == "client" else None)
    try:
        v = X.evaluate(body.expr, X.Env(row=body.row, raw=list(body.row.values()), ref=ref))
        return {"ok": True, "value": v if isinstance(v, (str, int, float, bool, type(None), list, dict)) else str(v)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


# ---------------------------------------------------------------- sniff + suggest
@router.get("/samples/{fid}")
async def sample_preview(fid: str, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    """The stored sample file read again, so a reopened profile shows every column and the first rows (not only the fingerprint headers)."""
    f = await session.get(StoredFile, fid)
    if f is None or (principal.realm == "client" and f.company_id not in (None, principal.company_id)):
        raise NotFound("Sample file not found.")
    try:
        res = sources.sniff(f.original_name or "sample", storage.read_file(f))
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"Could not read the sample file: {e}")
    return {**res, "sample_file_id": f.id, "file_name": f.original_name}


@router.post("/sniff")
async def sniff(file: UploadFile = File(...), principal: Principal = Depends(require("mapping.profile.edit")), session: AsyncSession = Depends(get_session)):
    data = await file.read()
    if len(data) > 25 * 1024 * 1024:
        raise ValidationFailed("Sample files must be 25 MB or smaller.")
    status, detail = storage.scan(data)
    if status != "clean":
        raise ValidationFailed(f"The file was blocked. {detail}")
    try:
        res = sources.sniff(file.filename or "sample", data)
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"Could not read the file: {e}")
    f = await storage.store_bytes(session, data, file.filename or "sample", owner_scope=f"company:{principal.company_id}" if principal.company_id else "bank",
                                  company_id=principal.company_id if principal.realm == "client" else None, kind="upload")
    return {**res, "sample_file_id": f.id, "file_name": f.original_name}


@router.post("/suggest")
async def suggest(body: SuggestRequest, principal: Principal = Depends(require("mapping.profile.edit"))):
    from app.modules.ai.service import suggest_mappings
    if body.target not in TARGETS:
        raise ValidationFailed("Unknown target.")
    return await suggest_mappings(body.target, body.headers, body.columns, body.rows, body.use_ai)


# ---------------------------------------------------------------- profiles
@router.get("/profiles")
async def profiles(status: str | None = None, target: str | None = None, q: str | None = None, params: ListParams = Depends(list_params),
                   principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    stmt = select(MappingProfile)
    if principal.realm == "client":
        stmt = stmt.where(or_(MappingProfile.company_id == principal.company_id, MappingProfile.company_id.is_(None)))
    if status:
        stmt = stmt.where(MappingProfile.status == status)
    if target:
        stmt = stmt.where(MappingProfile.target_format == target)
    if q:
        stmt = stmt.where(MappingProfile.name.ilike(f"%{q}%"))
    stmt = apply_sort(stmt, MappingProfile, params.sort, ["name", "status", "updated_at", "target_format"], "name")
    return await paginate(session, stmt, params, profile_dict)


@router.get("/profiles/{pid}")
async def get_profile(pid: str, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    p = await _profile(session, principal, pid)
    versions = (await session.execute(select(MappingProfileVersion).where(MappingProfileVersion.profile_id == p.id)
                                      .order_by(MappingProfileVersion.version_no.desc()))).scalars().all()
    out = profile_dict(p)
    out["versions"] = [version_dict(v) for v in versions]
    out["can_edit"] = principal.has("mapping.profile.edit") and (p.company_id is not None or principal.realm == "bank")
    return out


async def _validate_definition(session, principal, defn: ProfileDefinition) -> list[dict]:
    """Type-check every expression; return field errors."""
    tables = {t.name for t in (await session.execute(select(MappingLookupTable))).scalars() if _scope_ok(principal, t.company_id)}
    errors = []
    tschema = {f["path"]: f for f in TARGETS[defn.target]["fields"]}
    for i, fm in enumerate(defn.field_mappings):
        if fm.target not in tschema:
            errors.append({"field": f"field_mappings.{i}.target", "message": f"{fm.target} is not a field of {defn.target}."})
            continue
        if fm.expr:
            for iss in X.type_check(fm.expr, lookup_tables=tables):
                if iss.severity == "error":
                    errors.append({"field": f"field_mappings.{i}.expr", "message": f"{tschema[fm.target]['label']}: {iss.message}"})
    # a validation condition runs on the output record, so output field names are known there (dots as underscores, see engine._flat_vars)
    record_vars = {f.replace(".", "_") for f in tschema} | {f.split(".")[0] for f in tschema}
    for i, v in enumerate(defn.validations):
        if v.when:
            for iss in X.type_check(v.when, expected="bool", lookup_tables=tables, allowed_vars=record_vars):
                if iss.severity == "error":
                    errors.append({"field": f"validations.{i}.when", "message": iss.message})
    if defn.source.row_filter:
        for iss in X.type_check(defn.source.row_filter, expected="bool", lookup_tables=tables):
            if iss.severity == "error":
                errors.append({"field": "source.row_filter", "message": iss.message})
    if defn.aggregate:
        for path, ex in defn.aggregate.fields.items():
            for iss in X.type_check(ex, lookup_tables=tables):
                if iss.severity == "error":
                    errors.append({"field": f"aggregate.fields.{path}", "message": iss.message})
    mapped = {fm.target for fm in defn.field_mappings} | set(defn.defaults.keys()) | set((defn.aggregate.fields if defn.aggregate else {}).keys())
    missing = [tschema[r]["label"] for r in TARGETS[defn.target]["required"] if r not in mapped and r not in ("payment_type",)]
    if missing:
        errors.append({"field": "field_mappings", "message": "Required target fields are not mapped: " + ", ".join(missing) + "."})
    return errors


@router.post("/profiles")
async def create_profile(body: ProfileCreate, principal: Principal = Depends(require("mapping.profile.edit")), session: AsyncSession = Depends(get_session)):
    if body.bank_wide and principal.realm != "bank":
        raise Forbidden("Only the bank can create bank-wide profiles.")
    errs = await _validate_definition(session, principal, body.definition)
    if errs:
        raise ValidationFailed("The profile has problems.", field_errors=errs)
    p = MappingProfile(company_id=None if body.bank_wide or principal.realm == "bank" else principal.company_id, name=body.name,
                       description=body.description, source_kind=body.definition.source.kind, target_format=body.definition.target,
                       status="draft", sample_file_id=body.sample_file_id)
    session.add(p)
    await session.flush()
    v = MappingProfileVersion(profile_id=p.id, version_no=1, definition_json=body.definition.model_dump(mode="json"), status="draft",
                              change_note=body.change_note or "First version", canvas_json=body.canvas)
    session.add(v)
    await session.flush()
    p.draft_version_id = v.id
    await audit.record(session, "mapping.profile.create", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Created mapping profile {p.name}", after={"target": p.target_format}, link=f"/mapping/profiles/{p.id}")
    return {"id": p.id, "version_id": v.id, "message": f"Profile {p.name} saved as a draft."}


class CopyIn(BaseModel):
    name: str | None = None


@router.post("/profiles/{pid}/copy")
async def copy_profile(pid: str, body: CopyIn, principal: Principal = Depends(require("mapping.profile.edit")),
                       session: AsyncSession = Depends(get_session)):
    """An editable copy as a new draft owned by the caller's company (or the bank), from the published version, else the draft.
    This is how a customer adapts a bank-wide profile they can read but not change."""
    src = await _profile(session, principal, pid)
    vid = src.current_version_id or src.draft_version_id
    sv = await session.get(MappingProfileVersion, vid) if vid else None
    if sv is None:
        raise ValidationFailed("That profile has no version to copy.")
    name = (body.name or f"Copy of {src.name}").strip()[:120]
    p = MappingProfile(company_id=principal.company_id if principal.realm == "client" else None, name=name, description=src.description,
                       source_kind=src.source_kind, target_format=src.target_format, status="draft", sample_file_id=src.sample_file_id)
    session.add(p)
    await session.flush()
    v = MappingProfileVersion(profile_id=p.id, version_no=1, definition_json=sv.definition_json, status="draft",
                              change_note=f"Copied from {src.name} version {sv.version_no}", canvas_json=sv.canvas_json)
    session.add(v)
    await session.flush()
    p.draft_version_id = v.id
    await audit.record(session, "mapping.profile.copy", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Copied mapping profile {src.name} to {p.name}", after={"from": src.id}, link=f"/mapping/profiles/{p.id}")
    return {"id": p.id, "version_id": v.id, "message": f"{p.name} saved as a draft you can edit."}


class CopyIn(BaseModel):
    name: str | None = None


@router.post("/profiles/{pid}/copy")
async def copy_profile(pid: str, body: CopyIn, principal: Principal = Depends(require("mapping.profile.edit")),
                       session: AsyncSession = Depends(get_session)):
    """An editable copy as a new draft owned by the caller's company (or the bank), from the published version, else the draft.
    This is how a customer adapts a bank-wide profile they can read but not change."""
    src = await _profile(session, principal, pid)
    vid = src.current_version_id or src.draft_version_id
    sv = await session.get(MappingProfileVersion, vid) if vid else None
    if sv is None:
        raise ValidationFailed("That profile has no version to copy.")
    name = (body.name or f"Copy of {src.name}").strip()[:120]
    p = MappingProfile(company_id=principal.company_id if principal.realm == "client" else None, name=name, description=src.description,
                       source_kind=src.source_kind, target_format=src.target_format, status="draft", sample_file_id=src.sample_file_id)
    session.add(p)
    await session.flush()
    v = MappingProfileVersion(profile_id=p.id, version_no=1, definition_json=sv.definition_json, status="draft",
                              change_note=f"Copied from {src.name} version {sv.version_no}", canvas_json=sv.canvas_json)
    session.add(v)
    await session.flush()
    p.draft_version_id = v.id
    await audit.record(session, "mapping.profile.copy", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Copied mapping profile {src.name} to {p.name}", after={"from": src.id}, link=f"/mapping/profiles/{p.id}")
    return {"id": p.id, "version_id": v.id, "message": f"{p.name} saved as a draft you can edit."}


class CopyIn(BaseModel):
    name: str | None = None


@router.post("/profiles/{pid}/copy")
async def copy_profile(pid: str, body: CopyIn, principal: Principal = Depends(require("mapping.profile.edit")),
                       session: AsyncSession = Depends(get_session)):
    """An editable copy as a new draft owned by the caller's company (or the bank), from the published version, else the draft.
    This is how a customer adapts a bank-wide profile they can read but not change."""
    src = await _profile(session, principal, pid)
    vid = src.current_version_id or src.draft_version_id
    sv = await session.get(MappingProfileVersion, vid) if vid else None
    if sv is None:
        raise ValidationFailed("That profile has no version to copy.")
    name = (body.name or f"Copy of {src.name}").strip()[:120]
    p = MappingProfile(company_id=principal.company_id if principal.realm == "client" else None, name=name, description=src.description,
                       source_kind=src.source_kind, target_format=src.target_format, status="draft", sample_file_id=src.sample_file_id)
    session.add(p)
    await session.flush()
    v = MappingProfileVersion(profile_id=p.id, version_no=1, definition_json=sv.definition_json, status="draft",
                              change_note=f"Copied from {src.name} version {sv.version_no}", canvas_json=sv.canvas_json)
    session.add(v)
    await session.flush()
    p.draft_version_id = v.id
    await audit.record(session, "mapping.profile.copy", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Copied mapping profile {src.name} to {p.name}", after={"from": src.id}, link=f"/mapping/profiles/{p.id}")
    return {"id": p.id, "version_id": v.id, "message": f"{p.name} saved as a draft you can edit."}


@router.put("/profiles/{pid}")
async def update_profile(pid: str, body: ProfileUpdate, principal: Principal = Depends(require("mapping.profile.edit")),
                         session: AsyncSession = Depends(get_session)):
    p = await _profile(session, principal, pid)
    _can_edit(principal, p)
    if p.status == "retired":
        raise Conflict("Retired profiles cannot be edited.")
    if body.expected_version is not None and body.expected_version != p.version:
        raise Conflict("Someone else changed this profile. Reload it and try again.", code="version_conflict")
    errs = await _validate_definition(session, principal, body.definition)
    if errs:
        raise ValidationFailed("The profile has problems.", field_errors=errs)
    if body.definition.target != p.target_format:
        raise ValidationFailed("The target format cannot change. Create a new profile instead.")
    v = await session.get(MappingProfileVersion, p.draft_version_id) if p.draft_version_id else None
    if v is not None and v.status == "pending_approval":
        raise Conflict("A version of this profile is waiting for approval. Wait for the decision before editing.")
    if v is None or v.status != "draft":
        last = (await session.execute(select(MappingProfileVersion).where(MappingProfileVersion.profile_id == p.id)
                                      .order_by(MappingProfileVersion.version_no.desc()))).scalars().first()
        v = MappingProfileVersion(profile_id=p.id, version_no=(last.version_no + 1) if last else 1, definition_json={}, status="draft")
        session.add(v)
        await session.flush()
        p.draft_version_id = v.id
    before = v.definition_json
    v.definition_json = body.definition.model_dump(mode="json")
    v.canvas_json = body.canvas
    v.change_note = body.change_note
    if body.name:
        p.name = body.name
    if body.description is not None:
        p.description = body.description
    p.source_kind = body.definition.source.kind
    p.updated_at = utcnow()
    await audit.record(session, "mapping.profile.update", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Edited {p.name} (draft version {v.version_no})", before={"definition": before},
                       after={"definition": v.definition_json}, link=f"/mapping/profiles/{p.id}")
    return {"id": p.id, "version_id": v.id, "version_no": v.version_no, "message": f"Draft version {v.version_no} saved."}


@router.get("/profiles/{pid}/diff")
async def diff(pid: str, a: str, b: str, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    await _profile(session, principal, pid)
    va, vb = await session.get(MappingProfileVersion, a), await session.get(MappingProfileVersion, b)
    if not va or not vb or va.profile_id != pid or vb.profile_id != pid:
        raise NotFound("Version not found.")
    ja = json.dumps(va.definition_json, indent=2, sort_keys=True).splitlines()
    jb = json.dumps(vb.definition_json, indent=2, sort_keys=True).splitlines()
    lines = list(difflib.unified_diff(ja, jb, f"version {va.version_no}", f"version {vb.version_no}", lineterm="", n=2))
    fa = {m["target"]: m.get("expr") or json.dumps(m.get("const")) for m in va.definition_json.get("field_mappings", [])}
    fb = {m["target"]: m.get("expr") or json.dumps(m.get("const")) for m in vb.definition_json.get("field_mappings", [])}
    changes = []
    for k in sorted(set(fa) | set(fb)):
        if fa.get(k) != fb.get(k):
            changes.append({"field": k, "before": fa.get(k), "after": fb.get(k),
                            "kind": "added" if k not in fa else "removed" if k not in fb else "changed"})
    for key in ("validations", "source", "aggregate", "grouping", "error_policy", "control_totals", "defaults", "fingerprint"):
        if va.definition_json.get(key) != vb.definition_json.get(key):
            changes.append({"field": key, "before": json.dumps(va.definition_json.get(key)), "after": json.dumps(vb.definition_json.get(key)),
                            "kind": "changed"})
    return {"a": version_dict(va), "b": version_dict(vb), "changes": changes, "unified": lines}


class TestRunIn(BaseModel):
    sample_file_id: str | None = None
    version_id: str | None = None


@router.post("/profiles/{pid}/test")
async def test_run(pid: str, body: TestRunIn, principal: Principal = Depends(require("mapping.profile.edit")),
                   session: AsyncSession = Depends(get_session)):
    p = await _profile(session, principal, pid)
    fid = body.sample_file_id or p.sample_file_id
    f = await session.get(StoredFile, fid) if fid else None
    if f is None:
        raise ValidationFailed("Upload a sample file to test with.")
    vid = body.version_id or p.draft_version_id or p.current_version_id
    run = await engine.create_run(session, company_id=principal.company_id if principal.realm == "client" else p.company_id, file=f,
                                  profile_id=p.id, purpose="test", triggered_by=principal.id, test_run=True, version_id=vid)
    await session.commit()
    await engine.spawn(engine.execute(run.id))
    return {"run_id": run.id}


async def _pub_approved(session, req, v: MappingProfileVersion):
    p = await session.get(MappingProfile, v.profile_id)
    if p.current_version_id and p.current_version_id != v.id:
        old = await session.get(MappingProfileVersion, p.current_version_id)
        if old:
            old.status = "superseded"
    v.status = "published"
    v.published_at = utcnow()
    v.published_by = req.maker_id if req else None
    p.current_version_id = v.id
    if p.draft_version_id == v.id:
        p.draft_version_id = None
    p.status = "published"
    await audit.record(session, "mapping.profile.publish", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Published {p.name} version {v.version_no}", link=f"/mapping/profiles/{p.id}")


async def _pub_rejected(session, req, v: MappingProfileVersion):
    v.status = "draft"
    p = await session.get(MappingProfile, v.profile_id)
    if p.status == "pending_approval":
        p.status = "published" if p.current_version_id else "draft"


for _code in ("mapping.publish", "mapping.publish.bank"):
    approvals.register(_code, approvals.ActionHandler(entity_model=MappingProfileVersion, on_approved=_pub_approved, on_rejected=_pub_rejected,
                                                      on_void=_pub_rejected))


class PublishIn(BaseModel):
    change_note: str = ""


@router.post("/profiles/{pid}/publish")
async def publish(pid: str, body: PublishIn, principal: Principal = Depends(require("mapping.profile.publish")),
                  session: AsyncSession = Depends(get_session)):
    p = await _profile(session, principal, pid)
    _can_edit(principal, p)
    if p.company_id is None and not principal.has("mapping.publish.bank") and principal.realm != "bank":
        raise Forbidden("Only bank users can publish bank-wide profiles.")
    v = await session.get(MappingProfileVersion, p.draft_version_id) if p.draft_version_id else None
    if v is None or v.status != "draft":
        raise Conflict("There is no draft version to publish.")
    errs = await _validate_definition(session, principal, ProfileDefinition.model_validate(v.definition_json))
    if errs:
        raise ValidationFailed("Fix the profile before publishing.", field_errors=errs)
    if body.change_note:
        v.change_note = body.change_note
    action = "mapping.publish.bank" if p.company_id is None else "mapping.publish"
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type=action, entity=v,
                                 entity_type="mapping_profile_version",
                                 payload={"profile": p.name, "version_no": v.version_no, "target": p.target_format, "change_note": v.change_note},
                                 summary=f"Publish mapping profile {p.name} version {v.version_no}", link=f"/mapping/profiles/{p.id}",
                                 company_id=p.company_id, force_dual=True)
    if req is None:
        await _pub_approved(session, None, v)
        return {"status": "published", "message": f"{p.name} version {v.version_no} is published."}
    p.status = "pending_approval" if not p.current_version_id else p.status
    return {"status": "pending_approval", "request_id": req.id,
            "message": f"{p.name} version {v.version_no} sent for approval. Another person must approve it."}


class RetireIn(BaseModel):
    replacement_profile_id: str | None = None
    reason: str = ""


@router.post("/profiles/{pid}/retire")
async def retire(pid: str, body: RetireIn, principal: Principal = Depends(require("mapping.profile.publish")),
                 session: AsyncSession = Depends(get_session)):
    p = await _profile(session, principal, pid)
    _can_edit(principal, p)
    if body.replacement_profile_id:
        r = await _profile(session, principal, body.replacement_profile_id)
        if r.id == p.id or r.status != "published":
            raise ValidationFailed("The replacement must be a different, published profile.")
    p.status = "retired"
    p.replacement_profile_id = body.replacement_profile_id
    await audit.record(session, "mapping.profile.retire", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       reason=body.reason or None, summary=f"Retired {p.name}", link=f"/mapping/profiles/{p.id}")
    return {"ok": True, "message": f"{p.name} retired. Files can no longer run against it."}


# ---------------------------------------------------------------- runs
async def _run(session, principal, rid) -> MappingRun:
    r = await session.get(MappingRun, rid)
    if r is None:
        raise NotFound("Run not found.")
    if principal.realm == "client" and r.company_id != principal.company_id:
        raise NotFound("Run not found.")
    if principal.realm == "bank" and not (principal.has("ops.fileload.view") or principal.has("mapping.profile.view")):
        raise Forbidden("You do not have access to file runs.")
    return r


RUN_VIEW = ("mapping.profile.run", "mapping.profile.view", "sft.file.send", "ip.file.upload", "positivepay.issue.manage", "ops.fileload.view")


@router.post("/runs")
async def start_run(file: UploadFile = File(...), profile_id: str | None = Form(None), principal: Principal = Depends(require("mapping.profile.run")),
                    session: AsyncSession = Depends(get_session)):
    data = await file.read()
    up = await storage.safe_upload(session, data, file.filename or "file", owner_scope=f"company:{principal.company_id}", company_id=principal.company_id,
                                   max_size_mb=100, confirm_duplicate=True)
    if up.file is None:
        await session.commit()
        return {"outcome": up.outcome, "checks": up.checks, "message": up.message}
    run = await engine.create_run(session, company_id=principal.company_id, file=up.file, profile_id=profile_id, purpose="sft", triggered_by=principal.id)
    await session.commit()
    await engine.spawn(engine.execute(run.id))
    return {"run_id": run.id, "checks": up.checks}


@router.get("/runs")
async def runs(status: str | None = None, profile_id: str | None = None, params: ListParams = Depends(list_params),
               principal: Principal = Depends(require_any(*RUN_VIEW)), session: AsyncSession = Depends(get_session)):
    stmt = select(MappingRun)
    if principal.realm == "client":
        stmt = stmt.where(MappingRun.company_id == principal.company_id)
    if status:
        stmt = stmt.where(MappingRun.status.in_(status.split(",")))
    if profile_id:
        stmt = stmt.where(MappingRun.profile_id == profile_id)
    stmt = apply_sort(stmt, MappingRun, params.sort, ["created_at", "status", "input_name"], "-created_at")
    return await paginate(session, stmt, params, lambda r: engine.serialize_run(r))


@router.get("/runs/{rid}")
async def get_run(rid: str, principal: Principal = Depends(require_any(*RUN_VIEW)), session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    prof = await session.get(MappingProfile, r.profile_id) if r.profile_id else None
    out = engine.serialize_run(r, prof)
    if prof and r.profile_version_id:
        v = await session.get(MappingProfileVersion, r.profile_version_id)
        out["profile_version_no"] = v.version_no if v else None
    attempts = (await session.execute(select(DeliveryAttempt).where(DeliveryAttempt.run_id == r.id).order_by(DeliveryAttempt.at))).scalars().all()
    out["deliveries"] = [{"id": a.id, "status": a.status, "attempt_no": a.attempt_no, "response": a.response, "at": a.at, "file_ref": a.file_ref,
                          "next_retry_at": a.next_retry_at} for a in attempts]
    out["can_confirm"] = r.status == "review" and not r.test_run and r.purpose in ("sft", "positivepay", "ops")
    return out


@router.get("/runs/{rid}/records")
async def run_records(rid: str, status: str | None = None, page: int = 1, page_size: int = 20,
                      principal: Principal = Depends(require_any(*RUN_VIEW)), session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if page_size not in (10, 20, 50):
        raise ValidationFailed("Page size must be 10, 20 or 50.")
    st = engine.load_records(r.id)
    recs = st["records"]
    if status:
        recs = [x for x in recs if x["status"] in status.split(",")]
    items = recs[(page - 1) * page_size: page * page_size]
    raw = st["raw_rows"]
    for it in items:
        it["source"] = raw.get(str(it["rows"][0])) if it["status"] == "rejected" else None
        rec = it["record"]
        cred = rec.get("creditor") or {}
        for k in ("account", "iban"):
            if cred.get(k):
                cred[k] = "••••" + str(cred[k])[-4:]
    return {"items": items, "total": len(recs), "page": page, "page_size": page_size}


@router.get("/runs/{rid}/issues")
async def run_issues(rid: str, params: ListParams = Depends(list_params), principal: Principal = Depends(require_any(*RUN_VIEW)),
                     session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    stmt = select(MappingRunIssue).where(MappingRunIssue.run_id == r.id)
    stmt = apply_sort(stmt, MappingRunIssue, params.sort, ["source_row", "severity", "rule"], "source_row")
    return await paginate(session, stmt, params, lambda i: {"id": i.id, "row": i.source_row, "column": i.source_column, "severity": i.severity,
                                                            "rule": i.rule, "message": i.message, "original_value": i.original_value})


@router.get("/runs/{rid}/triage")
async def triage(rid: str, principal: Principal = Depends(require_any(*RUN_VIEW)), session: AsyncSession = Depends(get_session)):
    from app.modules.ai.service import ops_triage
    r = await _run(session, principal, rid)
    issues = [{"rule": i.rule, "source_column": i.source_column, "message": i.message, "original_value": i.original_value}
              for i in (await session.execute(select(MappingRunIssue).where(MappingRunIssue.run_id == r.id).limit(2000))).scalars()]
    prof = None
    if r.profile_version_id:
        v = await session.get(MappingProfileVersion, r.profile_version_id)
        if v:
            prof = {"target": v.definition_json.get("target"), "mappings": [{"target": m["target"], "expr": m.get("expr")}
                                                                            for m in v.definition_json.get("field_mappings", [])]}
    return await ops_triage(r.error, issues, prof)


@router.get("/runs/{rid}/lineage")
async def lineage(rid: str, q: str | None = None, page: int = 1, page_size: int = 20, principal: Principal = Depends(require_any(*RUN_VIEW)),
                  session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    stmt = select(MappingLineage).where(MappingLineage.run_id == r.id)
    if q:
        stmt = stmt.where(MappingLineage.output_record_ref.ilike(f"%{q}%"))
    rows = (await session.execute(stmt.order_by(MappingLineage.created_at).limit(page_size).offset((page - 1) * page_size))).scalars().all()
    from sqlalchemy import func
    total = (await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one()
    return {"items": [{"output": l.output_record_ref, "source_rows": l.source_row_numbers} for l in rows], "total": total, "page": page,
            "page_size": page_size}


class FixIn(BaseModel):
    fixes: list[RowFix]


@router.post("/runs/{rid}/fix")
async def fix(rid: str, body: FixIn, principal: Principal = Depends(require_any("mapping.profile.run", "sft.file.send", "ip.file.upload",
                                                                                 "positivepay.issue.manage", "ops.fileload.reprocess")),
              session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    res = await engine.fix_rows(session, r, [f.model_dump() for f in body.fixes])
    ok = sum(1 for x in res["results"] if x["status"] != "rejected")
    return {**res, "stats": r.stats_json, "message": f"{ok} of {len(res['results'])} fixed row(s) now pass."}


class DropIn(BaseModel):
    rows: list[int]


@router.post("/runs/{rid}/drop")
async def drop(rid: str, body: DropIn, principal: Principal = Depends(require_any("mapping.profile.run", "sft.file.send", "ip.file.upload",
                                                                                   "positivepay.issue.manage", "ops.fileload.reprocess")),
               session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if r.status != "review":
        raise Conflict("Rows can only be dropped while the run is waiting for review.")
    await engine.drop_rows(session, r, body.rows)
    return {"stats": r.stats_json, "message": f"Dropped {len(body.rows)} row(s)."}


@router.post("/runs/{rid}/confirm")
async def confirm(rid: str, principal: Principal = Depends(require_any("mapping.profile.run", "sft.file.send", "positivepay.issue.manage")),
                  session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if r.purpose not in ("sft", "positivepay", "ops"):
        raise Conflict("Payment imports are submitted from the import screen.")
    if r.status != "review":
        raise Conflict("This run is not waiting for confirmation.")
    await audit.record(session, "mapping.run.confirm", entity_type="mapping_run", entity_id=r.id, company_id=r.company_id,
                       summary=f"Confirmed {r.input_name} for delivery", link=f"/mapping/runs/{r.id}")
    await session.commit()
    await engine.spawn(engine.deliver_run(r.id, principal.id))
    return {"status": "delivering", "message": "Sending to the bank."}


class RerunIn(BaseModel):
    version_id: str | None = None
    profile_id: str | None = None
    reason: str = ""


@router.post("/runs/{rid}/rerun")
async def rerun(rid: str, body: RerunIn, principal: Principal = Depends(require_any("mapping.profile.run", "ops.fileload.reprocess")),
                session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if principal.realm == "bank" and not body.reason.strip():
        raise ValidationFailed("Give a reason for reprocessing.", field_errors=[{"field": "reason", "message": "Required."}])
    if body.profile_id and body.profile_id != r.profile_id:
        r.profile_id = body.profile_id
        p = await _profile(session, principal, body.profile_id)
        body.version_id = body.version_id or p.current_version_id
    new = await engine.rerun(session, r, version_id=body.version_id, triggered_by=principal.id, purpose="ops" if r.purpose == "test" else None)
    await audit.record(session, "mapping.run.rerun", entity_type="mapping_run", entity_id=new.id, company_id=r.company_id, reason=body.reason or None,
                       summary=f"Reprocessed {r.input_name} (from run {r.id[:8]})", link=f"/mapping/runs/{new.id}")
    await session.commit()
    await engine.spawn(engine.execute(new.id, auto_deliver=principal.realm == "bank"))
    return {"run_id": new.id, "message": "Reprocessing started."}


class CancelIn(BaseModel):
    reason: str = ""


@router.post("/runs/{rid}/cancel")
async def cancel_run(rid: str, body: CancelIn, principal: Principal = Depends(require_any("mapping.profile.run", "ops.fileload.reprocess")),
                     session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if principal.realm == "bank" and not body.reason.strip():
        raise ValidationFailed("Give a reason for cancelling.", field_errors=[{"field": "reason", "message": "Required."}])
    if r.status in ("completed", "cancelled"):
        raise Conflict(f"This run is already {r.status}.")
    r.status = "cancelled"
    r.finished_at = utcnow()
    from sqlalchemy import update as sa_update
    await session.execute(sa_update(DeliveryAttempt).where(DeliveryAttempt.run_id == r.id, DeliveryAttempt.status == "retrying").values(status="cancelled"))
    await audit.record(session, "mapping.run.cancel", entity_type="mapping_run", entity_id=r.id, company_id=r.company_id, reason=body.reason or None,
                       summary=f"Cancelled run for {r.input_name}", link=f"/mapping/runs/{r.id}")
    return {"ok": True}


@router.get("/runs/{rid}/outputs/{fid}")
async def output(rid: str, fid: str, principal: Principal = Depends(require_any(*RUN_VIEW)), session: AsyncSession = Depends(get_session)):
    r = await _run(session, principal, rid)
    if fid not in (r.output_file_ids or []):
        raise NotFound("Output not found.")
    f = await session.get(StoredFile, fid)
    data = storage.read_file(f)
    await audit.record(session, "file.download", entity_type="stored_file", entity_id=f.id, company_id=r.company_id,
                       summary=f"Downloaded output {f.original_name}")
    await session.commit()
    return Response(data, media_type=f.mime or "application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


# ---------------------------------------------------------------- lookups
def lookup_dict(t: MappingLookupTable) -> dict:
    return {"id": t.id, "name": t.name, "rows": t.rows_json, "bank_wide": t.company_id is None, "versions": len(t.history_json or []) + 1,
            "history": t.history_json, "updated_at": t.updated_at, "version": t.version}


@router.get("/lookups")
async def lookups(principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    stmt = select(MappingLookupTable)
    if principal.realm == "client":
        stmt = stmt.where(or_(MappingLookupTable.company_id == principal.company_id, MappingLookupTable.company_id.is_(None)))
    return [lookup_dict(t) for t in (await session.execute(stmt.order_by(MappingLookupTable.name))).scalars()]


@router.post("/lookups")
async def save_lookup(body: LookupTableIn, principal: Principal = Depends(require("mapping.lookup.manage")), session: AsyncSession = Depends(get_session)):
    if body.bank_wide and principal.realm != "bank":
        raise Forbidden("Only the bank can manage bank-wide lookup tables.")
    company_id = None if (body.bank_wide or principal.realm == "bank") else principal.company_id
    keys = [str(r.get("key", "")).strip() for r in body.rows]
    if any(not k for k in keys):
        raise ValidationFailed("Every row needs a key.")
    if len(set(keys)) != len(keys):
        raise ValidationFailed("Keys must be unique.")
    rows = [{"key": str(r["key"]).strip(), "value": r.get("value")} for r in body.rows]
    t = (await session.execute(select(MappingLookupTable).where(MappingLookupTable.name == body.name,
                                                                (MappingLookupTable.company_id == company_id) if company_id else MappingLookupTable.company_id.is_(None))
                               )).scalars().first()
    if t is None:
        t = MappingLookupTable(company_id=company_id, name=body.name, rows_json=rows, history_json=[])
        session.add(t)
        await session.flush()
        before = None
    else:
        before = t.rows_json
        t.history_json = [*(t.history_json or []), {"version": len(t.history_json or []) + 1, "rows": t.rows_json, "replaced_at": utcnow().isoformat()}]
        t.rows_json = rows
    await audit.record(session, "mapping.lookup.save", entity_type="mapping_lookup", entity_id=t.id, company_id=company_id,
                       before={"rows": before} if before is not None else None, after={"rows": rows}, summary=f"Saved lookup table {t.name}")
    return {"id": t.id, "message": f"Lookup table {t.name} saved."}


# ---------------------------------------------------------------- delivery routes
@router.get("/routes")
async def routes(principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    return [{"id": r.id, "name": r.name, "target_format": r.target_format, "adapter": r.adapter, "enabled": r.enabled}
            for r in (await session.execute(select(DeliveryRoute).order_by(DeliveryRoute.name))).scalars()]


# ---------------------------------------------------------------- canvas (spec 11.5)
class CanvasCompileIn(BaseModel):
    canvas: dict
    base: dict


class CanvasDecompileIn(BaseModel):
    definition: dict
    columns: list[str] = []


class CanvasLiveIn(BaseModel):
    canvas: dict
    base: dict
    sample_file_id: str
    row_index: int = 0


@router.post("/canvas/compile")
async def canvas_compile(body: CanvasCompileIn, principal: Principal = Depends(require("mapping.profile.view")),
                         session: AsyncSession = Depends(get_session)):
    from app.modules.mapping.compile_graph import GraphError, compile_graph
    try:
        out = compile_graph(body.canvas, body.base)
        defn = ProfileDefinition.model_validate(out)
    except (GraphError, X.ExprError) as e:
        return {"ok": False, "errors": [{"field": "canvas", "message": str(e)}]}
    except ValueError as e:
        return {"ok": False, "errors": [{"field": "definition", "message": str(e)[:400]}]}
    errs = await _validate_definition(session, principal, defn)
    return {"ok": not errs, "errors": errs, "definition": defn.model_dump(mode="json")}


@router.post("/canvas/decompile")
async def canvas_decompile(body: CanvasDecompileIn, principal: Principal = Depends(require("mapping.profile.view"))):
    from app.modules.mapping.compile_graph import decompile
    try:
        ProfileDefinition.model_validate(body.definition)
    except ValueError as e:
        raise ValidationFailed(f"The definition is not valid: {str(e)[:300]}")
    return decompile(body.definition, body.columns)


@router.get("/profiles/{pid}/versions/{vid}/canvas")
async def version_canvas(pid: str, vid: str, principal: Principal = Depends(require("mapping.profile.view")),
                         session: AsyncSession = Depends(get_session)):
    from app.modules.mapping.compile_graph import decompile
    await _profile(session, principal, pid)
    v = await session.get(MappingProfileVersion, vid)
    if v is None or v.profile_id != pid:
        raise NotFound("Version not found.")
    return {"canvas": v.canvas_json or decompile(v.definition_json), "definition": v.definition_json, "stored": bool(v.canvas_json)}


@router.post("/canvas/live")
async def canvas_live(body: CanvasLiveIn, principal: Principal = Depends(require("mapping.profile.view")),
                      session: AsyncSession = Depends(get_session)):
    from app.modules.mapping.compile_graph import GraphError, live_values
    f = await session.get(StoredFile, body.sample_file_id)
    if f is None or (principal.realm == "client" and f.company_id not in (None, principal.company_id)):
        raise NotFound("Sample file not found.")
    ref = await engine.load_refdata(session, principal.company_id if principal.realm == "client" else f.company_id)
    try:
        return live_values(body.canvas, body.base, storage.read_file(f), ref, body.row_index)
    except (GraphError, X.ExprError) as e:
        return {"error": str(e), "nodes": {}, "fields": {}, "rows": 0}
    except sources.SourceError as e:
        raise ValidationFailed(f"Could not read the sample file: {e}")
