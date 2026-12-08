"""Transition kit API (spec 12). Bank side: /api/transition. Customer side: /api/moving. SDK and agent: /api/sdk."""
from __future__ import annotations

from datetime import date

import yaml
from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.modules.mapping.models import MappingProfile, MappingProfileVersion
from app.modules.mapping.schemas import ProfileDefinition
from app.modules.transition import compare as C
from app.modules.transition import service as svc
from app.modules.transition.models import STAGE_LABELS, STAGES, ExamplePair, LegacyArtifact, MigrationCase, ParityRule, SdkInstallation, ShadowRun
from app.platform import audit
from app.platform.deps import require, require_any
from app.platform.entitlements import Principal
from app.platform.models import ApprovalRequest, Company, StoredFile
from app.platform.storage import read_file

router = APIRouter(prefix="/api/transition", tags=["transition"])
moving = APIRouter(prefix="/api/moving", tags=["transition"])
sdk = APIRouter(prefix="/api/sdk", tags=["sdk"])


async def _case(session: AsyncSession, cid: str) -> MigrationCase:
    return await svc.get_case(session, cid)


@router.get("/meta")
async def meta(principal: Principal = Depends(require("transition.view"))):
    return {"stages": [{"code": s, "label": STAGE_LABELS[s]} for s in STAGES], "artifact_kinds": svc.ARTIFACT_KINDS, "rule_kinds": svc.RULE_KINDS,
            "modes": svc.MODES, "importers": list(svc.I.IMPORTERS), "suggested_rules": [{"field": f, "reason": r} for f, r in C.SUGGESTED_RULES],
            "comparable_fields": [{"field": k, "label": v} for k, v in C.FIELD_LABELS.items()]}


@router.get("/cases")
async def cases(wave: str | None = None, principal: Principal = Depends(require("transition.view")), session: AsyncSession = Depends(get_session)):
    q = select(MigrationCase).order_by(MigrationCase.created_at)
    if wave:
        q = q.where(MigrationCase.wave == wave)
    rows = (await session.execute(q)).scalars().all()
    comps = {c.id: c for c in (await session.execute(select(Company).where(Company.id.in_([r.company_id for r in rows] or [""])))).scalars()}
    items = []
    for r in rows:
        d = svc.case_public(r, comps.get(r.company_id))
        d["readiness"] = await svc.readiness(session, r)
        agents = (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == r.company_id))).scalars().all()
        d["connections"] = [svc.installation_public(a) for a in agents]
        items.append(d)
    return {"items": items, "report": await svc.wave_report(session)}


class CaseIn(BaseModel):
    company_id: str
    legacy_customer_ref: str
    wave: str = "Wave 1"
    target_cutover_date: date | None = None
    target_format: str = "nacha"


@router.post("/cases")
async def create_case(body: CaseIn, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    if not body.legacy_customer_ref.strip():
        raise ValidationFailed("Enter the legacy customer reference.", field_errors=[{"field": "legacy_customer_ref", "message": "Required."}])
    c = await svc.create_case(session, principal, company_id=body.company_id, legacy_customer_ref=body.legacy_customer_ref, wave=body.wave,
                              target_cutover_date=body.target_cutover_date, target_format=body.target_format)
    return {"id": c.id, "message": "Migration case opened."}


@router.get("/cases/{cid}")
async def get_case(cid: str, principal: Principal = Depends(require("transition.view")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    comp = await session.get(Company, c.company_id)
    arts = (await session.execute(select(LegacyArtifact).where(LegacyArtifact.migration_case_id == c.id).order_by(LegacyArtifact.created_at))).scalars().all()
    pairs = (await session.execute(select(ExamplePair).where(ExamplePair.migration_case_id == c.id).order_by(ExamplePair.created_at))).scalars().all()
    rules = (await session.execute(select(ParityRule).where(ParityRule.migration_case_id == c.id, ParityRule.active.is_(True)))).scalars().all()
    runs = (await session.execute(select(ShadowRun).where(ShadowRun.migration_case_id == c.id).order_by(ShadowRun.created_at.desc()).limit(100))).scalars().all()
    agents = (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == c.company_id))).scalars().all()
    from app.modules.channels.models import ChannelEndpoint
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == c.company_id))).scalars().all()
    profile = await session.get(MappingProfile, c.mapping_profile_id) if c.mapping_profile_id else None
    pending = (await session.execute(select(ApprovalRequest).where(ApprovalRequest.entity_id == c.id, ApprovalRequest.status == "pending"))).scalars().first()
    latest = await svc.latest_runs(session, c)
    trend = [{"input_name": r.input_name, "business_date": r.business_date, "parity_score": r.parity_score, "hard_checks_ok": r.hard_checks_ok,
              "verdict": r.verdict} for r in reversed(latest[:30])]
    open_diffs: dict[str, dict] = {}
    for r in latest[:10]:
        for i in (r.diff_json or {}).get("issues", []):
            d = open_diffs.setdefault(i["field"], {"field": i["field"], "label": i["label"], "canonical": i.get("canonical"), "files": 0, "records": 0,
                                                   "example": (i.get("examples") or [None])[0]})
            d["files"] += 1
            d["records"] += i["differ"]
    return {**svc.case_public(c, comp), "stage_history": c.stage_history_json, "checklist": c.checklist_json, "contacts": c.contacts_json,
            "rollback_route": c.rollback_route_json, "planned_note": c.planned_note,
            "artifacts": [{"id": a.id, "kind": a.kind, "file_name": a.file_name, "notes": a.notes, "created_at": a.created_at,
                           "stored_file_id": a.stored_file_id} for a in arts],
            "pairs": [{"id": p.id, "label": p.label, "target_format": p.target_format, "created_at": p.created_at} for p in pairs],
            "rules": [{"id": r.id, "rule": r.rule, "config": r.config_json, "reason": r.reason} for r in rules],
            "runs": [svc.run_public(r) for r in runs], "trend": trend, "open_differences": sorted(open_diffs.values(), key=lambda d: -d["records"]),
            "readiness": await svc.readiness(session, c), "connections": [svc.installation_public(a) for a in agents],
            "channels": [{"id": e.id, "kind": e.kind, "name": e.name, "status": e.status} for e in eps],
            "profile": {"id": profile.id, "name": profile.name, "status": profile.status, "draft_version_id": profile.draft_version_id,
                        "current_version_id": profile.current_version_id} if profile else None,
            "pending_request": {"id": pending.id, "action_type": pending.action_type, "maker_id": pending.maker_id} if pending else None,
            "in_flight": await svc.in_flight(session, c.company_id) if c.route == "live" else []}


