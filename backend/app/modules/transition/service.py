"""Transition kit service (spec 12): migration cases, legacy artefacts, importers, example-pair inference, shadow runs,
parity rules, readiness, agent installations, and dual-controlled cutover and rollback.

Shadow runs process a file up to outbound file creation and stop: nothing is sent to processors.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.formats import registry
from app.modules.mapping import engine
from app.modules.mapping.compile_graph import decompile
from app.modules.mapping.models import MappingLookupTable, MappingProfile, MappingProfileVersion
from app.modules.mapping.schemas import ProfileDefinition
from app.modules.transition import compare as C
from app.modules.transition import importers as I
from app.modules.transition import infer as INF
from app.modules.transition.models import (STAGE_LABELS, STAGES, ExamplePair, LegacyArtifact, MigrationCase, ParityRule, SdkInstallation,
                                           ShadowRun)
from app.platform import approvals, audit
from app.platform.entitlements import Principal
from app.platform.models import Bank, Company
from app.platform.storage import read_file, store_bytes

ARTIFACT_KINDS = ("legacy_profile_export", "sample_input", "legacy_output", "filename_convention", "channel_config")
RULE_KINDS = ("ignore_field", "tolerance", "normalise")
MODES = ("direct", "dual_send", "shadow_only")
SDK_KINDS = ("python", "typescript", "cli", "agent", "widget")
ROLLBACK_DAYS = 30


# ---------------------------------------------------------------- cases
async def get_case(session: AsyncSession, case_id: str) -> MigrationCase:
    c = await session.get(MigrationCase, case_id)
    if c is None:
        raise NotFound("That migration case does not exist.")
    return c


def advance(case: MigrationCase, stage: str, actor: str | None = None, note: str = "") -> None:
    """Moves forward only (rollback moves back explicitly via set_stage)."""
    if STAGES.index(stage) > STAGES.index(case.stage):
        set_stage(case, stage, actor, note)


def set_stage(case: MigrationCase, stage: str, actor: str | None = None, note: str = "") -> None:
    hist = list(case.stage_history_json or [])
    hist.append({"from": case.stage, "to": stage, "at": utcnow().isoformat(timespec="seconds"), "by": actor, "note": note})
    case.stage_history_json = hist
    case.stage = stage


async def create_case(session: AsyncSession, principal: Principal, *, company_id: str, legacy_customer_ref: str, wave: str = "Wave 1",
                      target_cutover_date: date | None = None, target_format: str = "nacha") -> MigrationCase:
    comp = await session.get(Company, company_id)
    if comp is None:
        raise NotFound("Company not found.")
    exists = (await session.execute(select(MigrationCase).where(MigrationCase.company_id == company_id,
                                                                MigrationCase.stage != "legacy_decommissioned"))).scalars().first()
    if exists:
        raise Conflict(f"{comp.display_name} already has an open migration case.")
    if target_format not in INF.OUTPUT_PARSERS:
        raise ValidationFailed(f"Target format must be one of {', '.join(INF.OUTPUT_PARSERS)}.")
    case = MigrationCase(company_id=company_id, legacy_customer_ref=legacy_customer_ref.strip(), wave=wave or "Wave 1", owner_id=principal.id,
                         target_cutover_date=target_cutover_date, target_format=target_format,
                         stage_history_json=[{"from": None, "to": "discovered", "at": utcnow().isoformat(timespec="seconds"), "by": principal.id}],
                         checklist_json={"contacts_confirmed": False, "keys_imported": False, "rollback_route_tested": False, "customer_informed": False})
    session.add(case)
    await session.flush()
    for code, reason in C.SUGGESTED_RULES:
        session.add(ParityRule(migration_case_id=case.id, rule="ignore_field", config_json={"field": code}, reason=reason))
    await audit.record(session, "transition.case.create", entity_type="migration_case", entity_id=case.id, company_id=company_id,
                       summary=f"Migration case opened for {comp.display_name} ({case.legacy_customer_ref})", link=f"/transition/{case.id}")
    return case


async def add_artifact(session: AsyncSession, principal: Principal, case: MigrationCase, kind: str, name: str, data: bytes, notes: str = "") -> LegacyArtifact:
    if kind not in ARTIFACT_KINDS:
        raise ValidationFailed(f"Artefact kind must be one of {', '.join(ARTIFACT_KINDS)}.")
    f = await store_bytes(session, data, name, owner_scope="company", company_id=case.company_id, kind="upload")
    a = LegacyArtifact(migration_case_id=case.id, kind=kind, stored_file_id=f.id, file_name=name, notes=notes)
    session.add(a)
    await session.flush()
    advance(case, "artefacts_collected", principal.id)
    await audit.record(session, "transition.artifact.add", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       summary=f"Legacy artefact {name} ({kind.replace('_', ' ')}) added", link=f"/transition/{case.id}")
    return a


# ---------------------------------------------------------------- profiles
async def _profile_for(session: AsyncSession, case: MigrationCase, name: str) -> MappingProfile:
    if case.mapping_profile_id:
        p = await session.get(MappingProfile, case.mapping_profile_id)
        if p:
            return p
    p = MappingProfile(company_id=case.company_id, name=name, description="Built by the transition kit", source_kind="delimited",
                       target_format=case.target_format, status="draft")
    session.add(p)
    await session.flush()
    case.mapping_profile_id = p.id
    return p


async def _ensure_sample(session: AsyncSession, case: MigrationCase, p: MappingProfile) -> None:
    """The profile's sample file is a real customer input (first example pair, else the latest shadow run), so the studio shows every
    column and live values on the canvas."""
    if p.sample_file_id:
        return
    pair = (await session.execute(select(ExamplePair).where(ExamplePair.migration_case_id == case.id).order_by(ExamplePair.created_at))).scalars().first()
    if pair:
        p.sample_file_id = pair.input_file_id
        return
    run = (await session.execute(select(ShadowRun).where(ShadowRun.migration_case_id == case.id).order_by(ShadowRun.created_at.desc()))).scalars().first()
    if run and getattr(run, "input_file_id", None):
        p.sample_file_id = run.input_file_id


async def save_draft(session: AsyncSession, principal: Principal, case: MigrationCase, definition: dict, *, note: str,
                     lookups: dict[str, list] | None = None, extra_nodes: list[dict] | None = None, name: str | None = None) -> MappingProfileVersion:
    """Pushes a definition as the case profile's draft version (normal approval path still applies to publishing)."""
    defn = ProfileDefinition.model_validate(definition)
    comp = await session.get(Company, case.company_id)
    p = await _profile_for(session, case, name or f"{comp.display_name} legacy {case.target_format.upper()} export")
    await _ensure_sample(session, case, p)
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
    v.definition_json = defn.model_dump(mode="json")
    canvas = None
    try:
        canvas = decompile(v.definition_json, (v.definition_json.get("fingerprint") or {}).get("required_headers") or [])
    except Exception:  # noqa: BLE001 - canvas is rebuilt on open when missing
        canvas = None
    if canvas is not None and extra_nodes:
        canvas = {**canvas, "nodes": list(canvas.get("nodes", [])) + extra_nodes}
    v.canvas_json = canvas
    v.change_note = note
    p.source_kind = defn.source.kind
    p.updated_at = utcnow()
    for tname, rows in (lookups or {}).items():
        t = (await session.execute(select(MappingLookupTable).where(MappingLookupTable.company_id == case.company_id,
                                                                    MappingLookupTable.name == tname))).scalars().first()
        if t is None:
            session.add(MappingLookupTable(company_id=case.company_id, name=tname, rows_json=rows))
        else:
            t.history_json = list(t.history_json or []) + [{"at": utcnow().isoformat(), "rows": t.rows_json}]
            t.rows_json = rows
    await session.flush()
    advance(case, "profiles_built", principal.id)
    await audit.record(session, "mapping.profile.update", entity_type="mapping_profile", entity_id=p.id, company_id=case.company_id,
                       summary=f"Transition kit saved draft version {v.version_no} of {p.name}: {note}", before={"definition": before},
                       after={"definition": v.definition_json}, link=f"/mapping/profiles/{p.id}")
    return v


