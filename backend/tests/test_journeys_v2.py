"""v2 journeys: J03 integrated payables file, J04 wire in real time, J05 validation and rejects, J08 operations."""
from __future__ import annotations

import io
import re
from datetime import timedelta

from sqlalchemy import select, update

from app.core.db import sessionmaker
from pipeline import settle


def _near_business_day(days: int = 10):
    from app.platform.calendar import local_today
    d = local_today() + timedelta(days=days)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def _redate(src: str, d) -> str:
    return re.sub(r"\d{2}/\d{2}/20\d{2}", d.strftime("%m/%d/%Y"), src)


async def _profile_id(name: str) -> str:
    from app.modules.mapping.models import MappingProfile
    async with sessionmaker()() as s:
        return (await s.execute(select(MappingProfile).where(MappingProfile.name == name))).scalars().first().id


async def _upload(api, name: str, data: bytes, profile: str) -> dict:
    return await api.ok("post", "/api/payments/imports", files={"file": (name, io.BytesIO(data), "text/csv")},
                        data={"profile_id": await _profile_id(profile)})


async def _approve_file(as_user, pfid: str):
    ap = await as_user("acme.approver")
    q = await ap.ok("get", "/api/approvals?page_size=50")
    req = next(i for i in q["items"] if i["entity_id"] == pfid)
    await ap.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})


async def _make_today(pfid: str):
    from app.modules.payments.models import Payment
    from app.modules.payables import service as pay
    from app.platform.calendar import local_today
    async with sessionmaker()() as s:
        ps = (await s.execute(select(Payment).where(Payment.payment_file_id == pfid))).scalars().all()
        for p in ps:
            p.value_date = local_today()
            if p.status == "scheduled":
                await pay.queue_payment(s, p, await pay.processor(s, p.processor_code))
        await s.commit()


# ================================================================ J03
async def test_j03_integrated_payables_file(app, as_user, samples_dir):
    maker = await as_user("acme.maker")
    src = _redate((samples_dir / "ap_mixed_payables.csv").read_text(), _near_business_day())
    res = await _upload(maker, "ap_mixed_payables.csv", src.encode(), "Integrated payables (CSV)")
    pfid = res["payment_file_id"]
    pf = await maker.ok("get", f"/api/payments/imports/{pfid}")
    assert pf["status"] == "review" and pf["accepted_count"] == 8, pf
    sub = await maker.ok("post", f"/api/payments/imports/{pfid}/submit")
    assert sub["status"] == "pending_approval", sub
    await _approve_file(as_user, pfid)
    await _make_today(pfid)
    await settle(rounds=5)

    from app.modules.acks.models import CustomerAckDelivery
    from app.modules.payables.models import OutboundFile, WireMessage
    from app.modules.payments.models import Payment
    async with sessionmaker()() as s:
        ps = (await s.execute(select(Payment).where(Payment.payment_file_id == pfid))).scalars().all()
        by_ref = {p.end_to_end_id: p for p in ps}
        # every lane reaches its final state
        final = {p.end_to_end_id: p.status for p in ps}
        assert all(st in ("completed", "acknowledged") for st in final.values()), [(p.end_to_end_id, p.type, p.status, p.status_detail) for p in ps]
        assert by_ref["IP-V2004"].status == "completed" and by_ref["IP-V2004"].fed_ref
        assert by_ref["IP-V2003"].status == "completed", "check printed then mailed"
        assert by_ref["IP-V2005"].status == "completed" and by_ref["IP-V2007"].status == "completed", "cards settled"
        # split into one outbound file per processor, each with its vendor filename
        ofs = (await s.execute(select(OutboundFile).where(OutboundFile.id.in_({p.outbound_file_id for p in ps if p.outbound_file_id}))))
        ofs = ofs.scalars().all()
        procs = {o.processor_code: o for o in ofs}
        assert {"ACH", "CHECKS", "VISA", "BORA"} <= set(procs), procs.keys()
        assert procs["VISA"].filename.startswith("visa_payables_pay.") and procs["BORA"].filename.startswith("bora_payables_pay.")
        assert all(o.pgp_encrypted for o in ofs if o.processor_code in ("ACH", "CHECKS", "VISA", "BORA"))
        wm = (await s.execute(select(WireMessage).where(WireMessage.payment_id == by_ref["IP-V2004"].id))).scalars().all()
        assert [m.msg_type for m in wm][0] == "FTREQ", "the wire goes as a message, the fifth lane"
        # acknowledgements reach this customer only
        acme = ps[0].company_id
        dels = (await s.execute(select(CustomerAckDelivery).where(CustomerAckDelivery.ack_record_id.is_not(None)))).scalars().all()
        mine = [d for d in dels if d.company_id == acme]
        assert mine and all(d.company_id == acme for d in dels if d.processor_code in ("VISA", "BORA")), [(d.company_id, d.processor_code) for d in dels]
        assert any(d.filename.startswith("visa_payables_ack.") for d in mine)
    # the journey graph shows every lane
    files = await maker.ok("get", f"/api/payables/files/{pfid}")
    nodes = files["journey"]["nodes"]
    kinds = {n["type"] for n in nodes}
    assert {"source", "lane", "outbound", "processor", "ack", "customer"} <= kinds, kinds
    lanes = [n for n in nodes if n["type"] == "lane"]
    assert len(lanes) >= 4 and all(n["status"] == "done" for n in lanes), lanes
    acks = await maker.ok("get", "/api/payables/acks")
    assert acks["total"] >= 4


