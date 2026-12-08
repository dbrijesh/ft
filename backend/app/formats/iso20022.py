"""ISO 20022 writers: pain.001.001.09, pacs.008.001.08 (XSD-validated) and a camt.056 recall stub."""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from lxml import etree

XSD_DIR = Path(__file__).parent / "xsd"
NS = {
    "pain001": "urn:iso:std:iso:20022:tech:xsd:pain.001.001.09",
    "pacs008": "urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08",
    "camt056": "urn:iso:std:iso:20022:tech:xsd:camt.056.001.08",
}
SCHEMA_FILES = {"pain001": "pain.001.001.09.xsd", "pacs008": "pacs.008.001.08.xsd"}
CHARGES = {"OUR": "DEBT", "SHA": "SHAR", "BEN": "CRED", "DEBT": "DEBT", "SHAR": "SHAR", "CRED": "CRED", "SLEV": "SLEV"}
ZERO_DECIMAL = {"JPY", "KRW", "CLP", "VND"}
BIC_RE = re.compile(r"^[A-Z0-9]{4}[A-Z]{2}[A-Z0-9]{2}([A-Z0-9]{3})?$")


class IsoError(ValueError):
    pass


@dataclass
class Context:
    msg_id: str
    initiating_party: str
    debtor_name: str
    debtor_agent_bic: str
    debtor_agent_aba: str
    created: datetime | None = None


def amount_str(minor: int, ccy: str) -> str:
    if ccy in ZERO_DECIMAL:
        return str(minor)
    return f"{Decimal(minor) / 100:.2f}"


def bic_valid(bic: str | None) -> bool:
    return bool(bic) and bool(BIC_RE.match(bic))


def iban_valid(iban: str | None) -> bool:
    if not iban:
        return False
    s = iban.replace(" ", "").upper()
    if not re.fullmatch(r"[A-Z]{2}\d{2}[A-Z0-9]{1,30}", s):
        return False
    rearr = s[4:] + s[:4]
    digits = "".join(str(int(ch, 36)) for ch in rearr)
    return int(digits) % 97 == 1


def iban_checksum(country: str, bban: str) -> str:
    rearr = bban + country + "00"
    digits = "".join(str(int(ch, 36)) for ch in rearr.upper())
    return f"{98 - int(digits) % 97:02d}"


def _sub(parent, tag, text=None, **attrs):
    el = etree.SubElement(parent, tag, **attrs)
    if text is not None:
        el.text = str(text)
    return el


def _t(s: str | None, n: int) -> str:
    s = (s or "").strip()
    return s[:n] if s else "NOTPROVIDED"[:n]


def _agent(parent, tag, *, bic: str | None = None, aba: str | None = None, name: str | None = None):
    a = _sub(parent, tag)
    fi = _sub(a, "FinInstnId")
    if bic:
        _sub(fi, "BICFI", bic)
    if aba:
        cs = _sub(fi, "ClrSysMmbId")
        _sub(_sub(cs, "ClrSysId"), "Cd", "USABA")
        _sub(cs, "MmbId", aba)
    if name and not bic and not aba:
        _sub(fi, "Nm", name[:140])
    return a


def _party(parent, tag, name: str | None, address: dict | None = None):
    p = _sub(parent, tag)
    _sub(p, "Nm", _t(name, 140))
    addr = address or {}
    if any(addr.get(k) for k in ("line1", "city", "postal", "country", "state")):
        pa = _sub(p, "PstlAdr")
        if addr.get("line1"):
            _sub(pa, "StrtNm", addr["line1"][:70])
        if addr.get("postal"):
            _sub(pa, "PstCd", str(addr["postal"])[:16])
        if addr.get("city"):
            _sub(pa, "TwnNm", addr["city"][:35])
        if addr.get("state"):
            _sub(pa, "CtrySubDvsn", addr["state"][:35])
        if addr.get("country") and re.fullmatch(r"[A-Z]{2}", addr["country"]):
            _sub(pa, "Ctry", addr["country"])
    return p


def _account(parent, tag, *, iban: str | None = None, other: str | None = None):
    a = _sub(parent, tag)
    i = _sub(a, "Id")
    if iban:
        _sub(i, "IBAN", iban.replace(" ", "").upper())
    else:
        _sub(_sub(i, "Othr"), "Id", _t(other, 34))
    return a


def _rmt(parent, rec: dict):
    r = rec.get("remittance") or {}
    parts = []
    if r.get("invoice_numbers"):
        parts.append("INV " + ",".join(map(str, r["invoice_numbers"])))
    if r.get("free_text"):
        parts.append(str(r["free_text"]))
    if parts:
        _sub(_sub(parent, "RmtInf"), "Ustrd", " ".join(parts)[:140])


def _total(records: list[dict]) -> int:
    return sum(int(r["amount_minor"]) for r in records)


