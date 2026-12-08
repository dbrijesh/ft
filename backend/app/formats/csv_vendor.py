"""Configurable CSV layouts: BORA card payments, Payer Direct Hub settlement, the TreasuryHub standard customer
acknowledgement CSV, and the check processor status file (spec 11.9). Column layouts are configuration
(bank setting `csv_layouts`), these are the defaults.

BORA files never carry a card number: buyer and supplier identifiers, amounts and (when the program needs it)
an alias account number only. `assert_no_card_numbers` guards every BORA write.
"""
from __future__ import annotations

import csv
import io
import re

BORA_COLUMNS = ["record_type", "buyer_id", "supplier_id", "supplier_name", "payment_ref", "amount", "currency", "payment_date",
                "invoice_numbers", "alias_account"]
BORA_ACK_COLUMNS = ["payment_ref", "status", "code", "message"]
PDH_COLUMNS = ["settlement_date", "network", "buyer_id", "payment_ref", "amount", "status", "message"]
CUSTOMER_ACK_COLUMNS = ["file_name", "processor", "level", "reference", "result", "codes", "message", "amount", "payment_reference",
                        "end_to_end_id", "acknowledged_at"]
CHECK_STATUS_COLUMNS = ["check_number", "account_last4", "payment_ref", "status", "status_date", "tracking"]

DEFAULTS = {"bora": BORA_COLUMNS, "bora_ack": BORA_ACK_COLUMNS, "pdh": PDH_COLUMNS, "customer_ack": CUSTOMER_ACK_COLUMNS,
            "check_status": CHECK_STATUS_COLUMNS}

_PAN = re.compile(r"(?<!\d)(?:4\d{12}(?:\d{3})?|5[1-5]\d{14}|3[47]\d{13}|6(?:011|5\d{2})\d{12})(?!\d)")


class CardNumberFound(ValueError):
    pass


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def find_card_numbers(text: str) -> list[str]:
    return [m.group(0) for m in _PAN.finditer(re.sub(r"[ -]", "", text)) if luhn_ok(m.group(0))]


def assert_no_card_numbers(data: bytes) -> None:
    if find_card_numbers(data.decode("utf-8", errors="ignore")):
        raise CardNumberFound("A card number was found in a file that must not contain one.")


def write(rows: list[dict], columns: list[str]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\r\n")
    w.writeheader()
    for r in rows:
        w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in columns})
    return buf.getvalue().encode("utf-8")


def read(data: bytes) -> list[dict]:
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def write_bora(rows: list[dict], columns: list[str] | None = None) -> bytes:
    data = write([{**r, "record_type": r.get("record_type", "PAY")} for r in rows], columns or BORA_COLUMNS)
    assert_no_card_numbers(data)
    return data


def amount_str(minor: int) -> str:
    return f"{minor / 100:.2f}"


def parse_amount(s: str) -> int:
    return round(float(str(s).replace(",", "") or 0) * 100)
