"""Seed for the payables hub (spec 8.3, 19): PGP keys, transports, processors, windows, vendor profiles, layouts,
card program templates, and per-company card programs, lodged accounts, check stock and acknowledgement preferences.

All keys, card accounts and identifiers are synthetic. Mock processors hold their own private keys under
data/mocks/keys; only their public keys are loaded into TreasuryHub.
"""
from __future__ import annotations

import random

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import encrypt, mask
from app.formats.fixed_layout import SEED_LAYOUTS
from app.modules.bank_config import models as C
from app.modules.payables.models import AckPreference, CardProgram, CheckStock, LodgedAccount
from app.platform import pgp

# processor code, name, payment types, inbound format, ack formats, transport, mode, layout
PROCESSORS = [
    ("ACH", "ACH processor", ["ach"], "nacha", ["processing_report", "nacha_return"], "CD_ACH", "batch", ""),
    ("CHECKS", "Check print processor", ["check"], "check_issue", ["check_status"], "CD_CHECK", "batch", "check_issue_a03"),
    ("WIRES", "Wire host", ["wire_domestic", "wire_intl"], "hif_wire", ["ftrinf", "ftrrep"], "MQ_WIRES", "realtime", "hif_wire"),
    ("VISA", "VISA payables (card gateway)", ["card_visa"], "x12_820", ["x12_997", "x12_824"], "CD_CARD", "on_receipt", ""),
    ("BORA", "BORA payables (card gateway)", ["card_bora"], "bora_csv", ["bora_ack"], "CD_CARD", "on_receipt", ""),
    ("PDH", "Payer Direct Hub settlement", ["settlement"], "pdh_csv", ["pdh_csv"], "FOLDER_PDH", "batch", ""),
]
# transport code, name, kind, config, PGP key of the receiver, sign
TRANSPORTS = [
    ("CD_ACH", "Connect:Direct to the ACH processor", "connect_direct", {"node": "ACHPROC"}, "PGP_ACH", True),
    ("CD_CHECK", "Connect:Direct to the check processor", "connect_direct", {"node": "CHECKPROC"}, "PGP_CHECK", True),
    ("CD_CARD", "Connect:Direct to the card gateway", "connect_direct", {"node": "CARDGW"}, "PGP_CARD", True),
    ("MQ_WIRES", "MQ to the wire host", "mq", {"request_queue": "wires.request", "reply_queue": "wires.reply"}, "", False),
    ("FOLDER_PDH", "Payer Direct Hub settlement drop", "folder", {"path": "drop/pdh/in", "reply_path": "drop/pdh/replies"}, "", False),
    ("CD_AUDIT", "Connect:Direct for the monthly audit export", "connect_direct", {"node": "AUDITVAULT"}, "", False),
]
# window code, processor, cut-off, processing, NULL file when empty
WINDOWS = [
    ("ACH_1100", "ACH", "11:00", "Same day", False), ("ACH_1800", "ACH", "18:00", "Next day", False),
    ("ACH_2000", "ACH", "20:00", "Next day", True),
    ("CHK_1100", "CHECKS", "11:00", "Printed same day", False), ("CHK_2000", "CHECKS", "20:00", "Printed next day", False),
    ("PDH_0600", "PDH", "06:00", "Settlement file", False),
]
VENDOR_PROFILES = [
    ("ACH_DEFAULT", "th_ach", "ACH", "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}", "{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}", False),
    ("CHECKS_DEFAULT", "th_chk", "CHECKS", "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}", "{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}", False),
    ("VISA_DEFAULT", "visa_payables", "VISA", "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}", "{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}", False),
    ("BORA_DEFAULT", "bora_payables", "BORA", "{profile_name}_pay.{yyyyMMdd}_{HHmmssSSS}", "{profile_name}_ack.{yyyyMMdd}_{HHmmssSSS}", False),
]
CARD_TEMPLATES = [("VISA_STD", "VISA payables standard", "visa", ["V", "VP"], True), ("BORA_STD", "BORA payables standard", "bora", ["B", "BP"], False)]
MOCK_KEYS = [("PGP_ACH", "ACH processor key", "ACH", "ach_processor"), ("PGP_CHECK", "Check processor key", "CHECKS", "check_processor"),
             ("PGP_CARD", "Card gateway key", "VISA", "card_gateway")]


def synthetic_card_account(rnd: random.Random) -> str:
    """A 16-digit synthetic card account in the reserved 0-prefixed range (never a real BIN), failing the Luhn check on purpose."""
    while True:
        n = "0" + "".join(str(rnd.randint(0, 9)) for _ in range(15))
        if not _luhn(n):
            return n


def _luhn(n: str) -> bool:
    tot = 0
    for i, ch in enumerate(reversed(n)):
        d = int(ch)
        if i % 2:
            d = d * 2 - 9 if d > 4 else d * 2
        tot += d
    return tot % 10 == 0