async def import_legacy_profile(session: AsyncSession, principal: Principal, case: MigrationCase, name: str, data: bytes,
                                importer: str | None = None) -> dict:
    importer = importer or I.detect_importer(name, data)
    if importer not in I.IMPORTERS:
        raise ValidationFailed(f"Importer must be one of {', '.join(I.IMPORTERS)}.")
    try:
        res = I.IMPORTERS[importer](data, case.target_format, _prefix(case))
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"The legacy export could not be read: {e}") from e
    await add_artifact(session, principal, case, "legacy_profile_export", name, data)
    defn = res.definition()
    defn["field_mappings"] = [{"target": "payment_type", "const": "ach"}, {"target": "debtor_account_ref", "const": await _default_account(session, case)}] + \
        [m for m in defn["field_mappings"] if m["target"] not in ("payment_type", "debtor_account_ref")]
    v = await save_draft(session, principal, case, defn, note=f"Imported from {name}", lookups=res.lookups,
                         extra_nodes=I.needs_review_nodes(res.untranslated))
    out = res.public()
    out["version_id"] = v.id
    out["profile_id"] = case.mapping_profile_id
    return out


def _prefix(case: MigrationCase) -> str:
    return "mig_" + re.sub(r"[^a-z0-9]", "", (case.legacy_customer_ref or case.id[:6]).lower())[:12]