class CaseUpdate(BaseModel):
    wave: str | None = None
    target_cutover_date: date | None = None
    readiness_rule: dict | None = None
    checklist: dict | None = None
    contacts: list[dict] | None = None
    planned_note: str | None = None
    stage: str | None = None


@router.put("/cases/{cid}")
async def update_case(cid: str, body: CaseUpdate, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    before = svc.case_public(c, None)
    if body.wave:
        c.wave = body.wave
    if body.target_cutover_date is not None:
        c.target_cutover_date = body.target_cutover_date
    if body.readiness_rule is not None:
        n, m = int(body.readiness_rule.get("consecutive_files", 10)), float(body.readiness_rule.get("field_parity_min", 99.9))
        if not (1 <= n <= 60) or not (90 <= m <= 100):
            raise ValidationFailed("Consecutive files is 1 to 60; field parity is 90 to 100.")
        c.readiness_json = {"consecutive_files": n, "field_parity_min": m}
    if body.checklist is not None:
        c.checklist_json = {**(c.checklist_json or {}), **{k: bool(v) for k, v in body.checklist.items()}}
    if body.contacts is not None:
        c.contacts_json = body.contacts
    if body.planned_note is not None:
        c.planned_note = body.planned_note
    if body.stage:
        if body.stage != "legacy_decommissioned" or c.stage != "live":
            raise ValidationFailed("Stages move by themselves; only a live case can be marked legacy decommissioned.")
        if c.rollback_until and date.today() <= c.rollback_until:
            raise Conflict(f"The rollback period runs until {c.rollback_until:%B %d, %Y}.")
        svc.set_stage(c, "legacy_decommissioned", principal.id)
    await audit.record(session, "transition.case.update", entity_type="migration_case", entity_id=c.id, company_id=c.company_id, before=before,
                       after=svc.case_public(c, None), summary="Migration case updated", link=f"/transition/{c.id}")
    return {"message": "Saved."}


@router.post("/cases/{cid}/artifacts")
async def add_artifact(cid: str, kind: str = Form(...), notes: str = Form(""), file: UploadFile = File(...),
                       principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    data = await file.read()
    if kind == "legacy_output":
        return await svc.attach_legacy_output(session, principal, c, file.filename or "legacy", data)
    a = await svc.add_artifact(session, principal, c, kind, file.filename or "artefact", data, notes)
    return {"id": a.id, "message": "Artefact added."}


@router.post("/cases/{cid}/import-profile")
async def import_profile(cid: str, importer: str | None = Form(None), file: UploadFile = File(...),
                         principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    return await svc.import_legacy_profile(session, principal, c, file.filename or "export", await file.read(), importer)


@router.post("/cases/{cid}/pairs")
async def add_pair(cid: str, input_file: UploadFile = File(...), output_file: UploadFile = File(...),
                   principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    p = await svc.add_pair(session, principal, c, input_file.filename or "input", await input_file.read(), output_file.filename or "output",
                           await output_file.read())
    return {"id": p.id, "message": "Example pair added."}


class InferIn(BaseModel):
    save: bool = True


@router.post("/cases/{cid}/infer")
async def infer(cid: str, body: InferIn, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    return await svc.run_inference(session, principal, c, save=body.save)


@router.post("/cases/{cid}/shadow")
async def shadow(cid: str, file: UploadFile = File(...), legacy_output: UploadFile | None = File(None),
                 principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    r = await svc.shadow_run(session, c, input_name=file.filename or "input", data=await file.read(),
                             legacy_output=await legacy_output.read() if legacy_output else None,
                             legacy_name=legacy_output.filename if legacy_output else None, actor_id=principal.id)
    return svc.run_public(r, full=True)


@router.get("/cases/{cid}/runs/{rid}")
async def get_run(cid: str, rid: str, principal: Principal = Depends(require("transition.view")), session: AsyncSession = Depends(get_session)):
    r = await session.get(ShadowRun, rid)
    if r is None or r.migration_case_id != cid:
        raise NotFound("That shadow run does not exist.")
    return svc.run_public(r, full=True)


@router.post("/cases/{cid}/runs/{rid}/rerun")
async def rerun(cid: str, rid: str, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    r = await session.get(ShadowRun, rid)
    if r is None or r.migration_case_id != cid:
        raise NotFound("That shadow run does not exist.")
    return svc.run_public(await svc.rerun(session, principal, c, r), full=True)


@router.post("/cases/{cid}/rerun-all")
async def rerun_all(cid: str, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    """Re-process every file with the profile's current draft (after a fix on the canvas)."""
    c = await _case(session, cid)
    out = []
    for r in await svc.latest_runs(session, c):
        out.append(svc.run_public(await svc.rerun(session, principal, c, r)))
    return {"items": out, "readiness": await svc.readiness(session, c)}


@router.get("/cases/{cid}/runs/{rid}/download/{which}")
async def download(cid: str, rid: str, which: str, principal: Principal = Depends(require("transition.view")), session: AsyncSession = Depends(get_session)):
    r = await session.get(ShadowRun, rid)
    if r is None or r.migration_case_id != cid:
        raise NotFound("That shadow run does not exist.")
    fid = {"input": r.input_file_id, "legacy": r.legacy_output_file_id, "new": r.new_output_file_id}.get(which)
    f = await session.get(StoredFile, fid) if fid else None
    if f is None:
        raise NotFound("That file is not available.")
    await audit.record(session, "transition.download", entity_type="shadow_run", entity_id=r.id, summary=f"Downloaded {which} file of {r.input_name}")
    return Response(read_file(f), media_type="application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


class RuleIn(BaseModel):
    rule: str
    field: str
    reason: str
    amount: float | None = None
    how: str | None = None


@router.post("/cases/{cid}/rules")
async def add_rule(cid: str, body: RuleIn, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    cfg = {"field": body.field} | ({"amount": body.amount} if body.amount is not None else {}) | ({"how": body.how} if body.how else {})
    r = await svc.add_rule(session, principal, c, body.rule, cfg, body.reason)
    return {"id": r.id, "message": "Rule added. Runs were compared again.", "readiness": await svc.readiness(session, c)}


@router.delete("/cases/{cid}/rules/{rule_id}")
async def remove_rule(cid: str, rule_id: str, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    c = await _case(session, cid)
    await svc.remove_rule(session, principal, c, rule_id)
    return {"message": "Rule removed."}


class SwitchIn(BaseModel):
    reason: str


@router.post("/cases/{cid}/cutover")
async def cutover(cid: str, body: SwitchIn, principal: Principal = Depends(require("transition.cutover")), session: AsyncSession = Depends(get_session)):
    return await svc.request_switch(session, principal, await _case(session, cid), "cutover", body.reason)


@router.post("/cases/{cid}/rollback")
async def rollback(cid: str, body: SwitchIn, principal: Principal = Depends(require("transition.cutover")), session: AsyncSession = Depends(get_session)):
    return await svc.request_switch(session, principal, await _case(session, cid), "rollback", body.reason)


class ModeIn(BaseModel):
    mode: str


@router.post("/installations/{iid}/mode")
async def push_mode(iid: str, body: ModeIn, principal: Principal = Depends(require("transition.manage")), session: AsyncSession = Depends(get_session)):
    inst = await session.get(SdkInstallation, iid)
    if inst is None:
        raise NotFound("That installation does not exist.")
    await svc.push_mode(session, principal, inst, body.mode)
    return {"message": "Mode change sent. The agent applies it at its next heartbeat."}


# ---------------------------------------------------------------- customer side: Moving to TreasuryHub (spec 12.8)
async def _my_case(session: AsyncSession, principal: Principal) -> MigrationCase | None:
    return (await session.execute(select(MigrationCase).where(MigrationCase.company_id == principal.company_id,
                                                              MigrationCase.stage != "legacy_decommissioned"))).scalars().first()


@moving.get("")
async def my_move(principal: Principal = Depends(require_any("settings.sdk.manage", "settings.api.manage", "ip.file.upload", "ip.file.view", "admin.company.view")),
                  session: AsyncSession = Depends(get_session)):
    c = await _my_case(session, principal)
    if c is None:
        return {"in_transition": False}
    from app.modules.channels.models import ChannelEndpoint
    from app.platform.models import ApiClient
    eps = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == c.company_id))).scalars().all()
    clients = (await session.execute(select(ApiClient).where(ApiClient.company_id == c.company_id))).scalars().all()
    agents = (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == c.company_id))).scalars().all()
    sftp = next((e for e in eps if e.kind == "sftp"), None)
    changes = ["Your files, filenames and folders stay the same."]
    if sftp:
        changes.append("If you connect by SFTP, change the hostname to sftp.treasuryhub.example.test. Your SSH key and folders stay the same.")
    changes.append("If you drop files into a folder, install the TreasuryHub agent and point it at the same folder.")
    my_runs = [svc.run_public(r) for r in (await svc.latest_runs(session, c))[:5]]
    ready = await svc.readiness(session, c)
    journey = _journey(c, clients, agents, my_runs, ready)
    return {"in_transition": True, "journey": journey, "readiness": {k: ready.get(k) for k in ("streak", "needed", "ready")},
            "blockers": ready.get("blockers", [])[:5], "stage": c.stage, "stage_label": STAGE_LABELS[c.stage], "stage_index": STAGES.index(c.stage),
            "stages": [{"code": s, "label": STAGE_LABELS[s]} for s in STAGES], "target_cutover_date": c.target_cutover_date, "route": c.route,
            "what_changes": changes, "planned_note": c.planned_note,
            "downloads": [{"kind": k, **v} for k, v in DOWNLOADS.items()],
            "api_clients": [{"client_id": a.client_id, "name": a.name, "status": a.status} for a in clients],
            "connections": [svc.installation_public(a) for a in agents], "recent_self_tests": my_runs}


DOWNLOADS = {
    "agent": {"label": "TreasuryHub agent for Windows and Linux", "for": "Watches the folder your ERP already writes to and sends each file. "
              "Best if you drop files into a folder today.", "folders": ["agent", "python"]},
    "python": {"label": "Python SDK (treasuryhub-sdk)", "for": "For your developers: send files, check status and pull acknowledgements from code.",
               "folders": ["python"]},
    "cli": {"label": "Command line tool (thub)", "for": "For scripts and scheduled jobs: thub send, thub status, thub acks pull.", "folders": ["cli", "python"]},
    "typescript": {"label": "TypeScript SDK (@treasuryhub/sdk)", "for": "For Node.js integrations.", "folders": ["typescript"]},
    "widget": {"label": "Upload widget for your intranet", "for": "Lets staff upload payment files from your own intranet page.", "folders": ["widget"]},
}
MODES_HELP = {"dual_send": "Sends each file to TreasuryHub in shadow and still to your current platform. Nothing changes for your payments.",
              "shadow_only": "Sends only to TreasuryHub in shadow, for testing on a copy of the folder.",
              "direct": "Sends only to TreasuryHub. Use this after the switch-over date."}


def _journey(c: MigrationCase, clients, agents, runs: list[dict], ready: dict) -> list[dict]:
    at = STAGES.index(c.stage)
    tested = [r for r in runs if r["source"] in ("api", "agent", "sdk") or r["verdict"] in ("match", "explained")]
    dual = any(a.mode in ("dual_send", "shadow_only") for a in agents)
    steps = [
        ("credentials", "Get your API credentials", "Your administrator creates an API client under My Settings, API clients and devices. "
         "Keep the secret in a file on the computer that will send files.", bool(clients), "/settings/devices", "Open API clients"),
        ("install", "Install the agent or an SDK", "Download the agent below, unzip it next to your ERP export folder, and start it with the "
         "configuration file this page builds for you.", bool(agents), None, None),
        ("test", "Test a sample file", "Send one real file from your ERP below. TreasuryHub reads and checks it exactly as it will after the "
         "switch, and sends nothing to the processors.", bool(tested), None, None),
        ("side_by_side", "Run side by side", f"Set the agent to dual_send. Each file goes to your current platform as usual and to TreasuryHub "
         f"in shadow, where the two results are compared. {ready.get('needed', 10)} files in a row must match.", dual or at >= STAGES.index("shadow_running"),
         None, None),
        ("parity", "Reach parity", f"Your bank checks every difference. {ready.get('streak', 0)} of {ready.get('needed', 10)} files in a row match so far.",
         at >= STAGES.index("parity_reached"), None, None),
        ("switch", "Switch over", "On the agreed date your bank switches you to TreasuryHub. The agent changes to direct mode by itself "
         "if you allowed remote configuration; otherwise change mode to direct and restart it.", at >= STAGES.index("live"), None, None),
        ("decommission", "Retire the old connection", "After a quiet period your bank closes the old platform. Remove the legacy folder from "
         "the agent configuration.", at >= STAGES.index("legacy_decommissioned"), None, None),
    ]
    # a later step being done means the earlier ones were (an agent cannot connect without credentials)
    flags = [st[3] for st in steps]
    for i in range(len(flags) - 2, -1, -1):
        flags[i] = flags[i] or flags[i + 1]
    steps = [(*st[:3], flags[i], *st[4:]) for i, st in enumerate(steps)]
    out, current = [], None
    for code, title, how, done, link, link_label in steps:
        if not done and current is None:
            current = code
        out.append({"code": code, "title": title, "how": how, "done": done, "current": code == current, "link": link, "link_label": link_label})
    return out


def _zip_sdk(kind: str, extra: dict[str, str]) -> bytes:
    import io
    import pathlib
    import zipfile
    root = pathlib.Path(__file__).resolve().parents[4] / "sdk"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for folder in DOWNLOADS[kind]["folders"]:
            base = root / folder
            for f in sorted(base.rglob("*")):
                if f.is_file() and "__pycache__" not in f.parts and "node_modules" not in f.parts and not f.name.endswith((".pyc", ".log")) \
                        and ".egg-info" not in str(f) and f.name != "secret.txt":
                    z.write(f, f"treasuryhub-{kind}/{folder}/{f.relative_to(base).as_posix()}")
        for name, text in extra.items():
            z.writestr(f"treasuryhub-{kind}/{name}", text)
    return buf.getvalue()


INSTALL_TXT = {
    "agent": """TreasuryHub agent: install in five steps

1. Install Python 3.10 or later.
2. In this folder run:
     pip install ./python ./agent
3. Save your API client secret in secret.txt next to agent.yaml (one line, nothing else).
   Never email the secret or put it in the YAML file.
4. Check agent.yaml: the watch folder is where your ERP writes payment files today,
   and legacy.folder is where your current platform picks them up.
5. Try one pass, then run it as a service:
     treasuryhub-agent --config agent.yaml --once
     treasuryhub-agent --config agent.yaml

Windows service: use the Task Scheduler (At startup, run treasuryhub-agent --config C:\\path\\agent.yaml)
or NSSM. Linux: a systemd unit with ExecStart=treasuryhub-agent --config /etc/treasuryhub/agent.yaml.

Modes
  dual_send    file goes to your current platform as usual and to TreasuryHub in shadow (start here)
  shadow_only  only to TreasuryHub in shadow, for testing on a copy of the folder
  direct       only to TreasuryHub, after the switch-over date

The agent reports its version and mode to TreasuryHub every few minutes; you can see it on the
Moving to TreasuryHub page under Your connections.
""",
    "python": """TreasuryHub Python SDK

  pip install ./python

  from treasuryhub_sdk import TreasuryHub
  client = TreasuryHub("https://th.example.test", "th_...", open("secret.txt").read().strip())
  upload = client.files.upload("AP_20261204.csv", expected_count=412, expected_total="1250000.00")
  print(upload.wait(until="validated"))
  print(client.payments.status(end_to_end_id="INV-2291"))
  for ack in client.acks.list():
      print(ack)

See the guide "Moving to TreasuryHub" in TreasuryHub (Guides in the menu) for every call.
""",
    "cli": """thub command line tool

  pip install ./python ./cli
  thub login --base-url https://th.example.test --client-id th_xxx --secret-file secret.txt
  thub send AP_20261204.csv --wait      exit code 2 when rows were rejected
  thub status PMT-000123
  thub acks pull --to ./acks --naming "{processor}_{filename}"
""",
    "typescript": "TreasuryHub TypeScript SDK\n\n  npm install ./typescript\n\nSee typescript/README.md.\n",
    "widget": "TreasuryHub upload widget\n\nCopy widget/ to your intranet and follow widget/README.md. It needs an API client with upload rights.\n",
}


def _agent_yaml(base_url: str, client_id: str, host: str, mode: str, folder: str, pattern: str, legacy: str, acks: str, remote: bool) -> str:
    cfg = {"base_url": base_url, "client_id": client_id, "secret_file": "./secret.txt", "host_label": host, "mode": mode,
           "remote_config_allowed": remote, "pgp": False, "watch": [{"folder": folder, "pattern": pattern}],
           "acks": {"to": acks, "naming": "{processor}_{filename}"}, "interval_seconds": 10}
    if mode == "dual_send":
        cfg["legacy"] = {"folder": legacy}
    head = (f"# TreasuryHub agent configuration, generated {date.today().isoformat()}\n"
            f"# Mode {mode}: {MODES_HELP[mode]}\n# The secret goes in secret.txt next to this file, never here.\n")
    return head + yaml.safe_dump(cfg, sort_keys=False)


class AgentConfigIn(BaseModel):
    host_label: str = "ERP-SERVER-01"
    mode: str = "dual_send"
    watch_folder: str = "C:/ERP/export"
    pattern: str = "*.csv"
    legacy_folder: str = "C:/ERP/legacy_pickup"
    acks_folder: str = "C:/ERP/acks"
    remote_config_allowed: bool = True
    client_id: str | None = None


def _base_url(request) -> str:
    return str(request.base_url).rstrip("/")


@moving.post("/agent-config")
async def agent_config(body: AgentConfigIn, request: Request,
                       principal: Principal = Depends(require_any("settings.sdk.manage", "settings.api.manage", "ip.file.upload")),
                       session: AsyncSession = Depends(get_session)):
    """A ready agent.yaml for this company: its API client, this server, and the folders the customer names."""
    from app.platform.models import ApiClient
    if body.mode not in MODES_HELP:
        raise ValidationFailed(f"Mode must be one of {', '.join(MODES_HELP)}.")
    for f in ("host_label", "watch_folder", "pattern", "legacy_folder", "acks_folder"):
        v = getattr(body, f)
        if not v or len(v) > 200 or any(ch in v for ch in "\n\r"):
            raise ValidationFailed(f"{f.replace('_', ' ').capitalize()} is required, on one line, up to 200 characters.")
    clients = (await session.execute(select(ApiClient).where(ApiClient.company_id == principal.company_id, ApiClient.status == "active"))).scalars().all()
    cid = body.client_id if body.client_id in {c.client_id for c in clients} else (clients[0].client_id if clients else "replace-with-your-client-id")
    text = _agent_yaml(_base_url(request), cid, body.host_label, body.mode, body.watch_folder, body.pattern, body.legacy_folder, body.acks_folder,
                       body.remote_config_allowed)
    return {"yaml": text, "client_id": cid, "has_client": bool(clients), "mode_help": MODES_HELP[body.mode]}


@moving.get("/downloads/{kind}")
async def download(kind: str, request: Request,
                   principal: Principal = Depends(require_any("settings.sdk.manage", "settings.api.manage", "ip.file.upload", "ip.file.view",
                                                              "admin.company.view")),
                   session: AsyncSession = Depends(get_session)):
    if kind not in DOWNLOADS:
        raise NotFound("No such download.")
    extra = {"INSTALL.txt": INSTALL_TXT[kind]}
    if kind == "agent":
        from app.platform.models import ApiClient
        cl = (await session.execute(select(ApiClient).where(ApiClient.company_id == principal.company_id, ApiClient.status == "active"))).scalars().first()
        extra["agent.yaml"] = _agent_yaml(_base_url(request), cl.client_id if cl else "replace-with-your-client-id", "ERP-SERVER-01", "dual_send",
                                          "./watch", "*.csv", "./legacy_drop", "./acks", True)
    data = _zip_sdk(kind, extra)
    await audit.record(session, "transition.sdk.download", company_id=principal.company_id, summary=f"Downloaded {DOWNLOADS[kind]['label']}")
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="treasuryhub-{kind}.zip"'})


@moving.get("/sample")
async def sample(principal: Principal = Depends(require_any("settings.sdk.manage", "ip.file.upload", "ip.file.view")),
                 session: AsyncSession = Depends(get_session)):
    """A synthetic file in the customer's legacy layout (their first example pair input) to try the self-test with."""
    c = await _my_case(session, principal)
    if c is None:
        raise Conflict("Your company is not in transition.")
    pair = (await session.execute(select(ExamplePair).where(ExamplePair.migration_case_id == c.id).order_by(ExamplePair.created_at))).scalars().first()
    if pair is None:
        raise NotFound("Your bank has not loaded an example file yet.")
    f = await session.get(StoredFile, pair.input_file_id)
    return Response(read_file(f), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{f.original_name}"'})


@moving.post("/self-test")
async def self_test(file: UploadFile = File(...), principal: Principal = Depends(require_any("settings.sdk.manage", "ip.file.upload")),
                    session: AsyncSession = Depends(get_session)):
    """Sends a sample file in shadow and shows the result. Nothing is sent to processors."""
    c = await _my_case(session, principal)
    if c is None:
        raise Conflict("Your company is not in transition.")
    r = await svc.shadow_run(session, c, input_name=file.filename or "selftest.csv", data=await file.read(), source="api", actor_id=principal.id)
    stats = (r.diff_json or {}).get("stats") or {}
    return {"run_id": r.id, "verdict": r.verdict, "error": r.error, "accepted": stats.get("accepted"), "rejected": stats.get("rejected"),
            "issues": stats.get("issues", []), "parity_score": r.parity_score,
            "message": r.error or f"{stats.get('accepted', 0)} records read. Nothing was sent; this was a shadow test."}


# ---------------------------------------------------------------- SDK, CLI and agent (spec 12.2, 12.3)
class HeartbeatIn(BaseModel):
    sdk_kind: str
    version: str
    host_label: str
    mode: str = "direct"
    remote_config_allowed: bool = False
    folders: dict | None = None
    files_sent: int | None = None


@sdk.post("/heartbeat")
async def heartbeat(body: HeartbeatIn, principal: Principal = Depends(require_any("ip.file.upload", "settings.sdk.manage")),
                    session: AsyncSession = Depends(get_session)):
    inst = await svc.heartbeat(session, company_id=principal.company_id, client_id=principal.user.login_id,
                               sdk_kind=body.sdk_kind, version=body.version, host_label=body.host_label, mode=body.mode,
                               remote_config_allowed=body.remote_config_allowed, folders=body.folders, files_sent=body.files_sent)
    return {"installation_id": inst.id, "desired_mode": inst.desired_mode, "server_time": svc.utcnow().isoformat()}


@sdk.post("/shadow")
async def sdk_shadow(file: UploadFile = File(...), source: str = Form("agent"), principal: Principal = Depends(require("ip.file.upload")),
                     session: AsyncSession = Depends(get_session)):
    """dual_send and shadow_only agents post a copy here; it is processed in shadow and never sent."""
    c = await _my_case(session, principal)
    if c is None:
        raise Conflict("Your company is not in transition, so there is nothing to compare against. Use direct mode.")
    if c.route == "live":
        raise Conflict("Your company is live on TreasuryHub. Switch the agent to direct mode.")
    r = await svc.shadow_run(session, c, input_name=file.filename or "file", data=await file.read(), source=source if source in ("agent", "api", "sftp") else "agent",
                             actor_id=principal.id)
    return {"shadow_run_id": r.id, "verdict": r.verdict, "message": "Received for comparison. Nothing was sent."}


@sdk.get("/route")
async def my_route(principal: Principal = Depends(require_any("ip.file.upload", "settings.sdk.manage")), session: AsyncSession = Depends(get_session)):
    c = await _my_case(session, principal)
    return {"route": c.route if c else "live", "in_transition": c is not None}


async def _profile_by_ref(session: AsyncSession, principal: Principal, ref: str) -> MappingProfile:
    from sqlalchemy import or_
    q = select(MappingProfile).where((MappingProfile.id == ref) | (MappingProfile.name == ref))
    if principal.realm == "client":  # own profiles first, then bank-wide ones (readable by every company)
        q = q.where(or_(MappingProfile.company_id == principal.company_id, MappingProfile.company_id.is_(None)))
    rows = (await session.execute(q)).scalars().all()
    p = next((r for r in rows if r.company_id), None) or (rows[0] if rows else None)
    if p is None:
        raise NotFound(f"No mapping profile called {ref!r}.")
    return p


@sdk.get("/mapping/{ref}.yaml")
async def mapping_pull(ref: str, principal: Principal = Depends(require("mapping.profile.view")), session: AsyncSession = Depends(get_session)):
    """Mapping as code: the profile's definition as YAML, same structure as definition_json."""
    p = await _profile_by_ref(session, principal, ref)
    vid = p.current_version_id or p.draft_version_id
    v = await session.get(MappingProfileVersion, vid)
    doc = {"profile": p.name, "version": v.version_no, "status": v.status, "definition": v.definition_json}
    return Response(yaml.safe_dump(doc, sort_keys=False, allow_unicode=True), media_type="application/yaml",
                    headers={"Content-Disposition": f'attachment; filename="{p.name}.yaml"'})


@sdk.post("/mapping/push")
async def mapping_push(file: UploadFile = File(...), principal: Principal = Depends(require("mapping.profile.edit")),
                       session: AsyncSession = Depends(get_session)):
    """Pushed profiles always arrive as drafts and go through the normal approval path."""
    try:
        doc = yaml.safe_load((await file.read()).decode("utf-8"))
        defn = ProfileDefinition.model_validate(doc["definition"])
        name = str(doc.get("profile") or "").strip()
    except Exception as e:  # noqa: BLE001
        raise ValidationFailed(f"That is not a mapping profile YAML file: {e}") from e
    if not name:
        raise ValidationFailed("The YAML needs a profile name.")
    q = select(MappingProfile).where(MappingProfile.name == name)
    q = q.where(MappingProfile.company_id == principal.company_id) if principal.realm == "client" else q
    p = (await session.execute(q)).scalars().first()
    if p is None:
        p = MappingProfile(company_id=principal.company_id if principal.realm == "client" else None, name=name, source_kind=defn.source.kind,
                           target_format=defn.target, status="draft", description="Pushed as code")
        session.add(p)
        await session.flush()
    elif p.target_format != defn.target:
        raise ValidationFailed("The target format cannot change. Use a new profile name.")
    v = await session.get(MappingProfileVersion, p.draft_version_id) if p.draft_version_id else None
    if v is not None and v.status == "pending_approval":
        raise Conflict("A version of this profile is waiting for approval.")
    if v is None or v.status != "draft":
        last = (await session.execute(select(MappingProfileVersion).where(MappingProfileVersion.profile_id == p.id)
                                      .order_by(MappingProfileVersion.version_no.desc()))).scalars().first()
        v = MappingProfileVersion(profile_id=p.id, version_no=(last.version_no + 1) if last else 1, definition_json={}, status="draft")
        session.add(v)
        await session.flush()
        p.draft_version_id = v.id
    v.definition_json = defn.model_dump(mode="json")
    v.canvas_json = None
    v.change_note = f"Pushed as code from {file.filename}"
    await audit.record(session, "mapping.profile.push", entity_type="mapping_profile", entity_id=p.id, company_id=p.company_id,
                       summary=f"Draft version {v.version_no} of {p.name} pushed as code", link=f"/mapping/profiles/{p.id}")
    return {"profile_id": p.id, "version_id": v.id, "version_no": v.version_no,
            "message": f"Draft version {v.version_no} saved. Publish it through the normal approval path."}


# ---------------------------------------------------------------- SDK convenience endpoints (spec 12.2)
@sdk.get("/bank-key")
async def bank_key(principal: Principal = Depends(require_any("ip.file.upload", "settings.sdk.manage")), session: AsyncSession = Depends(get_session)):
    from app.modules.channels.router import _bank_public_key
    return await _bank_public_key(session)


@sdk.post("/files/upload")
async def sdk_upload(file: UploadFile = File(...), mailbox: str = Form("integrated-payables"), sha512: str | None = Form(None),
                     expected_count: int | None = Form(None), expected_total: str | None = Form(None),
                     principal: Principal = Depends(require("ip.file.upload")), session: AsyncSession = Depends(get_session)):
    """Upload through the API channel: PGP is decrypted, the checksum verified, and the file mapped like any other channel."""
    import hashlib

    from app.modules.channels import service as ch
    from app.modules.channels.models import ChannelEndpoint
    from app.modules.mapping import engine
    from app.modules.payments.models import PaymentFile
    if mailbox != "integrated-payables":
        raise ValidationFailed("Upload to the integrated-payables mailbox.", field_errors=[{"field": "mailbox", "message": "Unknown mailbox."}])
    data = await file.read()
    if sha512 and hashlib.sha512(data).hexdigest() != sha512.lower():
        raise ValidationFailed("The file's checksum does not match. It may have been changed in transit; send it again.", code="checksum_mismatch")
    comp = await session.get(Company, principal.company_id)
    ep = (await session.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == comp.id, ChannelEndpoint.kind == "api"))).scalars().first()
    if ep is not None and ep.status != "active":
        raise Conflict("The API channel is disabled for your company.")
    res = await ch.intake_file(session, comp, "api", file.filename or "upload", data, ep)
    if res.get("outcome") == "accepted":
        pf = await session.get(PaymentFile, res["payment_file_id"])
        pf.expected_count = expected_count
        if expected_total:
            pf.expected_total = int(round(float(expected_total.replace(",", "")) * 100))
        await session.commit()
        await engine.spawn(ch.process_accepted(res))
    return res


@sdk.get("/files/{fid}")
async def sdk_file(fid: str, principal: Principal = Depends(require_any("ip.file.view", "ip.file.upload")), session: AsyncSession = Depends(get_session)):
    from app.modules.payments.models import PaymentFile
    pf = await session.get(PaymentFile, fid)
    if pf is None or pf.company_id != principal.company_id:
        raise NotFound("That file does not exist.")
    controls = []
    if pf.expected_count is not None and pf.status != "mapping" and pf.expected_count != pf.total_count:
        controls.append(f"Expected {pf.expected_count} records; the file holds {pf.total_count}.")
    if pf.expected_total is not None and pf.status != "mapping" and pf.expected_total != pf.total_amount:
        controls.append(f"Expected total {pf.expected_total / 100:,.2f}; accepted total is {pf.total_amount / 100:,.2f}.")
    validated = pf.status in ("review", "submitted")
    return {"id": pf.id, "file_name": pf.file_name, "status": pf.status, "validated": validated, "total_count": pf.total_count,
            "accepted_count": pf.accepted_count, "rejected_count": pf.rejected_count, "total_amount_minor": pf.total_amount,
            "control_breaks": controls}


@sdk.get("/payments/status")
async def sdk_payment_status(end_to_end_id: str | None = None, reference: str | None = None,
                             principal: Principal = Depends(require_any("ip.file.view", "ip.file.upload")), session: AsyncSession = Depends(get_session)):
    from app.modules.payments.models import Payment
    if not (end_to_end_id or reference):
        raise ValidationFailed("Give end_to_end_id or reference.")
    q = select(Payment).where(Payment.company_id == principal.company_id)
    q = q.where(Payment.end_to_end_id == end_to_end_id) if end_to_end_id else q.where(Payment.reference == reference)
    rows = (await session.execute(q.order_by(Payment.created_at.desc()))).scalars().all()
    if not rows:
        raise NotFound("No payment matches.")
    return {"items": [{"reference": p.reference, "end_to_end_id": p.end_to_end_id, "status": p.status, "ack_status": p.ack_status,
                       "value_date": p.value_date, "processor": getattr(p, "processor_code", None)} for p in rows]}


@sdk.post("/mapping/test")
async def sdk_mapping_test(profile: str = Form(...), file: UploadFile = File(...), principal: Principal = Depends(require("mapping.profile.view")),
                           session: AsyncSession = Depends(get_session)):
    """Dry run: returns issues and a preview; nothing is stored or sent."""
    from app.modules.mapping import engine
    p = await _profile_by_ref(session, principal, profile)
    v = await session.get(MappingProfileVersion, p.draft_version_id or p.current_version_id)
    defn = ProfileDefinition.model_validate(v.definition_json)
    ref = await engine.load_refdata(session, p.company_id)
    ectx = await engine.load_enrich_context(session, p.company_id, v.id, None)
    res = engine.process(await file.read(), defn, ref, ectx)
    if res.fatal:
        return {"ok": False, "fatal": res.fatal, "line": res.fatal_line}
    issues = [{"row": i.row, "field": i.field, "severity": i.severity, "message": i.message} for r in res.records for i in r.issues]
    issues += [{"row": i.row, "field": i.field, "severity": i.severity, "message": i.message} for i in res.file_issues]
    return {"ok": not any(i["severity"] == "error" for i in issues), "profile": p.name, "version": v.version_no, "rows": res.rows_read,
            "accepted": sum(1 for r in res.records if r.status != "rejected"), "rejected": sum(1 for r in res.records if r.status == "rejected"),
            "issues": issues[:200], "preview": [r.record for r in res.records[:10]]}


@sdk.get("/installations")
async def my_installations(principal: Principal = Depends(require_any("settings.sdk.manage", "settings.api.manage")),
                           session: AsyncSession = Depends(get_session)):
    """My Settings: SDK and agent installations with version and mode (spec 15)."""
    rows = (await session.execute(select(SdkInstallation).where(SdkInstallation.company_id == principal.company_id)
                                  .order_by(SdkInstallation.last_seen_at.desc()))).scalars().all()
    return {"items": [svc.installation_public(i) for i in rows]}


@router.get("/cases/{cid}/runs/{rid}/explain")
async def explain(cid: str, rid: str, field: str, principal: Principal = Depends(require("transition.view")), session: AsyncSession = Depends(get_session)):
    """Explain one grouped difference in plain words and point at the mapping node (AI when enabled, rules otherwise)."""
    from app.modules.ai.service import explain_parity
    c = await _case(session, cid)
    r = await session.get(ShadowRun, rid)
    if r is None or r.migration_case_id != cid:
        raise NotFound("That shadow run does not exist.")
    issue = next((i for i in (r.diff_json or {}).get("issues", []) if i["field"] == field), None)
    if issue is None:
        raise NotFound("That field has no difference in this run.")
    current = None
    if issue.get("canonical") and c.mapping_profile_id:
        p = await session.get(MappingProfile, c.mapping_profile_id)
        v = await session.get(MappingProfileVersion, p.draft_version_id or p.current_version_id)
        current = next((m.get("expr") for m in (v.definition_json or {}).get("field_mappings", []) if m.get("target") == issue["canonical"]), None)
    out = await explain_parity(issue, current)
    out["current_expr"] = current
    out["profile_id"] = c.mapping_profile_id
    return out
