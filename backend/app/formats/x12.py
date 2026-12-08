"""ANSI X12 820 (payment order / remittance), 997 (functional acknowledgement) and 824 (application advice).

ISA/GS/ST envelopes with configurable separators and control numbers per trading partner; segment counts
in SE, group counts in GE, interchange counts in IEA. Writers and parsers round-trip.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime


class X12Error(ValueError):
    pass


@dataclass
class Envelope:
    sender_id: str
    receiver_id: str
    interchange_control: int  # ISA13, unique per trading partner
    group_control: int  # GS06
    functional_id: str = "RA"  # RA = 820, FA = 997, AG = 824
    element_sep: str = "*"
    segment_term: str = "~"
    sub_sep: str = ":"
    usage: str = "P"  # P production, T test
    version: str = "004010"
    created: datetime | None = None


def _isa(env: Envelope) -> str:
    c = env.created or datetime.now()
    e = env.element_sep
    return e.join(["ISA", "00", " " * 10, "00", " " * 10, "ZZ", env.sender_id.ljust(15)[:15], "ZZ", env.receiver_id.ljust(15)[:15],
                   c.strftime("%y%m%d"), c.strftime("%H%M"), "U", "00401", f"{env.interchange_control:09d}", "0", env.usage, env.sub_sep])


def _wrap(env: Envelope, sets: list[list[list[str]]], st_code: str) -> bytes:
    """sets: list of transaction sets, each a list of segments (lists of elements, without ST/SE)."""
    c = env.created or datetime.now()
    e, t = env.element_sep, env.segment_term
    segs = [_isa(env), e.join(["GS", env.functional_id, env.sender_id.strip(), env.receiver_id.strip(), c.strftime("%Y%m%d"), c.strftime("%H%M"),
                               str(env.group_control), "X", env.version])]
    for i, body in enumerate(sets, start=1):
        ctl = f"{i:04d}"
        st = [["ST", st_code, ctl]] + body
        segs += [e.join(s) for s in st]
        segs.append(e.join(["SE", str(len(st) + 1), ctl]))
    segs.append(e.join(["GE", str(len(sets)), str(env.group_control)]))
    segs.append(e.join(["IEA", "1", f"{env.interchange_control:09d}"]))
    return (t + "\n").join(segs).encode("ascii") + (t + "\n").encode("ascii")


def _clean(s) -> str:
    return "".join(ch for ch in str(s or "") if ch not in "*~:^\n\r").strip()[:60]


def _amt(minor: int) -> str:
    return f"{minor / 100:.2f}"


# ------------------------------------------------------------------ 820
def write_820(payments: list[dict], env: Envelope, payer_name: str) -> bytes:
    """payments: [{payment_ref, amount_minor, payment_date, buyer_id, supplier_id, supplier_name, account_type, invoices:[{number, date, amount_minor, discount_minor}]}]
    One transaction set per payment. No card number is ever written: VISA resolves it from the buyer's lodged account."""
    env.functional_id = "RA"
    sets = []
    for p in payments:
        d = p["payment_date"] if isinstance(p["payment_date"], date) else date.fromisoformat(str(p["payment_date"])[:10])
        body = [["BPR", "C", _amt(p["amount_minor"]), "C", "VPP" if p.get("network", "visa") == "visa" else "ZZZ", "", "", "", "", "", "", "", "", "",
                 "", "", d.strftime("%Y%m%d")],
                ["TRN", "1", _clean(p["payment_ref"])],
                ["REF", "BY", _clean(p.get("buyer_id"))],
                ["DTM", "097", d.strftime("%Y%m%d")],
                ["N1", "PR", _clean(payer_name)],
                ["N1", "PE", _clean(p.get("supplier_name")), "92", _clean(p.get("supplier_id"))]]
        if p.get("alias_account"):
            body.append(["REF", "AL", _clean(p["alias_account"])])
        body.append(["ENT", "1"])
        for inv in p.get("invoices") or []:
            body.append(["RMR", "IV", _clean(inv.get("number")), "PO", _amt(int(inv.get("amount_minor") or 0)), "",
                         _amt(int(inv.get("discount_minor") or 0))])
            if inv.get("date"):
                body.append(["DTM", "003", str(inv["date"]).replace("-", "")[:8]])
        sets.append(body)
    return _wrap(env, sets, "820")


def segments(data: bytes) -> tuple[list[list[str]], dict]:
    text = data.decode("ascii", errors="replace").strip()
    if not text.startswith("ISA"):
        raise X12Error("Not an X12 interchange (no ISA segment).")
    if len(text) < 106:
        raise X12Error("The ISA segment is too short.")
    esep = text[3]
    term = text[105]
    sub = text[104]
    segs = [s.strip().split(esep) for s in text.split(term) if s.strip()]
    return segs, {"element_sep": esep, "segment_term": term, "sub_sep": sub}


def envelope_info(segs: list[list[str]]) -> dict:
    isa = segs[0]
    gs = next((s for s in segs if s[0] == "GS"), None)
    info = {"sender_id": isa[6].strip(), "receiver_id": isa[8].strip(), "interchange_control": int(isa[13]),
            "functional_id": gs[1] if gs else None, "group_control": int(gs[6]) if gs else None}
    _check_counts(segs)
    return info


def _check_counts(segs: list[list[str]]) -> None:
    st_start = None
    sets = 0
    for i, s in enumerate(segs):
        if s[0] == "ST":
            st_start = i
            sets += 1
        elif s[0] == "SE":
            if st_start is None:
                raise X12Error("SE without ST.")
            n = i - st_start + 1
            if int(s[1]) != n:
                raise X12Error(f"SE segment count {s[1]} does not match {n} segments.")
            st_start = None
        elif s[0] == "GE" and int(s[1]) != sets:
            raise X12Error(f"GE transaction set count {s[1]} does not match {sets}.")
        elif s[0] == "IEA" and int(s[2]) != int(segs[0][13]):
            raise X12Error("IEA control number does not match ISA13.")