def seed_config(s: AsyncSession, V) -> None:
    from mocks.base import ensure_key
    bank = pgp.generate("Evergreen Commercial Bank (synthetic)", "files@evergreen.example.test")
    s.add(V(C.PgpKey, "PGP_BANK", code="PGP_BANK", name="Bank signing and decryption key", owner="bank", owner_ref="",
            public_key=bank.public_armored, fingerprint=bank.fingerprint, status="active", private_key_ref=pgp.save_private(bank, "bank")))
    for code, nm, owner_ref, mock in MOCK_KEYS:
        pub, _ = ensure_key(mock)
        s.add(V(C.PgpKey, code, code=code, name=nm, owner="processor", owner_ref=owner_ref, public_key=pub, fingerprint=pgp.fingerprint_of(pub),
                status="active", private_key_ref=""))
    for code, nm, kind, cfg, key, sign in TRANSPORTS:
        s.add(V(C.Transport, code, code=code, name=nm, kind=kind, config_json=cfg, pgp_key_code=key, sign=sign, enabled=True))
    for code, nm, types, fmt, acks, tr, mode, lay in PROCESSORS:
        s.add(V(C.Processor, code, code=code, name=nm, payment_types=types, system_of_record=True, inbound_format=fmt, ack_formats=acks,
                transport_code=tr, mode=mode, layout_code=lay, enabled=True))
    for code, prc, cut, proc, null in WINDOWS:
        s.add(V(C.ProcessingWindow, code, code=code, processor_code=prc, cutoff_local_time=cut, processing_time=proc,
                business_days_only=True, send_null_file_if_empty=null))
    for code, name, prc, pay, ack, null in VENDOR_PROFILES:
        s.add(V(C.VendorProfile, code, code=code, profile_name=name, processor_code=prc, company_id="", filename_pay_pattern=pay,
                filename_ack_pattern=ack, record_indicator_rule="", pgp_key_code="", requires_null_file=null))
    for code, (nm, lay) in SEED_LAYOUTS.items():
        s.add(V(C.FixedLayout, code, code=code, name=nm, record_length=0, record_types_json=lay))
    for code, nm, net, ind, alias in CARD_TEMPLATES:
        s.add(V(C.CardProgramTemplate, code, code=code, name=nm, network=net, record_indicator_values=ind, requires_alias_account=alias))
    for k, v in {"wire_hours": {"open": "08:00", "close": "18:00"}, "future_dating_days": 33,
                 "mocks": {"delay_seconds": 2, "reject_rate": 0.0, "return_rate": 0.0, "stall_rate": 0.0, "settlement_break_rate": 0.0}}.items():
        s.add(V(C.BankSetting, k, key=k, value_json={"value": v}, description=k.replace("_", " ").capitalize()))


async def seed_company(s: AsyncSession, comp, ci: int, rnd: random.Random, vendors: list[str]) -> None:
    s.add(CheckStock(company_id=comp.id, layout_id="check_print", logo_ref=f"logo_{comp.company_code.lower()}", signature_ref=f"sig_{comp.company_code.lower()}"))
    for pr in ("ACH", "CHECKS", "WIRES", "VISA", "BORA", "PDH"):
        s.add(AckPreference(company_id=comp.id, processor_code=pr, delivery="in_app", format="csv"))
    from app.modules.channels.models import ChannelEndpoint
    s.add(ChannelEndpoint(company_id=comp.id, kind="web", name="Web upload"))
    s.add(ChannelEndpoint(company_id=comp.id, kind="api", name="REST API and SDK"))
    if ci == 0:
        # Acme connects the way it did with the legacy platform: SFTP with a legacy folder layout, plus PGP FTP and Connect:Direct
        s.add(ChannelEndpoint(company_id=comp.id, kind="sftp", name="Compatible SFTP",
                              config_json={"username": comp.company_code.lower(), "home_layout": {"inbound/ach": "payments", "outbound/acks": "acks"}}))
        s.add(ChannelEndpoint(company_id=comp.id, kind="ftp_pgp", name="FTP with PGP", require_pgp=True, config_json={}))
        s.add(ChannelEndpoint(company_id=comp.id, kind="connect_direct", name="Connect:Direct from the customer", config_json={}))
    if ci % 3 == 2:
        return  # essentials package: no card programs
    suppliers = {v: f"SUP{rnd.randint(100000, 999999)}" for v in vendors}
    visa = CardProgram(company_id=comp.id, template_code="VISA_STD", network="visa", buyer_id=f"VB{rnd.randint(1000000, 9999999)}",
                       record_indicator_values=["V", "VP"], vendor_profile_code="VISA_DEFAULT", requires_alias_account=True, supplier_ids=suppliers)
    bora = CardProgram(company_id=comp.id, template_code="BORA_STD", network="bora", buyer_id=f"BB{rnd.randint(1000000, 9999999)}",
                       record_indicator_values=["B", "BP"], vendor_profile_code="BORA_DEFAULT", requires_alias_account=False, supplier_ids=suppliers)
    s.add_all([visa, bora])
    await s.flush()
    card = synthetic_card_account(rnd)
    s.add(LodgedAccount(card_program_id=visa.id, default_card_account_enc=encrypt(card), default_card_account_mask=mask(card),
                        alias_account_number=f"ALIAS{rnd.randint(10000000, 99999999)}"))
