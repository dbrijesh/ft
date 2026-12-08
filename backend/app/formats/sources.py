"""Source-file readers for the mapping engine, plus layout sniffing (spec 10.1, 10.5 step 1).

Delimited and fixed-width sources are streamed line by line; footer rows are held back with a
small buffer so `skip_footer_rows` works without reading the whole file into memory.
"""
from __future__ import annotations

import codecs
import csv
import io
import json
import re
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Iterator

from openpyxl import load_workbook


class SourceError(ValueError):
    def __init__(self, message: str, line: int | None = None):
        super().__init__(message)
        self.line = line


@dataclass
class Row:
    no: int  # 1-based physical line / row number in the source
    values: dict[str, Any]
    raw: list[Any] = field(default_factory=list)


@dataclass
class ParseResult:
    headers: list[str]
    header_rows: list[list[str]]
    footer_rows: list[list[str]]


def _decode_lines(data: bytes, encoding: str) -> Iterator[tuple[int, str]]:
    dec = codecs.getincrementaldecoder(encoding)(errors="strict")
    buf = ""
    line_no = 0
    view = memoryview(data)
    pos = 0
    if encoding.lower().replace("-", "") in ("utf8", "utf8sig") and data[:3] == codecs.BOM_UTF8:
        pos = 3
    chunk = 1 << 16
    while pos < len(data):
        try:
            buf += dec.decode(view[pos:pos + chunk].tobytes())
        except UnicodeDecodeError as e:
            bad_line = line_no + buf.count("\n") + 1
            raise SourceError(f"The file is not valid {encoding} text near line {bad_line} (byte {pos + e.start}). "
                              f"Check the encoding setting.", bad_line)
        pos += chunk
        *lines, buf = buf.split("\n")
        for ln in lines:
            line_no += 1
            yield line_no, ln.rstrip("\r")
    buf += dec.decode(b"", final=True)
    if buf:
        line_no += 1
        yield line_no, buf.rstrip("\r")


def read_delimited(data: bytes, src: dict, meta: ParseResult) -> Iterator[Row]:
    enc = src.get("encoding") or "utf-8"
    delim = src.get("delimiter") or ","
    quote = src.get("quote") or '"'
    header_rows = int(src.get("header_rows", 1))
    footer_n = int(src.get("skip_footer_rows", 0))
    lines = _decode_lines(data, enc)

    def physical() -> Iterator[tuple[int, list[str]]]:
        # csv.reader over a generator of lines, tracking the starting line of each record
        pending: list[tuple[int, str]] = []
        for no, ln in lines:
            if not ln.strip() and not pending:
                continue
            pending.append((no, ln))
            text = "\n".join(x[1] for x in pending)
            if text.count(quote) % 2 == 1:
                continue  # quoted field spans lines
            try:
                rec = next(csv.reader([text], delimiter=delim, quotechar=quote))
            except csv.Error as e:
                raise SourceError(f"Line {pending[0][0]}: {e}", pending[0][0])
            yield pending[0][0], rec
            pending = []
        if pending:
            raise SourceError(f"Line {pending[0][0]}: a quoted value is never closed.", pending[0][0])

    it = physical()
    headers: list[str] = []
    for i in range(header_rows):
        try:
            no, rec = next(it)
        except StopIteration:
            raise SourceError("The file has no data rows.")
        meta.header_rows.append(rec)
        if i == header_rows - 1:
            headers = [h.strip() for h in rec]
    if not headers:
        headers = [f"col{i + 1}" for i in range(64)]
    meta.headers = headers
    buf: deque = deque()
    for no, rec in it:
        buf.append((no, rec))
        if len(buf) > footer_n:
            n0, r0 = buf.popleft()
            yield Row(n0, {headers[i] if i < len(headers) else f"col{i + 1}": v for i, v in enumerate(r0)}, r0)
    meta.footer_rows.extend(r for _, r in buf)


def read_fixed_width(data: bytes, src: dict, meta: ParseResult) -> Iterator[Row]:
    enc = src.get("encoding") or "utf-8"
    cols = src.get("fixed_width_columns") or []
    if not cols:
        raise SourceError("Fixed-width source needs fixed_width_columns.")
    header_rows = int(src.get("header_rows", 0))
    footer_n = int(src.get("skip_footer_rows", 0))
    record_filter = src.get("record_prefix")  # optional: only lines starting with this are data
    meta.headers = [c["name"] for c in cols]
    buf: deque = deque()
    seen = 0
    for no, ln in _decode_lines(data, enc):
        if not ln.strip():
            continue
        seen += 1
        if seen <= header_rows:
            meta.header_rows.append([ln])
            continue
        buf.append((no, ln))
        if len(buf) > footer_n:
            n0, l0 = buf.popleft()
            if record_filter and not l0.startswith(record_filter):
                continue
            vals = {c["name"]: l0[c["start"] - 1:c["start"] - 1 + c["length"]].strip() for c in cols}
            yield Row(n0, vals, [l0])
    meta.footer_rows.extend([ln] for _, ln in buf)


