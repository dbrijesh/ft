"""The mock processors: ACH (PEP+ style), check print (Broadridge style), card gateway with VISA and BORA
(Momentum style), Payer Direct Hub settlement, and the wire host (PAYplus style) over MQ."""
from __future__ import annotations

import json
import random
from datetime import date, datetime, timedelta

from app.formats import csv_vendor, fixed_layout, nacha, x12
from mocks import base

# ============================================================================ ACH processor
def ach_tick() -> int:
    s = base.settings()
    n = 0
    st = base.load_state()
    for p in base.pending_files(base.NODES["ach"], s["delay_seconds"]):
        meta = base.meta_of(p)
        name = p.name
        if name.startswith("TEST_"):
            base.reply(base.NODES["ach"], f"{name}.ok", b"TEST OK\r\n", name, test=True)
            base.done(p)
            n += 1
            continue
        try:
            data = base.maybe_decrypt("ach_processor", p.read_bytes())
            parsed = nacha.parse(data)
            entries = [(b, e) for b in parsed["batches"] for e in b["entries"]]
            status, code, msg = "ACCEPTED", "", f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'} accepted" if entries else "NULL file accepted"
        except Exception as e:  # noqa: BLE001
            entries, status, code, msg = [], "REJECTED", "F01", f"File rejected: {e}"[:200]
        rpt = csv_vendor.write([{"file": name, "status": status, "code": code, "message": msg}], ["file", "status", "code", "message"])
        base.reply(base.NODES["ach"], f"{name}.rpt", rpt, name)
        if status == "ACCEPTED":
            for b, e in entries:
                forced_return = "RETURN" in e["name"].upper()
                forced_noc = "NOC" in e["name"].upper()
                if forced_return or forced_noc or base.chance(s["return_rate"]):
                    st["returns_due"].append({"file": name, "trace": e["trace"], "name": e["name"], "amount": e["amount"], "routing": e["routing"],
                                              "account": e["account"], "code": "C01" if forced_noc else ("R01" if forced_return else random.choice(["R01", "R03", "R04"])),
                                              "due": (datetime.now() + timedelta(seconds=s["delay_seconds"])).isoformat(), "sec": b["sec_code"]})
        base.done(p)
        n += 1
    # returns and NOCs come back in a later file, like a real ACH processor
    due = [r for r in st["returns_due"] if datetime.fromisoformat(r["due"]) <= datetime.now()]
    if due:
        base.reply(base.NODES["ach"], f"returns_{base.stamp()}.ach", _return_file(due), due[0]["file"], kind="returns")
        st["returns_due"] = [r for r in st["returns_due"] if r not in due]
        n += 1
    base.save_state(st)
    return n


def _return_file(items: list[dict]) -> bytes:
    """A NACHA return/NOC file: each entry carries a 99 (or 98) addenda with the code and the original trace."""
    batch = nacha.Batch(sec_code=items[0].get("sec") or "CCD", entry_description="RETURNS", effective_date=date.today(),
                        company_name="ACH PROCESSOR", company_id="9999999999")
    for r in items:
        code = r["code"]
        # addenda: code(3) + date of death(6, blank) + original trace(15) + original RDFI(8) + reason text
        add = f"{code}      {r['trace']:<15}{r['routing'][:8]}{'Corrected account number' if code.startswith('C') else 'Returned by RDFI'}"
        batch.entries.append(nacha.Entry(transaction_code="21", routing=r["routing"], account=r["account"], amount=r["amount"] if not code.startswith("C") else 0,
                                         individual_id=r["trace"][-15:], name=r["name"], addenda=add))
    ctx = nacha.Context(immediate_destination="021000021", immediate_origin=" 999999999", destination_name="TREASURYHUB", origin_name="ACH PROCESSOR",
                        odfi_routing="021000021", file_id_modifier="R", reference_code="RETURNS")
    data, _ = nacha.write([batch], ctx)
    return data


