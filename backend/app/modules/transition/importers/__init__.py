"""Legacy profile importers (spec 12.5). One plugin per legacy export shape; each returns a draft definition and the
rules it could not translate (shown on the canvas as Expression nodes marked "needs review")."""
from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

# legacy target names -> canonical paths
TARGET_NAMES = {
    "receiver name": "creditor.name", "payee name": "creditor.name", "beneficiary name": "creditor.name", "name": "creditor.name",
    "receiving dfi": "creditor.routing", "routing": "creditor.routing", "aba": "creditor.routing", "rdfi": "creditor.routing",
    "dfi account": "creditor.account", "account": "creditor.account", "account number": "creditor.account",
    "amount": "amount_minor", "effective date": "requested_date", "pay date": "requested_date", "value date": "requested_date",
    "individual id": "ach.individual_id", "transaction code": "ach.transaction_code", "entry description": "ach.entry_description",
    "sec code": "ach.sec_code", "addenda": "ach.addenda", "check number": "check.check_number", "memo": "check.memo",
    "invoice": "remittance.invoice_numbers", "reference": "end_to_end_id", "currency": "currency", "bic": "creditor.bic", "iban": "creditor.iban",
}


@dataclass
class ImportResult:
    source: dict
    target: str
    field_mappings: list[dict] = field(default_factory=list)
    lookups: dict[str, list[dict]] = field(default_factory=dict)
    untranslated: list[dict] = field(default_factory=list)  # {"target", "source", "rule", "reason"}
    importer: str = ""

    def definition(self) -> dict:
        return {"source": self.source, "target": self.target, "field_mappings": self.field_mappings, "validations": [], "grouping": {"by": []},
                "fingerprint": {"required_headers": sorted({m["source"] for m in self.untranslated if m.get("source")} |
                                                           set(re.findall(r"col\('([^']+)'\)", " ".join(m.get("expr") or "" for m in self.field_mappings))))[:6]},
                "error_policy": "reject_rows"}

    def public(self) -> dict:
        return {"importer": self.importer, "definition": self.definition(), "lookups": self.lookups, "untranslated": self.untranslated,
                "translated": len(self.field_mappings)}


def _q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


_DATE = {"YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY", "YYYYMMDD", "MM-DD-YYYY", "YYMMDD", "DD.MM.YYYY"}


def translate_rule(source: str, rule: str, target: str, lookup_prefix: str) -> tuple[dict | None, dict | None, str | None]:
    """Returns (field mapping, lookup table, reason it could not be translated)."""
    r = (rule or "").strip()
    up = r.upper()
    col = f"col({_q(source)})" if source else None
    if up.startswith("CONST"):
        return {"target": target, "const": r[5:].strip().strip("'\"")}, None, None
    if not col:
        return None, None, "No source column and the rule is not a constant."
    if up in ("COPY", "", "DIRECT"):
        return {"target": target, "expr": col}, None, None
    if up == "TRIM":
        return {"target": target, "expr": f"trim({col})"}, None, None
    if up in ("UPPER", "TRIM UPPER", "UPPER TRIM"):
        return {"target": target, "expr": f"upper(trim({col}))" if "TRIM" in up else f"upper({col})"}, None, None
    if up in ("DOLLARS TO CENTS", "TO CENTS", "AMOUNT"):
        return {"target": target, "expr": f"to_minor({col})"}, None, None
    if up.startswith("DATE"):
        pat = r[4:].strip()
        if pat.upper() in _DATE:
            return {"target": target, "expr": f"parse_date({col}, {_q(pat.upper())})"}, None, None
        return None, None, f"Date pattern {pat!r} is not recognised."
    m = re.fullmatch(r"(?i)PAD LEFT (\d+)(?: WITH (.))?", r)
    if m:
        return {"target": target, "expr": f"pad_left(trim({col}), {m.group(1)}, {_q(m.group(2) or '0')})"}, None, None
    m = re.fullmatch(r"(?i)MAP (.+)", r)
    if m:
        rows = []
        for part in m.group(1).split(";"):
            if "=" not in part:
                return None, None, f"Map entry {part!r} has no '='."
            k, v = part.split("=", 1)
            rows.append({"key": k.strip(), "value": v.strip()})
        name = f"{lookup_prefix}_{target.replace('.', '_')}"
        return {"target": target, "expr": f"lookup({_q(name)}, trim({col}))"}, {"name": name, "rows": rows}, None
    return None, None, "The legacy rule language is not translated automatically."


