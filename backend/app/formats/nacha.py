"""NACHA ACH file writer and parser (spec 10.8).

94-character records; file header (1), batch header (5), entry detail (6), addenda (7),
batch control (8), file control (9); blocking factor 10 padded with all-9 records;
entry hash = sum of the 8-digit RDFI routing numbers, last 10 digits.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

RECORD = 94
BLOCK = 10
ALLOWED = re.compile(r"^[A-Za-z0-9 !\"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~]*$")
CREDIT_CODES = {"21", "22", "23", "31", "32", "33", "41", "42", "51", "52"}  # 21, 31, 41, 51: returns and NOCs of credits
DEBIT_CODES = {"26", "27", "28", "36", "37", "38", "46", "47", "55", "56"}  # 26, 36, 46, 56: returns and NOCs of debits
SEC_CODES = {"PPD", "CCD", "CTX", "WEB", "TEL"}


class NachaError(ValueError):
    pass


def clean(s: str | None) -> str:
    s = (s or "").upper()
    s = s.encode("ascii", "replace").decode().replace("?", " ") if not s.isascii() else s
    return "".join(ch if ALLOWED.match(ch) else " " for ch in s)


def alpha(s: str | None, n: int) -> str:
    return clean(s)[:n].ljust(n)


def num(v: int | str, n: int) -> str:
    s = str(v)
    if not s.isdigit():
        raise NachaError(f"Expected digits, got {s!r}")
    if len(s) > n:
        raise NachaError(f"Value {s} is longer than {n} digits")
    return s.zfill(n)


def aba_check_digit(first8: str) -> str:
    w = [3, 7, 1, 3, 7, 1, 3, 7]
    total = sum(int(d) * w[i] for i, d in enumerate(first8))
    return str((10 - total % 10) % 10)


def aba_valid(aba: str | None) -> bool:
    if not aba or not re.fullmatch(r"\d{9}", aba):
        return False
    return aba_check_digit(aba[:8]) == aba[8]


def file_id_modifier(n: int) -> str:
    """0 -> 'A' ... 25 -> 'Z', 26 -> '0' ... 35 -> '9'."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return alphabet[n % len(alphabet)]


@dataclass
class Context:
    immediate_destination: str  # 9 digit routing (written as ' ' + 9)
    immediate_origin: str  # 10 chars
    destination_name: str
    origin_name: str
    odfi_routing: str  # 9 digits; first 8 used
    file_id_modifier: str = "A"
    reference_code: str = ""
    created: datetime | None = None
    company_name: str = ""
    company_id: str = ""  # 10 chars, often '1' + EIN


@dataclass
class Entry:
    transaction_code: str
    routing: str
    account: str
    amount: int
    individual_id: str
    name: str
    addenda: str | None = None
    discretionary: str = ""
    source_ref: str = ""  # for lineage


@dataclass
class Batch:
    sec_code: str
    entry_description: str
    effective_date: date
    entries: list[Entry] = field(default_factory=list)
    company_name: str = ""
    company_id: str = ""
    discretionary: str = ""
    descriptive_date: str = ""


def _line(s: str) -> str:
    if len(s) != RECORD:
        raise NachaError(f"Record length {len(s)} != 94: {s!r}")
    return s