async def _default_account(session: AsyncSession, case: MigrationCase) -> str:
    from app.platform.models import Account
    a = (await session.execute(select(Account).where(Account.company_id == case.company_id).order_by(Account.created_at))).scalars().first()
    return a.nickname if a else "Operating"


async def add_pair(session: AsyncSession, principal: Principal, case: MigrationCase, input_name: str, input_data: bytes, output_name: str,
                   output_data: bytes) -> ExamplePair:
    try:
        INF.OUTPUT_PARSERS[case.target_format](output_data)
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"{output_name} is not a valid {case.target_format.upper()} file: {e}") from e
    fi = await store_bytes(session, input_data, input_name, owner_scope="company", company_id=case.company_id, kind="upload")
    fo = await store_bytes(session, output_data, output_name, owner_scope="company", company_id=case.company_id, kind="upload")
    p = ExamplePair(migration_case_id=case.id, input_file_id=fi.id, expected_output_file_id=fo.id, target_format=case.target_format, label=input_name)
    session.add(p)
    await session.flush()
    advance(case, "artefacts_collected", principal.id)
    await audit.record(session, "transition.pair.add", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       summary=f"Example pair {input_name} and {output_name} added")
    return p


async def run_inference(session: AsyncSession, principal: Principal, case: MigrationCase, *, save: bool = True) -> dict:
    from app.platform.models import StoredFile
    pairs = (await session.execute(select(ExamplePair).where(ExamplePair.migration_case_id == case.id).order_by(ExamplePair.created_at))).scalars().all()
    if not pairs:
        raise ValidationFailed("Add at least one example pair first.")
    blobs, name = [], "input.csv"
    for p in pairs:
        fi, fo = await session.get(StoredFile, p.input_file_id), await session.get(StoredFile, p.expected_output_file_id)
        blobs.append((read_file(fi), read_file(fo)))
        name = fi.original_name
    try:
        res = INF.infer(blobs, target=case.target_format, input_name=name, table_prefix=_prefix(case),
                        constants={"debtor_account_ref": await _default_account(session, case)})
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"Inference could not run: {e}") from e
    if save:
        nodes = []
        for i, f in enumerate([f for f in res["fields"] if f["confidence"] < 100]):
            nodes.append({"id": f"infer{i + 1}", "type": "note", "position": {"x": 1000, "y": 900 + 110 * i},
                          "data": {"text": f"{f['target']}: reproduced on {f['proven_on']} of {f['total']} records ({f['confidence']}%).",
                                   "needs_review": True, "target": f["target"], "failing": f["failing"]}})
        v = await save_draft(session, principal, case, res["definition"], note=f"Inferred from {len(pairs)} example pairs",
                             lookups=res["lookups"], extra_nodes=nodes)
        res["version_id"] = v.id
        res["profile_id"] = case.mapping_profile_id
    await audit.record(session, "transition.infer", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       summary=f"Mapping inferred from {len(pairs)} pairs, overall confidence {res['overall_confidence']}%")
    return res


# ---------------------------------------------------------------- shadow runs
async def _version_for_shadow(session: AsyncSession, case: MigrationCase) -> MappingProfileVersion:
    if not case.mapping_profile_id:
        raise ValidationFailed("Build a mapping profile for this case first.")
    p = await session.get(MappingProfile, case.mapping_profile_id)
    vid = p.draft_version_id or p.current_version_id
    if not vid:
        raise ValidationFailed("The case profile has no version yet.")
    return await session.get(MappingProfileVersion, vid)


async def build_output(session: AsyncSession, case: MigrationCase, v: MappingProfileVersion, data: bytes, created: datetime | None) -> tuple[bytes | None, dict]:
    """Runs mapping stages 2-6 and the target writer in memory. Returns (output bytes, stats)."""
    defn = ProfileDefinition.model_validate(v.definition_json)
    ref = await engine.load_refdata(session, case.company_id)
    ectx = await engine.load_enrich_context(session, case.company_id, v.id, None)
    res = engine.process(data, defn, ref, ectx)
    if res.fatal:
        return None, {"error": res.fatal}
    accepted = [r for r in res.records if r.status != "rejected"]
    rejected = [r for r in res.records if r.status == "rejected"]
    bank = (await session.execute(select(Bank))).scalars().first()
    comp = await session.get(Company, case.company_id)
    ctx = registry.WriteContext(run_id=v.id, profile_version=v.version_no,
                                bank={"name": bank.name, "short_name": bank.short_name, "routing_number": bank.routing_number,
                                      "immediate_origin": bank.immediate_origin, "immediate_destination": bank.immediate_destination, "bic": bank.bic},
                                company={"name": comp.display_name, "code": comp.company_code, "ach_company_id": comp.ach_company_id},
                                created=created, grouping=list(defn.grouping.by or []))
    files = registry.write_target(defn.target, [r.record for r in accepted], ctx)
    stats = {"rows": res.rows_read, "accepted": len(accepted), "rejected": len(rejected),
             "issues": [{"row": i.row, "field": i.field, "message": i.message} for r in rejected for i in r.issues if i.severity == "error"][:20]}
    if not files:
        return None, {**stats, "error": "No records were accepted, so no output file was built."}
    return files[0].data, stats


