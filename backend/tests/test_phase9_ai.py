"""Phase 9: AI features fall back to rules when no OPENROUTER_API_KEY is set (tests run without one)."""
from __future__ import annotations

from app.modules.ai.service import rule_explain_parity, rule_message_triage


def test_explain_parity_rules():
    issue = {"field": "entry.name", "label": "Entry name", "canonical": "creditor.name", "differ": 3,
             "examples": [{"legacy": "LEE AND PARK LOGISTICS", "new": "LEE & PARK LOGISTICS"}, {"legacy": "SMITH AND SONS", "new": "SMITH & SONS"}]}
    r = rule_explain_parity(issue, "upper(trim(col('PayeeName')))")
    assert r["kind"] == "replace" and r["systematic"] and "'&' as 'AND'" in r["explanation"]
    assert r["suggested_expr"] == "replace(upper(trim(col('PayeeName'))), '&', 'AND')"
    pad = rule_explain_parity({"field": "entry.individual_id", "examples": [{"legacy": "000123", "new": "123"}]}, "col('Id')")
    assert pad["kind"] == "padding" and pad["suggested_expr"] == "pad_left(col('Id'), 6, '0')"
    case = rule_explain_parity({"field": "x", "examples": [{"legacy": "ABC", "new": "abc"}]}, "col('a')")
    assert case["suggested_expr"] == "upper(col('a'))"
    mixed = rule_explain_parity({"field": "x", "examples": [{"legacy": "ABC", "new": "abc"}, {"legacy": "0012", "new": "12"}]}, "col('a')")
    assert not mixed["systematic"] and mixed["suggested_expr"] is None


def test_message_triage_rules():
    msgs = [{"id": "1", "queue": "wires.reply", "msg_type": "FTRINF", "last_error": "Could not parse the reply"}] * 3 + \
           [{"id": "2", "queue": "wires.request", "msg_type": "FTREQ", "last_error": "Wire host did not answer"}]
    r = rule_message_triage(msgs)
    assert r["source"] == "rules" and r["groups"][0]["count"] == 3
    assert "could not be read" in r["suggestions"][0] and "did not answer in time" in r["suggestions"][1]
    assert rule_message_triage([])["summary"] == "No messages in backout."


async def test_explain_and_triage_endpoints(app, as_user):
    ops = await as_user("ops1")
    t = await ops.ok("get", "/api/ops/messages/triage")
    assert t["source"] == "rules" and "summary" in t
