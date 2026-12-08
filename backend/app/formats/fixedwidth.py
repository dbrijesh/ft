"""Configurable fixed-width writer used by the positive-pay issue file and check print vendor file.
The layout lives in bank settings, so the bank can change it without code changes (spec 10.8)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

DEFAULT_POSITIVE_PAY_LAYOUT = {
    "record_length": 80,
    "date_format": "%m%d%Y",
    "header": [
        {"const": "H"}, {"field": "bank_id", "width": 9, "align": "right", "pad": "0"},
        {"field": "file_date", "width": 8, "type": "date"}, {"field": "company_code", "width": 10},
    ],
    "detail": [
        {"const": "D"},
        {"field": "account", "width": 12, "align": "right", "pad": "0"},
        {"field": "check_number", "width": 10, "align": "right", "pad": "0"},
        {"field": "amount_minor", "width": 12, "align": "right", "pad": "0", "type": "amount"},
        {"field": "issue_date", "width": 8, "type": "date"},
        {"field": "void", "width": 1, "map": {"true": "V", "false": " "}},
        {"field": "payee", "width": 35},
    ],
    "trailer": [
        {"const": "T"}, {"field": "count", "width": 8, "align": "right", "pad": "0"},
        {"field": "total_minor", "width": 14, "align": "right", "pad": "0", "type": "amount"},
    ],
}

DEFAULT_CHECK_PRINT_LAYOUT = {
    "record_length": 200,
    "date_format": "%Y%m%d",
    "header": [{"const": "HDR"}, {"field": "company_code", "width": 10}, {"field": "file_date", "width": 8, "type": "date"}],
    "detail": [
        {"const": "CHK"},
        {"field": "check_number", "width": 10, "align": "right", "pad": "0"},
        {"field": "issue_date", "width": 8, "type": "date"},
        {"field": "amount_minor", "width": 12, "align": "right", "pad": "0", "type": "amount"},
        {"field": "account", "width": 12, "align": "right", "pad": "0"},
        {"field": "payee", "width": 40},
        {"field": "line1", "width": 35}, {"field": "city", "width": 20}, {"field": "state", "width": 2},
        {"field": "postal", "width": 10}, {"field": "memo", "width": 30},
    ],
    "trailer": [{"const": "TRL"}, {"field": "count", "width": 8, "align": "right", "pad": "0"},
                {"field": "total_minor", "width": 14, "align": "right", "pad": "0", "type": "amount"}],
}


class FixedWidthError(ValueError):
    pass


def _fmt(spec: dict, values: dict[str, Any], date_format: str) -> str:
    if "const" in spec:
        return spec["const"]
    v = values.get(spec["field"])
    t = spec.get("type")
    if t == "date" and v not in (None, ""):
        if isinstance(v, str):
            v = date.fromisoformat(v[:10])
        v = v.strftime(spec.get("format", date_format))
    elif t == "amount":
        v = str(int(v or 0))
    if "map" in spec:
        v = spec["map"].get(str(v).lower(), spec["map"].get("default", ""))
    s = "" if v is None else str(v)
    w = spec["width"]
    if len(s) > w:
        if t == "amount" or spec.get("align") == "right" and spec.get("pad") == "0":
            raise FixedWidthError(f"Value for {spec['field']} ({s}) is wider than {w}.")
        s = s[:w]
    pad = spec.get("pad", " ")
    return s.rjust(w, pad) if spec.get("align") == "right" else s.ljust(w, pad)


def render_line(specs: list[dict], values: dict, layout: dict) -> str:
    line = "".join(_fmt(s, values, layout.get("date_format", "%m%d%Y")) for s in specs)
    n = layout.get("record_length")
    return line.ljust(n)[:n] if n else line


def write(records: list[dict], layout: dict, header_values: dict | None = None) -> bytes:
    lines = []
    hv = {"file_date": datetime.now().date(), **(header_values or {})}
    if layout.get("header"):
        lines.append(render_line(layout["header"], hv, layout))
    total = 0
    for r in records:
        lines.append(render_line(layout["detail"], r, layout))
        total += int(r.get("amount_minor") or 0)
    if layout.get("trailer"):
        lines.append(render_line(layout["trailer"], {**hv, "count": len(records), "total_minor": total}, layout))
    return ("\r\n".join(lines) + "\r\n").encode("ascii", errors="replace")


def parse(data: bytes, layout: dict) -> dict:
    """Parse a file written with `layout` (used for round-trip tests and by the mock core)."""
    lines = [ln for ln in data.decode("ascii").splitlines() if ln.strip()]
    det_prefix = layout["detail"][0].get("const", "")
    out = {"records": [], "trailer": None}
    for ln in lines:
        if det_prefix and ln.startswith(det_prefix):
            pos = 0
            rec = {}
            for s in layout["detail"]:
                w = len(s["const"]) if "const" in s else s["width"]
                if "field" in s:
                    rec[s["field"]] = ln[pos:pos + w].strip()
                pos += w
            out["records"].append(rec)
        elif layout.get("trailer") and ln.startswith(layout["trailer"][0].get("const", "~")):
            pos = 0
            rec = {}
            for s in layout["trailer"]:
                w = len(s["const"]) if "const" in s else s["width"]
                if "field" in s:
                    rec[s["field"]] = ln[pos:pos + w].strip()
                pos += w
            out["trailer"] = rec
    return out