# ============================================================================ check processor
def check_tick() -> int:
    s = base.settings()
    st = base.load_state()
    n = 0
    lay = fixed_layout.CHECK_ISSUE_A03
    for p in base.pending_files(base.NODES["check"], s["delay_seconds"]):
        name = p.name
        if name.startswith("TEST_"):
            base.reply(base.NODES["check"], f"{name}.ok", b"TEST OK\r\n", name, test=True)
            base.done(p)
            continue
        if name.endswith(".prt"):  # print file: logos, signatures, remittance; nothing to report back separately
            base.done(p)
            continue
        data = base.maybe_decrypt("check_processor", p.read_bytes())
        rows = []
        for rec in fixed_layout.parse(lay, data):
            if rec["type"] != "detail":
                continue
            v = rec["values"]
            void = "VOID" in (v.get("payee") or "").upper()
            rows.append({"check_number": v["check_number"], "account_last4": str(v.get("account", ""))[-4:], "payment_ref": v.get("payment_ref"),
                         "status": "VOIDED" if void else "PRINTED", "status_date": date.today().isoformat(), "tracking": ""})
            if not void:
                st["checks_due"].append({"file": name, "row": {**rows[-1], "status": "MAILED", "tracking": f"USPS{random.randint(10**9, 10**10 - 1)}"},
                                         "due": (datetime.now() + timedelta(seconds=s["delay_seconds"])).isoformat()})
        base.reply(base.NODES["check"], f"status_{base.stamp()}.csv", csv_vendor.write(rows, csv_vendor.CHECK_STATUS_COLUMNS), name)
        base.done(p)
        n += 1
    due = [c for c in st["checks_due"] if datetime.fromisoformat(c["due"]) <= datetime.now()]
    if due:
        base.reply(base.NODES["check"], f"status_{base.stamp()}.csv", csv_vendor.write([c["row"] for c in due], csv_vendor.CHECK_STATUS_COLUMNS),
                   due[0]["file"])
        st["checks_due"] = [c for c in st["checks_due"] if c not in due]
        n += 1
    base.save_state(st)
    return n


# ============================================================================ card gateway, VISA and BORA
def card_tick() -> int:
    s = base.settings()
    st = base.load_state()
    n = 0
    for p in base.pending_files(base.NODES["card"], s["delay_seconds"]):
        name = p.name
        if name.startswith("TEST_"):
            base.reply(base.NODES["card"], f"{name}.ok", b"TEST OK\r\n", name, test=True)
            base.done(p)
            continue
        raw = base.maybe_decrypt("card_gateway", p.read_bytes())
        if raw.lstrip().startswith(b"ISA"):
            _visa(name, raw, s, st)
        else:
            _bora(name, raw, s, st)
        base.done(p)
        n += 1
    due = [x for x in st["settle_due"] if datetime.fromisoformat(x["due"]) <= datetime.now()]
    if due:
        rows = []
        for x in due:
            brk = base.chance(s["settlement_break_rate"])
            rows.append({"settlement_date": date.today().isoformat(), "network": x["network"], "buyer_id": x["buyer_id"], "payment_ref": x["ref"],
                         "amount": csv_vendor.amount_str(x["amount"] - (100 if brk else 0)), "status": "BREAK" if brk else "SETTLED",
                         "message": "Settled amount differs by 1.00" if brk else ""})
        d = base.data_dir("drop", "pdh", "replies")
        name = f"settlement_{base.stamp()}.csv"
        (d / name).write_bytes(csv_vendor.write(rows, csv_vendor.PDH_COLUMNS))
        (d / (name + ".meta.json")).write_text(json.dumps({"filename": name}))
        st["settle_due"] = [x for x in st["settle_due"] if x not in due]
        n += 1
    base.save_state(st)
    return n


def _visa(name: str, raw: bytes, s: dict, st: dict) -> None:
    try:
        parsed = x12.parse_820(raw)
    except x12.X12Error as e:
        env = x12.Envelope("VISAGW", "TREASURYHUB", random.randint(1, 999999), random.randint(1, 999999))
        ack = x12.write_997(env, {"functional_id": "RA", "group_control": 0}, [{"st_control": "0000", "result": "R", "errors": ["1"]}], "R")
        base.reply(base.NODES["card"], f"997_{base.stamp()}.x12", ack, name, error=str(e))
        return
    info = parsed["envelope"]
    env = x12.Envelope("VISAGW", info["sender_id"], random.randint(1, 999999), random.randint(1, 999999))
    sets = [{"st_control": pm["st_control"], "result": "A"} for pm in parsed["payments"]]
    base.reply(base.NODES["card"], f"997_{base.stamp()}.x12", x12.write_997(env, {"functional_id": "RA", "group_control": info["group_control"]}, sets, "A"), name)
    items = []
    for pm in parsed["payments"]:
        rejected = "REJECT" in (pm.get("supplier_name") or "").upper() or base.chance(s["reject_rate"])
        items.append({"ref": pm["payment_ref"], "result": "TR" if rejected else "TA", "codes": ["SUP"] if rejected else [],
                      "message": "Supplier is not enrolled with the network" if rejected else ""})
        if not rejected:
            st["settle_due"].append({"ref": pm["payment_ref"], "amount": pm["amount_minor"], "buyer_id": pm.get("buyer_id"), "network": "VISA",
                                     "due": (datetime.now() + timedelta(seconds=s["delay_seconds"] * 2)).isoformat()})
    env2 = x12.Envelope("VISAGW", info["sender_id"], random.randint(1, 999999), random.randint(1, 999999))
    base.reply(base.NODES["card"], f"824_{base.stamp()}.x12",
               x12.write_824(env2, {"group_control": info["group_control"], "filename": name}, items), name)


