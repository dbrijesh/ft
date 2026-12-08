"""Dashboard (spec 6): the Payables today flow and the Acknowledgements widget come from real data and follow entitlements."""
from __future__ import annotations


async def test_payables_and_acks_widgets(app, as_user):
    adm = await as_user("acme.admin")
    d = await adm.ok("get", "/api/home/dashboard")
    assert {"payables", "acks"} <= set(d["available_widgets"]), d["available_widgets"]
    assert d["labels"]["payables"] == "Payables today"
    p = d["widgets"]["payables"]
    assert p["nodes"][0]["id"] == "files" and p["nodes"][0]["type"] == "source"
    lanes = [n for n in p["nodes"] if n["type"] == "lane"]
    assert len(p["edges"]) == len(lanes)
    assert sum(n["data"]["count"] for n in lanes) == p["nodes"][0]["data"]["items"]
    assert all(n["status"] in ("done", "in_flight", "partial", "failed", "pending") for n in lanes)
    a = d["widgets"]["acks"]
    assert set(a) >= {"accepted", "rejected", "pending", "days"} and a["days"] == 7
    # bank users do not get customer widgets
    ba = await as_user("bankadmin1")
    bd = await ba.ok("get", "/api/home/dashboard")
    assert "payables" not in bd["available_widgets"] and "acks" not in bd["available_widgets"]
