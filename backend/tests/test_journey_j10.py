"""J10 customer transition (spec 22): create a migration case, import the legacy profile, infer the mapping from legacy_pairs/,
connect an agent in dual_send, run 10 shadow files, see the deliberate quirk in the diff, fix it on the canvas, reach parity,
cut over with dual approval, roll back, cut over again."""
from __future__ import annotations

import io

from sqlalchemy import select

from app.core.db import sessionmaker


async def _acme_id() -> str:
    from app.platform.models import Company
    async with sessionmaker()() as s:
        return (await s.execute(select(Company).where(Company.company_code == "ACME"))).scalars().first().id


def _f(name: str, data: bytes):
    return (name, io.BytesIO(data), "application/octet-stream")


async def _decide(user, case_id: str, decision: str = "approve"):
    q = await user.ok("get", "/api/approvals?page_size=50")
    req = next(i for i in q["items"] if i["entity_id"] == case_id)
    return await user.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": decision})


async def test_j10_customer_transition(app, as_user, samples_dir):
    from app.seed.legacy import shadow_files
    impl = await as_user("impl1")
    acme = await _acme_id()

    # 1. migration case
    case = await impl.ok("post", "/api/transition/cases", json={"company_id": acme, "legacy_customer_ref": "LGCY-ACME-01", "wave": "Wave 1"})
    cid = case["id"]
    dup = await impl.post("/api/transition/cases", json={"company_id": acme, "legacy_customer_ref": "X"})
    assert dup.status_code == 409

    # 2. import the legacy profile export: one rule cannot be translated and lands on the canvas as needs review
    lp = samples_dir / "legacy_pairs"
    imp = await impl.ok("post", f"/api/transition/cases/{cid}/import-profile",
                        files={"file": _f("legacy_profile_export.csv", (lp / "legacy_profile_export.csv").read_bytes())})
    assert imp["importer"] == "csv_fieldmap"
    assert len(imp["untranslated"]) == 1 and "SUBSTRING" in imp["untranslated"][0]["rule"]
    canvas = await impl.ok("get", f"/api/mapping/profiles/{imp['profile_id']}/versions/{imp['version_id']}/canvas")
    assert any(n["data"].get("needs_review") for n in canvas["canvas"]["nodes"])

    # 3. infer from the five example pairs; the payee name is explained on 29 of 30 records (the '&' quirk)
    for csv_path in sorted(lp.glob("AP_*.csv")):
        out = csv_path.with_name(csv_path.stem + ".legacy.ach")
        await impl.ok("post", f"/api/transition/cases/{cid}/pairs",
                      files={"input_file": _f(csv_path.name, csv_path.read_bytes()), "output_file": _f(out.name, out.read_bytes())})
    inf = await impl.ok("post", f"/api/transition/cases/{cid}/infer", json={"save": True})
    by = {f["target"]: f for f in inf["fields"]}
    assert by["amount_minor"]["confidence"] == 100 and by["requested_date"]["confidence"] == 100
    assert by["ach.transaction_code"]["kind"] == "lookup"
    assert 90 < by["creditor.name"]["confidence"] < 100 and by["creditor.name"]["proven_on"] == 29
    assert "AND" in by["creditor.name"]["failing"][0]["expected"]
    assert inf["unexplained"] == []

    # 4. the customer's agent connects in dual_send and allows remote config
    it = await as_user("acme.it")
    hb = await it.ok("post", "/api/sdk/heartbeat", json={"sdk_kind": "agent", "version": "1.0.0", "host_label": "ACME-ERP-01", "mode": "dual_send",
                                                         "remote_config_allowed": True, "folders": {"watch": "C:/erp/out"}})
    assert hb["desired_mode"] is None
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["stage"] == "connected" and detail["connections"][0]["mode"] == "dual_send"

    # 5. ten shadow files through the agent; the bank drops the legacy outputs
    files = shadow_files(10)
    for name, inp, legacy in files:
        r = await it.ok("post", "/api/sdk/shadow", files={"file": _f(f"{name}.csv", inp)}, data={"source": "agent"})
        assert r["verdict"] == "waiting"
        m = await impl.ok("post", f"/api/transition/cases/{cid}/artifacts", data={"kind": "legacy_output"},
                          files={"file": _f(f"{name}.legacy.ach", legacy)})
        assert m["matched"] is True
    # nothing was sent downstream: no outbound files exist for shadow work
    from app.modules.payables.models import OutboundFile
    from app.modules.payments.models import PaymentFile
    async with sessionmaker()() as s:
        assert (await s.execute(select(OutboundFile))).scalars().first() is None
        assert len((await s.execute(select(PaymentFile).where(PaymentFile.shadow.is_(True)))).scalars().all()) == 10

    # 6. the quirk shows as one grouped difference on the payee name
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["stage"] == "shadow_running" and detail["route"] == "shadow"
    assert not detail["readiness"]["ready"]
    diffs = detail["open_differences"]
    assert [d["field"] for d in diffs] == ["entry.name"] and diffs[0]["canonical"] == "creditor.name"
    bad = next(r for r in detail["runs"] if r["verdict"] == "mismatch")
    run = await impl.ok("get", f"/api/transition/cases/{cid}/runs/{bad['id']}")
    issue = run["diff"]["issues"][0]
    assert issue["differ"] == 1 and "AND" in issue["examples"][0]["legacy"] and "&" in issue["examples"][0]["new"]
    assert run["diff"]["hard"]["credit_total"]["ok"] is True
    # accepted differences (creation date, trace numbers) are listed separately, not scored
    assert {"header.file_creation_date", "entry.trace"} <= {i["field"] for i in run["diff"]["ignored"]}
    # amounts cannot be ignored
    r = await impl.post(f"/api/transition/cases/{cid}/rules", json={"rule": "ignore_field", "field": "entry.amount", "reason": "not allowed"})
    assert r.status_code == 422

    # 7. fix it on the canvas (edit the draft definition) and re-run
    pid = detail["profile"]["id"]
    prof = await impl.ok("get", f"/api/mapping/profiles/{pid}")
    draft = next(v for v in prof["versions"] if v["id"] == detail["profile"]["draft_version_id"])
    defn = draft["definition"]
    ex = await impl.ok("get", f"/api/transition/cases/{cid}/runs/{bad['id']}/explain?field=entry.name")
    assert ex["source"] == "rules" and ex["kind"] == "replace" and ex["node"] == "creditor.name"
    assert ex["suggested_expr"] == "replace(upper(trim(col('PayeeName'))), '&', 'AND')"
    for m in defn["field_mappings"]:
        if m["target"] == "creditor.name":
            m["expr"] = ex["suggested_expr"]
    await impl.ok("put", f"/api/mapping/profiles/{pid}", json={"definition": defn, "change_note": "Legacy writes & as AND"})
    rr = await impl.ok("post", f"/api/transition/cases/{cid}/rerun-all")
    assert rr["readiness"]["ready"] and rr["readiness"]["streak"] == 10
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["stage"] == "parity_reached" and detail["open_differences"] == []

    # 8. cutover needs a published profile, then dual approval
    r = await impl.post(f"/api/transition/cases/{cid}/cutover", json={"reason": "Parity reached over ten files"})
    assert r.status_code == 409 and "Publish" in r.json()["error"]["message"]
    await impl.ok("post", f"/api/mapping/profiles/{pid}/publish", json={"change_note": "Transition profile"})
    pub_approver = await as_user("acme.approver")
    q = await pub_approver.ok("get", "/api/approvals?page_size=50")
    preq = next(i for i in q["items"] if i["action_type"] == "mapping.publish")
    await pub_approver.ok("post", f"/api/approvals/{preq['id']}/decide", json={"decision": "approve"})

    co = await impl.ok("post", f"/api/transition/cases/{cid}/cutover", json={"reason": "Parity reached over ten files"})
    assert co["request_id"]
    again = await impl.post(f"/api/transition/cases/{cid}/cutover", json={"reason": "twice"})
    assert again.status_code == 409
    impl2 = await as_user("impl2")
    q = await impl2.get("/api/approvals?page_size=50")
    assert all(i["entity_id"] != cid for i in q.json().get("items", []))  # implementation specialists cannot approve
    approver = await as_user("bankadmin1")
    await _decide(approver, cid)
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["stage"] == "live" and detail["route"] == "live" and detail["rollback_until"]
    assert detail["rollback_route"]["route"] == "legacy"
    hb = await it.ok("post", "/api/sdk/heartbeat", json={"sdk_kind": "agent", "version": "1.0.0", "host_label": "ACME-ERP-01", "mode": "dual_send",
                                                         "remote_config_allowed": True})
    assert hb["desired_mode"] == "direct"
    await it.ok("post", "/api/sdk/heartbeat", json={"sdk_kind": "agent", "version": "1.0.0", "host_label": "ACME-ERP-01", "mode": "direct",
                                                    "remote_config_allowed": True})
    r = await it.post("/api/sdk/shadow", files={"file": _f("AP_20261201.csv", files[0][1])})
    assert r.status_code == 409  # live customers send directly

    # 9. roll back (dual-controlled), then cut over again
    rb = await impl.ok("post", f"/api/transition/cases/{cid}/rollback", json={"reason": "Customer asked to pause over month end"})
    assert isinstance(rb["in_flight"], list)
    await _decide(approver, cid)
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["route"] == "shadow" and detail["stage"] == "shadow_running"
    hb = await it.ok("post", "/api/sdk/heartbeat", json={"sdk_kind": "agent", "version": "1.0.0", "host_label": "ACME-ERP-01", "mode": "direct",
                                                         "remote_config_allowed": True})
    assert hb["desired_mode"] == "dual_send"

    await impl.ok("post", f"/api/transition/cases/{cid}/cutover", json={"reason": "Month end done"})
    await _decide(await as_user("bankadmin2"), cid)
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    assert detail["route"] == "live" and detail["stage"] == "live"
    stages = [h["to"] for h in detail["stage_history"]]
    assert stages.count("live") == 2 and "parity_reached" in stages

    # customer view and the audit trail
    move = await (await as_user("acme.admin")).ok("get", "/api/moving")
    assert move["in_transition"] and move["stage"] == "live"
    steps = {j["code"]: j for j in move["journey"]}
    assert [j["code"] for j in move["journey"]] == ["credentials", "install", "test", "side_by_side", "parity", "switch", "decommission"]
    assert all(steps[k]["done"] for k in ("credentials", "install", "side_by_side", "parity", "switch")), {k: v["done"] for k, v in steps.items()}
    assert steps["decommission"]["current"] and not steps["decommission"]["done"]

    # the customer's IT team gets real packages and a ready agent configuration
    it = await as_user("acme.it")
    import zipfile
    r = await it.get("/api/moving/downloads/agent")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert "treasuryhub-agent/INSTALL.txt" in names and "treasuryhub-agent/agent.yaml" in names
    assert any(n.startswith("treasuryhub-agent/agent/treasuryhub_agent/") for n in names) and any(n.startswith("treasuryhub-agent/python/") for n in names)
    assert not any("__pycache__" in n or n.endswith("secret.txt") for n in names)
    assert (await it.get("/api/moving/downloads/nope")).status_code == 404
    cfg = await it.ok("post", "/api/moving/agent-config", json={"host_label": "ACME-ERP-01", "mode": "dual_send", "watch_folder": "D:/AP/out",
                                                                   "pattern": "AP_*.csv", "legacy_folder": "D:/AP/legacy", "acks_folder": "D:/AP/acks"})
    import yaml
    y = yaml.safe_load(cfg["yaml"])
    assert y["mode"] == "dual_send" and y["watch"][0]["folder"] == "D:/AP/out" and y["legacy"]["folder"] == "D:/AP/legacy"
    assert y["client_id"] == cfg["client_id"] and "secret" not in y and y["secret_file"] == "./secret.txt"
    direct = yaml.safe_load((await it.ok("post", "/api/moving/agent-config", json={"mode": "direct"}))["yaml"])
    assert "legacy" not in direct
    bad = await it.post("/api/moving/agent-config", json={"mode": "sideways"})
    assert bad.status_code == 422
    smp = await it.get("/api/moving/sample")
    assert smp.status_code == 200 and b"PayeeName" in smp.content
    from app.platform.models import AuditEvent as AuditLog
    async with sessionmaker()() as s:
        acts = set((await s.execute(select(AuditLog.action).where(AuditLog.action.like("transition.%")))).scalars().all())
    assert {"transition.case.create", "transition.infer", "transition.shadow.run", "transition.cutover", "transition.rollback"} <= acts


async def test_mapping_as_code_roundtrip(app, as_user):
    it = await as_user("acme.it")
    profiles = await it.ok("get", "/api/mapping/profiles?page_size=50")
    name = profiles["items"][0]["name"]
    r = await it.get(f"/api/sdk/mapping/{name}.yaml")
    assert r.status_code == 200 and "definition:" in r.text
    import yaml
    doc = yaml.safe_load(r.text)
    doc["profile"] = "ap-export-as-code"
    res = await it.ok("post", "/api/sdk/mapping/push", files={"file": ("ap.yaml", io.BytesIO(yaml.safe_dump(doc).encode()), "application/yaml")})
    assert res["version_no"] == 1 and "approval" in res["message"]
    bad = await it.post("/api/sdk/mapping/push", files={"file": ("x.yaml", io.BytesIO(b"nope: [1"), "application/yaml")})
    assert bad.status_code == 422