# ================================================================ J04
async def _wire(maker, as_user, name: str, amount: int = 2_500_000, key: str | None = None) -> str:
    """Key and approve a wire. `maker` is the signed-in maker: signing in again would end that session (one session per user)."""
    from app.modules.bank_config.models import RoutingDirectory
    meta = await maker.ok("get", "/api/payments/meta")
    wt = next(t for t in meta["types"] if t["type"] == "wire_domestic")
    async with sessionmaker()() as s:
        rt = (await s.execute(select(RoutingDirectory).where(RoutingDirectory.fedwire_enabled.is_(True)))).scalars().first().aba
    body = {"type": "wire_domestic", "from_account_id": meta["accounts"][0]["id"], "amount_minor": amount, "value_date": wt["earliest_date"],
            "beneficiary": {"name": name, "account": "4401009001", "routing": rt}, "purpose": "Supplier payment", "obi": "Invoice 4410"}
    res = await maker.ok("post", "/api/payments", json={**body, "submit": True}, headers={"Idempotency-Key": key or f"j04-{name}"})
    pid = res["id"]
    for who in ("acme.approver", "acme.approver2"):
        p = await maker.ok("get", f"/api/payments/{pid}")
        if p["status"] != "pending_approval":
            break
        ap = await as_user(who)
        q = await ap.ok("get", "/api/approvals?page_size=50")
        req = next((i for i in q["items"] if i["entity_id"] == pid), None)
        if req:
            await ap.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})
    from app.modules.payments.models import Payment
    from app.platform.calendar import local_today
    async with sessionmaker()() as s:
        p = await s.get(Payment, pid)
        if p.status == "scheduled":
            from app.modules.payables import service as pay
            p.value_date = local_today()
            await pay.queue_payment(s, p, await pay.processor(s, p.processor_code))
            await s.commit()
    return pid


async def _set_wire_hours(v: dict):
    from app.modules.bank_config.models import BankSetting
    async with sessionmaker()() as s:
        await s.execute(update(BankSetting).where(BankSetting.key == "wire_hours").values(value_json={"value": v}))
        await s.commit()


async def test_j04_wire_after_hours_held_then_released(app, as_user):
    maker = await as_user("acme.maker")
    await _set_wire_hours({"open": "00:00", "close": "00:00", "all_days": True})  # closed all day
    try:
        pid = await _wire(maker, as_user, "Harbor Supplies")
        p = await maker.ok("get", f"/api/payments/{pid}")
        assert p["status"] == "held" and "wire hours" in (p["hold_reason"] or ""), p
        await settle(rounds=1)
        assert (await maker.ok("get", f"/api/payments/{pid}"))["status"] == "held", "stays held while the wire host is closed"
    finally:
        await _set_wire_hours({"open": "00:00", "close": "23:59", "all_days": True})
    await settle(rounds=3)
    p = await maker.ok("get", f"/api/payments/{pid}")
    assert p["status"] == "completed" and p["fed_ref"], p
    assert "Released at wire opening" in [e["reason"] for e in p["events"]]


