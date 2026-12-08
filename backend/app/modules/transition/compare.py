"""Comparator, parity rules and readiness (spec 12.6).

Both outputs are parsed with the same parser and compared record by record and field by field.
  parity score = matching fields / compared fields (fields under an ignore rule are not compared)
  hard checks  = record count and totals must match
Differences are grouped by field so one systematic difference shows as one issue across all records.
"""
from __future__ import annotations

import re
from typing import Any

from app.formats import nacha

HEADER_FIELDS = ["immediate_destination", "immediate_origin", "file_creation_date", "file_id_modifier", "destination_name", "origin_name",
                 "reference_code"]
BATCH_FIELDS = ["service_class", "company_name", "company_id", "sec_code", "entry_description", "effective_date"]
ENTRY_FIELDS = ["transaction_code", "routing", "account", "amount", "individual_id", "name", "addenda", "trace"]
FIELD_LABELS = {f"entry.{f}": f"Entry {f.replace('_', ' ')}" for f in ENTRY_FIELDS} | \
               {f"batch.{f}": f"Batch {f.replace('_', ' ')}" for f in BATCH_FIELDS} | \
               {f"header.{f}": f"File {f.replace('_', ' ')}" for f in HEADER_FIELDS}
# which canonical field produces each output field (opens the canvas focused on it)
CANONICAL_FOR = {"entry.name": "creditor.name", "entry.routing": "creditor.routing", "entry.account": "creditor.account", "entry.amount": "amount_minor",
                 "entry.individual_id": "ach.individual_id", "entry.transaction_code": "ach.transaction_code", "entry.addenda": "ach.addenda",
                 "batch.effective_date": "requested_date", "batch.sec_code": "ach.sec_code", "batch.entry_description": "ach.entry_description"}
SUGGESTED_RULES = [("header.file_creation_date", "Each platform stamps its own creation date"),
                   ("header.file_id_modifier", "Each platform keeps its own file ID modifier sequence"),
                   ("header.reference_code", "Free reference code per platform"),
                   ("header.origin_name", "Origin name comes from bank onboarding"),
                   ("batch.company_name", "Company name comes from bank onboarding"),
                   ("batch.company_id", "Company ID comes from bank onboarding"),
                   ("entry.trace", "Trace numbers follow each platform's own sequence")]


def _flatten_nacha(data: bytes) -> tuple[dict, list[dict], list[dict], dict]:
    p = nacha.parse(data)
    batches, entries = [], []
    for bi, b in enumerate(p["batches"]):
        batches.append({k: b[k] for k in BATCH_FIELDS})
        for e in b["entries"]:
            entries.append({**{k: e.get(k) for k in ENTRY_FIELDS}, "_batch": bi})
    totals = {"entries": len(entries), "credit": p["control"]["total_credit"], "debit": p["control"]["total_debit"], "batches": len(batches)}
    return p["header"], batches, entries, totals


def _normalise(v: Any, how: str) -> Any:
    s = "" if v is None else str(v)
    if how == "upper_strip":
        return re.sub(r"\s+", " ", s.strip().upper())
    if how == "digits_only":
        return re.sub(r"\D", "", s)
    if how == "strip_leading_zeros":
        return s.lstrip("0")
    if how == "alnum":
        return re.sub(r"[^A-Z0-9]", "", s.upper())
    return v


def _align(legacy: list[dict], new: list[dict]) -> list[tuple[dict | None, dict | None]]:
    """Amount + routing + account first, then amount + name, then position."""
    remaining = list(range(len(new)))
    pairs = []
    for le in legacy:
        pick = next((i for i in remaining if (new[i]["amount"], new[i]["routing"], new[i]["account"]) == (le["amount"], le["routing"], le["account"])), None)
        if pick is None:
            pick = next((i for i in remaining if new[i]["amount"] == le["amount"]), None)
        if pick is None and remaining:
            pick = remaining[0]
        if pick is not None:
            remaining.remove(pick)
        pairs.append((le, new[pick] if pick is not None else None))
    pairs += [(None, new[i]) for i in remaining]
    return pairs