def write(batches: list[Batch], ctx: Context) -> tuple[bytes, list[dict]]:
    """Return file bytes and a trace list [{trace, source_ref, batch_no}] for lineage."""
    created = ctx.created or datetime.now()
    lines: list[str] = []
    lines.append(_line(
        "1" + "01" + (" " + num(ctx.immediate_destination, 9)) + ctx.immediate_origin.rjust(10)[:10]
        + created.strftime("%y%m%d") + created.strftime("%H%M") + ctx.file_id_modifier + "094" + "10" + "1"
        + alpha(ctx.destination_name, 23) + alpha(ctx.origin_name, 23) + alpha(ctx.reference_code, 8)))
    odfi8 = num(ctx.odfi_routing, 9)[:8]
    file_entry_count = 0
    file_hash = 0
    file_debit = file_credit = 0
    traces: list[dict] = []
    trace_seq = 0
    for bno, b in enumerate(batches, start=1):
        if b.sec_code not in SEC_CODES:
            raise NachaError(f"Unsupported SEC code {b.sec_code}")
        credits = any(e.transaction_code in CREDIT_CODES for e in b.entries)
        debits = any(e.transaction_code in DEBIT_CODES for e in b.entries)
        scc = "200" if credits and debits else ("220" if credits else "225")
        comp_name = b.company_name or ctx.company_name
        comp_id = b.company_id or ctx.company_id
        lines.append(_line(
            "5" + scc + alpha(comp_name, 16) + alpha(b.discretionary, 20) + alpha(comp_id, 10) + b.sec_code
            + alpha(b.entry_description, 10) + alpha(b.descriptive_date, 6) + b.effective_date.strftime("%y%m%d")
            + "   " + "1" + odfi8 + num(bno, 7)))
        count = 0
        bhash = 0
        bdebit = bcredit = 0
        for seq, e in enumerate(b.entries, start=1):
            if e.transaction_code not in CREDIT_CODES | DEBIT_CODES:
                raise NachaError(f"Unsupported transaction code {e.transaction_code}")
            if not aba_valid(e.routing):
                raise NachaError(f"Invalid routing number for {e.name}")
            if e.amount < 0 or e.amount > 99_999_999_99:
                raise NachaError("Entry amount out of range")
            trace_seq += 1
            trace = odfi8 + num(trace_seq, 7)
            lines.append(_line(
                "6" + e.transaction_code + e.routing[:8] + e.routing[8] + alpha(e.account, 17) + num(e.amount, 10)
                + alpha(e.individual_id, 15) + alpha(e.name, 22) + alpha(e.discretionary, 2)
                + ("1" if e.addenda else "0") + trace))
            traces.append({"trace": trace, "source_ref": e.source_ref, "batch_no": bno})
            count += 1
            if e.addenda:
                lines.append(_line("7" + "05" + alpha(e.addenda, 80) + num(1, 4) + trace[-7:]))
                count += 1
            bhash += int(e.routing[:8])
            if e.transaction_code in CREDIT_CODES:
                bcredit += e.amount
            else:
                bdebit += e.amount
        bhash_s = str(bhash)[-10:].zfill(10)
        lines.append(_line(
            "8" + scc + num(count, 6) + bhash_s + num(bdebit, 12) + num(bcredit, 12) + alpha(comp_id, 10)
            + " " * 19 + " " * 6 + odfi8 + num(bno, 7)))
        file_entry_count += count
        file_hash += bhash
        file_debit += bdebit
        file_credit += bcredit
    record_count = len(lines) + 1
    blocks = (record_count + BLOCK - 1) // BLOCK
    lines.append(_line(
        "9" + num(len(batches), 6) + num(blocks, 6) + num(file_entry_count, 8) + str(file_hash)[-10:].zfill(10)
        + num(file_debit, 12) + num(file_credit, 12) + " " * 39))
    while len(lines) % BLOCK:
        lines.append("9" * RECORD)
    return ("\n".join(lines) + "\n").encode("ascii"), traces