def read_excel(data: bytes, src: dict, meta: ParseResult) -> Iterator[Row]:
    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001
        raise SourceError(f"The file could not be opened as an Excel workbook: {e}")
    sheet = src.get("sheet")
    if sheet:
        if sheet not in wb.sheetnames:
            raise SourceError(f"The workbook has no sheet named {sheet!r}. Sheets: {', '.join(wb.sheetnames)}.")
        ws = wb[sheet]
    else:
        ws = wb.worksheets[0]
    header_rows = int(src.get("header_rows", 1))
    footer_n = int(src.get("skip_footer_rows", 0))
    headers: list[str] = []
    buf: deque = deque()
    for i, r in enumerate(ws.iter_rows(values_only=True), start=1):
        vals = ["" if v is None else (v.strftime("%Y-%m-%d") if isinstance(v, datetime) else v) for v in r]
        if i <= header_rows:
            meta.header_rows.append([str(v) for v in vals])
            if i == header_rows:
                headers = [str(v).strip() for v in vals]
                meta.headers = headers
            continue
        if all(v == "" for v in vals):
            continue
        buf.append((i, vals))
        if len(buf) > footer_n:
            n0, v0 = buf.popleft()
            yield Row(n0, {headers[j] if j < len(headers) else f"col{j + 1}": v for j, v in enumerate(v0)}, v0)
    meta.footer_rows.extend([str(x) for x in v] for _, v in buf)
    wb.close()


def _jsonpath(obj: Any, path: str) -> Iterator[tuple[Any, dict]]:
    """Tiny JSONPath subset: $.a.b[*].c[*] . Yields (item, parent_fields)."""
    p = (path or "$").strip()
    if p.startswith("$"):
        p = p[1:]
    tokens = [t for t in re.split(r"\.(?![^\[]*\])", p.lstrip(".")) if t] if p else []

    def walk(o: Any, toks: list[str], parents: dict) -> Iterator[tuple[Any, dict]]:
        if not toks:
            yield o, parents
            return
        t = toks[0]
        m = re.fullmatch(r"([^\[]*)(\[\*\])?", t)
        name, star = m.group(1), m.group(2)
        nxt = o.get(name) if name and isinstance(o, dict) else o
        if star:
            if not isinstance(nxt, list):
                return
            for item in nxt:
                newp = dict(parents)
                if isinstance(item, dict) and len(toks) > 1:
                    for k, v in item.items():
                        if not isinstance(v, (list, dict)):
                            newp[k] = v  # nearest parent wins for the short name
                            if name:
                                newp[f"{name}.{k}"] = v
                yield from walk(item, toks[1:], newp)
        else:
            if isinstance(o, dict):
                for k, v in o.items():
                    if not isinstance(v, (list, dict)):
                        parents = {**parents, k: v}
            yield from walk(nxt, toks[1:], parents)

    yield from walk(obj, tokens, {})


def _flatten(d: Any, prefix: str = "") -> dict:
    out = {}
    if isinstance(d, dict):
        for k, v in d.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                out.update(_flatten(v, key))
            else:
                out[key] = v
    else:
        out[prefix or "value"] = d
    return out


def read_json(data: bytes, src: dict, meta: ParseResult) -> Iterator[Row]:
    enc = src.get("encoding") or "utf-8"
    text = data.decode(enc, errors="strict") if data else ""
    items: list[tuple[Any, dict, int]] = []
    doc = None
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        if text.lstrip().startswith("[") or text.count("\n") < 1:
            raise SourceError(f"Line {e.lineno}: the JSON is not valid ({e.msg}).", e.lineno)
    if doc is not None:
        if isinstance(doc, list) and not src.get("record_path"):
            items = [(x, {}, i + 1) for i, x in enumerate(doc)]
        else:
            items = [(x, parents, i + 1) for i, (x, parents) in enumerate(_jsonpath(doc, src.get("record_path") or "$[*]"))]
    else:  # JSON Lines
        for no, ln in enumerate(text.splitlines(), start=1):
            if ln.strip():
                try:
                    items.append((json.loads(ln), {}, no))
                except json.JSONDecodeError as e:
                    raise SourceError(f"Line {no}: the JSON line is not valid ({e.msg}).", no)
    headers: list[str] = []
    for obj, parents, no in items:
        flat = {**{f"$parent.{k}": v for k, v in parents.items()}, **_flatten(obj)}
        # keep nested lists available too (e.g. invoices)
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, list):
                    flat[k] = v
        for k in flat:
            if k not in headers:
                headers.append(k)
        meta.headers = headers
        yield Row(no, flat, [])


