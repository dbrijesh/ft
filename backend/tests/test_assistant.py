"""Treasury assistant: questions become charts from the user's own data, follow-ups adjust them, pins re-run with fresh data,
and nobody sees data their role does not allow."""
from __future__ import annotations


async def test_assistant_answers_with_charts_and_pins(app, as_user):
    tr = await as_user("acme.approver")
    meta = await tr.ok("get", "/api/assistant/tools")
    names = {t["name"] for t in meta["tools"]}
    assert {"balances_by_account", "transactions_by_day", "payments_summary"} <= names
    assert "migration_status" not in names and meta["examples"]

    r = await tr.ok("post", "/api/assistant/ask", json={"question": "What is our available balance by account?"})
    w = r["widgets"][0]
    assert w["tool"] == "balances_by_account" and w["chart"] == "bar" and w["data"]["rows"]
    assert w["data"]["kpi"]["value"] > 0 and "Total available" in r["answer"]

    r = await tr.ok("post", "/api/assistant/ask", json={"question": "Show credits and debits by day for the last 2 weeks"})
    w = r["widgets"][0]
    assert w["tool"] == "transactions_by_day" and w["args"]["days"] == 14
    assert [x["key"] for x in w["data"]["series"]] == ["credits", "debits"], "asking for both keeps both"
    # a follow-up changes the chart, keeps the question
    r2 = await tr.ok("post", "/api/assistant/ask", json={"question": "make it a line", "history": [{"question": r["question"], "widgets": r["widgets"]}]})
    assert r2["widgets"][0]["tool"] == "transactions_by_day" and r2["widgets"][0]["chart"] == "line" and r2["widgets"][0]["args"]["days"] == 14

    # a dashboard question gives several charts
    r = await tr.ok("post", "/api/assistant/ask", json={"question": "Build me a dashboard"})
    assert len(r["widgets"]) >= 3

    # pin, list (re-run), reorder, remove
    await tr.ok("post", "/api/assistant/dashboard", json={"tool": "balances_by_account", "args": {"limit": 5}, "chart": "bar", "title": "Top 5 balances"})
    await tr.ok("post", "/api/assistant/dashboard", json={"tool": "payments_summary", "args": {"group_by": "type"}, "chart": "table", "title": "Payments by type"})
    d = await tr.ok("get", "/api/assistant/dashboard")
    assert [x["title"] for x in d["widgets"]] == ["Top 5 balances", "Payments by type"] and len(d["widgets"][0]["data"]["rows"]) <= 5
    await tr.ok("put", "/api/assistant/dashboard/1", json={"to": 0})
    d = await tr.ok("get", "/api/assistant/dashboard")
    assert d["widgets"][0]["title"] == "Payments by type"
    await tr.ok("delete", "/api/assistant/dashboard/0")
    assert len((await tr.ok("get", "/api/assistant/dashboard"))["widgets"]) == 1


async def test_assistant_respects_entitlements(app, as_user):
    files = await as_user("acme.files")
    meta = await files.ok("get", "/api/assistant/tools")
    assert "balances_by_account" not in {t["name"] for t in meta["tools"]}
    r = await files.post("/api/assistant/dashboard", json={"tool": "balances_by_account", "args": {}, "chart": "bar"})
    assert r.status_code == 422
    w = await files.ok("post", "/api/assistant/widgets/run", json={"tool": "balances_by_account", "args": {}})
    assert w["error"] and "data" not in w
    # a bank implementation user sees migration data, not customer balances
    impl = await as_user("impl1")
    r = await impl.ok("post", "/api/assistant/ask", json={"question": "How many customers are at each migration stage?"})
    assert r["widgets"][0]["tool"] == "migration_status" and r["widgets"][0]["data"]["kpi"]["label"] == "Migration cases"
    # unknown or injected arguments are dropped
    w = await impl.ok("post", "/api/assistant/widgets/run", json={"tool": "migration_status", "args": {"sql": "drop table x"}})
    assert w["args"] == {}