def _bora(name: str, raw: bytes, s: dict, st: dict) -> None:
    rows = csv_vendor.read(raw)
    out = []
    for r in rows:
        bad_pan = bool(csv_vendor.find_card_numbers(",".join(r.values())))
        rejected = bad_pan or "REJECT" in (r.get("supplier_name") or "").upper() or base.chance(s["reject_rate"])
        out.append({"payment_ref": r.get("payment_ref"), "status": "REJECTED" if rejected else "ACCEPTED",
                    "code": ("PAN" if bad_pan else "SUP") if rejected else "", "message": ("Card number found in file" if bad_pan else
                                                                                           "Supplier is not enrolled") if rejected else ""})
        if not rejected:
            st["settle_due"].append({"ref": r.get("payment_ref"), "amount": csv_vendor.parse_amount(r.get("amount") or "0"), "buyer_id": r.get("buyer_id"),
                                     "network": "BORA", "due": (datetime.now() + timedelta(seconds=s["delay_seconds"] * 2)).isoformat()})
    base.reply(base.NODES["card"], f"bora_ack_{base.stamp()}.csv", csv_vendor.write(out, csv_vendor.BORA_ACK_COLUMNS), name)


# ============================================================================ wire host (MQ)
async def wire_tick(session) -> int:
    """Read FTREQ from the request queue, reply FTRINF then FTRREP with a Fed reference or a rejection."""
    from app.platform.messaging import transport as mq
    from app.processors import parse_wire_reply  # noqa: F401  (format reference)
    s = base.settings()
    st = base.load_state()
    n = 0
    while True:
        msg = await mq.get(session, "wires.request")
        if msg is None:
            break
        head = msg.payload.splitlines()[0] if msg.payload else ""
        parts = head.split("|")
        corr = msg.correlation_id or (parts[1] if len(parts) > 1 else "")
        reply_q = msg.reply_to or "wires.reply"
        if parts[0] == "PING":
            await mq.put(session, reply_q + ".test", f"PONG|{corr}", correlation_id=corr, msg_type="PONG")
        elif parts[0] == "FTREQ":
            line = msg.payload.splitlines()[1] if len(msg.payload.splitlines()) > 1 else ""
            rec = fixed_layout.parse(fixed_layout.HIF_WIRE, line.encode())[0]["values"] if line else {}
            name = (rec.get("beneficiary_name") or "").upper()
            outcome = "reject" if "REJECT" in name else ("stall" if "STALL" in name or base.chance(s["stall_rate"]) else "complete")
            st["wires"][corr] = {"outcome": outcome, "stage": 0, "reply_to": reply_q, "trn": rec.get("trn"),
                                 "next": (datetime.now() + timedelta(seconds=s["delay_seconds"])).isoformat()}
            await mq.put(session, reply_q, f"FTRINF|{corr}|RECEIVED|Received by the wire host", correlation_id=corr, msg_type="FTRINF")
        elif parts[0] == "FTRQRY":
            w = st["wires"].get(corr)
            stat = "IN_PROCESS" if w and w["outcome"] == "stall" else ("UNKNOWN" if not w else "IN_PROCESS")
            await mq.put(session, reply_q, f"FTRINF|{corr}|{stat}|Status query answered by the wire host", correlation_id=corr, msg_type="FTRINF")
        await mq.complete(session, msg)
        n += 1
    now = datetime.now()
    for corr, w in list(st["wires"].items()):
        if datetime.fromisoformat(w["next"]) > now or w["stage"] >= 2:
            continue
        q = w["reply_to"]
        if w["stage"] == 0:
            await mq.put(session, q, f"FTRINF|{corr}|IN_PROCESS|In process", correlation_id=corr, msg_type="FTRINF")
            w["stage"] = 1
            w["next"] = (now + timedelta(seconds=s["delay_seconds"])).isoformat()
            if w["outcome"] == "stall":
                w["stage"] = 2  # never finishes: exercises the end-of-day board
        elif w["stage"] == 1:
            if w["outcome"] == "reject":
                await mq.put(session, q, f"FTRREP|{corr}|UNSUCCESSFUL||Beneficiary bank rejected the wire (test rule)", correlation_id=corr, msg_type="FTRREP")
            else:
                fed = f"{date.today():%Y%m%d}MMQFMP{random.randint(10, 99)}{random.randint(100000, 999999):06d}"
                await mq.put(session, q, f"FTRREP|{corr}|COMPLETED|{fed}|", correlation_id=corr, msg_type="FTRREP")
            w["stage"] = 2
        n += 1
    st["wires"] = {k: v for k, v in st["wires"].items() if v["stage"] < 2 or v["outcome"] == "stall"}
    base.save_state(st)
    return n