def read_xml(data: bytes, src: dict, meta: ParseResult) -> Iterator[Row]:
    from lxml import etree
    try:
        doc = etree.fromstring(data)
    except etree.XMLSyntaxError as e:
        raise SourceError(f"Line {e.lineno}: the XML is not well formed ({e.msg}).", e.lineno)
    path = src.get("record_path") or "/*/*"
    if path.startswith("$"):
        path = "/" + path[2:].replace("[*]", "").replace(".", "/")
    nodes = doc.xpath(path)
    headers: list[str] = []
    for i, n in enumerate(nodes, start=1):
        vals: dict[str, Any] = {f"@{k}": v for k, v in n.attrib.items()}
        for child in n.iter():
            if child is n or not isinstance(child.tag, str):
                continue
            tag = etree.QName(child).localname
            if len(child) == 0:
                rel = []
                p = child
                while p is not None and p is not n:
                    rel.append(etree.QName(p).localname)
                    p = p.getparent()
                key = ".".join(reversed(rel))
                vals[key] = (child.text or "").strip()
                vals.setdefault(tag, (child.text or "").strip())
        for k in vals:
            if k not in headers:
                headers.append(k)
        meta.headers = headers
        yield Row(n.sourceline or i, vals, [])


READERS = {"delimited": read_delimited, "fixed_width": read_fixed_width, "excel": read_excel, "json": read_json, "xml": read_xml}


def read(data: bytes, src: dict) -> tuple[Iterator[Row], ParseResult]:
    kind = src.get("kind", "delimited")
    if kind not in READERS:
        raise SourceError(f"Unknown source kind {kind!r}.")
    meta = ParseResult([], [], [])
    return READERS[kind](data, src, meta), meta


# ---------------- sniffing ----------------
DATE_PATTERNS = [
    (r"^\d{4}-\d{2}-\d{2}$", "YYYY-MM-DD"), (r"^\d{1,2}/\d{1,2}/\d{4}$", "MM/DD/YYYY"), (r"^\d{8}$", "YYYYMMDD"),
    (r"^\d{1,2}-\d{1,2}-\d{4}$", "MM-DD-YYYY"), (r"^\d{1,2}\.\d{1,2}\.\d{4}$", "DD.MM.YYYY"),
]
MONEY_RE = re.compile(r"^\(?-?[$€£¥]?\s?-?\d{1,3}(,\d{3})*(\.\d{1,2})?\)?$|^-?[$€£¥]?\d+(\.\d{1,2})$")
NUMBER_RE = re.compile(r"^-?\d+(\.\d+)?$")


def detect_kind(name: str, data: bytes) -> str:
    n = name.lower()
    if n.endswith(".xlsx") or data[:2] == b"PK":
        return "excel"
    if n.endswith(".json") or n.endswith(".jsonl"):
        return "json"
    if n.endswith(".xml") or data.lstrip()[:5] == b"<?xml":
        return "xml"
    head = data[:4096].decode("utf-8", errors="ignore")
    lines = [ln for ln in head.splitlines() if ln.strip()][:10]
    if lines and all(d not in lines[0] for d in (",", "|", "\t", ";")):
        lens = {len(ln) for ln in lines[:-1]}
        if len(lens) <= 2:
            return "fixed_width"
    return "delimited"


def detect_encoding(data: bytes) -> str:
    if data[:3] == codecs.BOM_UTF8:
        return "utf-8-sig"
    try:
        data[:65536].decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        return "cp1252"


def infer_type(values: list[Any]) -> dict:
    vals = [v for v in values if v not in (None, "")]
    if not vals:
        return {"type": "text"}
    sv = [str(v).strip() for v in vals]
    for rx, pat in DATE_PATTERNS:
        if all(re.match(rx, s) for s in sv):
            if pat == "MM/DD/YYYY" and any(int(s.split("/")[0]) > 12 for s in sv):
                pat = "DD/MM/YYYY"
            if pat == "YYYYMMDD" and not all(1900 < int(s[:4]) < 2100 and 1 <= int(s[4:6]) <= 12 for s in sv):
                break
            return {"type": "date", "pattern": pat}
    if all(NUMBER_RE.match(s) for s in sv):
        if all(len(s) == 9 and s.isdigit() for s in sv):
            from app.formats.nacha import aba_valid
            if all(aba_valid(s) for s in sv):
                return {"type": "routing"}
        if any("." in s for s in sv):
            return {"type": "money" if all(len(s.split(".")[1]) <= 2 for s in sv if "." in s) else "number"}
        return {"type": "number"}
    if all(MONEY_RE.match(s) for s in sv):
        return {"type": "money"}
    return {"type": "text"}