_DATE_IN_NAME = re.compile(r"(20\d{2})(\d{2})(\d{2})")


def _business_date(name: str) -> date | None:
    m = _DATE_IN_NAME.search(name)
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None
    except ValueError:
        return None


def _stem(name: str) -> str:
    return name.split(".")[0].upper()


async def rules_for(session: AsyncSession, case: MigrationCase) -> list[dict]:
    rows = (await session.execute(select(ParityRule).where(ParityRule.migration_case_id == case.id, ParityRule.active.is_(True)))).scalars().all()
    return [{"id": r.id, "rule": r.rule, "config": r.config_json, "reason": r.reason} for r in rows]


async def _compare_run(session: AsyncSession, case: MigrationCase, run: ShadowRun) -> None:
    from app.platform.models import StoredFile
    if not (run.legacy_output_file_id and run.new_output_file_id):
        return
    legacy = read_file(await session.get(StoredFile, run.legacy_output_file_id))
    new = read_file(await session.get(StoredFile, run.new_output_file_id))
    try:
        r = C.compare(legacy, new, await rules_for(session, case))
    except Exception as e:  # noqa: BLE001
        run.verdict, run.error = "error", f"The outputs could not be compared: {e}"
        return
    run.parity_score, run.hard_checks_ok, run.verdict = r["score"], r["hard_ok"], r["verdict"]
    run.diff_json = {k: r[k] for k in ("hard", "issues", "ignored", "records", "compared", "differ", "explained")}


async def shadow_run(session: AsyncSession, case: MigrationCase, *, input_name: str, data: bytes, legacy_output: bytes | None = None,
                     legacy_name: str | None = None, source: str = "bank", actor_id: str | None = None, rerun_of: str | None = None) -> ShadowRun:
    """Process a copy of a live file up to outbound file creation. Nothing is sent."""
    from app.modules.payments.models import PaymentFile
    v = await _version_for_shadow(session, case)
    bdate = _business_date(input_name)
    fin = await store_bytes(session, data, input_name, owner_scope="company", company_id=case.company_id, kind="upload")
    run = ShadowRun(migration_case_id=case.id, mapping_profile_version_id=v.id, input_file_id=fin.id, input_name=input_name, source=source,
                    business_date=bdate, rerun_of=rerun_of)
    session.add(run)
    session.add(PaymentFile(company_id=case.company_id, channel={"agent": "desktop_agent"}.get(source, source if source in ("sftp", "api") else "web"),
                            shadow=True, stored_file_id=fin.id, file_name=input_name, status="submitted"))
    created = datetime.combine(bdate, datetime.min.time()).replace(hour=7) if bdate else None
    out, stats = await build_output(session, case, v, data, created)
    if out is None:
        run.verdict, run.error = "error", stats.get("error") or "The file could not be mapped."
    else:
        fo = await store_bytes(session, out, f"{_stem(input_name)}.shadow.{case.target_format}", owner_scope="company", company_id=case.company_id)
        run.new_output_file_id = fo.id
    run.diff_json = {"stats": stats}
    if legacy_output is not None:
        fl = await store_bytes(session, legacy_output, legacy_name or f"{_stem(input_name)}.legacy", owner_scope="company", company_id=case.company_id,
                               kind="upload")
        run.legacy_output_file_id = fl.id
    else:
        fl = await _find_waiting_legacy(session, case, input_name)
        if fl:
            run.legacy_output_file_id = fl
    await session.flush()
    if run.verdict != "error":
        await _compare_run(session, case, run)
        if run.diff_json.get("hard") is not None:
            run.diff_json = {**run.diff_json, "stats": stats}
    advance(case, "shadow_running", actor_id)
    if case.route == "legacy":
        case.route = "shadow"
    await _check_parity_stage(session, case, actor_id)
    await audit.record(session, "transition.shadow.run", entity_type="shadow_run", entity_id=run.id, company_id=case.company_id, actor_id=actor_id,
                       summary=f"Shadow run of {input_name}: {run.verdict}" + (f", parity {run.parity_score}%" if run.parity_score is not None else ""),
                       link=f"/transition/{case.id}/runs/{run.id}")
    return run