def write_pain001(records: list[dict], ctx: Context) -> bytes:
    if not records:
        raise IsoError("No records to write.")
    ns = NS["pain001"]
    root = etree.Element("Document", nsmap={None: ns})
    doc = _sub(root, "CstmrCdtTrfInitn")
    gh = _sub(doc, "GrpHdr")
    _sub(gh, "MsgId", ctx.msg_id[:35])
    _sub(gh, "CreDtTm", (ctx.created or datetime.now()).replace(microsecond=0).isoformat())
    _sub(gh, "NbOfTxs", len(records))
    _sub(gh, "CtrlSum", f"{Decimal(_total(records)) / 100:.2f}")
    _sub(_sub(gh, "InitgPty"), "Nm", _t(ctx.initiating_party, 140))
    # one PmtInf per (requested_date, debtor account, currency)
    groups: dict[tuple, list[dict]] = {}
    for r in records:
        groups.setdefault((r["requested_date"], r.get("debtor_account_ref", ""), r.get("currency", "USD")), []).append(r)
    for gi, ((d, acct, ccy), recs) in enumerate(groups.items(), start=1):
        pi = _sub(doc, "PmtInf")
        _sub(pi, "PmtInfId", f"{ctx.msg_id[:30]}-{gi}")
        _sub(pi, "PmtMtd", "TRF")
        _sub(pi, "NbOfTxs", len(recs))
        _sub(pi, "CtrlSum", f"{Decimal(_total(recs)) / 100:.2f}")
        _sub(_sub(pi, "ReqdExctnDt"), "Dt", str(d))
        _party(pi, "Dbtr", ctx.debtor_name)
        _account(pi, "DbtrAcct", other=acct or "UNKNOWN")
        _agent(pi, "DbtrAgt", bic=ctx.debtor_agent_bic)
        for r in recs:
            tx = _sub(pi, "CdtTrfTxInf")
            pid = _sub(tx, "PmtId")
            _sub(pid, "EndToEndId", _t(r.get("end_to_end_id"), 35))
            amt = _sub(tx, "Amt")
            _sub(amt, "InstdAmt", amount_str(int(r["amount_minor"]), r.get("currency", "USD")), Ccy=r.get("currency", "USD"))
            wire = r.get("wire") or {}
            if wire.get("charges"):
                _sub(tx, "ChrgBr", CHARGES.get(wire["charges"], "SHAR"))
            if wire.get("intermediary_bic"):
                _agent(tx, "IntrmyAgt1", bic=wire["intermediary_bic"])
            c = r.get("creditor") or {}
            if c.get("bic") or c.get("routing"):
                _agent(tx, "CdtrAgt", bic=c.get("bic") or None, aba=None if c.get("bic") else c.get("routing"))
            _party(tx, "Cdtr", c.get("name"), c.get("address"))
            if c.get("iban") or c.get("account"):
                _account(tx, "CdtrAcct", iban=c.get("iban") or None, other=c.get("account"))
            if wire.get("purpose"):
                _sub(_sub(tx, "Purp"), "Prtry", wire["purpose"][:35])
            _rmt(tx, r)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def write_pacs008(records: list[dict], ctx: Context) -> bytes:
    if not records:
        raise IsoError("No records to write.")
    ns = NS["pacs008"]
    root = etree.Element("Document", nsmap={None: ns})
    doc = _sub(root, "FIToFICstmrCdtTrf")
    gh = _sub(doc, "GrpHdr")
    _sub(gh, "MsgId", ctx.msg_id[:35])
    _sub(gh, "CreDtTm", (ctx.created or datetime.now()).replace(microsecond=0).isoformat())
    _sub(gh, "NbOfTxs", len(records))
    _sub(gh, "CtrlSum", f"{Decimal(_total(records)) / 100:.2f}")
    ccys = {r.get("currency", "USD") for r in records}
    if len(ccys) == 1:
        _sub(gh, "TtlIntrBkSttlmAmt", amount_str(_total(records), ccys.pop()), Ccy=records[0].get("currency", "USD"))
    dates = {str(r["requested_date"]) for r in records}
    if len(dates) == 1:
        _sub(gh, "IntrBkSttlmDt", dates.pop())
    st = _sub(gh, "SttlmInf")
    _sub(st, "SttlmMtd", "CLRG")
    for r in records:
        tx = _sub(doc, "CdtTrfTxInf")
        pid = _sub(tx, "PmtId")
        _sub(pid, "InstrId", _t(r.get("end_to_end_id"), 35))
        _sub(pid, "EndToEndId", _t(r.get("end_to_end_id"), 35))
        _sub(pid, "UETR", r.get("uetr") or str(uuid.uuid4()))
        if r.get("payment_type") == "instant":
            _sub(_sub(_sub(tx, "PmtTpInf"), "LclInstrm"), "Prtry", "INSTANT")
        ccy = r.get("currency", "USD")
        _sub(tx, "IntrBkSttlmAmt", amount_str(int(r["amount_minor"]), ccy), Ccy=ccy)
        _sub(tx, "IntrBkSttlmDt", str(r["requested_date"]))
        wire = r.get("wire") or {}
        _sub(tx, "ChrgBr", CHARGES.get(wire.get("charges") or "SHA", "SHAR"))
        _agent(tx, "InstgAgt", bic=ctx.debtor_agent_bic)
        if wire.get("intermediary_bic"):
            _agent(tx, "IntrmyAgt1", bic=wire["intermediary_bic"])
        _party(tx, "Dbtr", r.get("debtor_name") or ctx.debtor_name)
        _account(tx, "DbtrAcct", other=r.get("debtor_account_ref") or "UNKNOWN")
        _agent(tx, "DbtrAgt", aba=ctx.debtor_agent_aba)
        c = r.get("creditor") or {}
        _agent(tx, "CdtrAgt", bic=c.get("bic") or None, aba=None if c.get("bic") else (c.get("routing") or None),
               name=None if (c.get("bic") or c.get("routing")) else "UNKNOWN")
        _party(tx, "Cdtr", c.get("name"), c.get("address"))
        if c.get("iban") or c.get("account"):
            _account(tx, "CdtrAcct", iban=c.get("iban") or None, other=c.get("account"))
        if wire.get("purpose"):
            _sub(_sub(tx, "Purp"), "Prtry", wire["purpose"][:35])
        _rmt(tx, r)
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