def parse(data: bytes) -> dict:
    """Parse and verify a NACHA file. Raises NachaError on structural problems."""
    text = data.decode("ascii", errors="strict")
    lines = [ln.rstrip("\r") for ln in text.split("\n") if ln.strip("\r") != ""]
    for i, ln in enumerate(lines, start=1):
        if len(ln) != RECORD:
            raise NachaError(f"Line {i} is {len(ln)} characters; NACHA records are 94.")
    if len(lines) % BLOCK:
        raise NachaError("File is not blocked to a multiple of 10 records.")
    if not lines or lines[0][0] != "1":
        raise NachaError("File header record (1) missing.")
    hdr = lines[0]
    out = {"header": {"immediate_destination": hdr[3:13].strip(), "immediate_origin": hdr[13:23].strip(),
                      "file_creation_date": hdr[23:29], "file_id_modifier": hdr[33], "destination_name": hdr[40:63].strip(),
                      "origin_name": hdr[63:86].strip(), "reference_code": hdr[86:94].strip()},
           "batches": [], "control": None}
    batch = None
    file_hash = file_entries = file_debit = file_credit = 0
    for i, ln in enumerate(lines[1:], start=2):
        t = ln[0]
        if t == "5":
            if batch is not None:
                raise NachaError(f"Line {i}: batch header before previous batch control.")
            batch = {"service_class": ln[1:4], "company_name": ln[4:20].strip(), "company_id": ln[40:50].strip(),
                     "sec_code": ln[50:53], "entry_description": ln[53:63].strip(), "effective_date": ln[69:75],
                     "batch_number": int(ln[87:94]), "entries": [], "_hash": 0, "_count": 0, "_debit": 0, "_credit": 0}
        elif t == "6":
            if batch is None:
                raise NachaError(f"Line {i}: entry outside a batch.")
            e = {"transaction_code": ln[1:3], "routing": ln[3:12], "account": ln[12:29].strip(), "amount": int(ln[29:39]),
                 "individual_id": ln[39:54].strip(), "name": ln[54:76].strip(), "addenda_indicator": ln[78],
                 "trace": ln[79:94], "addenda": None}
            batch["entries"].append(e)
            batch["_hash"] += int(ln[3:11])
            batch["_count"] += 1
            if e["transaction_code"] in CREDIT_CODES:
                batch["_credit"] += e["amount"]
            else:
                batch["_debit"] += e["amount"]
        elif t == "7":
            if batch is None or not batch["entries"]:
                raise NachaError(f"Line {i}: addenda without an entry.")
            batch["entries"][-1]["addenda"] = ln[3:83].strip()
            batch["_count"] += 1
        elif t == "8":
            if batch is None:
                raise NachaError(f"Line {i}: batch control without a batch.")
            cnt, h, d, c = int(ln[4:10]), int(ln[10:20]), int(ln[20:32]), int(ln[32:44])
            if cnt != batch["_count"]:
                raise NachaError(f"Batch {batch['batch_number']}: entry/addenda count {cnt} != {batch['_count']}.")
            if h != batch["_hash"] % 10**10:
                raise NachaError(f"Batch {batch['batch_number']}: entry hash mismatch.")
            if d != batch["_debit"] or c != batch["_credit"]:
                raise NachaError(f"Batch {batch['batch_number']}: debit/credit totals mismatch.")
            file_hash += batch["_hash"]
            file_entries += batch["_count"]
            file_debit += batch["_debit"]
            file_credit += batch["_credit"]
            out["batches"].append({k: v for k, v in batch.items() if not k.startswith("_")})
            batch = None
        elif t == "9":
            if ln == "9" * RECORD:
                continue
            if out["control"] is not None:
                raise NachaError(f"Line {i}: second file control record.")
            bc, blocks, ec, h, d, c = int(ln[1:7]), int(ln[7:13]), int(ln[13:21]), int(ln[21:31]), int(ln[31:43]), int(ln[43:55])
            if bc != len(out["batches"]):
                raise NachaError("File control batch count mismatch.")
            if ec != file_entries:
                raise NachaError("File control entry/addenda count mismatch.")
            if h != file_hash % 10**10:
                raise NachaError("File control entry hash mismatch.")
            if d != file_debit or c != file_credit:
                raise NachaError("File control totals mismatch.")
            if blocks != len(lines) // BLOCK:
                raise NachaError("File control block count mismatch.")
            out["control"] = {"batch_count": bc, "block_count": blocks, "entry_addenda_count": ec, "entry_hash": h,
                              "total_debit": d, "total_credit": c}
        else:
            raise NachaError(f"Line {i}: unknown record type {t!r}.")
    if batch is not None:
        raise NachaError("Last batch has no batch control record.")
    if out["control"] is None:
        raise NachaError("File control record (9) missing.")
    return out