async def _find_waiting_legacy(session: AsyncSession, case: MigrationCase, input_name: str) -> str | None:
    a = (await session.execute(select(LegacyArtifact).where(LegacyArtifact.migration_case_id == case.id, LegacyArtifact.kind == "legacy_output")
                               .order_by(LegacyArtifact.created_at.desc()))).scalars().all()
    for x in a:
        if _stem(x.file_name).startswith(_stem(input_name)) and x.notes != "matched":
            x.notes = "matched"
            return x.stored_file_id
    return None


async def attach_legacy_output(session: AsyncSession, principal: Principal | None, case: MigrationCase, name: str, data: bytes) -> dict:
    """Legacy output dropped by the bank; matched to a waiting run by customer filename and date."""
    fl = await store_bytes(session, data, name, owner_scope="company", company_id=case.company_id, kind="upload")
    runs = (await session.execute(select(ShadowRun).where(ShadowRun.migration_case_id == case.id, ShadowRun.legacy_output_file_id.is_(None))
                                  .order_by(ShadowRun.created_at.desc()))).scalars().all()
    run = next((r for r in runs if _stem(name).startswith(_stem(r.input_name))), None)
    if run is None:
        session.add(LegacyArtifact(migration_case_id=case.id, kind="legacy_output", stored_file_id=fl.id, file_name=name, notes="waiting"))
        await session.flush()
        return {"matched": False, "message": "No shadow run is waiting for this file yet. It will be matched when the customer file arrives."}
    run.legacy_output_file_id = fl.id
    await _compare_run(session, case, run)
    await _check_parity_stage(session, case, principal.id if principal else None)
    await audit.record(session, "transition.legacy.attach", entity_type="shadow_run", entity_id=run.id, company_id=case.company_id,
                       summary=f"Legacy output {name} matched to {run.input_name}: {run.verdict}")
    return {"matched": True, "run_id": run.id, "verdict": run.verdict, "parity_score": run.parity_score}


async def rerun(session: AsyncSession, principal: Principal, case: MigrationCase, run: ShadowRun) -> ShadowRun:
    """Re-process the same input with the profile's current draft (after a fix on the canvas)."""
    from app.platform.models import StoredFile
    data = read_file(await session.get(StoredFile, run.input_file_id))
    legacy = read_file(await session.get(StoredFile, run.legacy_output_file_id)) if run.legacy_output_file_id else None
    return await shadow_run(session, case, input_name=run.input_name, data=data, legacy_output=legacy, source=run.source, actor_id=principal.id,
                            rerun_of=run.id)


async def recompare_all(session: AsyncSession, case: MigrationCase) -> int:
    n = 0
    for r in (await session.execute(select(ShadowRun).where(ShadowRun.migration_case_id == case.id))).scalars():
        if r.legacy_output_file_id and r.new_output_file_id:
            stats = (r.diff_json or {}).get("stats")
            await _compare_run(session, case, r)
            r.diff_json = {**r.diff_json, "stats": stats}
            n += 1
    await _check_parity_stage(session, case, None)
    return n


async def latest_runs(session: AsyncSession, case: MigrationCase) -> list[ShadowRun]:
    """One run per input file (the newest), newest business date first."""
    rows = (await session.execute(select(ShadowRun).where(ShadowRun.migration_case_id == case.id).order_by(ShadowRun.created_at.desc()))).scalars().all()
    seen, out = set(), []
    for r in rows:
        if r.input_name in seen:
            continue
        seen.add(r.input_name)
        out.append(r)
    out.sort(key=lambda r: (r.business_date or date.min, r.created_at), reverse=True)
    return out


async def readiness(session: AsyncSession, case: MigrationCase) -> dict:
    runs = [r for r in await latest_runs(session, case) if r.verdict != "waiting" and r.legacy_output_file_id]
    cfg = case.readiness_json or {}
    res = C.readiness([{"hard_ok": r.hard_checks_ok, "score": r.parity_score, "verdict": r.verdict} for r in runs],
                      int(cfg.get("consecutive_files", 10)), float(cfg.get("field_parity_min", 99.9)))
    blockers: dict[str, int] = {}
    for r in runs[:20]:
        for i in (r.diff_json or {}).get("issues", []):
            blockers[i["label"]] = blockers.get(i["label"], 0) + 1
        if r.verdict == "error":
            blockers["Run failed"] = blockers.get("Run failed", 0) + 1
    res["blockers"] = [{"cause": k, "files": v} for k, v in sorted(blockers.items(), key=lambda kv: -kv[1])]
    return res