def compare(legacy_data: bytes, new_data: bytes, rules: list[dict] | None = None) -> dict:
    """rules: [{"rule": "ignore_field"|"tolerance"|"normalise", "config": {...}, "reason": "..."}]"""
    rules = rules or []
    ignored = {r["config"].get("field"): r.get("reason", "") for r in rules if r["rule"] == "ignore_field"}
    tolerance = {r["config"].get("field"): float(r["config"].get("amount", 0)) for r in rules if r["rule"] == "tolerance"}
    normalise = {r["config"].get("field"): r["config"].get("how", "upper_strip") for r in rules if r["rule"] == "normalise"}
    lh, lb, le, lt = _flatten_nacha(legacy_data)
    nh, nb, ne, nt = _flatten_nacha(new_data)
    fields: dict[str, dict] = {}
    explained_diffs = 0

    def cmp(key: str, a: Any, b: Any, record: str) -> None:
        nonlocal explained_diffs
        f = fields.setdefault(key, {"field": key, "label": FIELD_LABELS.get(key, key), "compared": 0, "differ": 0, "examples": [],
                                    "canonical": CANONICAL_FOR.get(key), "ignored": key in ignored})
        if key in normalise:
            a, b = _normalise(a, normalise[key]), _normalise(b, normalise[key])
        same = a == b
        if not same and key in tolerance:
            try:
                same = abs(float(a) - float(b)) <= tolerance[key]
            except (TypeError, ValueError):
                pass
        if key in ignored:
            if not same:
                explained_diffs += 1
                f["differ"] += 1
                if len(f["examples"]) < 3:
                    f["examples"].append({"record": record, "legacy": a, "new": b})
            return
        f["compared"] += 1
        if not same:
            f["differ"] += 1
            if len(f["examples"]) < 10:
                f["examples"].append({"record": record, "legacy": a, "new": b})

    for k in HEADER_FIELDS:
        cmp(f"header.{k}", lh.get(k), nh.get(k), "file header")
    for i, (a, b) in enumerate(zip(lb, nb)):
        for k in BATCH_FIELDS:
            cmp(f"batch.{k}", a.get(k), b.get(k), f"batch {i + 1}")
    records = []
    for idx, (a, b) in enumerate(_align(le, ne)):
        if a is None or b is None:
            records.append({"index": idx + 1, "legacy": a, "new": b, "differ": ["missing"]})
            continue
        label = f"entry {idx + 1} ({a['name'] or b['name']})"
        before = {k: v["differ"] for k, v in fields.items()}
        for k in ENTRY_FIELDS:
            cmp(f"entry.{k}", a.get(k), b.get(k), label)
        diff_fields = [k for k, v in fields.items() if v["differ"] != before.get(k, 0) and not v["ignored"]]
        if len(records) < 200:
            records.append({"index": idx + 1, "legacy": {k: a[k] for k in ENTRY_FIELDS}, "new": {k: b[k] for k in ENTRY_FIELDS}, "differ": diff_fields})
    compared = sum(f["compared"] for f in fields.values())
    differ = sum(f["differ"] for f in fields.values() if not f["ignored"])
    score = round(100.0 * (compared - differ) / compared, 3) if compared else 0.0
    hard = {"entries": {"legacy": lt["entries"], "new": nt["entries"], "ok": lt["entries"] == nt["entries"]},
            "credit_total": {"legacy": lt["credit"], "new": nt["credit"], "ok": lt["credit"] == nt["credit"]},
            "debit_total": {"legacy": lt["debit"], "new": nt["debit"], "ok": lt["debit"] == nt["debit"]}}
    hard_ok = all(v["ok"] for v in hard.values())
    issues = sorted([f for f in fields.values() if f["differ"] and not f["ignored"]], key=lambda f: -f["differ"])
    verdict = "match" if hard_ok and differ == 0 and explained_diffs == 0 else ("explained" if hard_ok and differ == 0 else "mismatch")
    return {"score": score, "hard": hard, "hard_ok": hard_ok, "verdict": verdict, "compared": compared, "differ": differ,
            "explained": explained_diffs, "issues": issues, "ignored": [{"field": k, "reason": v} for k, v in ignored.items()],
            "fields": fields, "records": records}


def readiness(runs: list[dict], consecutive_files: int = 10, field_parity_min: float = 99.9) -> dict:
    """runs: newest first, each {"hard_ok", "score", "verdict"}."""
    streak = 0
    for r in runs:
        if r.get("hard_ok") and (r.get("score") or 0) >= field_parity_min:
            streak += 1
        else:
            break
    blockers = {}
    return {"ready": streak >= consecutive_files, "streak": streak, "needed": consecutive_files, "field_parity_min": field_parity_min,
            "blockers": blockers}
