"""Processor connectors (spec 8.3). One connector per downstream processor; each implements

    build_outbound(items, ctx) -> list[Built]      canonical payment items -> files in the processor's format
    parse_ack(raw, meta) -> ParsedAck              the processor's acknowledgement -> file and item results

Sending is done by the processor's configured transport (app/transports). The registry maps a processor's
`inbound_format` to its connector, so adding a processor is configuration plus (at most) one connector.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Protocol

from app.formats import csv_vendor, fixed_layout, nacha, x12
from app.modules.payables.filenames import render


@dataclass
class SendContext:
    bank: dict
    company: dict  # name, code, ach_company_id, id
    processor: object  # bank_config.Processor row
    vendor_profile: object | None  # bank_config.VendorProfile row
    layout: dict | None = None
    print_layout: dict | None = None
    file_seq: int = 0  # files already sent today for this company and vendor profile (NACHA file ID modifier)
    interchange_control: int = 1  # X12 control numbers per trading partner
    when: datetime | None = None
    check_stock: dict = field(default_factory=dict)
    null_file: bool = False
    shadow: bool = False

    @property
    def profile_name(self) -> str:
        return self.vendor_profile.profile_name if self.vendor_profile else self.company.get("code", "CO").lower()

    def filename(self, suffix: str = "") -> str:
        pattern = self.vendor_profile.filename_pay_pattern if self.vendor_profile else "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}"
        return render(pattern, self.profile_name, self.when or datetime.now()) + suffix


@dataclass
class Built:
    filename: str
    data: bytes
    format: str
    item_refs: dict[str, str]  # payment id -> reference inside the file (trace, check number, ST control, payment ref)
    control: dict = field(default_factory=dict)
    item_count: int = 0
    total_amount: int = 0
    kind: str = "payment"  # payment | print | null


@dataclass
class ParsedAck:
    format: str
    file_result: str | None  # accepted | accepted_with_errors | rejected | None (item-level only)
    items: list[dict]  # {ref, result, codes, message, extra}
    match_hints: dict  # filename, interchange_control, group_control, buyer_id, payment_refs, correlation_id
    summary: str = ""


class ProcessorConnector(Protocol):
    code: str

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]: ...

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck: ...


# ------------------------------------------------------------------ ACH (NACHA, PEP+ style)
class AchConnector:
    code = "nacha"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        b = ctx.bank
        batches: dict[tuple, nacha.Batch] = {}
        for it in items:
            a = it.get("ach") or {}
            key = (a.get("sec_code") or "CCD", it["requested_date"], a.get("entry_description") or "PAYMENTS")
            if key not in batches:
                batches[key] = nacha.Batch(sec_code=key[0], entry_description=key[2], effective_date=date.fromisoformat(key[1]),
                                           company_name=ctx.company["name"], company_id=ctx.company.get("ach_company_id") or "1000000000")
            c = it.get("creditor") or {}
            batches[key].entries.append(nacha.Entry(
                transaction_code=a.get("transaction_code") or "22", routing=c.get("routing") or "", account=str(c.get("account") or ""),
                amount=int(it["amount_minor"]), individual_id=(a.get("individual_id") or it.get("end_to_end_id") or "")[:15],
                name=c.get("name") or "", addenda=a.get("addenda") or None, source_ref=it["item_key"]))
        mod = nacha.file_id_modifier(ctx.file_seq)
        nctx = nacha.Context(immediate_destination=b["immediate_destination"], immediate_origin=b["immediate_origin"],
                             destination_name=b.get("short_name", "") + " ACH", origin_name=ctx.company["name"], odfi_routing=b["routing_number"],
                             file_id_modifier=mod, reference_code=ctx.profile_name[:8].upper(), created=ctx.when,
                             company_name=ctx.company["name"], company_id=ctx.company.get("ach_company_id") or "1000000000")
        data, traces = nacha.write(list(batches.values()), nctx)
        nacha.parse(data)  # structural self-check: entry hash, counts, blocking
        refs: dict[str, str] = {}
        for t in traces:
            refs.setdefault(t["source_ref"], t["trace"])
        total = sum(int(i["amount_minor"]) for i in items)
        return [Built(ctx.filename(), data, "nacha", refs, {"file_id_modifier": mod, "traces": {t["source_ref"]: t["trace"] for t in traces}},
                      len(items), total, "null" if not items else "payment")]

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        """ACH processor replies: a processing report (CSV: file,status,code,message) or a NACHA return/NOC file."""
        text = raw.decode("ascii", errors="replace")
        if text.startswith("101"):
            parsed = nacha.parse(raw)
            items = []
            for b in parsed["batches"]:
                for e in b["entries"]:
                    # return/NOC addenda: code(3) + 6 blank + original trace(15) + original RDFI(8) + reason text
                    ad = e.get("addenda") or ""
                    code = ad[:3] if ad[:1] in ("R", "C") else "R01"
                    kind = "noc" if code.startswith("C") else "returned"
                    orig = ad[9:24].strip()
                    items.append({"ref": orig or e.get("trace", ""), "result": kind, "codes": [code], "message": ad[32:].strip(),
                                  "extra": {"orig_trace": orig}})
            return ParsedAck("nacha_return", None, items, {"filename": meta.get("filename")}, f"{len(items)} return/NOC entr{'y' if len(items) == 1 else 'ies'}")
        rows = csv_vendor.read(raw)
        r0 = rows[0] if rows else {}
        status = (r0.get("status") or "").lower()
        res = {"accepted": "accepted", "rejected": "rejected", "accepted_with_errors": "accepted_with_errors"}.get(status, "accepted")
        return ParsedAck("processing_report", res, [], {"filename": r0.get("file")}, r0.get("message") or f"File {res.replace('_', ' ')}",)


# ------------------------------------------------------------------ Checks (A03-style issue + print file, Broadridge style)
class CheckConnector:
    code = "check_issue"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        layout = ctx.layout or fixed_layout.CHECK_ISSUE_A03
        plo = ctx.print_layout or fixed_layout.CHECK_PRINT
        when = ctx.when or datetime.now()
        refs = {}
        issue_rows, print_rows = [], []
        for it in items:
            chk = it.get("check") or {}
            c = it.get("creditor") or {}
            ad = c.get("address") or {}
            refs[it["item_key"]] = str(chk.get("check_number"))
            issue_rows.append({"values": {"account": it["debtor_account_ref"], "check_number": chk.get("check_number"), "amount_minor": it["amount_minor"],
                                          "issue_date": it["requested_date"], "void": "", "payee": c.get("name"), "payment_ref": it["end_to_end_id"]}})
            children = [{"type": "remittance", "values": {"invoice_number": inv.get("number"), "invoice_date": inv.get("date"),
                                                          "amount_minor": inv.get("amount_minor"), "discount_minor": inv.get("discount_minor") or 0}}
                        for inv in ((it.get("remittance") or {}).get("invoices") or [])]
            print_rows.append({"values": {"check_number": chk.get("check_number"), "issue_date": it["requested_date"], "amount_minor": it["amount_minor"],
                                          "account": it["debtor_account_ref"], "payee": c.get("name"), "address1": ad.get("line1"),
                                          "address2": ad.get("line2"), "city": ad.get("city"), "state": ad.get("state"), "postal": ad.get("postal"),
                                          "memo": chk.get("memo"), "deliver_by": chk.get("deliver_by") or "mail", "payment_ref": it["end_to_end_id"]},
                               "children": children})
        total = sum(int(i["amount_minor"]) for i in items)
        trailer = {"count": len(items), "total_minor": total}
        issue = fixed_layout.write(layout, {"bank_id": ctx.bank["routing_number"], "file_date": when.date(), "company_code": ctx.company["code"],
                                            "profile_name": ctx.profile_name}, issue_rows, trailer)
        printf = fixed_layout.write(plo, {"company_code": ctx.company["code"], "file_date": when.date(), "logo_ref": ctx.check_stock.get("logo_ref", ""),
                                          "signature_ref": ctx.check_stock.get("signature_ref", "")}, print_rows, trailer)
        base = ctx.filename()
        return [Built(base, issue, "check_issue", refs, {"layout": "check_issue"}, len(items), total),
                Built(base + ".prt", printf, "check_print", refs, {"layout": "check_print"}, len(items), total, "print")]

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        rows = csv_vendor.read(raw)
        items = [{"ref": r.get("payment_ref") or r.get("check_number"), "result": (r.get("status") or "").lower(), "codes": [],
                  "message": f"Check {r.get('check_number')} {r.get('status', '').lower()}" + (f" ({r['tracking']})" if r.get("tracking") else ""),
                  "extra": {"check_number": r.get("check_number")}} for r in rows]
        return ParsedAck("check_status", None, items, {"filename": meta.get("filename"), "payment_refs": [i["ref"] for i in items]},
                         f"{len(items)} check status update(s)")


# ------------------------------------------------------------------ Wires (HIF-style in FTREQ over MQ, PAYplus style)
def ftreq(payment_id: str, hif_line: str, when: datetime | None = None) -> str:
    return f"FTREQ|{payment_id}|{(when or datetime.now()).isoformat(timespec='seconds')}\n{hif_line}\n"


def parse_wire_reply(text: str) -> dict:
    head = text.strip().splitlines()[0]
    parts = head.split("|")
    if parts[0] not in ("FTRINF", "FTRREP") or len(parts) < 3:
        raise ValueError(f"Not a wire host reply: {head[:40]!r}")
    if parts[0] == "FTRINF":
        return {"type": "FTRINF", "correlation_id": parts[1], "status": parts[2], "text": parts[3] if len(parts) > 3 else ""}
    return {"type": "FTRREP", "correlation_id": parts[1], "result": parts[2], "fed_ref": parts[3] if len(parts) > 3 else "",
            "reason": parts[4] if len(parts) > 4 else ""}


class WireConnector:
    code = "hif_wire"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        layout = ctx.layout or fixed_layout.HIF_WIRE
        out = []
        for it in items:
            c = it.get("creditor") or {}
            ad = c.get("address") or {}
            w = it.get("wire") or {}
            intl = it["payment_type"] == "wire_intl"
            trn = it["end_to_end_id"][:16]
            line = fixed_layout.write_record(layout, "detail", {
                "msg_type": "FTREQ", "business_function": "CTR", "trn": trn, "value_date": it["requested_date"], "currency": it.get("currency", "USD"),
                "amount_minor": it["amount_minor"], "sender_aba": ctx.bank["routing_number"], "debtor_account": it["debtor_account_ref"],
                "debtor_name": ctx.company["name"], "receiver_aba": "" if intl else (c.get("routing") or ""), "beneficiary_bic": c.get("bic") or "",
                "intermediary_bic": w.get("intermediary_bic") or "", "beneficiary_account": c.get("iban") or c.get("account") or "",
                "beneficiary_name": c.get("name"), "beneficiary_address": ad.get("line1"), "beneficiary_city": ad.get("city"),
                "beneficiary_country": ad.get("country") or ("US" if not intl else ""), "obi": w.get("obi") or "", "purpose": w.get("purpose") or ""})
            msg = ftreq(it["payment_id"], line, ctx.when)
            out.append(Built(f"FTREQ_{trn}", msg.encode(), "ftreq", {it["item_key"]: trn}, {"correlation_id": it["payment_id"], "trn": trn},
                             1, int(it["amount_minor"])))
        return out

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        r = parse_wire_reply(raw.decode())
        if r["type"] == "FTRINF":
            return ParsedAck("mq_reply", None, [{"ref": r["correlation_id"], "result": "in_process", "codes": [r["status"]], "message": r["text"],
                                                  "extra": r}], {"correlation_id": r["correlation_id"]}, f"Wire status: {r['status']}")
        res = "completed" if r["result"] == "COMPLETED" else "unsuccessful"
        return ParsedAck("mq_reply", None, [{"ref": r["correlation_id"], "result": res, "codes": [r["result"]], "message": r["reason"], "extra": r}],
                         {"correlation_id": r["correlation_id"]}, f"Wire {res}")


# ------------------------------------------------------------------ Cards: VISA (X12 820 via card gateway)
class VisaConnector:
    code = "x12_820"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        env = x12.Envelope(sender_id=ctx.bank.get("short_name", "BANK").upper()[:15], receiver_id="VISAGW", interchange_control=ctx.interchange_control,
                           group_control=ctx.interchange_control, created=ctx.when)
        pays = []
        refs = {}
        for i, it in enumerate(items, start=1):
            card = it.get("card") or {}
            pays.append({"payment_ref": it["end_to_end_id"], "amount_minor": it["amount_minor"], "payment_date": it["requested_date"],
                         "buyer_id": card.get("buyer_id"), "supplier_id": card.get("supplier_id"), "supplier_name": (it.get("creditor") or {}).get("name"),
                         "network": "visa", "invoices": (it.get("remittance") or {}).get("invoices") or []})
            refs[it["item_key"]] = f"{i:04d}"
        data = x12.write_820(pays, env, ctx.company["name"])
        csv_vendor.assert_no_card_numbers(data)
        total = sum(int(i["amount_minor"]) for i in items)
        buyer = (items[0].get("card") or {}).get("buyer_id") if items else ""
        return [Built(ctx.filename(), data, "x12_820", refs, {"interchange_control": env.interchange_control, "group_control": env.group_control,
                                                              "buyer_id": buyer, "payment_refs": {it["item_key"]: it["end_to_end_id"] for it in items}},
                      len(items), total)]

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        segs, _ = x12.segments(raw)
        st = next((s[1] for s in segs if s[0] == "ST"), "")
        if st == "997":
            p = x12.parse_997(raw)
            g = p["group_result"] or {}
            file_res = x12.RESULT_997.get(g.get("code", "A"), "accepted")
            items = [{"ref": s["st_control"], "result": x12.RESULT_997.get(s.get("result", "A"), "accepted"), "codes": s.get("errors", []),
                      "message": "", "extra": {"by": "st_control"}} for s in p["sets"]]
            return ParsedAck("x12_997", file_res, items, {"group_control": (p["group"] or {}).get("group_control"), "filename": meta.get("filename")},
                             f"Functional acknowledgement: {file_res.replace('_', ' ')}")
        if st == "824":
            p = x12.parse_824(raw)
            items = [{"ref": i["ref"], "result": x12.RESULT_824.get(i["result"], "accepted"), "codes": i["codes"], "message": i["message"],
                      "extra": {"by": "payment_ref"}} for i in p["items"]]
            rej = sum(1 for i in items if i["result"] == "rejected")
            file_res = "rejected" if items and rej == len(items) else ("accepted_with_errors" if rej else "accepted")
            gc = next((i.get("original_group_control") for i in p["items"] if i.get("original_group_control")), None)
            return ParsedAck("x12_824", file_res, items, {"group_control": int(gc) if gc else None, "reference": p["reference"],
                                                          "payment_refs": [i["ref"] for i in items], "filename": meta.get("filename")},
                             f"Application advice: {len(items) - rej} accepted, {rej} rejected")
        raise ValueError(f"Unexpected X12 transaction set {st}.")


# ------------------------------------------------------------------ Cards: BORA (vendor CSV via card gateway)
class BoraConnector:
    code = "bora_csv"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        rows = []
        refs = {}
        for it in items:
            card = it.get("card") or {}
            rows.append({"buyer_id": card.get("buyer_id"), "supplier_id": card.get("supplier_id"), "supplier_name": (it.get("creditor") or {}).get("name"),
                         "payment_ref": it["end_to_end_id"], "amount": csv_vendor.amount_str(int(it["amount_minor"])), "currency": it.get("currency", "USD"),
                         "payment_date": it["requested_date"],
                         "invoice_numbers": ";".join(str(i.get("number")) for i in ((it.get("remittance") or {}).get("invoices") or [])),
                         "alias_account": card.get("alias_account") or ""})
            refs[it["item_key"]] = it["end_to_end_id"]
        data = csv_vendor.write_bora(rows)
        total = sum(int(i["amount_minor"]) for i in items)
        buyer = (items[0].get("card") or {}).get("buyer_id") if items else ""
        return [Built(ctx.filename(".csv"), data, "bora_csv", refs, {"buyer_id": buyer, "payment_refs": {it["item_key"]: it["end_to_end_id"] for it in items}},
                      len(items), total)]

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        if raw.lstrip().startswith(b"ISA"):
            return VisaConnector().parse_ack(raw, meta)
        rows = csv_vendor.read(raw)
        items = [{"ref": r.get("payment_ref"), "result": {"ACCEPTED": "accepted", "REJECTED": "rejected"}.get((r.get("status") or "").upper(), "accepted"),
                  "codes": [r["code"]] if r.get("code") else [], "message": r.get("message") or "", "extra": {"by": "payment_ref"}} for r in rows]
        rej = sum(1 for i in items if i["result"] == "rejected")
        file_res = "rejected" if items and rej == len(items) else ("accepted_with_errors" if rej else "accepted")
        return ParsedAck("csv", file_res, items, {"payment_refs": [i["ref"] for i in items], "filename": meta.get("filename")},
                         f"{len(items) - rej} accepted, {rej} rejected")


# ------------------------------------------------------------------ Payer Direct Hub (settlement CSV, inbound only)
class SettlementConnector:
    code = "pdh_csv"

    def build_outbound(self, items: list[dict], ctx: SendContext) -> list[Built]:
        return []

    def parse_ack(self, raw: bytes, meta: dict) -> ParsedAck:
        rows = csv_vendor.read(raw)
        items = [{"ref": r.get("payment_ref"), "result": "settled" if (r.get("status") or "").upper() == "SETTLED" else "settlement_break",
                  "codes": [r.get("status", "")], "message": r.get("message") or "",
                  "extra": {"amount_minor": csv_vendor.parse_amount(r.get("amount") or "0"), "buyer_id": r.get("buyer_id"), "network": r.get("network")}}
                 for r in rows]
        return ParsedAck("settlement", None, items, {"payment_refs": [i["ref"] for i in items], "filename": meta.get("filename")},
                         f"{len(items)} settlement line(s)")


CONNECTORS: dict[str, ProcessorConnector] = {c.code: c for c in (AchConnector(), CheckConnector(), WireConnector(), VisaConnector(),
                                                                  BoraConnector(), SettlementConnector())}


def connector_for(processor) -> ProcessorConnector:
    c = CONNECTORS.get(processor.inbound_format)
    if c is None:
        raise KeyError(f"No connector for format {processor.inbound_format}.")
    return c


def to_json(obj) -> str:
    return json.dumps(obj, default=str)