async def _check_parity_stage(session: AsyncSession, case: MigrationCase, actor: str | None) -> None:
    if case.stage in ("shadow_running", "parity_reached"):
        r = await readiness(session, case)
        if r["ready"] and case.stage == "shadow_running":
            set_stage(case, "parity_reached", actor, f"{r['streak']} consecutive files at parity")
        elif not r["ready"] and case.stage == "parity_reached":
            set_stage(case, "shadow_running", actor, "Parity streak broken")


async def add_rule(session: AsyncSession, principal: Principal, case: MigrationCase, rule: str, config: dict, reason: str) -> ParityRule:
    if rule not in RULE_KINDS:
        raise ValidationFailed(f"Rule must be one of {', '.join(RULE_KINDS)}.")
    if not config.get("field"):
        raise ValidationFailed("Choose the field the rule applies to.", field_errors=[{"field": "field", "message": "Required."}])
    if len(reason.strip()) < 5:
        raise ValidationFailed("Give a reason for the accepted difference.", field_errors=[{"field": "reason", "message": "A reason is required."}])
    if config["field"] in C.CANONICAL_FOR and rule == "ignore_field" and config["field"] in ("entry.amount", "entry.routing", "entry.account"):
        raise ValidationFailed("Amounts, routing and account numbers cannot be ignored. Fix the mapping instead.")
    r = ParityRule(migration_case_id=case.id, rule=rule, config_json=config, reason=reason.strip())
    session.add(r)
    await session.flush()
    await audit.record(session, "transition.rule.add", entity_type="parity_rule", entity_id=r.id, company_id=case.company_id, after=config,
                       reason=reason, summary=f"Parity rule {rule.replace('_', ' ')} on {config['field']}")
    await recompare_all(session, case)
    return r


async def remove_rule(session: AsyncSession, principal: Principal, case: MigrationCase, rule_id: str) -> None:
    r = await session.get(ParityRule, rule_id)
    if r is None or r.migration_case_id != case.id:
        raise NotFound("That rule does not exist.")
    r.active = False
    await audit.record(session, "transition.rule.remove", entity_type="parity_rule", entity_id=r.id, company_id=case.company_id,
                       summary=f"Parity rule on {r.config_json.get('field')} removed")
    await recompare_all(session, case)


# ---------------------------------------------------------------- agents and SDK installations
async def heartbeat(session: AsyncSession, *, company_id: str, client_id: str, sdk_kind: str, version: str, host_label: str, mode: str,
                    remote_config_allowed: bool = False, folders: dict | None = None, files_sent: int | None = None) -> SdkInstallation:
    if sdk_kind not in SDK_KINDS:
        raise ValidationFailed(f"sdk_kind must be one of {', '.join(SDK_KINDS)}.")
    if mode not in MODES:
        raise ValidationFailed(f"mode must be one of {', '.join(MODES)}.")
    inst = (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == company_id, SdkInstallation.sdk_kind == sdk_kind,
                                                                SdkInstallation.host_label == host_label))).scalars().first()
    new = inst is None
    if new:
        inst = SdkInstallation(company_id=company_id, sdk_kind=sdk_kind, host_label=host_label)
        session.add(inst)
    changed_mode = not new and inst.mode != mode
    inst.client_id, inst.sdk_version, inst.mode, inst.last_seen_at = client_id, version, mode, utcnow()
    inst.remote_config_allowed = remote_config_allowed
    if folders is not None:
        inst.folders_json = folders
    if files_sent is not None:
        inst.files_sent = files_sent
    if inst.desired_mode == mode:
        inst.desired_mode = None
    await session.flush()
    if new or changed_mode:
        await audit.record(session, "transition.agent.heartbeat", entity_type="sdk_installation", entity_id=inst.id, company_id=company_id,
                           summary=f"{sdk_kind} {version} on {host_label} reporting in {mode.replace('_', ' ')} mode")
    case = (await session.execute(select(MigrationCase).where(MigrationCase.company_id == company_id,
                                                              MigrationCase.stage != "legacy_decommissioned"))).scalars().first()
    if case:
        advance(case, "connected", None, f"{sdk_kind} on {host_label}")
    return inst


async def push_mode(session: AsyncSession, principal: Principal, inst: SdkInstallation, mode: str) -> None:
    if mode not in MODES:
        raise ValidationFailed(f"Mode must be one of {', '.join(MODES)}.")
    if not inst.remote_config_allowed:
        raise Conflict("The customer has not allowed remote configuration on this installation.")
    inst.desired_mode = mode
    await audit.record(session, "transition.agent.mode", entity_type="sdk_installation", entity_id=inst.id, company_id=inst.company_id,
                       before={"mode": inst.mode}, after={"desired_mode": mode}, summary=f"Mode change to {mode.replace('_', ' ')} pushed to {inst.host_label}")


