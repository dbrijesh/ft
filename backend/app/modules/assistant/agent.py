"""Treasury assistant: turns a question into widget specs (tool + arguments + chart), runs them with the user's own entitlements, and
answers in a sentence. The AI only plans and summarises; data always comes from the read-only tools. Without an AI key a rule-based
planner handles the same questions."""
from __future__ import annotations

import json
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.service import _EMAIL, _IBAN, LLMClient, _json
from app.modules.assistant.tools import CHARTS, TOOLS, Tool, allowed_tools, clean_args, run_widget
from app.platform.calendar import local_today
from app.platform.entitlements import Principal

# keyword → tool, most specific first
_RULES: list[tuple[str, str]] = [
    (r"\b(migrat|moving|cutover|shadow|legacy)", "migration_status"),
    (r"\b(ack|acknowledg)", "acknowledgements"),
    (r"\b(outbound|processor file)", "outbound_by_processor"),
    (r"\bpayment files?\b|\bfiles? (?:we|i) (?:sent|uploaded)|\buploaded\b", "payment_files_status"),
    (r"\b(trend|over time|history|daily balance|balance.*(?:week|month|days))", "balance_trend"),
    (r"\b(balance|cash position|how much cash|available)", "balances_by_account"),
    (r"\b(vendor|supplier|counterpart|payee|who (?:did we|do we) pay|biggest|largest|top)", "top_counterparties"),
    (r"\b(credit|debit|inflow|outflow|net flow|cash flow|transactions?|deposits?)", "transactions_by_day"),
    (r"\b(payments?|wires?|ach|checks?|cards?|transfers?)", "payments_summary"),
]
_CHART_WORDS = {"line": "line", "trend": "line", "bar": "bar", "column": "bar", "table": "table", "list": "table", "number": "kpi", "kpi": "kpi",
                "total": "kpi"}


def _rule_args(q: str) -> dict:
    s = q.lower()
    a: dict = {}
    m = re.search(r"(?:last|past|previous)\s+(\d+)\s*(day|week|month)s?", s)
    if m:
        a["days"] = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]
    elif re.search(r"\b(last|past|this) week\b", s):
        a["days"] = 7
    elif re.search(r"\b(last|past|this) month\b", s):
        a["days"] = 30
    elif re.search(r"\b(last|past|this) (quarter)\b", s):
        a["days"] = 90
    elif "today" in s:
        a["days"] = 1
    deb, cred = re.search(r"\b(debit|outflow|paid|spend|spent)", s), re.search(r"\b(credit|inflow|deposit|received|receipts)", s)
    if deb and not cred:
        a["direction"] = "debit"
    elif cred and not deb:
        a["direction"] = "credit"
    m = re.search(r"\btop\s+(\d+)", s)
    if m:
        a["limit"] = min(int(m.group(1)), 25)
    m = re.search(r"\bby (status|type|day)\b", s)
    if m:
        a["group_by"] = m.group(1)
    return a


def _rule_chart(q: str) -> str | None:
    s = q.lower()
    for w, c in _CHART_WORDS.items():
        if re.search(rf"\b(as an? |as |show (?:it )?as |make it an? |make it ){w}\b", s):
            return c
    return None


def rule_plan(question: str, tools: list[Tool], history: list[dict]) -> dict:
    s = question.lower()
    names = {t.name for t in tools}
    chart = _rule_chart(question)
    # follow-up that only changes the chart or the period: reuse the previous widget
    prev = next((h.get("widgets") for h in reversed(history) if h.get("widgets")), None)
    if prev and (chart or re.match(r"^\s*(now |and |what about |same |only |just )", s)):
        w = dict(prev[0])
        if w.get("tool") in names:
            args = {**w.get("args", {}), **_rule_args(question)}
            return {"widgets": [{**w, "args": args, "chart": chart or w.get("chart")}], "source": "rules"}
    picked = []
    for pat, name in _RULES:
        if name in names and re.search(pat, s) and name not in picked:
            picked.append(name)
    if re.search(r"\b(dashboard|overview|summary|how are we doing|snapshot)\b", s) or not picked:
        picked = [n for n in ("balances_by_account", "transactions_by_day", "payments_summary", "payment_files_status",
                              "outbound_by_processor", "acknowledgements", "migration_status") if n in names][:4] if not picked or "dashboard" in s else picked
    args = _rule_args(question)
    widgets = [{"tool": n, "args": clean_args(TOOLS[n], args), "chart": chart if len(picked) == 1 and chart else TOOLS[n].default_chart,
                "title": TOOLS[n].title} for n in picked[:4]]
    return {"widgets": widgets, "source": "rules"}


def _catalog(tools: list[Tool]) -> str:
    return json.dumps([{"tool": t.name, "description": t.description, "params": t.params, "default_chart": t.default_chart} for t in tools])


