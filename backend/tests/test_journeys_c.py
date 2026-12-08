"""API-level journeys: secure file transfer (v1 J04), operations (v1 J06), J11 personal settings, and the mapping studio form view (v1 J09)."""
from __future__ import annotations

import io
import re
from datetime import timedelta

from sqlalchemy import select, update

from app.core.db import sessionmaker, utcnow


async def _profile_id(name: str) -> str:
    from app.modules.mapping.models import MappingProfile
    async with sessionmaker()() as s:
        return (await s.execute(select(MappingProfile).where(MappingProfile.name == name))).scalars().first().id


async def _set_route_failure(target: str, fail: bool) -> None:
    from app.modules.mapping.models import DeliveryRoute
    async with sessionmaker()() as s:
        for r in (await s.execute(select(DeliveryRoute).where(DeliveryRoute.target_format == target))).scalars():
            r.config_json = {**(r.config_json or {}), "simulate_failure": fail}
        await s.commit()


async def _send(api, mailbox_id: str, name: str, data: bytes, **form) -> dict:
    res = await api.ok("post", "/api/sft/send", files=[("files", (name, io.BytesIO(data), "application/octet-stream"))],
                       data={"mailbox_id": mailbox_id, **{k: str(v).lower() if isinstance(v, bool) else v for k, v in form.items()}})
    return res["results"][0]


def _payroll_variant(src: bytes, n: int) -> bytes:
    """Same layout, different content (so it is not a duplicate): change one employee id."""
    return src.replace(b"E0005", f"E09{n:02d}".encode(), 1)


# ================================================================ J04
async def test_j04_secure_file_transfer(app, as_user, samples_dir):
    from app.platform.storage import EICAR
    from mockcore import core
    files = await as_user("acme.files")
    mbs = await files.ok("get", "/api/sft/mailboxes")
    ach_mb = next(m for m in mbs["mailboxes"] if m["name"] == "ACH Origination")
    payroll_pid = await _profile_id("Payroll fixed width (120)")
    # malware stub blocks EICAR
    res = await _send(files, ach_mb["id"], "payroll_bad.txt", EICAR + b"\n")
    assert res["outcome"] == "blocked" and "EICAR" in res["message"]
    # upload, mapping runs, review
    data = (samples_dir / "payroll_fixed_width.txt").read_bytes()
    res = await _send(files, ach_mb["id"], "payroll_fixed_width.txt", data, profile_id=payroll_pid)
    tid = res["transfer_id"]
    t = await files.ok("get", f"/api/sft/transfers/{tid}")
    assert t["run_status"] == "review", t
    assert t["run"]["stats"]["accepted"] == 5
    # duplicate warning on the same bytes
    dup = await _send(files, ach_mb["id"], "payroll_again.txt", data, profile_id=payroll_pid)
    assert dup.get("duplicate_of") and not dup.get("transfer_id")
    # confirm: delivered, receipt issued, acknowledged by the mock core
    conf = await files.ok("post", f"/api/sft/transfers/{tid}/confirm")
    assert conf["reference"]
    receipt = await files.get(f"/api/sft/transfers/{tid}/receipt")
    assert receipt.status_code == 200 and b"SHA-512" in receipt.content
    t = await files.ok("get", f"/api/sft/transfers/{tid}")
    assert t["status"] == "delivered", t["status"]
    await core.process_outbound(min_age_seconds=0, reject_rate=0, return_rate=0)
    t = await files.ok("get", f"/api/sft/transfers/{tid}")
    assert t["status"] == "acknowledged", t["status"]

    # failed delivery retries, then operations reprocesses
    await _set_route_failure("nacha", True)
    try:
        res = await _send(files, ach_mb["id"], "payroll_feb2.txt", _payroll_variant(data, 1), profile_id=payroll_pid)
        tid2, rid2 = res["transfer_id"], res["mapping_run_id"]
        await files.ok("post", f"/api/sft/transfers/{tid2}/confirm")
        from app.modules.mapping import engine
        from app.modules.mapping.models import DeliveryAttempt
        for _ in range(3):
            async with sessionmaker()() as s:
                await s.execute(update(DeliveryAttempt).where(DeliveryAttempt.run_id == rid2, DeliveryAttempt.status == "retrying")
                                .values(next_retry_at=utcnow() - timedelta(seconds=1)))
                await s.commit()
                await engine.retry_due_deliveries(s)
        t = await files.ok("get", f"/api/sft/transfers/{tid2}")
        assert t["status"] == "failed", t["status"]
        async with sessionmaker()() as s:
            n = len((await s.execute(select(DeliveryAttempt).where(DeliveryAttempt.run_id == rid2))).scalars().all())
        assert n == 3, "three attempts with backoff"
    finally:
        await _set_route_failure("nacha", False)
    ops = await as_user("ops1")
    loads = await ops.ok("get", "/api/ops/file-loads?status=failed")
    assert any(r["id"] == rid2 for r in loads["items"])
    r = await ops.post(f"/api/mapping/runs/{rid2}/rerun", json={})
    assert r.status_code == 422, "bank users must give a reason"
    new = await ops.ok("post", f"/api/mapping/runs/{rid2}/rerun", json={"reason": "Middleware folder restored"})
    run = await ops.ok("get", f"/api/mapping/runs/{new['run_id']}")
    assert run["status"] == "completed", run["status"]

    # receive a bank file in an outbound mailbox and download it
    from app.modules.sft import service as sft_svc
    from app.platform import storage
    from app.platform.models import User
    async with sessionmaker()() as s:
        u = (await s.execute(select(User).where(User.login_id == "acme.files"))).scalars().first()
        f = await storage.store_bytes(s, b"Synthetic statement for February 2027\n", "statement_2027_02.txt", owner_scope=f"company:{u.company_id}",
                                      company_id=u.company_id, kind="output")
        await sft_svc.deliver_to_client(s, u.company_id, f, "Statements", "Monthly statement")
        await s.commit()
    out = await files.ok("get", "/api/sft/transfers?direction=outbound")
    st = next(i for i in out["items"] if i["file_name"] == "statement_2027_02.txt")
    dl = await files.post(f"/api/sft/transfers/{st['id']}/download")
    assert dl.status_code == 200 and dl.content.startswith(b"Synthetic statement")
    st = await files.ok("get", f"/api/sft/transfers/{st['id']}")
    assert st["status"] == "downloaded"