def sniff(name: str, data: bytes, max_rows: int = 100) -> dict:
    """Guess layout and column types; return a source config plus the first rows."""
    kind = detect_kind(name, data)
    src: dict[str, Any] = {"kind": kind, "encoding": detect_encoding(data) if kind not in ("excel",) else "utf-8"}
    sheets: list[str] = []
    if kind == "delimited":
        head = data[:8192].decode(src["encoding"], errors="ignore")
        try:
            dialect = csv.Sniffer().sniff(head.split("\n", 5)[0] + "\n" + "\n".join(head.split("\n")[1:5]), delimiters=",|\t;")
            src["delimiter"] = dialect.delimiter
        except csv.Error:
            src["delimiter"] = ","
        src["quote"] = '"'
        src["header_rows"] = 1
        lines = [ln for ln in head.splitlines() if ln.strip()]
        # footer detection: last line has fewer columns or starts with TRAILER/TOTAL
        tail = data[-2048:].decode(src["encoding"], errors="ignore").splitlines()
        tail = [t for t in tail if t.strip()]
        if tail and re.match(r"^(TRAILER|TOTAL|T,|FOOTER|99)", tail[-1].strip().upper()):
            src["skip_footer_rows"] = 1
        else:
            src["skip_footer_rows"] = 0
        if lines and not re.search(r"[A-Za-z]", lines[0]):
            src["header_rows"] = 0
    elif kind == "excel":
        wb = load_workbook(io.BytesIO(data), read_only=True)
        sheets = wb.sheetnames
        wb.close()
        src["sheet"] = sheets[0] if sheets else None
        src["header_rows"] = 1
        src["skip_footer_rows"] = 0
    elif kind == "json":
        try:
            doc = json.loads(data.decode("utf-8"))
            if isinstance(doc, dict):
                for k, v in doc.items():
                    if isinstance(v, list) and v and isinstance(v[0], dict):
                        src["record_path"] = f"$.{k}[*]"
                        break
        except json.JSONDecodeError:
            pass
    elif kind == "xml":
        from lxml import etree
        try:
            doc = etree.fromstring(data)
            if len(doc):
                first = doc[0]
                src["record_path"] = f"/*/*[local-name()='{etree.QName(first).localname}']"
        except etree.XMLSyntaxError:
            pass
    elif kind == "fixed_width":
        text = data.decode(src["encoding"], errors="ignore").splitlines()
        text = [t for t in text if t.strip()]
        src["header_rows"] = 1 if text and text[0][:1].isalpha() and len(text) > 2 and text[0][:1] != text[1][:1] else 0
        src["skip_footer_rows"] = 1 if len(text) > 2 and text[-1][:1] != text[-2][:1] else 0
        src["fixed_width_columns"] = guess_fixed_columns(text[src["header_rows"]:len(text) - src["skip_footer_rows"]][:50])
    rows: list[Row] = []
    headers: list[str] = []
    error = None
    try:
        it, meta = read(data, src)
        for r in it:
            rows.append(r)
            if len(rows) >= max_rows:
                break
        headers = meta.headers
    except SourceError as e:
        error = str(e)
    columns = []
    for h in headers:
        t = infer_type([r.values.get(h) for r in rows if not isinstance(r.values.get(h), list)])
        columns.append({"name": h, **t, "sample": next((str(r.values.get(h)) for r in rows if r.values.get(h) not in (None, "")), "")})
    return {"source": src, "sheets": sheets, "columns": columns, "headers": headers,
            "rows": [{"no": r.no, "values": {k: (v if not isinstance(v, list) else f"[{len(v)} items]") for k, v in r.values.items()}} for r in rows],
            "error": error}


def guess_fixed_columns(lines: list[str]) -> list[dict]:
    """Split fixed-width lines at positions where every line has a space boundary."""
    if not lines:
        return []
    width = max(len(ln) for ln in lines)
    padded = [ln.ljust(width) for ln in lines]
    is_space = [all(ln[i] == " " for ln in padded) for i in range(width)]
    cols = []
    start = None
    for i in range(width + 1):
        sp = i == width or is_space[i]
        if not sp and start is None:
            start = i
        elif sp and start is not None:
            # merge digit/alpha transitions? keep simple
            cols.append({"name": f"field{len(cols) + 1}", "start": start + 1, "length": i - start})
            start = None
    return cols