async def test_j04_stalled_wire_on_end_of_day_board(app, as_user):
    maker = await as_user("acme.maker")
    pid = await _wire(maker, as_user, "STALL Logistics")
    await settle(rounds=3)
    p = await maker.ok("get", f"/api/payments/{pid}")
    assert p["status"] in ("sent", "acknowledged"), p["status"]
    ops = await as_user("ops1")
    board = await ops.ok("get", "/api/ops/wire-eod")
    assert any(i["id"] == pid for i in board["items"])
    msgs = await ops.ok("get", f"/api/ops/wire-eod/{pid}/messages")
    assert msgs["items"][0]["type"] == "FTREQ"
    await ops.ok("post", f"/api/ops/wire-eod/{pid}/query")
    r = await ops.post("/api/ops/wire-eod/close", json={"day": board["day"], "reason": "End of day"})
    assert r.status_code == 409, "the day cannot close with open wires"
    await ops.ok("post", f"/api/ops/wire-eod/{pid}/unsuccessful", json={"reason": "No reply from the wire host by end of day"})
    p = await maker.ok("get", f"/api/payments/{pid}")
    assert p["status"] == "unsuccessful"
    board = await ops.ok("get", "/api/ops/wire-eod")
    assert not any(i["id"] == pid for i in board["items"])


# ================================================================ J05
async def test_j05_bad_payables_issues_fix_and_duplicate(app, as_user, samples_dir):
    maker = await as_user("acme.maker2")
    src = (samples_dir / "bad_payables.csv").read_text()
    near = _near_business_day(8)
    src = src.replace("12/16/2026", near.strftime("%m/%d/%Y"))
    sat = near + timedelta(days=(5 - near.weekday()) % 7 or 7)
    src = src.replace("12/19/2026", sat.strftime("%m/%d/%Y"))
    data = src.encode()
    res = await _upload(maker, "bad_payables.csv", data, "Integrated payables, test defects (CSV)")
    pfid, rid = res["payment_file_id"], res["run_id"]
    pf = await maker.ok("get", f"/api/payments/imports/{pfid}")
    assert pf["rejected_count"] == 4 and pf["accepted_count"] == 2, pf
    issues = await maker.ok("get", f"/api/mapping/runs/{rid}/issues")
    items = issues["items"] if isinstance(issues, dict) else issues
    rules = {i.get("rule") or i.get("code") for i in items}
    assert {"routing_valid", "business_day"} <= rules, rules
    # inline fix of the bad routing row
    rejected = await maker.ok("get", f"/api/mapping/runs/{rid}/records?status=rejected")
    bad = next(r for r in rejected["items"] if r["record"]["creditor"]["name"] == "Bad Routing Co")
    from app.seed.samples import R1
    await maker.ok("post", f"/api/mapping/runs/{rid}/fix", json={"fixes": [{"row": bad["rows"][0], "values": {"Routing": R1}}]})
    pf = await maker.ok("get", f"/api/payments/imports/{pfid}")
    assert pf["rejected_count"] == 3, pf
    # the unknown card record indicator is caught at intake with one clear message
    r = await maker.post(f"/api/payments/imports/{pfid}/submit")
    assert r.status_code == 422
    probs = r.json()["error"]["problems"]
    assert len(probs) == 1 and "record indicator Q" in probs[0]["field_errors"][0]["message"], probs
    # the same bytes again are caught as a duplicate
    dup = await _upload(maker, "bad_payables_again.csv", data, "Integrated payables, test defects (CSV)")
    assert dup.get("duplicate_of") and not dup.get("payment_file_id")