# ================================================================ J06
async def test_j06_operations(app, as_user, samples_dir):
    files = await as_user("acme.files")
    mbs = await files.ok("get", "/api/sft/mailboxes")
    ach_mb = next(m for m in mbs["mailboxes"] if m["name"] == "ACH Origination")
    # a payroll file whose trailer total is wrong fails under reject_file
    data = (samples_dir / "payroll_fixed_width.txt").read_bytes()
    lines = data.decode().splitlines()
    lines[-1] = lines[-1][:7] + "000000001167701" + lines[-1][22:]
    bad = ("\n".join(lines) + "\n").encode()
    res = await _send(files, ach_mb["id"], "payroll_trailer_bad.txt", bad, profile_id=await _profile_id("Payroll fixed width (120)"))
    rid = res["mapping_run_id"]
    ops = await as_user("ops1")
    loads = await ops.ok("get", "/api/ops/file-loads?status=failed")
    row = next(r for r in loads["items"] if r["id"] == rid)
    issues = await ops.ok("get", f"/api/mapping/runs/{rid}/issues")
    assert any("control" in (i.get("rule") or "") for i in issues["items"]), issues
    # fix the profile: a new version that trusts the record count only (bank admin edits, second admin approves)
    ba, ba2 = await as_user("bankadmin1"), await as_user("bankadmin2")
    pid = await _profile_id("Payroll fixed width (120)")
    prof = await ba.ok("get", f"/api/mapping/profiles/{pid}")
    defn = prof["current"]["definition"] if "current" in prof else prof["versions"][0]["definition"]
    defn["control_totals"] = {"expect_count_from": defn["control_totals"]["expect_count_from"], "amount_is_major_units": False}
    upd = await ba.ok("put", f"/api/mapping/profiles/{pid}", json={"definition": defn, "change_note": "Trailer amount is unreliable"})
    pub = await ba.ok("post", f"/api/mapping/profiles/{pid}/publish", json={"change_note": "Count-only control"})
    await ba2.ok("post", f"/api/approvals/{pub['request_id']}/decide", json={"decision": "approve"})
    new = await ops.ok("post", f"/api/mapping/runs/{rid}/rerun", json={"version_id": upd["version_id"], "reason": "Client trailer amount is wrong"})
    run = await ops.ok("get", f"/api/mapping/runs/{new['run_id']}")
    assert run["status"] in ("completed", "review"), run["status"]
    # related audit trail by correlation id
    corr = row.get("correlation_id")
    trail = await ops.ok("get", f"/api/ops/audit?correlation_id={corr}")
    assert trail["total"] >= 1 and all(e["correlation_id"] == corr for e in trail["items"])
    # run a scheduled job manually, reason required
    r = await ops.post("/api/ops/jobs/audit.verify/run", json={"reason": ""})
    assert r.status_code == 422
    job = await ops.ok("post", "/api/ops/jobs/audit.verify/run", json={"reason": "Daily check after reprocessing"})
    assert job["status"] in ("success", "succeeded", "ok", "completed"), job