def installation_public(i: SdkInstallation) -> dict:
    stale = i.last_seen_at is None or (utcnow() - i.last_seen_at) > timedelta(minutes=15)
    return {"id": i.id, "sdk_kind": i.sdk_kind, "version": i.sdk_version, "host_label": i.host_label, "mode": i.mode, "desired_mode": i.desired_mode,
            "remote_config_allowed": i.remote_config_allowed, "last_seen_at": i.last_seen_at, "connected": not stale, "files_sent": i.files_sent,
            "folders": i.folders_json}


# ---------------------------------------------------------------- cutover and rollback (dual-controlled)
async def in_flight(session: AsyncSession, company_id: str) -> list[dict]:
    from app.modules.payments.models import Payment
    rows = (await session.execute(select(Payment).where(Payment.company_id == company_id,
                                                        Payment.status.in_(("approved", "scheduled", "queued", "sent", "acknowledged")))
                                  .order_by(Payment.created_at.desc()).limit(200))).scalars().all()
    return [{"id": p.id, "reference": p.reference, "status": p.status, "payment_type": getattr(p, "payment_type", None),
             "amount_minor": getattr(p, "amount_minor", None)} for p in rows]


async def request_switch(session: AsyncSession, principal: Principal, case: MigrationCase, action: str, reason: str) -> dict:
    """action: cutover | rollback. Always dual-controlled."""
    comp = await session.get(Company, case.company_id)
    if case.pending_action:
        raise Conflict(f"A {case.pending_action} is already waiting for approval.")
    if len(reason.strip()) < 5:
        raise ValidationFailed("Give a reason.", field_errors=[{"field": "reason", "message": "A reason is required."}])
    if action == "cutover":
        r = await readiness(session, case)
        if case.route == "live":
            raise Conflict("This customer is already live on TreasuryHub.")
        if not r["ready"]:
            raise Conflict(f"Parity is not reached yet: {r['streak']} of {r['needed']} consecutive files meet the readiness rule.")
        p = await session.get(MappingProfile, case.mapping_profile_id) if case.mapping_profile_id else None
        if p is None or not p.current_version_id:
            raise Conflict("Publish the case's mapping profile before cutover.")
    elif action == "rollback":
        if case.route != "live":
            raise Conflict("Rollback is only possible while the customer is live.")
        if case.rollback_until and date.today() > case.rollback_until:
            raise Conflict(f"The rollback period ended on {case.rollback_until:%B %d, %Y}.")
    else:
        raise ValidationFailed("Action is cutover or rollback.")
    flights = await in_flight(session, case.company_id)
    payload = {"action": action, "reason": reason.strip(), "company": comp.display_name, "route_from": case.route,
               "route_to": "live" if action == "cutover" else "shadow", "in_flight": len(flights)}
    case.pending_action = action
    req = await approvals.submit(session, principal=principal, maker_id=principal.id, action_type=f"transition.{action}", entity=case,
                                 entity_type="migration_case", payload=payload, link=f"/transition/{case.id}", company_id=case.company_id,
                                 summary=f"{'Cutover' if action == 'cutover' else 'Rollback'} for {comp.display_name}", force_dual=True)
    await audit.record(session, f"transition.{action}.request", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       reason=reason, after=payload, summary=f"{action.capitalize()} requested for {comp.display_name}", link=f"/transition/{case.id}")
    return {"request_id": req.id if req else None, "in_flight": flights,
            "message": f"{action.capitalize()} sent for approval. Another person must approve it."}


async def _set_agents(session: AsyncSession, company_id: str, mode: str) -> list[str]:
    changed = []
    for i in (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == company_id,
                                                                  SdkInstallation.sdk_kind == "agent"))).scalars():
        if i.remote_config_allowed and i.mode != mode:
            i.desired_mode = mode
            changed.append(i.host_label)
    return changed


async def _cutover_approved(session: AsyncSession, req, case: MigrationCase) -> None:
    case.pending_action = None
    case.rollback_route_json = {"route": "legacy", "legacy_customer_ref": case.legacy_customer_ref, "agent_mode": "dual_send",
                                "recorded_at": utcnow().isoformat(timespec="seconds")}
    case.rollback_until = date.today() + timedelta(days=ROLLBACK_DAYS)
    case.route = "live"
    if case.stage != "cutover_approved":
        set_stage(case, "cutover_approved", req.maker_id, "Cutover approved")
    set_stage(case, "live", req.maker_id, "Routes switched from shadow to live")
    agents = await _set_agents(session, case.company_id, "direct")
    await audit.record(session, "transition.cutover", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       summary=f"Cutover complete; rollback available until {case.rollback_until:%B %d, %Y}" +
                               (f"; agent mode direct pushed to {', '.join(agents)}" if agents else ""), link=f"/transition/{case.id}")