async def plan(question: str, principal: Principal, history: list[dict]) -> dict:
    tools = allowed_tools(principal)
    if not tools:
        return {"widgets": [], "source": "rules"}
    base = rule_plan(question, tools, history)
    client = LLMClient()
    if not client.enabled:
        return base
    system = ("You plan dashboard widgets for a treasury user. Reply with JSON {\"widgets\": [{\"tool\", \"args\", \"chart\", \"title\"}]}, "
              "one to four widgets. Use only these tools and parameters: " + _catalog(tools) + f". chart is one of {list(CHARTS)}. "
              "Titles are short, in sentence case. Today is " + local_today().isoformat() + ". If the question is a follow-up, adjust the "
              "previous widgets. Never invent tools.")
    prior = [{"q": h.get("question"), "widgets": [{k: w.get(k) for k in ("tool", "args", "chart", "title")} for w in h.get("widgets", [])]}
             for h in history[-3:]]
    data = _json(await client.complete("assistant_plan", system, json.dumps({"question": question, "previous": prior})))
    if isinstance(data, dict) and isinstance(data.get("widgets"), list):
        allowed = {t.name for t in tools}
        ws = []
        for w in data["widgets"][:4]:
            if isinstance(w, dict) and w.get("tool") in allowed:
                ws.append({"tool": w["tool"], "args": clean_args(TOOLS[w["tool"]], w.get("args")),
                           "chart": w.get("chart") if w.get("chart") in CHARTS else TOOLS[w["tool"]].default_chart,
                           "title": str(w.get("title") or TOOLS[w["tool"]].title)[:120]})
        if ws:
            return {"widgets": ws, "source": "ai"}
    return base


def _fmt(v) -> str:
    return f"{v:,.2f}" if isinstance(v, float) else str(v)


def rule_answer(results: list[dict]) -> str:
    parts = []
    for r in results:
        d = r.get("data") or {}
        if r.get("error"):
            parts.append(f"{r['title']}: {r['error']}")
        elif d.get("kpi"):
            k = d["kpi"]
            extra = f" ({k['pct']:+.1f}%)" if k.get("pct") is not None else (f", {k['sub']}" if k.get("sub") else "")
            parts.append(f"{k['label']}: {_fmt(k['value'])}{(' ' + k['unit']) if k.get('unit') else ''}{extra}.")
        elif d.get("rows"):
            first = d["rows"][0]
            x = d.get("x")
            parts.append(f"{r['title']}: {len(d['rows'])} rows" + (f", led by {first.get(x)}." if x and x in first else "."))
        else:
            parts.append(f"{r['title']}: no data for this period.")
    if len(parts) > 1:
        return "\n".join("- " + p for p in parts)
    return parts[0] if parts else "I could not find data for that question."


async def answer(question: str, results: list[dict]) -> tuple[str, str]:
    text = rule_answer(results)
    client = LLMClient()
    if not client.enabled:
        return text, "rules"
    compact = [{"title": r.get("title"), "kpi": (r.get("data") or {}).get("kpi"), "rows": (r.get("data") or {}).get("rows", [])[:8],
                "error": r.get("error")} for r in results]
    out = await client.complete("assistant_answer", "Answer the treasury user's question using only the numbers given. " + FORMAT_RULES + " If data is missing, say so.",
                                json.dumps({"question": question, "results": compact}, default=str), json_mode=False)
    return ((out or "").strip()[:1400].rsplit("\n", 1)[0] if len((out or "").strip()) > 1400 else (out or "").strip() or text), ("ai" if out else "rules")


# ======================================================================= agentic mode
FORMAT_RULES = ("Format the answer for easy reading: first one short sentence that answers the question with the key figure. Then at most six "
                "lines, each starting with '- ', one item per line (a name and its amount, for example '- **Operating 5 ••••2449:** $9,133,473.63'). "
                "Write amounts with a $ sign and thousands separators, and **bold** the names and key figures. Put any caution, such as mixed currencies "
                "or rows not shown, in one last line that starts with 'Note: '. No headings, tables or emoji, no exclamation marks, sentence case. Amounts are USD "
                "unless a row says otherwise.")
MAX_ROUNDS = 5
MAX_WIDGETS = 6


def _tool_defs(tools: list[Tool]) -> list[dict]:
    defs = []
    for t in tools:
        props = {k: {"type": ["string", "number"], "description": v} for k, v in t.params.items()}
        props["chart"] = {"type": "string", "enum": list(CHARTS), "description": "how to show this result to the user"}
        props["title"] = {"type": "string", "description": "short title in sentence case"}
        defs.append({"type": "function", "function": {"name": t.name, "description": f"{t.title}. {t.description}",
                                                      "parameters": {"type": "object", "properties": props}}})
    return defs


