"""Bank configuration aids (spec 10): filename preview for vendor profiles and the fixed-layout ruler."""
from __future__ import annotations

import re


async def test_filename_preview(app, as_user):
    ba = await as_user("bankadmin1")
    r = await ba.ok("post", "/api/config/preview/filename", json={"pattern": "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}", "profile_name": "acme"})
    assert r["problems"] == [] and len(r["examples"]) == 2
    assert all(re.fullmatch(r"acme_pay\.\d{8}_\d{9}", x) for x in r["examples"]), r["examples"]
    assert r["examples"][0] != r["examples"][1], "two consecutive files get different names"
    bad = await ba.ok("post", "/api/config/preview/filename", json={"pattern": "{profile_name}_{nonsense}", "profile_name": "acme"})
    assert bad["problems"] and bad["examples"] == []


async def test_layout_ruler(app, as_user):
    ba = await as_user("bankadmin1")
    rows = await ba.ok("get", "/api/config/fixed_layouts")
    items = rows["rows"]
    layout = next(r for r in items if r["values"]["record_types_json"].get("records"))["values"]["record_types_json"]
    rtype = layout["records"][0]["type"]
    r = await ba.ok("post", "/api/config/preview/layout", json={"layout": layout, "record_type": rtype})
    assert r["problems"] == [] and rtype in r["record_types"]
    assert r["width"] == len(r["line"])
    for f in r["fields"]:
        assert r["line"][f["start"] - 1:f["end"]] == f["text"] and f["end"] - f["start"] + 1 == f["length"]
    # an overlap is reported, not drawn
    broken = {"records": [{"type": "detail", "id": "D", "fields": [{"name": "a", "start": 1, "length": 5}, {"name": "b", "start": 3, "length": 4}]}]}
    r = await ba.ok("post", "/api/config/preview/layout", json={"layout": broken, "record_type": "detail"})
    assert r["problems"] and "overlaps" in r["problems"][0]


async def test_onboarding_sets_up_integrated_payables(app, as_user):
    from sqlalchemy import select

    from app.core.db import sessionmaker
    from app.modules.channels.models import ChannelEndpoint
    from app.modules.payables.models import AckPreference, CardProgram, CheckStock
    rm = await as_user("rm1")
    base = {"profile": {"legal_name": "Initech Payables LLC", "company_code": "INITECH", "ach_company_id": "1999888111"},
            "accounts": [{"account_number": "9123456700", "nickname": "Operating"}], "service_package": "complete",
            "admin": {"login_id": "initech.admin", "first_name": "Bill", "last_name": "Lumb", "email": "bill@initech.example.com"}}
    r = await rm.post("/api/bank/companies/onboard", json={**base, "payables": {"channels": ["web", "telnet"], "card_templates": ["NOPE"]}})
    assert r.status_code == 422
    fields = {e["field"] for e in r.json()["error"]["field_errors"]}
    assert {"payables.channels", "payables.card_templates"} <= fields
    res = await rm.ok("post", "/api/bank/companies/onboard", json={**base, "payables": {
        "ack_delivery": "mailbox", "channels": ["web", "api", "sftp"], "card_templates": ["BORA_STD"], "check_stock": True}})
    cid = res["id"]
    async with sessionmaker()() as s:
        prefs = (await s.execute(select(AckPreference).where(AckPreference.company_id == cid))).scalars().all()
        eps = (await s.execute(select(ChannelEndpoint).where(ChannelEndpoint.company_id == cid))).scalars().all()
        cps = (await s.execute(select(CardProgram).where(CardProgram.company_id == cid))).scalars().all()
        stock = (await s.execute(select(CheckStock).where(CheckStock.company_id == cid))).scalars().all()
    assert prefs and all(p.delivery == "mailbox" for p in prefs)
    assert sorted(e.kind for e in eps) == ["api", "sftp", "web"]
    assert next(e for e in eps if e.kind == "sftp").config_json["username"] == "initech"
    assert [c.network for c in cps] == ["bora"] and cps[0].record_indicator_values == ["B", "BP"]
    assert len(stock) == 1
