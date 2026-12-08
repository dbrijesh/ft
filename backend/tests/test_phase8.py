"""Phase 8: Integrated Payables activity report, Sunrise, monthly audit export, SDK installations."""
from __future__ import annotations

from datetime import date


async def test_ip_activity_report(app, as_user):
    rep = await as_user("acme.admin")
    meta = await rep.ok("get", "/api/reporting/meta")
    assert "ip_activity" in {t["key"] for t in meta["report_types"]}
    reporter = await as_user("acme.reporter")
    for group in ("file", "type", "processor", "status", "channel", "sec_code"):
        r = await reporter.ok("post", "/api/reporting/run", json={"report_type": "ip_activity", "criteria": {"group_by": group}, "page_size": 50})
        rows, summary = r["report"]["rows"], r["report"]["summary"]
        assert sum(x["count"] for x in rows) == summary["payments"]
        assert sum(x["total"] for x in rows) == summary["total"]
        assert set(summary) >= {"source_totals", "sec_code_volumes", "files"}
    bad = await reporter.post("/api/reporting/run", json={"report_type": "ip_activity", "criteria": {"group_by": "colour"}, "page_size": 10})
    assert bad.status_code == 422
    sunrise = await reporter.ok("post", "/api/reporting/run", json={"report_type": "sunrise", "criteria": {}, "page_size": 50})
    assert {"closing_total", "expected_debits", "exceptions_due"} <= set(sunrise["report"]["summary"])


async def test_monthly_audit_export(app, as_user):
    from app.platform.calendar import local_today
    # some admin activity this month: a role or user change shows up as admin_change, logins as activity
    adm = await as_user("acme.admin")
    await adm.ok("get", "/api/admin/users?page_size=10")
    aud = await as_user("auditor1")
    month = local_today().strftime("%Y-%m")
    r = await aud.ok("post", "/api/ops/audit/monthly-export", json={"month": month})
    assert f"AUDIT_{month.replace('-', '')}.csv" in r["message"] and "sent over CD_AUDIT" in r["message"]
    from app.core.config import get_settings
    out = get_settings().data_dir / "cd" / "AUDITVAULT" / "to_node" / f"AUDIT_{month.replace('-', '')}.csv"
    text = out.read_text()
    assert text.startswith("kind,occurred_at,actor_login") and "user_activity" in text and "auth.login" in text
    assert "summary,actor_login,logins" in text
    bad = await aud.post("/api/ops/audit/monthly-export", json={"month": "2026/13"})
    assert bad.status_code == 422
    maker = await as_user("acme.maker")
    assert (await maker.post("/api/ops/audit/monthly-export", json={})).status_code == 403
    from app.modules.operations.service import previous_month
    assert previous_month(date(2026, 1, 15)) == (date(2025, 12, 1), date(2025, 12, 31))


async def test_sdk_installations_listed(app, as_user):
    it = await as_user("acme.it")
    await it.ok("post", "/api/sdk/heartbeat", json={"sdk_kind": "cli", "version": "1.0.0", "host_label": "BUILD-01", "mode": "direct"})
    r = await it.ok("get", "/api/sdk/installations")
    row = next(i for i in r["items"] if i["host_label"] == "BUILD-01")
    assert row["sdk_kind"] == "cli" and row["version"] == "1.0.0" and row["connected"]
    bad = await it.post("/api/sdk/heartbeat", json={"sdk_kind": "cobol", "version": "1", "host_label": "x", "mode": "direct"})
    assert bad.status_code == 422