def write_camt056(original_msg_id: str, end_to_end_id: str, amount_minor: int, ccy: str, reason: str, case_id: str) -> bytes:
    """Recall request stub (not XSD-validated; logged and sent to the mock core)."""
    ns = NS["camt056"]
    root = etree.Element("Document", nsmap={None: ns})
    doc = _sub(root, "FIToFIPmtCxlReq")
    assg = _sub(doc, "Assgnmt")
    _sub(assg, "Id", case_id[:35])
    _sub(assg, "CreDtTm", datetime.now().replace(microsecond=0).isoformat())
    und = _sub(doc, "Undrlyg")
    tx = _sub(und, "TxInf")
    _sub(tx, "OrgnlGrpInf").append(etree.fromstring(f"<OrgnlMsgId xmlns='{ns}'>{original_msg_id[:35]}</OrgnlMsgId>"))
    _sub(tx, "OrgnlEndToEndId", end_to_end_id[:35])
    _sub(tx, "OrgnlIntrBkSttlmAmt", amount_str(amount_minor, ccy), Ccy=ccy)
    _sub(_sub(tx, "CxlRsnInf"), "AddtlInf", reason[:105])
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)


@lru_cache
def _schema(kind: str) -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(XSD_DIR / SCHEMA_FILES[kind])))


def validate(xml: bytes, kind: str) -> list[str]:
    """Return a list of XSD errors (empty when valid)."""
    try:
        doc = etree.fromstring(xml)
    except etree.XMLSyntaxError as e:
        return [f"XML is not well formed: {e}"]
    schema = _schema(kind)
    if schema.validate(doc):
        return []
    return [f"Line {e.line}: {e.message}" for e in schema.error_log]


def parse(xml: bytes) -> dict:
    """Parse pain.001 / pacs.008 into {kind, msg_id, nb_of_txs, ctrl_sum, transactions:[...]}"""
    doc = etree.fromstring(xml)
    ns = doc.nsmap.get(None, "")
    kind = "pain001" if "pain.001" in ns else "pacs008" if "pacs.008" in ns else "unknown"
    def find(el, path):
        parts = path.split("/")
        cur = el
        for p in parts:
            cur = cur.find(f"{{{ns}}}{p}") if cur is not None else None
        return cur
    def text(el, path):
        x = find(el, path)
        return x.text if x is not None else None
    if kind == "pain001":
        body = find(doc, "CstmrCdtTrfInitn")
    else:
        body = find(doc, "FIToFICstmrCdtTrf")
    gh = find(body, "GrpHdr")
    txs = []
    for tx in body.iter(f"{{{ns}}}CdtTrfTxInf"):
        amt = find(tx, "Amt/InstdAmt") if kind == "pain001" else find(tx, "IntrBkSttlmAmt")
        txs.append({"end_to_end_id": text(tx, "PmtId/EndToEndId"), "amount": amt.text if amt is not None else None,
                    "currency": amt.get("Ccy") if amt is not None else None, "creditor": text(tx, "Cdtr/Nm")})
    return {"kind": kind, "msg_id": text(gh, "MsgId"), "nb_of_txs": int(text(gh, "NbOfTxs") or 0),
            "ctrl_sum": text(gh, "CtrlSum"), "transactions": txs}
