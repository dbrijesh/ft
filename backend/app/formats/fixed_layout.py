"""Fixed-width layouts driven by configuration (spec 11.9, 4.10 `fixed_layout`).

A layout is a dict (stored in the `fixed_layout` config table as record_types_json):

{
  "date_format": "%Y%m%d",
  "records": [
    {"type": "header",  "id": "H", "fields": [ {"name": "record_type", "start": 1, "length": 1, "const": "H"}, ... ]},
    {"type": "detail",  "id": "D", "fields": [...]},
    {"type": "remittance", "id": "R", "parent": "detail", "fields": [...]},
    {"type": "trailer", "id": "T", "fields": [...]}
  ]
}

Field keys: name, start (1-based), length, const, format (text|number|amount|date), justify (left|right),
pad (" " or "0"), upper (bool). The first field of each record holds the record id.
The real processor specifications (A03 check issue, HIF wire) are owned by the processors; the seeded
layouts are plausible placeholders and swapping in the real field map is a configuration change.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any


class LayoutError(ValueError):
    pass


def record_def(layout: dict, rtype: str) -> dict | None:
    return next((r for r in layout.get("records", []) if r["type"] == rtype), None)


def record_width(rdef: dict) -> int:
    return max((f["start"] - 1 + f["length"] for f in rdef["fields"]), default=0)


def check_layout(layout: dict) -> list[str]:
    """Overlaps, gaps are allowed; overlaps and bad positions are not."""
    problems = []
    for r in layout.get("records", []):
        used: dict[int, str] = {}
        for f in r.get("fields", []):
            if f.get("start", 0) < 1 or f.get("length", 0) < 1:
                problems.append(f"{r['type']}.{f.get('name')}: start and length must be 1 or more.")
                continue
            for pos in range(f["start"], f["start"] + f["length"]):
                if pos in used:
                    problems.append(f"{r['type']}: {f['name']} overlaps {used[pos]} at position {pos}.")
                    break
                used[pos] = f["name"]
    return problems


def _fmt(f: dict, v: Any, date_format: str) -> str:
    if "const" in f:
        v = f["const"]
    fmt = f.get("format", "text")
    n = f["length"]
    if v is None:
        v = ""
    if fmt == "amount":
        s = str(int(v or 0))
        just, pad = "right", "0"
    elif fmt == "number":
        s = "".join(ch for ch in str(v) if ch.isdigit())
        just, pad = "right", "0"
    elif fmt == "date":
        if isinstance(v, str) and v:
            v = date.fromisoformat(v[:10])
        s = v.strftime(f.get("date_format") or date_format) if isinstance(v, (date, datetime)) else ""
        just, pad = "left", " "
    else:
        s = str(v)
        if f.get("upper", True):
            s = s.upper()
        just, pad = "left", " "
    just = f.get("justify", just)
    pad = f.get("pad", pad)
    if len(s) > n:
        if fmt in ("amount", "number"):
            raise LayoutError(f"{f['name']}: value {s} does not fit in {n} positions.")
        s = s[:n]
    return s.rjust(n, pad) if just == "right" else s.ljust(n, pad)


def write_record(layout: dict, rtype: str, values: dict) -> str:
    rdef = record_def(layout, rtype)
    if rdef is None:
        raise LayoutError(f"The layout has no {rtype} record.")
    width = max(record_width(rdef), int(layout.get("record_length") or 0))
    buf = [" "] * width
    for f in rdef["fields"]:
        s = _fmt(f, values.get(f["name"]), layout.get("date_format", "%Y%m%d"))
        buf[f["start"] - 1:f["start"] - 1 + f["length"]] = list(s)
    line = "".join(buf)
    return line if layout.get("record_length") else line.rstrip() or line


def write(layout: dict, header: dict | None, details: list[dict], trailer: dict | None) -> bytes:
    """details: [{"values": {...}, "children": [{"type": "remittance", "values": {...}}]}]"""
    lines = []
    if header is not None and record_def(layout, "header"):
        lines.append(write_record(layout, "header", header))
    for d in details:
        lines.append(write_record(layout, d.get("type", "detail"), d["values"]))
        for c in d.get("children", []):
            lines.append(write_record(layout, c["type"], c["values"]))
    if trailer is not None and record_def(layout, "trailer"):
        lines.append(write_record(layout, "trailer", trailer))
    return ("\r\n".join(lines) + "\r\n").encode("ascii", errors="replace")


def _parse_value(f: dict, raw: str, date_format: str) -> Any:
    fmt = f.get("format", "text")
    s = raw.strip()
    if fmt == "amount":
        return int(s or 0)
    if fmt == "number":
        return s.lstrip("0") or ("0" if s else "")
    if fmt == "date":
        if not s:
            return None
        return datetime.strptime(s, f.get("date_format") or date_format).date().isoformat()
    return s


def parse(layout: dict, data: bytes) -> list[dict]:
    """Return [{"type": ..., "values": {...}, "line": n}] using the record id in each record's first field."""
    by_id = {}
    for r in layout.get("records", []):
        first = min(r["fields"], key=lambda f: f["start"])
        by_id[(first["start"], first["length"], str(first.get("const", r.get("id", ""))))] = r
    out = []
    for n, line in enumerate(data.decode("ascii", errors="replace").splitlines(), start=1):
        if not line.strip():
            continue
        rdef = None
        for (start, length, ident), r in by_id.items():
            if line[start - 1:start - 1 + length] == ident:
                rdef = r
                break
        if rdef is None:
            raise LayoutError(f"Line {n}: unknown record type {line[:3]!r}.")
        vals = {}
        for f in rdef["fields"]:
            raw = line[f["start"] - 1:f["start"] - 1 + f["length"]].ljust(f["length"])
            vals[f["name"]] = _parse_value(f, raw, layout.get("date_format", "%Y%m%d"))
        out.append({"type": rdef["type"], "values": vals, "line": n})
    return out