async def _rollback_approved(session: AsyncSession, req, case: MigrationCase) -> None:
    case.pending_action = None
    case.route = "shadow"
    set_stage(case, "shadow_running", req.maker_id, "Rolled back to the legacy route; TreasuryHub back in shadow")
    agents = await _set_agents(session, case.company_id, (case.rollback_route_json or {}).get("agent_mode", "dual_send"))
    flights = await in_flight(session, case.company_id)
    await audit.record(session, "transition.rollback", entity_type="migration_case", entity_id=case.id, company_id=case.company_id,
                       after={"in_flight": [f["reference"] for f in flights]},
                       summary=f"Rolled back to the legacy platform; {len(flights)} payments in flight stay on TreasuryHub and are not re-sent" +
                               (f"; agents set to dual send on {', '.join(agents)}" if agents else ""), link=f"/transition/{case.id}")


async def _switch_rejected(session: AsyncSession, req, case: MigrationCase) -> None:
    case.pending_action = None


approvals.register("transition.cutover", approvals.ActionHandler(entity_model=MigrationCase, on_approved=_cutover_approved, on_rejected=_switch_rejected,
                                                                 on_void=_switch_rejected, pending_status=None))
approvals.register("transition.rollback", approvals.ActionHandler(entity_model=MigrationCase, on_approved=_rollback_approved,
                                                                  on_rejected=_switch_rejected, on_void=_switch_rejected, pending_status=None))


# ---------------------------------------------------------------- views
def run_public(r: ShadowRun, full: bool = False) -> dict:
    d = r.diff_json or {}
    out = {"id": r.id, "input_name": r.input_name, "business_date": r.business_date, "created_at": r.created_at, "verdict": r.verdict,
           "parity_score": r.parity_score, "hard_checks_ok": r.hard_checks_ok, "source": r.source, "rerun_of": r.rerun_of, "error": r.error,
           "has_legacy_output": bool(r.legacy_output_file_id), "issue_count": len(d.get("issues", [])), "stats": d.get("stats"),
           "top_issue": (d.get("issues") or [{}])[0].get("label")}
    if full:
        out.update({"diff": {k: d.get(k) for k in ("hard", "issues", "ignored", "records", "compared", "differ", "explained")},
                    "mapping_profile_version_id": r.mapping_profile_version_id, "input_file_id": r.input_file_id,
                    "legacy_output_file_id": r.legacy_output_file_id, "new_output_file_id": r.new_output_file_id})
    return out


def case_public(c: MigrationCase, company: Company | None) -> dict:
    return {"id": c.id, "company_id": c.company_id, "company": company.display_name if company else "", "legacy_customer_ref": c.legacy_customer_ref,
            "wave": c.wave, "stage": c.stage, "stage_label": STAGE_LABELS[c.stage], "stage_index": STAGES.index(c.stage), "route": c.route,
            "target_cutover_date": c.target_cutover_date, "rollback_until": c.rollback_until, "pending_action": c.pending_action,
            "mapping_profile_id": c.mapping_profile_id, "target_format": c.target_format, "readiness_rule": c.readiness_json,
            "owner_id": c.owner_id, "updated_at": c.updated_at}


async def wave_report(session: AsyncSession) -> dict:
    cases = (await session.execute(select(MigrationCase))).scalars().all()
    per_stage = {s: 0 for s in STAGES}
    durations: dict[str, list[float]] = {s: [] for s in STAGES}
    for c in cases:
        per_stage[c.stage] += 1
        hist = c.stage_history_json or []
        for a, b in zip(hist, hist[1:]):
            try:
                durations[a["to"]].append((datetime.fromisoformat(b["at"]) - datetime.fromisoformat(a["at"])).total_seconds() / 86400)
            except (KeyError, ValueError):
                continue
    blockers: dict[str, int] = {}
    for c in cases:
        if c.stage in ("shadow_running", "parity_reached"):
            for b in (await readiness(session, c))["blockers"]:
                blockers[b["cause"]] = blockers.get(b["cause"], 0) + 1
    waves = sorted({c.wave for c in cases})
    return {"stages": [{"stage": s, "label": STAGE_LABELS[s], "cases": per_stage[s],
                        "avg_days": round(sum(durations[s]) / len(durations[s]), 1) if durations[s] else None} for s in STAGES],
            "waves": [{"wave": w, "cases": sum(1 for c in cases if c.wave == w)} for w in waves],
            "blockers": [{"cause": k, "cases": v} for k, v in sorted(blockers.items(), key=lambda kv: -kv[1])]}