# ================================================================ J08
async def test_j08_operations_reprocess_replay_link(app, as_user):
    from app.modules.bank_config.models import Transport
    from app.modules.payables import service as pay
    from app.modules.payables.models import OutboundFile
    from app.platform.messaging import transport as mq
    ops = await as_user("ops1")
    # 1. a failed outbound file is reprocessed once the node is back
    async with sessionmaker()() as s:
        await s.execute(update(Transport).where(Transport.code == "CD_CHECK").values(config_json={"node": "CHECKPROC", "fail_next": True}))
        await s.commit()
    maker = await as_user("acme.maker")
    meta = await maker.ok("get", "/api/payments/meta")
    chk = next(t for t in meta["types"] if t["type"] == "check")
    res = await maker.ok("post", "/api/payments", json={
        "type": "check", "from_account_id": meta["accounts"][0]["id"], "amount_minor": 45_000, "value_date": chk["earliest_date"], "check_number": "77001",
        "beneficiary": {"name": "Coho Materials", "address": {"line1": "5 Quarry Road", "city": "Austin", "state": "TX", "postal": "78703", "country": "US"}},
        "submit": True}, headers={"Idempotency-Key": "j08-check"})
    pid = res["id"]
    ap = await as_user("acme.approver")
    q = await ap.ok("get", "/api/approvals?page_size=50")
    req = next(i for i in q["items"] if i["entity_id"] == pid)
    await ap.ok("post", f"/api/approvals/{req['id']}/decide", json={"decision": "approve"})
    from app.modules.payments.models import Payment
    from app.platform.calendar import local_today
    async with sessionmaker()() as s:
        p = await s.get(Payment, pid)
        p.value_date = local_today()
        if p.status == "scheduled":
            await pay.queue_payment(s, p, await pay.processor(s, p.processor_code))
        await s.commit()
    await settle(rounds=1)
    async with sessionmaker()() as s:
        p = await s.get(Payment, pid)
        of = await s.get(OutboundFile, p.outbound_file_id)
        for _ in range(4):
            if of.status == "failed":
                break
            await pay.send_outbound(s, of)
        assert of.status == "failed", of.status
        oid = of.id
        await s.execute(update(Transport).where(Transport.code == "CD_CHECK").values(config_json={"node": "CHECKPROC"}))
        await s.commit()
    lst = await ops.ok("get", "/api/ops/outbound?filter[status]=failed")
    assert any(i["id"] == oid for i in lst["items"])
    r = await ops.post(f"/api/ops/outbound/{oid}/reprocess", json={"reason": ""})
    assert r.status_code == 422, "a reason is required"
    out = await ops.ok("post", f"/api/ops/outbound/{oid}/reprocess", json={"reason": "Check processor node back online"})
    assert out["ok"], out
    await settle(rounds=3)
    assert (await maker.ok("get", f"/api/payments/{pid}"))["status"] == "completed"

    # 2. a message that fails three times goes to backout and is replayed
    async with sessionmaker()() as s:
        await mq.put(s, "wires.reply", "GARBLED|x", correlation_id="j08-corr", msg_type="FTRINF")
        await s.commit()
    for _ in range(3):
        async with sessionmaker()() as s:
            m = await mq.get(s, "wires.reply")
            await mq.fail(s, m, "Could not parse the reply")
            await s.commit()
    page = await ops.ok("get", "/api/ops/messages?filter[status]=backout")
    m = next(i for i in page["items"] if i["correlation_id"] == "j08-corr")
    rep = await ops.ok("post", f"/api/ops/messages/{m['id']}/replay", json={"reason": "Wire host fixed the reply format"})
    assert rep["id"]

    # 3. an acknowledgement that matches nothing waits on the unmatched queue and is linked by hand
    from app.formats import x12
    from mocks import base
    env = x12.Envelope("VISAGW", "TREASURYHUB", 424242, 424242)
    data = x12.write_824(env, {"group_control": 987654, "filename": "unknown"}, [{"ref": "NO-SUCH-REF", "result": "TA", "codes": [], "message": ""}])
    (base.outbox("CARDGW") / "824_orphan.x12").write_bytes(data)
    from app.modules.acks.service import ingest_all
    async with sessionmaker()() as s:
        await ingest_all(s)
        await s.commit()
    um = await ops.ok("get", "/api/ops/unmatched-acks")
    rec = next(i for i in um["items"] if i["filename"] == "824_orphan.x12")
    det = await ops.ok("get", f"/api/ops/unmatched-acks/{rec['id']}")
    visa = next(c for c in det["candidates"] if c["processor_code"] == "VISA")
    await ops.ok("post", f"/api/ops/unmatched-acks/{rec['id']}/link", json={"outbound_file_id": visa["id"], "reason": "Matched by buyer reference"})
    um = await ops.ok("get", "/api/ops/unmatched-acks")
    assert not any(i["id"] == rec["id"] for i in um["items"])
    # the transport monitor and test round trip
    tm = await ops.ok("get", "/api/ops/transports")
    assert {t["code"] for t in tm["items"]} >= {"CD_ACH", "MQ_WIRES"}
    t = await ops.ok("post", "/api/ops/transports/CD_ACH/test")
    assert t["ok"], t
    t = await ops.ok("post", "/api/ops/transports/MQ_WIRES/test")
    assert t["ok"], t


