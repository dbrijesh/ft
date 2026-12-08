"""Infer a mapping from example pairs (spec 12.5).

For pairs of (legacy input file, output the legacy platform produced from it):
  1. parse the output with the target parser into canonical records;
  2. align output records to input rows (amount, then name, then position);
  3. for each canonical field, search the transforms that reproduce the output across every aligned record: direct copy,
     trim and case, padding, date pattern change, number to minor units, constant, lookup table built from observed pairs;
  4. return a mapping with a per-field confidence (share reproduced exactly) and the fields it could not explain.
Only NACHA outputs are inferred today; the shape is generic per target parser (`OUTPUT_PARSERS`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from app.formats import nacha, sources
from app.modules.mapping import expr as X

DATE_PATTERNS = ["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY", "YYYYMMDD", "MM-DD-YYYY", "M/D/YYYY", "DD.MM.YYYY"]
FIELD_KIND = {"creditor.name": ("text", 22), "creditor.routing": ("digits", 9), "creditor.account": ("text", 17), "amount_minor": ("amount", 0),
              "ach.individual_id": ("text", 15), "ach.transaction_code": ("code", 2), "requested_date": ("date", 0), "ach.sec_code": ("code", 3),
              "ach.entry_description": ("text", 10), "ach.addenda": ("text", 80)}
REQUIRED = ["amount_minor", "requested_date", "creditor.name", "creditor.account", "creditor.routing"]


def parse_nacha_output(data: bytes) -> list[dict]:
    p = nacha.parse(data)
    out = []
    for b in p["batches"]:
        eff = datetime.strptime(b["effective_date"], "%y%m%d").date() if b["effective_date"].strip() else None
        for e in b["entries"]:
            out.append({"creditor.name": e["name"], "creditor.routing": e["routing"], "creditor.account": e["account"], "amount_minor": e["amount"],
                        "ach.individual_id": e["individual_id"], "ach.transaction_code": e["transaction_code"], "requested_date": eff,
                        "ach.sec_code": b["sec_code"], "ach.entry_description": b["entry_description"], "ach.addenda": e["addenda"] or ""})
    return out


OUTPUT_PARSERS = {"nacha": parse_nacha_output}


@dataclass
class FieldResult:
    target: str
    expr: str | None = None
    const: Any = None
    confidence: float = 0.0
    proven_on: int = 0
    total: int = 0
    files: int = 0
    kind: str = ""  # copy | trim | case | date | minor | constant | lookup | pad
    failing: list[dict] = field(default_factory=list)
    lookup: dict | None = None

    def public(self) -> dict:
        return {"target": self.target, "expr": self.expr, "const": self.const, "confidence": round(self.confidence * 100, 1), "proven_on": self.proven_on,
                "total": self.total, "files": self.files, "kind": self.kind, "failing": self.failing[:5], "lookup": self.lookup,
                "explained": self.confidence > 0}


def _norm(target: str, v: Any) -> Any:
    kind, length = FIELD_KIND.get(target, ("text", 0))
    if v is None:
        return None
    if kind == "amount":
        try:
            return int(v)
        except (TypeError, ValueError):
            return None
    if kind == "date":
        if isinstance(v, datetime):
            return v.date()
        return v if isinstance(v, date) else None
    s = nacha.clean(str(v)) if kind in ("text", "code") else str(v)
    s = s[:length] if length else s
    return s.strip()


def _q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _candidates(target: str, columns: list[str]) -> list[tuple[str, str]]:
    kind, _ = FIELD_KIND.get(target, ("text", 0))
    out = []
    for c in columns:
        col = f"col({_q(c)})"
        if kind == "amount":
            out += [(f"to_minor({col})", "minor"), (f"to_number({col})", "copy")]
        elif kind == "date":
            out += [(f"parse_date({col}, {_q(p)})", "date") for p in DATE_PATTERNS]
        elif kind == "digits":
            out += [(col, "copy"), (f"trim({col})", "trim"), (f"pad_left(trim({col}), 9, '0')", "pad")]
        else:
            out += [(col, "copy"), (f"trim({col})", "trim"), (f"upper(trim({col}))", "case")]
    return out


def _align(rows: list[sources.Row], recs: list[dict], columns: list[str]) -> list[tuple[sources.Row, dict]]:
    """Amount first, then name, then position."""
    minor: dict[int, list[int]] = {}
    for i, r in enumerate(rows):
        for c in columns:
            v = r.values.get(c)
            try:
                minor.setdefault(int(X.compile_tree(X.parse("to_minor(col('x'))"))(X.Env(row={"x": v}, raw=[], ref=X.RefData()))), []).append(i)
            except Exception:  # noqa: BLE001
                continue
    used: set[int] = set()
    pairs = []
    for k, rec in enumerate(recs):
        cands = [i for i in dict.fromkeys(minor.get(rec["amount_minor"], [])) if i not in used]
        if len(cands) > 1:
            name = (rec.get("creditor.name") or "").upper()
            by_name = [i for i in cands if any(name and name[:8] in str(rows[i].values.get(c) or "").upper() for c in columns)]
            cands = by_name or cands
        i = cands[0] if cands else (k if k < len(rows) and k not in used else None)
        if i is not None:
            used.add(i)
            pairs.append((rows[i], rec))
    return pairs


def _evaluate(src: str, row: sources.Row, ref: X.RefData) -> Any:
    try:
        return X.compile_tree(X.parse(src))(X.Env(row=row.values, raw=row.raw, ref=ref))
    except Exception:  # noqa: BLE001
        return None


def infer(pairs: list[tuple[bytes, bytes]], *, target: str = "nacha", input_name: str = "input.csv", table_prefix: str = "infer",
          constants: dict | None = None) -> dict:
    if target not in OUTPUT_PARSERS:
        raise ValueError(f"Inference supports {', '.join(OUTPUT_PARSERS)} outputs.")
    sniff = sources.sniff(input_name, pairs[0][0])
    src_spec = {k: v for k, v in (sniff.get("source") or {"kind": "delimited"}).items() if k in ("kind", "encoding", "delimiter", "quote", "header_rows",
                                                                                                "skip_footer_rows", "sheet")}
    aligned: list[tuple[int, sources.Row, dict]] = []
    columns: list[str] = []
    for fi, (inp, out) in enumerate(pairs):
        it, meta = sources.read(inp, src_spec)
        rows = list(it)
        columns = columns or meta.headers
        recs = OUTPUT_PARSERS[target](out)
        aligned += [(fi, r, rec) for r, rec in _align(rows, recs, meta.headers)]
    ref = X.RefData()
    results: list[FieldResult] = []
    total = len(aligned)
    for tgt in FIELD_KIND:
        expected = [_norm(tgt, rec.get(tgt)) for _, _, rec in aligned]
        if all(v in (None, "") for v in expected):
            continue
        best: FieldResult | None = None
        best_exact = -1
        for src, kind in _candidates(tgt, columns):
            ok, exact, failing = 0, 0, []
            for (fi, row, rec), exp in zip(aligned, expected):
                raw = _evaluate(src, row, ref)
                got = _norm(tgt, raw)
                if got == exp and exp is not None:
                    ok += 1
                    exact += 1 if (raw == rec.get(tgt) or (isinstance(raw, str) and raw == str(rec.get(tgt)))) else 0
                elif len(failing) < 5:
                    failing.append({"file": fi + 1, "row": row.no, "expected": str(exp), "got": str(got)})
            conf = ok / total if total else 0
            if best is None or conf > best.confidence or (conf == best.confidence and conf > 0 and exact > best_exact):
                best = FieldResult(tgt, expr=src, confidence=conf, proven_on=ok, total=total, kind=kind, failing=failing)
                best_exact = exact
        distinct = {v for v in expected if v is not None}
        if len(distinct) == 1 and (best is None or best.confidence < 1):
            v = next(iter(distinct))
            best = FieldResult(tgt, const=v.isoformat() if isinstance(v, date) else v, confidence=1.0, proven_on=total, total=total, kind="constant")
        if best is None or best.confidence < 0.5:  # a transform that explains most records beats a memorised table
            lk = _lookup_candidate(tgt, aligned, expected, columns, table_prefix)
            if lk is not None and (best is None or lk.confidence > best.confidence):
                best = lk
        if best is None or best.confidence == 0:
            best = FieldResult(tgt, confidence=0, total=total, failing=[{"expected": str(e)} for e in expected[:3]])
        best.files = len({fi for fi, _, _ in aligned})
        results.append(best)
    mappings = [{"target": "payment_type", "const": "ach"}, {"target": "debtor_account_ref", "const": (constants or {}).get("debtor_account_ref", "Operating")}]
    lookups = {}
    for r in results:
        if r.confidence <= 0:
            continue
        if r.expr is not None:
            mappings.append({"target": r.target, "expr": r.expr})
        else:
            mappings.append({"target": r.target, "const": r.const})
        if r.lookup:
            lookups[r.lookup["name"]] = r.lookup["rows"]
    definition = {"source": src_spec, "fingerprint": {"required_headers": columns[: min(6, len(columns))]}, "target": target,
                  "field_mappings": mappings, "validations": [{"rule": "routing_valid", "field": "creditor.routing"},
                                                             {"rule": "range", "field": "amount_minor", "min": 1}],
                  "grouping": {"by": []}, "error_policy": "reject_rows"}
    unexplained = [r.target for r in results if r.confidence == 0] + [f for f in REQUIRED if f not in {r.target for r in results}]
    return {"definition": definition, "fields": [r.public() for r in results], "unexplained": unexplained, "lookups": lookups,
            "records": total, "files": len(pairs), "columns": columns,
            "overall_confidence": round(100 * sum(r.confidence for r in results) / max(1, len(results)), 1)}


def _lookup_candidate(tgt: str, aligned, expected, columns: list[str], prefix: str) -> FieldResult | None:
    """A lookup table built from observed value pairs: the output must be a function of one column with few values."""
    best = None
    for c in columns:
        table: dict[str, Any] = {}
        consistent = True
        for (_, row, _), exp in zip(aligned, expected):
            k = str(row.values.get(c) or "").strip()
            if k in table and table[k] != exp:
                consistent = False
                break
            table[k] = exp
        if not consistent or not (1 < len(table) <= min(12, max(2, len(aligned) // 5))):
            continue  # only categorical columns (few distinct values) become lookup tables
        if all(str(k).upper() == str(v) for k, v in table.items()):
            continue  # identity: the copy candidates already cover it
        name = f"{prefix}_{tgt.replace('.', '_')}"
        r = FieldResult(tgt, expr=f"lookup({_q(name)}, trim(col({_q(c)})))", confidence=1.0, proven_on=len(aligned), total=len(aligned), kind="lookup",
                        lookup={"name": name, "rows": [{"key": k, "value": v} for k, v in sorted(table.items())]})
        if best is None:
            best = r
    return best