def ruler(layout: dict, rtype: str, values: dict | None = None) -> dict:
    """For the layout editor's ruler view: a sample line plus each field's span."""
    rdef = record_def(layout, rtype)
    if rdef is None:
        raise LayoutError(f"No {rtype} record.")
    sample = values or {f["name"]: _sample_value(f) for f in rdef["fields"]}
    line = write_record(layout, rtype, sample)
    return {"line": line, "width": len(line),
            "fields": [{"name": f["name"], "start": f["start"], "end": f["start"] + f["length"] - 1, "length": f["length"],
                        "format": f.get("format", "text"), "text": line[f["start"] - 1:f["start"] - 1 + f["length"]]}
                       for f in sorted(rdef["fields"], key=lambda f: f["start"])]}


def _sample_value(f: dict) -> Any:
    fmt = f.get("format", "text")
    if "const" in f:
        return f["const"]
    if fmt == "amount":
        return 125000
    if fmt == "number":
        return "1234"
    if fmt == "date":
        return date.today()
    return f["name"].replace("_", " ")[: f["length"]]


def F(name: str, start: int, length: int, fmt: str = "text", **kw) -> dict:
    return {"name": name, "start": start, "length": length, "format": fmt, **kw}


# ---------------------------------------------------------------- seeded placeholder layouts
CHECK_ISSUE_A03 = {
    "date_format": "%m%d%Y", "record_length": 120,
    "records": [
        {"type": "header", "id": "H", "fields": [F("record_type", 1, 1, const="H"), F("bank_id", 2, 9, "number"), F("file_date", 11, 8, "date"),
                                                 F("company_code", 19, 10), F("profile_name", 29, 20)]},
        {"type": "detail", "id": "D", "fields": [F("record_type", 1, 1, const="D"), F("account", 2, 17, "number"), F("check_number", 19, 10, "number"),
                                                 F("amount_minor", 29, 12, "amount"), F("issue_date", 41, 8, "date"), F("void", 49, 1),
                                                 F("payee", 50, 40), F("payment_ref", 90, 20)]},
        {"type": "trailer", "id": "T", "fields": [F("record_type", 1, 1, const="T"), F("count", 2, 8, "number"), F("total_minor", 10, 14, "amount")]},
    ]}