# ================================================================ J06
async def test_j06_channels_sftp_pgp_ftp_plain_ftp_refused(app, as_user, samples_dir):
    import asyncssh

    from app.core.config import get_settings
    from app.modules.channels import service as ch
    from app.modules.payments.models import PaymentFile
    from app.platform import pgp
    it = await as_user("acme.it")
    chans = await it.ok("get", "/api/channels")
    kinds = {c["kind"]: c for c in chans["items"]}
    assert {"web", "api", "sftp", "ftp_pgp", "connect_direct"} <= set(kinds)
    assert chans["bank_pgp_key"]["public_key"].startswith("-----BEGIN PGP PUBLIC KEY BLOCK")
    # the customer registers the SSH key it already uses (a private key is refused as a PGP key)
    key = asyncssh.generate_private_key("ssh-ed25519")
    bad = await it.put(f"/api/channels/{kinds['ftp_pgp']['id']}/keys", json={"customer_pgp_key": "-----BEGIN PGP PRIVATE KEY BLOCK-----"})
    assert bad.status_code == 422
    await it.ok("put", f"/api/channels/{kinds['sftp']['id']}/keys", json={"ssh_public_key": key.export_public_key().decode()})
    src = _redate((samples_dir / "ap_mixed_payables.csv").read_text(), _near_business_day(12)).replace("IP-V", "SF-V")
    src = src.replace("V200", "V500")
    server = await ch.start_sftp(port=0)
    port = server.sockets[0].getsockname()[1]
    try:
        async with asyncssh.connect("127.0.0.1", port, username="acme", client_keys=[key], known_hosts=None) as conn:
            async with conn.start_sftp_client() as sftp:
                assert set(await sftp.listdir("/")) >= {"inbound", "outbound"}, "legacy layout mirrored"
                async with sftp.open("/inbound/ach/ap_sftp.csv", "wb") as f:
                    await f.write(src.encode())
        other = asyncssh.generate_private_key("ssh-ed25519")
        try:
            await asyncssh.connect("127.0.0.1", port, username="acme", client_keys=[other], known_hosts=None)
            raise AssertionError("an unknown key must be refused")
        except asyncssh.PermissionDenied:
            pass
    finally:
        await ch.stop_sftp()
    data_dir = get_settings().data_dir
    # FTP with PGP: encrypted to the bank's key -> accepted; the same file unencrypted -> refused; plain FTP -> refused
    enc = pgp.encrypt(src.replace("SF-V", "FP-V").replace("V500", "V600").encode(), chans["bank_pgp_key"]["public_key"], filename="ap.csv")
    (data_dir / "ftp" / "ACME" / "in").mkdir(parents=True, exist_ok=True)
    (data_dir / "ftp" / "ACME" / "in" / "ap_pgp.csv.pgp").write_bytes(enc)
    (data_dir / "ftp" / "ACME" / "in" / "ap_clear.csv").write_bytes(b"Vendor ID,Vendor Name\nV1,X\n")
    (data_dir / "ftp_plain" / "ACME" / "in").mkdir(parents=True, exist_ok=True)
    (data_dir / "ftp_plain" / "ACME" / "in" / "ap_plain.csv").write_bytes(b"Vendor ID,Vendor Name\nV1,X\n")
    async with sessionmaker()() as s:
        msg = await ch.scan_inbound(s)
    assert msg.startswith("2 file(s) accepted, 2 refused"), msg
    async with sessionmaker()() as s:
        pfs = {p.channel: p for p in (await s.execute(select(PaymentFile).where(PaymentFile.channel.in_(("sftp", "ftp_pgp"))))).scalars()}
    assert pfs["sftp"].status == "review" and pfs["sftp"].accepted_count == 8, pfs["sftp"].status
    assert pfs["ftp_pgp"].status == "review" and pfs["ftp_pgp"].file_name == "ap_pgp.csv"
    refused = data_dir / "ftp_plain" / "ACME" / "in" / "refused" / "ap_plain.csv.reason.txt"
    assert "Plain FTP is not accepted" in refused.read_text()
    assert "only files encrypted" in (data_dir / "ftp" / "ACME" / "in" / "refused" / "ap_clear.csv.reason.txt").read_text()
    # acknowledgements from J03 were written back to the mirrored SFTP folder with the vendor ack names
    acks = list((data_dir / "sftp_home" / "ACME" / "outbound" / "acks").glob("*_ack.*"))
    assert acks, "acknowledgements written back to /outbound/acks"
    # EICAR is blocked on the web channel
    maker = await as_user("acme.maker2")
    eicar = b"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    r = await maker.ok("post", "/api/payments/imports", files={"file": ("eicar.csv", io.BytesIO(eicar), "text/csv")})
    assert r["outcome"] == "blocked" and not r.get("payment_file_id")
    # outbound file download for operations
    ops = await as_user("ops1")
    lst = await ops.ok("get", "/api/ops/outbound?filter[processor]=ACH")
    dl = await ops.get(f"/api/ops/outbound/{lst['items'][0]['id']}/download")
    assert dl.status_code == 200 and dl.content[:3] == b"101"