def _mask_light(text: str) -> str:
    """Tool results already show accounts as last four digits; only emails and IBANs still need hiding. Amounts must stay readable."""
    return _EMAIL.sub("<email>", _IBAN.sub(lambda m: "IBAN••••" + m.group(0)[-4:], text))


def _compact(result: dict) -> str:
    d = result.get("data") or {}
    body = {"error": result.get("error")} if result.get("error") else {k: d.get(k) for k in ("kpi", "totals", "period", "as_of", "note") if d.get(k) is not None}
    if not result.get("error"):
        body["rows"] = (d.get("rows") or [])[:50]
        body["row_count"] = len(d.get("rows") or [])
    return _mask_light(json.dumps(body, default=str))[:12000]


def _history_messages(history: list[dict]) -> list[dict]:
    out = []
    for h in history[-3:]:
        if h.get("question"):
            out.append({"role": "user", "content": str(h["question"])[:500]})
        if h.get("answer"):
            out.append({"role": "assistant", "content": str(h["answer"])[:800]})
    return out


async def run_agent(session: AsyncSession, principal: Principal, question: str, history: list[dict]) -> dict | None:
    """Tool-calling loop: the model looks at the data with the user's own read-only tools, as many times as it needs (up to five rounds),
    then answers. Returns None when AI is off or the first call fails, so the caller can use the rule-based planner."""
    client = LLMClient()
    tools = allowed_tools(principal)
    if not client.enabled or not tools:
        return None
    system = ("You are a treasury analyst inside a bank's cash management portal. Answer the user's question by calling the tools: they read the "
              "user's own data and change nothing. Call several tools, or the same tool with different periods, when it helps; look at the results "
              "before deciding what to do next. For each call pick the chart that shows the result best. Use only numbers the tools returned; "
              "say what you could not find. " + FORMAT_RULES + " Today is " + local_today().isoformat() +
              ". If the question is not about the user's treasury data, say what you can help with.")
    messages: list[dict] = [{"role": "system", "content": system}, *_history_messages(history), {"role": "user", "content": _mask_light(question)}]
    defs = _tool_defs(tools)
    widgets: list[dict] = []
    steps: list[dict] = []
    final = None
    for round_no in range(MAX_ROUNDS):
        msg = await client.chat("assistant_agent", messages, defs if len(widgets) < MAX_WIDGETS else None)
        if msg is None:
            if round_no == 0:
                return None
            break
        calls = msg.get("tool_calls") or []
        if not calls:
            final = (msg.get("content") or "").strip()
            break
        messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
        for call in calls[:4]:
            fn = call.get("function") or {}
            try:
                raw = json.loads(fn.get("arguments") or "{}")
            except ValueError:
                raw = {}
            name = fn.get("name", "")
            if name not in TOOLS or len(widgets) >= MAX_WIDGETS:
                messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": json.dumps({"error": "That tool is not available."})})
                continue
            spec = {"tool": name, "args": clean_args(TOOLS[name], raw), "chart": raw.get("chart"), "title": str(raw.get("title") or "")[:120] or None}
            res = await run_widget(session, principal, spec)
            if not res.get("error"):
                widgets.append(res)
            steps.append({"tool": name, "title": TOOLS[name].title, "args": res.get("args") or {}, "ok": not res.get("error")})
            messages.append({"role": "tool", "tool_call_id": call.get("id"), "content": _compact(res)})
    if final is None:
        msg = await client.chat("assistant_agent", messages + [{"role": "user", "content": "Answer now using what you have found."}], None)
        final = ((msg or {}).get("content") or "").strip()
    text = (final or rule_answer(widgets)).strip()
    if len(text) > 1400:  # keep whole lines
        text = text[:1400].rsplit("\n", 1)[0]
    return {"widgets": widgets, "answer": text, "steps": steps}


async def ask(session: AsyncSession, principal: Principal, question: str, history: list[dict]) -> dict:
    try:
        ag = await run_agent(session, principal, question, history)
    except Exception:  # noqa: BLE001  the rule-based planner always works
        ag = None
    if ag is not None:
        suggestions = [t.title for t in allowed_tools(principal)][:6]
        return {"question": question, "answer": ag["answer"], "widgets": ag["widgets"], "steps": ag["steps"], "plan_source": "agent",
                "answer_source": "agent", "suggestions": suggestions if not ag["widgets"] else []}
    p = await plan(question, principal, history)
    results = [await run_widget(session, principal, w) for w in p["widgets"]]
    text, src = await answer(question, results)
    suggestions = [t.title for t in allowed_tools(principal)][:6]
    return {"question": question, "answer": text, "widgets": results, "steps": [], "plan_source": p["source"], "answer_source": src,
            "suggestions": suggestions if not results else []}