def _finish(res: ImportResult, rows: list[tuple[str, str, str]], prefix: str) -> ImportResult:
    for source, tgt_name, rule in rows:
        target = TARGET_NAMES.get((tgt_name or "").strip().lower())
        if target is None:
            res.untranslated.append({"target": None, "legacy_target": tgt_name, "source": source, "rule": rule,
                                     "reason": f"{tgt_name!r} has no TreasuryHub field."})
            continue
        fm, lk, why = translate_rule(source, rule, target, prefix)
        if fm is None:
            res.untranslated.append({"target": target, "legacy_target": tgt_name, "source": source, "rule": rule, "reason": why})
            continue
        res.field_mappings.append(fm)
        if lk:
            res.lookups[lk["name"]] = lk["rows"]
    return res


def import_csv_fieldmap(data: bytes, target: str = "nacha", prefix: str = "legacy") -> ImportResult:
    """CSV field-map sheet: Source Column, Target Field, Rule."""
    rdr = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    norm = {h: h.strip().lower() for h in rdr.fieldnames or []}
    get = lambda row, *names: next((row[h] for h, n in norm.items() if n in names and row.get(h) is not None), "")  # noqa: E731
    rows = [(get(r, "source column", "source"), get(r, "target field", "target"), get(r, "rule", "transform")) for r in rdr]
    res = ImportResult(source={"kind": "delimited", "delimiter": ",", "header_rows": 1}, target=target, importer="csv_fieldmap")
    return _finish(res, rows, prefix)


def import_xml_map(data: bytes, target: str = "nacha", prefix: str = "legacy") -> ImportResult:
    """Generic XML map export: <map><field source=".." target=".." rule=".."/>...</map> (also accepts child elements)."""
    root = ET.fromstring(data)
    rows = []
    for f in root.iter():
        if f.tag.lower().endswith(("field", "mapping")) and (f.get("target") or f.findtext("target")):
            rows.append((f.get("source") or f.findtext("source") or "", f.get("target") or f.findtext("target") or "",
                         f.get("rule") or f.findtext("rule") or ""))
    res = ImportResult(source={"kind": "delimited", "delimiter": root.get("delimiter", ","), "header_rows": int(root.get("header_rows", 1))},
                       target=target, importer="xml_map")
    return _finish(res, rows, prefix)


def import_fixed_width_sheet(data: bytes, target: str = "nacha", prefix: str = "legacy") -> ImportResult:
    """Fixed-width layout sheet: Field, Start, Length, Target, Rule."""
    rdr = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    cols, rows = [], []
    for r in rdr:
        r = {k.strip().lower(): (v or "").strip() for k, v in r.items()}
        cols.append({"name": r["field"], "start": int(r["start"]), "length": int(r["length"])})
        if r.get("target"):
            rows.append((r["field"], r["target"], r.get("rule") or "TRIM"))
    res = ImportResult(source={"kind": "fixed_width", "header_rows": 0, "fixed_width_columns": cols}, target=target, importer="fixed_width_sheet")
    return _finish(res, rows, prefix)


IMPORTERS = {"csv_fieldmap": import_csv_fieldmap, "xml_map": import_xml_map, "fixed_width_sheet": import_fixed_width_sheet}


def detect_importer(name: str, data: bytes) -> str:
    head = data.lstrip()[:200].decode("utf-8", "replace").lower()
    if head.startswith("<"):
        return "xml_map"
    if "start" in head and "length" in head:
        return "fixed_width_sheet"
    return "csv_fieldmap"


def needs_review_nodes(untranslated: list[dict]) -> list[dict]:
    """Canvas Expression nodes for rules the importer could not translate."""
    out = []
    for i, u in enumerate(untranslated):
        out.append({"id": f"review{i + 1}", "type": "expression", "position": {"x": 600, "y": 900 + 110 * i},
                    "data": {"expr": "", "needs_review": True, "legacy_rule": u.get("rule"), "legacy_target": u.get("legacy_target"),
                             "source": u.get("source"), "target": u.get("target"), "reason": u.get("reason")}})
    return out