CHECK_PRINT = {
    "date_format": "%Y%m%d", "record_length": 0,
    "records": [
        {"type": "header", "id": "HDR", "fields": [F("record_type", 1, 3, const="HDR"), F("company_code", 4, 10), F("file_date", 14, 8, "date"),
                                                   F("logo_ref", 22, 20), F("signature_ref", 42, 20)]},
        {"type": "detail", "id": "CHK", "fields": [F("record_type", 1, 3, const="CHK"), F("check_number", 4, 10, "number"), F("issue_date", 14, 8, "date"),
                                                   F("amount_minor", 22, 12, "amount"), F("account", 34, 17, "number"), F("payee", 51, 40),
                                                   F("address1", 91, 35), F("address2", 126, 35), F("city", 161, 25), F("state", 186, 2),
                                                   F("postal", 188, 10), F("memo", 198, 40), F("deliver_by", 238, 7), F("payment_ref", 245, 20)]},
        {"type": "remittance", "id": "RMT", "parent": "detail", "fields": [F("record_type", 1, 3, const="RMT"), F("invoice_number", 4, 20),
                                                                           F("invoice_date", 24, 8, "date"), F("amount_minor", 32, 12, "amount"),
                                                                           F("discount_minor", 44, 12, "amount")]},
        {"type": "trailer", "id": "TRL", "fields": [F("record_type", 1, 3, const="TRL"), F("count", 4, 8, "number"), F("total_minor", 12, 14, "amount")]},
    ]}

HIF_WIRE = {
    "date_format": "%Y%m%d", "record_length": 0,
    "records": [
        {"type": "detail", "id": "W", "fields": [
            F("record_type", 1, 1, const="W"), F("msg_type", 2, 5), F("business_function", 7, 3), F("trn", 10, 16),
            F("value_date", 26, 8, "date"), F("currency", 34, 3), F("amount_minor", 37, 15, "amount"),
            F("sender_aba", 52, 9, "number"), F("debtor_account", 61, 17, "number"), F("debtor_name", 78, 35),
            F("receiver_aba", 113, 9), F("beneficiary_bic", 122, 11), F("intermediary_bic", 133, 11),
            F("beneficiary_account", 144, 34), F("beneficiary_name", 178, 35), F("beneficiary_address", 213, 35),
            F("beneficiary_city", 248, 35), F("beneficiary_country", 283, 2), F("obi", 285, 140), F("purpose", 425, 35)]},
    ]}

POSITIVE_PAY = {
    "date_format": "%m%d%Y", "record_length": 80,
    "records": [
        {"type": "header", "id": "H", "fields": [F("record_type", 1, 1, const="H"), F("bank_id", 2, 9, "number"), F("file_date", 11, 8, "date"),
                                                 F("company_code", 19, 10)]},
        {"type": "detail", "id": "D", "fields": [F("record_type", 1, 1, const="D"), F("account", 2, 12, "number"), F("check_number", 14, 10, "number"),
                                                 F("amount_minor", 24, 12, "amount"), F("issue_date", 36, 8, "date"), F("void", 44, 1),
                                                 F("payee", 45, 35)]},
        {"type": "trailer", "id": "T", "fields": [F("record_type", 1, 1, const="T"), F("count", 2, 8, "number"), F("total_minor", 10, 14, "amount")]},
    ]}

SEED_LAYOUTS = {
    "check_issue_a03": ("Check issue (A03-style)", CHECK_ISSUE_A03),
    "check_print": ("Check print with remittance", CHECK_PRINT),
    "hif_wire": ("Wire host message (HIF-style)", HIF_WIRE),
    "positive_pay": ("Positive pay issue", POSITIVE_PAY),
}