def parse_820(data: bytes) -> dict:
    segs, seps = segments(data)
    info = envelope_info(segs)
    out = []
    cur = None
    inv = None
    for s in segs:
        tag = s[0]
        if tag == "ST":
            cur = {"st_control": s[2], "invoices": [], "alias_account": None}
        elif tag == "BPR" and cur is not None:
            cur["amount_minor"] = round(float(s[2]) * 100)
            cur["payment_date"] = s[16] if len(s) > 16 else None
        elif tag == "TRN" and cur is not None:
            cur["payment_ref"] = s[2]
        elif tag == "REF" and cur is not None:
            if s[1] == "BY":
                cur["buyer_id"] = s[2]
            elif s[1] == "AL":
                cur["alias_account"] = s[2]
        elif tag == "N1" and cur is not None:
            if s[1] == "PR":
                cur["payer_name"] = s[2]
            elif s[1] == "PE":
                cur["supplier_name"] = s[2]
                cur["supplier_id"] = s[4] if len(s) > 4 else ""
        elif tag == "RMR" and cur is not None:
            inv = {"number": s[2], "amount_minor": round(float(s[4]) * 100), "discount_minor": round(float(s[6]) * 100) if len(s) > 6 and s[6] else 0}
            cur["invoices"].append(inv)
        elif tag == "DTM" and cur is not None and s[1] == "003" and inv is not None:
            inv["date"] = f"{s[2][:4]}-{s[2][4:6]}-{s[2][6:8]}"
        elif tag == "SE" and cur is not None:
            out.append(cur)
            cur = None
            inv = None
    return {"envelope": info, "separators": seps, "payments": out}


# ------------------------------------------------------------------ 997
def write_997(env: Envelope, acked_group: dict, set_results: list[dict], group_result: str) -> bytes:
    """acked_group: {functional_id, group_control}; set_results: [{st_code, st_control, result: A|E|R, errors:[codes]}]."""
    env.functional_id = "FA"
    body = [["AK1", acked_group["functional_id"], str(acked_group["group_control"])]]
    for r in set_results:
        body.append(["AK2", r.get("st_code", "820"), r["st_control"]])
        for code in r.get("errors", []):
            body.append(["AK3", "BPR", "1", "", code])
        body.append(["AK5", r["result"]] + (list(r.get("errors", []))[:5] if r["result"] != "A" else []))
    accepted = sum(1 for r in set_results if r["result"] in ("A", "E"))
    body.append(["AK9", group_result, str(len(set_results)), str(len(set_results)), str(accepted)])
    return _wrap(env, [body], "997")


def parse_997(data: bytes) -> dict:
    segs, _ = segments(data)
    info = envelope_info(segs)
    group = None
    sets = []
    cur = None
    result = None
    for s in segs:
        if s[0] == "AK1":
            group = {"functional_id": s[1], "group_control": int(s[2])}
        elif s[0] == "AK2":
            cur = {"st_code": s[1], "st_control": s[2], "errors": []}
        elif s[0] == "AK3" and cur is not None:
            cur["errors"].append(s[4] if len(s) > 4 else "")
        elif s[0] == "AK5" and cur is not None:
            cur["result"] = s[1]
            for x in s[2:]:
                if x and x not in cur["errors"]:
                    cur["errors"].append(x)
            sets.append(cur)
            cur = None
        elif s[0] == "AK9":
            result = {"code": s[1], "included": int(s[2]), "received": int(s[3]), "accepted": int(s[4])}
    return {"envelope": info, "group": group, "sets": sets, "group_result": result}


# ------------------------------------------------------------------ 824
def write_824(env: Envelope, original: dict, items: list[dict]) -> bytes:
    """original: {group_control, interchange_control, filename}; items: [{ref, result: TA|TE|TR, codes:[], message}]
    OTI01: TA accepted, TE accepted with errors, TR rejected; TED carries the error code and text."""
    env.functional_id = "AG"
    c = env.created or datetime.now()
    body = [["BGN", "00", _clean(original.get("filename", "ACK"))[:30], c.strftime("%Y%m%d")]]
    for it in items:
        body.append(["OTI", it["result"], "TN", _clean(it["ref"]), "", "", "", "", str(original.get("group_control", "")), "820"])
        for code in it.get("codes", []):
            body.append(["TED", _clean(code), _clean(it.get("message", ""))])
    return _wrap(env, [body], "824")


def parse_824(data: bytes) -> dict:
    segs, _ = segments(data)
    info = envelope_info(segs)
    bgn = next((s for s in segs if s[0] == "BGN"), None)
    items = []
    cur = None
    for s in segs:
        if s[0] == "OTI":
            cur = {"result": s[1], "ref": s[3], "codes": [], "message": "",
                   "original_group_control": s[8] if len(s) > 8 else ""}
            items.append(cur)
        elif s[0] == "TED" and cur is not None:
            cur["codes"].append(s[1])
            cur["message"] = (cur["message"] + "; " if cur["message"] else "") + (s[2] if len(s) > 2 else "")
    return {"envelope": info, "reference": bgn[2] if bgn else "", "items": items}


RESULT_824 = {"TA": "accepted", "TE": "accepted_with_errors", "TR": "rejected"}
RESULT_997 = {"A": "accepted", "E": "accepted_with_errors", "R": "rejected", "P": "accepted_with_errors"}