async def test_guides_by_audience(app, as_user):
    it = await as_user("acme.it")
    slugs = {g["slug"] for g in await it.ok("get", "/api/home/guides")}
    assert {"moving-to-treasuryhub", "treasury-assistant"} <= slugs and "migration-runbook" not in slugs
    g = await it.ok("get", "/api/home/guides/moving-to-treasuryhub")
    assert g["title"] == "Moving to TreasuryHub" and g["body"].startswith("# Moving to TreasuryHub") and "treasuryhub-agent --config" in g["body"]
    assert (await it.get("/api/home/guides/migration-runbook")).status_code == 404
    assert (await it.get("/api/home/guides/..%2F..%2FREADME")).status_code == 404
    impl = await as_user("impl1")
    assert "migration-runbook" in {g["slug"] for g in await impl.ok("get", "/api/home/guides")}


async def test_password_only_sign_in_when_mfa_is_off(app, monkeypatch):
    """MFA_REQUIRED=false: the password step starts the session directly; MFA stays the default."""
    import httpx
    from app.core.config import get_settings
    s = get_settings()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.post("/api/auth/login", json={"login_id": "acme.reporter", "password": "Password1!"})
        assert r.status_code == 200 and "mfa_token" in r.json() and "access_token" not in r.json()
        monkeypatch.setattr(s, "mfa_required", False)
        r = await c.post("/api/auth/login", json={"login_id": "acme.reporter", "password": "Password1!"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["mfa_required"] is False and body["access_token"] and "mfa_token" not in body
        me = await c.get("/api/me", headers={"Authorization": "Bearer " + body["access_token"]})
        assert me.status_code == 200 and body["user"]["login_id"] == "acme.reporter"
        bad = await c.post("/api/auth/login", json={"login_id": "acme.reporter", "password": "wrong"})
        assert bad.status_code == 401


async def test_agent_mode_calls_tools_in_a_loop_and_respects_entitlements(app, as_user, monkeypatch):
    """With an AI key the model drives the tools. Here the model is scripted: it looks at payments, tries a bank-only tool, then answers."""
    import json
    from app.modules.ai.service import LLMClient
    seen: list[list[dict]] = []

    async def fake_chat(self, feature, messages, tools=None):
        seen.append(messages)
        n = sum(1 for m in messages if m["role"] == "tool")
        if n == 0:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "list_payments", "arguments": json.dumps({"days": 90, "limit": 5, "chart": "table"})}},
                {"id": "c2", "type": "function", "function": {"name": "migration_status", "arguments": "{}"}}]}
        return {"role": "assistant", "content": "**You have** payments listed above."}

    monkeypatch.setattr(LLMClient, "enabled", property(lambda self: True))
    monkeypatch.setattr(LLMClient, "chat", fake_chat)
    tr = await as_user("acme.approver")
    r = await tr.ok("post", "/api/assistant/ask", json={"question": "List my recent payments"})
    assert r["plan_source"] == "agent" and r["answer"] == "**You have** payments listed above."
    assert [w["tool"] for w in r["widgets"]] == ["list_payments"] and r["widgets"][0]["chart"] == "table"
    assert [(s["tool"], s["ok"]) for s in r["steps"]] == [("list_payments", True), ("migration_status", False)], "a bank-only tool is refused for a client user"
    tool_msgs = [m for m in seen[-1] if m["role"] == "tool"]
    assert "not have access" in tool_msgs[1]["content"]
    # the offered tool list only has what this user may use
    offered = {t["name"] for t in (await tr.ok("get", "/api/assistant/tools"))["tools"]}
    assert "list_payments" in offered and "find_transactions" in offered and "migration_status" not in offered
    # a model that fails falls back to the rule-based planner
    async def broken(self, feature, messages, tools=None):
        return None
    monkeypatch.setattr(LLMClient, "chat", broken)
    r = await tr.ok("post", "/api/assistant/ask", json={"question": "What is our available balance by account?"})
    assert r["plan_source"] != "agent" and r["widgets"][0]["tool"] == "balances_by_account"
