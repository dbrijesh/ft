"""AI assistance (spec 12.6). Every feature has a rule-based fallback; the AI only suggests.

LLMClient talks to OpenRouter (OpenAI-compatible chat API). Data is masked before it leaves the app,
and only sizes and latency are logged.
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from statistics import mean, pstdev

import httpx
from rapidfuzz import fuzz
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import sessionmaker
from app.modules.mapping.targets import TARGETS

FEATURE_BUDGET = {"switch_explain": 400, "assistant_agent": 1200, "assistant_plan": 700, "assistant_answer": 400, "mapping_suggest": 1500, "ask_accounts": 800, "anomaly": 300, "ops_triage": 600, "parity_explain": 500}


# ======================================================================= masking + client
_ACCT = re.compile(r"\b\d{6,17}\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{8,30}\b")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def mask_text(s: str) -> str:
    s = _IBAN.sub(lambda m: "IBAN••••" + m.group(0)[-4:], s)
    s = _ACCT.sub(lambda m: "••••" + m.group(0)[-4:], s)
    return _EMAIL.sub("<email>", s)


class LLMClient:
    def __init__(self, model: str | None = None):
        s = get_settings()
        self.key = s.openrouter_api_key
        self.model = model or s.openrouter_model

    @property
    def enabled(self) -> bool:
        return bool(self.key)

    async def complete(self, feature: str, system: str, user: str, *, json_mode: bool = True) -> str | None:
        if not self.enabled:
            return None
        from app.platform.models import LlmCallLog
        prompt = mask_text(user)
        t = time.perf_counter()
        status, text = "ok", None
        try:
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.post("https://openrouter.ai/api/v1/chat/completions",
                                 headers={"Authorization": f"Bearer {self.key}", "X-Title": "TreasuryHub"},
                                 json={"model": self.model, "max_tokens": FEATURE_BUDGET.get(feature, 600),
                                       "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                                       **({"response_format": {"type": "json_object"}} if json_mode else {})})
                r.raise_for_status()
                text = r.json()["choices"][0]["message"]["content"]
        except Exception as e:  # noqa: BLE001
            status = f"error:{type(e).__name__}"[:20]
        ms = int((time.perf_counter() - t) * 1000)
        try:
            async with sessionmaker()() as s:
                s.add(LlmCallLog(feature=feature, model=self.model, prompt_chars=len(system) + len(prompt), response_chars=len(text or ""),
                                 latency_ms=ms, status=status))
                await s.commit()
        except Exception:  # noqa: BLE001
            pass
        return text


    async def chat(self, feature: str, messages: list[dict], tools: list[dict] | None = None) -> dict | None:
        """One chat turn with optional tool definitions (OpenAI-style). Returns the assistant message, or None when AI is off or fails."""
        if not self.enabled:
            return None
        from app.platform.models import LlmCallLog
        t = time.perf_counter()
        status, msg = "ok", None
        try:
            async with httpx.AsyncClient(timeout=60) as c:
                r = await c.post("https://openrouter.ai/api/v1/chat/completions",
                                 headers={"Authorization": f"Bearer {self.key}", "X-Title": "TreasuryHub"},
                                 json={"model": self.model, "max_tokens": FEATURE_BUDGET.get(feature, 800), "messages": messages,
                                       **({"tools": tools, "tool_choice": "auto"} if tools else {})})
                r.raise_for_status()
                msg = r.json()["choices"][0]["message"]
        except Exception as e:  # noqa: BLE001
            status = f"error:{type(e).__name__}"[:20]
        ms = int((time.perf_counter() - t) * 1000)
        try:
            async with sessionmaker()() as s:
                s.add(LlmCallLog(feature=feature, model=self.model, prompt_chars=sum(len(str(m.get("content") or "")) for m in messages),
                                 response_chars=len(str((msg or {}).get("content") or "")), latency_ms=ms, status=status))
                await s.commit()
        except Exception:  # noqa: BLE001
            pass
        return msg


def _json(text: str | None):
    if not text:
        return None
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    try:
        return json.loads(m.group(0) if m else text)
    except (ValueError, AttributeError):
        return None


# ======================================================================= mapping suggestions (10.5)
def _norm(h: str) -> str:
    return re.sub(r"[^a-z0-9 #]", " ", h.lower()).strip()


def _expr_for(header: str, col_type: dict, field: dict) -> str:
    ref = f"col('{header}')"
    ftype = field["type"]
    t = (col_type or {}).get("type")
    if ftype == "date":
        pat = (col_type or {}).get("pattern") or "MM/DD/YYYY"
        return f"parse_date({ref}, '{pat}')"
    if field["path"].endswith("amount_minor"):
        return f"to_minor({ref})"
    if ftype == "number":
        return f"to_number({ref})"
    if field["path"] == "payment_type":
        return f"lookup('method_codes', trim({ref}), default='ach')"
    if field["path"] == "remittance.invoice_numbers":
        return f"split({ref}, ',')"
    if t in ("routing",) or field["path"].endswith("routing"):
        return f"pad_left(trim({ref}), 9, '0')"
    if field["path"] in ("currency", "creditor.bic", "wire.charges", "ach.sec_code"):
        return f"upper(trim({ref}))"
    return f"trim({ref})"


def rule_suggestions(target: str, headers: list[str], columns: list[dict]) -> list[dict]:
    types = {c.get("name"): c for c in columns or []}
    fields = TARGETS[target]["fields"]
    scored = []
    for f in fields:
        best = None
        for h in headers:
            nh = _norm(h)
            score = max([fuzz.ratio(nh, s) for s in f.get("synonyms", [])] + [fuzz.ratio(nh, f["label"].lower()), 0])
            if nh in f.get("synonyms", []):
                score = 100
            ct = types.get(h) or {}
            if f["type"] == "date" and ct.get("type") == "date":
                score += 8
            if f["path"].endswith("amount_minor") and ct.get("type") in ("money", "number"):
                score += 8
            if f["path"].endswith("routing") and ct.get("type") == "routing":
                score += 20
            if best is None or score > best[0]:
                best = (score, h)
        if best and best[0] >= 72:
            scored.append((best[0], f, best[1]))
    # one header per field, best first; a header may feed at most two fields
    used: dict[str, int] = {}
    out = []
    for score, f, h in sorted(scored, key=lambda x: -x[0]):
        if used.get(h, 0) >= 2:
            continue
        used[h] = used.get(h, 0) + 1
        ct = types.get(h) or {}
        reason = f"Column '{h}' looks like {f['label'].lower()}"
        if ct.get("pattern"):
            reason += f"; dates are {ct['pattern']}"
        out.append({"target": f["path"], "expr": _expr_for(h, ct, f), "confidence": round(min(score, 100) / 100, 2), "reason": reason + ".",
                    "source": "rules"})
    return sorted(out, key=lambda s: [x["path"] for x in fields].index(s["target"]))


async def suggest_mappings(target: str, headers: list[str], columns: list[dict], rows: list[dict], use_ai: bool = True) -> dict:
    from app.modules.mapping import expr as X
    base = rule_suggestions(target, headers, columns)
    client = LLMClient()
    if not (use_ai and client.enabled):
        return {"suggestions": base, "ai_used": False}
    fields = [{"path": f["path"], "label": f["label"], "type": f["type"]} for f in TARGETS[target]["fields"]]
    sample = [{k: mask_text(str(v))[:40] for k, v in r.items()} for r in rows[:5]]
    system = ("You map source file columns to target fields for a bank file-mapping tool. Reply with JSON {\"suggestions\": [{\"target\": path, "
              "\"expr\": expression, \"confidence\": 0..1, \"reason\": short sentence}]}. Expressions use functions: "
              + ", ".join(f["name"] for f in X.function_catalog()) + ". Refer to columns as col('Header'). Dates: parse_date(col('X'), 'MM/DD/YYYY'). "
              "Money to minor units: to_minor(col('X')). Only use headers that exist.")
    user = json.dumps({"target_fields": fields, "headers": headers, "column_types": columns, "sample_rows": sample})
    data = _json(await client.complete("mapping_suggest", system, user))
    ai = []
    for s in (data or {}).get("suggestions", []) if isinstance(data, dict) else []:
        try:
            exp = str(s["expr"])
            path = str(s["target"])
            if path not in {f["path"] for f in fields}:
                continue
            problems = X.type_check(exp, headers=headers, lookup_tables={"method_codes"})
            if any(p.severity == "error" for p in problems):
                continue
            ai.append({"target": path, "expr": exp, "confidence": float(s.get("confidence", 0.7)), "reason": str(s.get("reason", ""))[:200],
                       "source": "ai"})
        except (KeyError, TypeError, ValueError):
            continue
    merged = {s["target"]: s for s in base}
    for s in ai:
        if s["target"] not in merged or s["confidence"] > merged[s["target"]]["confidence"]:
            merged[s["target"]] = s
    order = [f["path"] for f in fields]
    return {"suggestions": sorted(merged.values(), key=lambda s: order.index(s["target"])), "ai_used": bool(ai)}


# ======================================================================= payment anomaly flags
async def payment_anomalies(session: AsyncSession, p) -> list[dict]:
    from app.modules.payments.models import Beneficiary, Payment
    flags: list[dict] = []
    name = (p.beneficiary_json or {}).get("name") or ""
    history = (await session.execute(select(Payment.amount, Payment.created_at).where(
        Payment.company_id == p.company_id, Payment.id != p.id,
        func.json_extract(Payment.beneficiary_json, "$.name") == name,
        Payment.status.in_(("approved", "scheduled", "queued", "sent", "acknowledged", "completed"))).limit(200))).all()
    amounts = [a for a, _ in history]
    first_time = not amounts
    if p.beneficiary_id:
        ben = await session.get(Beneficiary, p.beneficiary_id)
        first_time = first_time and (ben is None or ben.first_paid_at is None)
    if first_time and p.type not in ("book",):
        big = p.amount >= 1_000_000
        flags.append({"code": "new_beneficiary", "severity": "warn" if big else "info",
                      "reason": f"First payment to {name or 'this payee'}" + (f", and it is large ({p.amount / 100:,.2f})." if big else ".")})
    if len(amounts) >= 3:
        m, sd = mean(amounts), pstdev(amounts) or 1
        if p.amount > m * 3 and (p.amount - m) / sd > 3:
            flags.append({"code": "amount_outlier", "severity": "warn",
                          "reason": f"{p.amount / 100:,.2f} is {p.amount / m:.1f} times the usual amount paid to {name} ({m / 100:,.2f})."})
    hour = datetime.now().hour
    if hour < 6 or hour >= 22:
        flags.append({"code": "odd_hour", "severity": "info", "reason": f"Created at {datetime.now():%H:%M}, outside normal business hours."})
    if p.amount % 100_000 == 0 and p.amount >= 500_000:
        since = datetime.utcnow() - timedelta(hours=2)
        burst = (await session.execute(select(func.count()).where(Payment.company_id == p.company_id, Payment.created_at >= since,
                                                                  Payment.amount % 100_000 == 0, Payment.amount >= 500_000))).scalar_one()
        if burst >= 3:
            flags.append({"code": "round_burst", "severity": "warn",
                          "reason": f"{burst} round-amount payments in the last two hours."})
    return flags


async def anomaly_flags_for_requests(session: AsyncSession, items: list[dict]) -> None:
    """Attach anomaly flags to serialized approval requests that are payments."""
    from app.modules.payments.models import Payment
    for it in items:
        if not str(it.get("action_type", "")).startswith("payment.") or it.get("entity_type") != "payment":
            continue
        p = await session.get(Payment, it.get("entity_id"))
        if p is None:
            continue
        flags = p.anomaly_flags or []
        it["anomaly_flags"] = flags
        it["anomaly_source"] = "rules"


# ======================================================================= ask your accounts
ASK_HELP = "Try: 'which accounts dropped more than 20% this week?', 'debits over 10000 last 7 days', 'credits yesterday on operating'."


def rule_parse_question(q: str, accounts: list[dict]) -> dict:
    s = q.lower()
    today = date.today()
    out: dict = {"report_type": "prior_day_detail", "criteria": {}, "explanation": []}
    m = re.search(r"(?:last|past)\s+(\d+)\s+days?", s)
    if m:
        n = int(m.group(1))
        out["criteria"].update(date_from=(today - timedelta(days=n)).isoformat(), date_to=today.isoformat())
        out["explanation"].append(f"last {n} days")
    elif "this week" in s:
        start = today - timedelta(days=today.weekday())
        out["criteria"].update(date_from=start.isoformat(), date_to=today.isoformat())
        out["explanation"].append("this week")
    elif "this month" in s:
        out["criteria"].update(date_from=today.replace(day=1).isoformat(), date_to=today.isoformat())
        out["explanation"].append("this month")
    elif "yesterday" in s:
        out["explanation"].append("the previous business day")
    if re.search(r"\b(debit|debits|outflow|paid out|withdraw)", s):
        out["criteria"]["direction"] = "debit"
        out["explanation"].append("debits only")
    elif re.search(r"\b(credit|credits|inflow|deposit|received)", s):
        out["criteria"]["direction"] = "credit"
        out["explanation"].append("credits only")
    m = re.search(r"(?:over|above|more than|greater than|>)\s*\$?([\d,]+(?:\.\d+)?)\s*(k|m)?(?!\s*%)", s)
    if m:
        v = float(m.group(1).replace(",", "")) * {"k": 1_000, "m": 1_000_000}.get(m.group(2) or "", 1)
        out["criteria"]["amount_min"] = v
        out["explanation"].append(f"amount at least {v:,.2f}")
    m = re.search(r"(?:under|below|less than|<)\s*\$?([\d,]+(?:\.\d+)?)\s*(k|m)?(?!\s*%)", s)
    if m:
        v = float(m.group(1).replace(",", "")) * {"k": 1_000, "m": 1_000_000}.get(m.group(2) or "", 1)
        out["criteria"]["amount_max"] = v
        out["explanation"].append(f"amount at most {v:,.2f}")
    picked = [a["id"] for a in accounts if a["nickname"].lower() in s or a["mask"][-4:] in s]
    if picked:
        out["criteria"]["account_ids"] = picked
        out["explanation"].append("accounts: " + ", ".join(a["label"] for a in accounts if a["id"] in picked))
    m = re.search(r"(dropped|fell|decreased|declined|rose|increased|grew)\s+(?:by\s+)?(?:more than\s+)?(\d+)\s*%", s)
    if m or "balance" in s:
        out["report_type"] = "balance_change"
        pct = float(m.group(2)) if m else 0
        out["criteria"]["change_pct"] = -pct if m and m.group(1) in ("dropped", "fell", "decreased", "declined") else pct
        out["criteria"].setdefault("date_from", (today - timedelta(days=7)).isoformat())
        out["criteria"].setdefault("date_to", today.isoformat())
        out["explanation"].insert(0, "balance change" + (f" of {pct:.0f}% or more" if m else ""))
    return out


async def ask_accounts(question: str, accounts: list[dict]) -> dict:
    base = rule_parse_question(question, accounts)
    client = LLMClient()
    source = "rules"
    if client.enabled:
        system = ("Turn a treasury user's question into a JSON report query: {\"report_type\": \"prior_day_detail\"|\"balance_change\"|\"prior_day_balance\", "
                  "\"criteria\": {date_from, date_to (ISO), direction (credit|debit), amount_min, amount_max (major units), account_ids, change_pct}, "
                  "\"explanation\": [short phrases]}. Only use account ids from the list. Today is " + date.today().isoformat() + ".")
        data = _json(await client.complete("ask_accounts", system, json.dumps({"question": question, "accounts": accounts})))
        if isinstance(data, dict) and data.get("report_type") in ("prior_day_detail", "balance_change", "prior_day_balance"):
            crit = {k: v for k, v in (data.get("criteria") or {}).items() if k in ("date_from", "date_to", "direction", "amount_min", "amount_max",
                                                                                     "account_ids", "change_pct")}
            valid_ids = {a["id"] for a in accounts}
            if "account_ids" in crit:
                crit["account_ids"] = [i for i in crit["account_ids"] if i in valid_ids] or None
            base = {"report_type": data["report_type"], "criteria": {k: v for k, v in crit.items() if v not in (None, "", [])},
                    "explanation": [str(x) for x in data.get("explanation", [])][:6]}
            source = "ai"
    base["source"] = source
    base["summary"] = "Showing " + (", ".join(base["explanation"]) if base["explanation"] else "the latest transactions") + "."
    return base


async def balance_change(session: AsyncSession, accts, date_from: date, date_to: date, change_pct: float | None) -> dict:
    from app.modules.reporting.models import BalanceSnapshot
    rows = []
    for a in accts:
        snaps = (await session.execute(select(BalanceSnapshot.as_of_date, BalanceSnapshot.amount).where(
            BalanceSnapshot.account_id == a.id, BalanceSnapshot.type == "ledger", BalanceSnapshot.intraday.is_(False),
            BalanceSnapshot.as_of_date >= date_from - timedelta(days=4), BalanceSnapshot.as_of_date <= date_to).order_by(BalanceSnapshot.as_of_date))).all()
        if len(snaps) < 2:
            continue
        start = next((amt for d, amt in snaps if d >= date_from), snaps[0][1])
        start_d = next((d for d, amt in snaps if d >= date_from), snaps[0][0])
        end_d, end = snaps[-1]
        pct = ((end - start) / abs(start) * 100) if start else 0.0
        if change_pct is None or change_pct == 0 or (change_pct < 0 and pct <= change_pct) or (change_pct > 0 and pct >= change_pct):
            rows.append({"account": f"{a.nickname} {a.account_mask}", "currency": a.currency, "start_date": start_d.isoformat(), "start": start,
                         "end_date": end_d.isoformat(), "end": end, "change": end - start, "change_pct": round(pct, 1)})
    rows.sort(key=lambda r: r["change_pct"])
    cols = [{"key": "account", "label": "Account", "money": False}, {"key": "currency", "label": "Currency", "money": False},
            {"key": "start_date", "label": "From", "money": False}, {"key": "start", "label": "Start ledger", "money": True},
            {"key": "end_date", "label": "To", "money": False}, {"key": "end", "label": "End ledger", "money": True},
            {"key": "change", "label": "Change", "money": True}, {"key": "change_pct", "label": "Change %", "money": False}]
    return {"title": "Balance change", "columns": cols, "rows": rows, "total_rows": len(rows), "summary": {}}


# ======================================================================= ops triage
def rule_triage(run_error: str | None, issues: list[dict]) -> dict:
    groups: dict[tuple, dict] = {}
    for i in issues:
        k = (i.get("rule"), i.get("source_column"))
        g = groups.setdefault(k, {"rule": i.get("rule"), "column": i.get("source_column"), "count": 0, "example": i.get("message"),
                                  "example_value": i.get("original_value")})
        g["count"] += 1
    top = sorted(groups.values(), key=lambda g: -g["count"])[:5]
    hints = []
    for g in top:
        if g["rule"] in ("parse_date", "transform") and g["example_value"] and re.match(r"^\d{1,2}/\d{1,2}/\d{4}$", str(g["example_value"])):
            a, b, _ = str(g["example_value"]).split("/")
            if int(a) > 12:
                hints.append(f"Column '{g['column']}' uses DD/MM/YYYY; the profile expects MM/DD/YYYY. Change the parse_date pattern.")
        if g["rule"] == "routing_valid":
            hints.append(f"{g['count']} row(s) have routing numbers that fail the check digit. Ask the client to correct them or drop the rows.")
        if g["rule"] == "control_total":
            hints.append("The file's trailer total does not match the records. The file may be truncated or edited; ask for a fresh copy.")
        if g["rule"] == "required":
            hints.append(f"{g['count']} row(s) are missing {g['column'] or 'a required field'}. Fix inline or map a default.")
        if g["rule"] == "business_day":
            hints.append("Some dates fall on weekends or holidays. Use next_business_day() in the mapping, or fix the dates.")
    if run_error and not top:
        hints.append(run_error)
    summary = (f"{sum(g['count'] for g in top)} issue(s) in {len(top)} group(s)." if top else (run_error or "No issues recorded."))
    return {"summary": summary, "groups": top, "suggestions": hints, "source": "rules"}


async def ops_triage(run_error: str | None, issues: list[dict], profile_summary: dict | None = None) -> dict:
    base = rule_triage(run_error, issues)
    client = LLMClient()
    if not client.enabled:
        return base
    system = ("You help bank operations analysts understand why a file mapping run failed. Reply JSON {\"summary\": one or two plain sentences, "
              "\"suggestions\": [short actionable fixes]}. Do not invent data.")
    user = json.dumps({"error": run_error, "issue_groups": base["groups"], "profile": profile_summary or {}})
    data = _json(await client.complete("ops_triage", system, user))
    if isinstance(data, dict) and data.get("summary"):
        base["summary"] = str(data["summary"])[:500]
        base["suggestions"] = [str(s)[:300] for s in data.get("suggestions", [])][:5] or base["suggestions"]
        base["source"] = "ai"
    return base


# ======================================================================= parity difference explanation (spec 12.6, 18)
def _classify(legacy: str, new: str) -> tuple[str, str, str | None]:
    """Returns (kind, plain explanation, expression transform to apply to the current expression as {e})."""
    a, b = str(legacy or ""), str(new or "")
    if a == b:
        return "same", "The values match.", None
    if a.upper() == b.upper():
        return "case", "The legacy platform writes this field in capitals; TreasuryHub keeps the original case.", "upper({e})"
    if a.strip() == b.strip() or " ".join(a.split()) == " ".join(b.split()):
        return "spacing", "The values differ only in spaces.", "trim({e})"
    if a.lstrip("0") == b.lstrip("0") and a != b:
        n = len(a)
        return "padding", f"The legacy platform pads this field with leading zeros to {n} characters.", f"pad_left({{e}}, {n}, '0')"
    def fits(v: str) -> bool:  # equal, or equal once cut to the legacy field width
        return v == a or (len(v) > len(a) and v.startswith(a))
    for x, y in (("&", "AND"), ("@", "AT"), ("#", "NO"), ("%", "PCT")):
        if x in b and (fits(b.replace(x, y)) or fits(" ".join(b.replace(x, f" {y} ").split()))):
            return "replace", f"The legacy platform writes '{x}' as '{y}' in this field.", f"replace({{e}}, '{x}', '{y}')"
    if a and b and (a.startswith(b) or b.startswith(a)):
        short, long_ = sorted((a, b), key=len)
        return "truncation", f"One side is cut to {len(short)} characters; the full value is {len(long_)} characters.", None
    if re.fullmatch(r"\d{6}|\d{8}", a) and re.fullmatch(r"\d{6}|\d{8}", b):
        return "date", "The dates differ; check the date pattern and whether one side moves weekend dates to the next business day.", None
    return "value", "The values differ in a way the rules cannot name; compare the examples.", None


def rule_explain_parity(issue: dict, current_expr: str | None = None) -> dict:
    """issue: one grouped difference from the comparator ({field, label, canonical, differ, examples})."""
    ex = issue.get("examples") or []
    kinds = [_classify(e.get("legacy"), e.get("new")) for e in ex]
    distinct = {k[0] for k in kinds}
    kind, text, transform = kinds[0] if kinds else ("value", "No examples were recorded.", None)
    systematic = len(distinct) == 1
    where = issue.get("canonical")
    out = {"field": issue.get("field"), "label": issue.get("label"), "kind": kind, "systematic": systematic, "records": issue.get("differ", 0),
           "explanation": (text if systematic else "Several kinds of difference: " + "; ".join(sorted({k[1] for k in kinds}))),
           "node": where, "source": "rules", "suggested_expr": None}
    if where:
        out["explanation"] += f" The mapping node for {where} produces this field."
    if systematic and transform and current_expr:
        out["suggested_expr"] = transform.replace("{e}", current_expr)
    return out


async def explain_parity(issue: dict, current_expr: str | None = None) -> dict:
    base = rule_explain_parity(issue, current_expr)
    client = LLMClient()
    if not client.enabled:
        return base
    system = ("You help a bank implementation specialist compare a legacy payment file with TreasuryHub's output. Given a grouped difference "
              "with examples, reply JSON {\"explanation\": one or two plain sentences on the systematic difference, \"suggested_expr\": an "
              "expression in the TreasuryHub mapping language that fixes it, or null}. Use only functions such as upper, trim, replace, "
              "pad_left, parse_date, format_date. Do not invent data.")
    user = json.dumps({"field": issue.get("label"), "canonical_field": issue.get("canonical"), "current_expr": current_expr,
                       "examples": (issue.get("examples") or [])[:5], "rule_reading": base["explanation"]}, default=str)
    data = _json(await client.complete("parity_explain", system, user))
    if isinstance(data, dict) and data.get("explanation"):
        base["explanation"] = str(data["explanation"])[:500]
        sug = data.get("suggested_expr")
        if sug:
            from app.modules.mapping import expr as X
            try:
                X.parse(str(sug))  # only offer expressions that parse; a person still applies them on the canvas
                base["suggested_expr"] = str(sug)[:400]
            except Exception:  # noqa: BLE001
                pass
        base["source"] = "ai"
    return base


# ======================================================================= message triage (Message Monitor)
_MSG_HINTS = [
    (re.compile(r"(?i)parse|format|garbled|unexpected"), "The reply could not be read. Check the wire host's message layout, then replay."),
    (re.compile(r"(?i)timeout|no answer|did not answer"), "The other side did not answer in time. Check the transport monitor, then replay."),
    (re.compile(r"(?i)duplicate"), "The message was already processed. Usually safe to leave in backout."),
    (re.compile(r"(?i)unknown (payment|reference)|no payment"), "The reply names a payment TreasuryHub does not know. Check the reference before replaying."),
]


def rule_message_triage(messages: list[dict]) -> dict:
    groups: dict[tuple, dict] = {}
    for m in messages:
        err = (m.get("last_error") or "No error recorded").strip()
        k = (m.get("queue"), m.get("msg_type"), err[:80])
        g = groups.setdefault(k, {"queue": m.get("queue"), "msg_type": m.get("msg_type"), "error": err[:300], "count": 0, "example_id": m.get("id")})
        g["count"] += 1
    top = sorted(groups.values(), key=lambda g: -g["count"])[:5]
    hints = []
    for g in top:
        hint = next((h for rx, h in _MSG_HINTS if rx.search(g["error"])), None)
        hints.append(f"{g['count']} on {g['queue']}: {hint or 'Open an example to see the payload.'}")
    summary = f"{sum(g['count'] for g in top)} message(s) in backout in {len(top)} group(s)." if top else "No messages in backout."
    return {"summary": summary, "groups": top, "suggestions": hints, "source": "rules"}


async def message_triage(messages: list[dict]) -> dict:
    base = rule_message_triage(messages)
    client = LLMClient()
    if not client.enabled or not base["groups"]:
        return base
    system = ("You help bank operations analysts understand why messages to and from a wire host failed. Reply JSON {\"summary\": one or two "
              "plain sentences, \"suggestions\": [short actionable fixes]}. Do not invent data.")
    data = _json(await client.complete("ops_triage", system, json.dumps({"groups": base["groups"]}, default=str)))
    if isinstance(data, dict) and data.get("summary"):
        base["summary"] = str(data["summary"])[:500]
        base["suggestions"] = [str(s)[:300] for s in data.get("suggestions", [])][:5] or base["suggestions"]
        base["source"] = "ai"
    return base