# ================================================================ J08
async def test_j11_personal_settings(app, as_user):
    from mockcore import core
    rep = await as_user("acme.reporter")
    prof = await rep.ok("get", "/api/settings/profile")
    body = {"first_name": prof["first_name"], "last_name": "Shaw-Lee", "email": prof["email"], "phone": prof.get("phone") or "",
            "phone_ext": "", "sms_opt_in": False}
    res = await rep.ok("put", "/api/settings/profile", json=body)
    assert res["last_name"] == "Shaw-Lee" and not res["needs_verification"]
    assert (await rep.ok("get", "/api/settings/profile"))["last_name"] == "Shaw-Lee", "save persists"
    # email change requires verification
    res = await rep.ok("put", "/api/settings/profile", json={**body, "email": "riley.new@example.com"})
    assert res["needs_verification"] == ["email"]
    assert (await rep.ok("get", "/api/settings/profile"))["email"] == prof["email"], "not changed until verified"
    mail = await rep.ok("get", "/api/dev/mail?to=riley.new@example.com")
    code = re.search(r"code is (\d{6})", mail[0]["body"]).group(1)
    r = await rep.post("/api/settings/profile/verify", json={"field": "email", "code": "000000" if code != "000000" else "111111"})
    assert r.status_code == 422
    await rep.ok("post", "/api/settings/profile/verify", json={"field": "email", "code": code})
    assert (await rep.ok("get", "/api/settings/profile"))["email"] == "riley.new@example.com"
    # subscribe to a balance alert and receive it after the next BAI2 load
    accts = await rep.ok("get", "/api/reporting/accounts")
    items = accts["accounts"]
    acct = items[0]["id"]
    await rep.ok("post", "/api/settings/subscriptions", json={"alert_code": "balance_below", "channels": ["in_app"], "account_id": acct,
                                                              "threshold_minor": 10 ** 15})
    await core.generate_bai(ingest=True, seed=11)
    from app.platform import notifications
    async with sessionmaker()() as s:
        if hasattr(notifications, "deliver_pending"):
            await notifications.deliver_pending(s)
            await s.commit()
    notes = await rep.ok("get", "/api/notifications?kind=alert")
    rows = notes["items"] if isinstance(notes, dict) else notes
    assert any("below" in (n["title"] + n["body"]).lower() for n in rows), rows


# ================================================================ mapping studio, form view (v1 J09; the v2 J09 canvas journey is test_journey_j09.py)
async def test_mapping_studio_form_view(app, as_user, samples_dir):
    ba, ba2 = await as_user("bankadmin1"), await as_user("bankadmin2")
    data = (samples_dir / "ap_vendor_payments.csv").read_bytes()
    sn = await ba.ok("post", "/api/mapping/sniff", files={"file": ("ap_vendor_payments.csv", io.BytesIO(data), "text/csv")})
    assert "Vendor Name" in sn["headers"]
    sug = await ba.ok("post", "/api/mapping/suggest", json={"target": "canonical_payment", "headers": sn["headers"], "columns": sn["columns"],
                                                            "rows": [r["values"] for r in sn["rows"]], "use_ai": True})
    assert sug["ai_used"] is False, "no API key: rules only"
    by_target = {s["target"]: s for s in sug["suggestions"]}
    assert "amount_minor" in by_target and "creditor.name" in by_target
    # a lookup table for method codes
    await ba.ok("post", "/api/mapping/lookups", json={"name": "ap_methods", "rows": [{"key": "ACH", "value": "ach"}, {"key": "CHK", "value": "check"}],
                                                      "bank_wide": True})
    maps = [{"target": s["target"], "expr": s["expr"]} for s in sug["suggestions"] if s["target"] not in ("payment_type", "debtor_account_ref")]
    maps += [{"target": "payment_type", "expr": "lookup('ap_methods', upper(trim(col('Method'))), default='ach')"},
             {"target": "debtor_account_ref", "const": "Operating"}]
    defn = {"source": sn["source"], "target": "canonical_payment", "field_mappings": maps,
            "validations": [{"rule": "required", "fields": ["creditor.name", "amount_minor"]}], "error_policy": "reject_rows"}
    created = await ba.ok("post", "/api/mapping/profiles", json={"name": "AP studio test", "definition": defn, "sample_file_id": sn["sample_file_id"],
                                                                 "bank_wide": True})
    pid, v1 = created["id"], created["version_id"]
    # test run on the sample
    tr = await ba.ok("post", f"/api/mapping/profiles/{pid}/test", json={})
    run = await ba.ok("get", f"/api/mapping/runs/{tr['run_id']}")
    assert run["stats"]["records_out"] == 6, run
    # publish needs a second person
    pub = await ba.ok("post", f"/api/mapping/profiles/{pid}/publish", json={"change_note": "First version"})
    assert pub["status"] == "pending_approval"
    r = await ba.post(f"/api/approvals/{pub['request_id']}/decide", json={"decision": "approve"})
    assert r.status_code in (403, 409), "maker cannot approve their own publish"
    await ba2.ok("post", f"/api/approvals/{pub['request_id']}/decide", json={"decision": "approve"})
    p = await ba.ok("get", f"/api/mapping/profiles/{pid}")
    assert p["status"] == "published"
    # edit to a new version; the diff shows the change
    defn2 = {**defn, "field_mappings": [m if m["target"] != "debtor_account_ref" else {"target": "debtor_account_ref", "const": "Payroll"} for m in maps]}
    upd = await ba.ok("put", f"/api/mapping/profiles/{pid}", json={"definition": defn2, "change_note": "Pay from payroll"})
    assert upd["version_no"] == 2
    d = await ba.ok("get", f"/api/mapping/profiles/{pid}/diff?a={v1}&b={upd['version_id']}")
    ch = next(c for c in d["changes"] if c["field"] == "debtor_account_ref")
    assert "Operating" in ch["before"] and "Payroll" in ch["after"]
