"""Synthetic legacy platform (spec 19, 22 item 7): a customer's ERP export as the legacy system received it, and the NACHA
file the legacy system produced from it. Used for example-pair inference and shadow runs.

The legacy platform has quirks a migration must surface:
  - payee names: '&' is rewritten as 'AND' (the deliberate quirk; only some files contain '&')
  - accepted differences: its own file creation time, file ID modifier 'L', reference code 'LEGACY', company name 'ACME MFG',
    and its own trace number sequence.

Run:  python -m app.seed.legacy      (rewrites samples/legacy_pairs/)
"""
from __future__ import annotations

import csv
import io
import random
from datetime import date, datetime, timedelta

from app.formats import nacha
from app.seed.samples import R1, R2, R3, SAMPLES, aba

LEGACY_DIR = SAMPLES / "legacy_pairs"
BANK_ABA = aba("50000000")
DEST_ABA = aba("50999999")
HEADERS = ["PayeeName", "BankRouting", "BankAcct", "AmountUSD", "PayDate", "VendorNo", "AcctType"]
PAYEES = ["NORTHWIND SUPPLY", "Contoso Parts", "Fabrikam Packaging", "tailspin freight", "Litware Office", "Proseware Labs",
          "Wingtip Media", "Blue Yonder Shipping", "Coho Materials", "Alpine Services", "Trey Consulting", "Woodgrove Utilities"]
QUIRK_PAYEES = ["Smith & Sons Hardware", "Lee & Park Logistics"]


def legacy_rows(n: int, seed: int, pay_date: date, quirk: bool) -> list[list[str]]:
    rnd = random.Random(seed)
    rows = []
    payees = rnd.sample(PAYEES, n - (1 if quirk else 0)) + ([rnd.choice(QUIRK_PAYEES)] if quirk else [])
    rnd.shuffle(payees)
    for i, name in enumerate(payees):
        amt = rnd.randint(5_000, 2_500_000)
        rows.append([f"  {name} " if i % 3 == 0 else name, rnd.choice([R1, R2, R3]), f"77{rnd.randint(10**7, 10**8 - 1)}",
                     f"{amt / 100:.2f}", pay_date.isoformat(), f"VN{rnd.randint(1000, 9999)}", rnd.choice(["C", "C", "S"])])
    return rows


def input_csv(rows: list[list[str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(HEADERS)
    w.writerows(rows)
    return buf.getvalue().encode()


def legacy_nacha(rows: list[list[str]], created: datetime) -> bytes:
    """What the legacy platform sent to the ACH processor for these rows."""
    by_date: dict[str, list[list[str]]] = {}
    for r in rows:
        by_date.setdefault(r[4], []).append(r)
    batches = []
    for d, rs in by_date.items():
        b = nacha.Batch(sec_code="CCD", entry_description="VENDOR PAY", effective_date=date.fromisoformat(d), company_name="ACME MFG",
                        company_id="9876543210")
        for r in rs:
            name = r[0].strip().upper().replace("&", "AND")  # the quirk
            b.entries.append(nacha.Entry(transaction_code="32" if r[6] == "S" else "22", routing=r[1], account=r[2],
                                         amount=int(round(float(r[3]) * 100)), individual_id=r[5], name=name))
        batches.append(b)
    ctx = nacha.Context(immediate_destination=DEST_ABA, immediate_origin=" " + BANK_ABA, destination_name="EVERGREEN OPS", origin_name="ACME MFG",
                        odfi_routing=BANK_ABA, file_id_modifier="L", reference_code="LEGACY", created=created, company_name="ACME MFG",
                        company_id="9876543210")
    data, _ = nacha.write(batches, ctx)
    return data


def pair(i: int, start: date, quirk_on: set[int]) -> tuple[str, bytes, bytes]:
    d = start + timedelta(days=i)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    rows = legacy_rows(6, 1000 + i, d, i in quirk_on)
    return f"AP_{d:%Y%m%d}", input_csv(rows), legacy_nacha(rows, datetime.combine(d, datetime.min.time()).replace(hour=6, minute=15 + i))


def example_pairs() -> list[tuple[str, bytes, bytes]]:
    """Five pairs; pair 4 carries the '&' quirk."""
    return [pair(i, date(2026, 11, 2), {3}) for i in range(5)]


def shadow_files(n: int = 10, start: date | None = None, quirk_every: int = 4) -> list[tuple[str, bytes, bytes]]:
    """Live files during the parallel run, with the legacy output for each."""
    start = start or date(2026, 11, 16)
    out, i, k = [], 0, 0
    while len(out) < n:
        d = start + timedelta(days=i)
        i += 1
        if d.weekday() >= 5:
            continue
        rows = legacy_rows(6, 5000 + k, d, k % quirk_every == 1)
        out.append((f"AP_{d:%Y%m%d}", input_csv(rows), legacy_nacha(rows, datetime.combine(d, datetime.min.time()).replace(hour=6, minute=30))))
        k += 1
    return out


LEGACY_PROFILE_EXPORT = """Source Column,Target Field,Rule
PayeeName,Receiver Name,TRIM UPPER
BankRouting,Receiving DFI,COPY
BankAcct,DFI Account,COPY
AmountUSD,Amount,DOLLARS TO CENTS
PayDate,Effective Date,DATE YYYY-MM-DD
VendorNo,Individual ID,COPY
AcctType,Transaction Code,MAP C=22;S=32
,Entry Description,CONST VENDOR PAY
,SEC Code,CONST CCD
PayeeName,Discretionary Data,"SUBSTRING(PAYEE,1,2) IF NOT BLANK ELSE 'XX'"
"""


def write_all() -> None:
    LEGACY_DIR.mkdir(parents=True, exist_ok=True)
    for name, inp, out in example_pairs():
        (LEGACY_DIR / f"{name}.csv").write_bytes(inp)
        (LEGACY_DIR / f"{name}.legacy.ach").write_bytes(out)
    (LEGACY_DIR / "legacy_profile_export.csv").write_text(LEGACY_PROFILE_EXPORT)
    (LEGACY_DIR / "README.txt").write_text(
        "Five legacy input files (AP_*.csv) and the NACHA files the legacy platform produced from them (*.legacy.ach).\n"
        "AP_20261105 holds a payee with '&': the legacy platform rewrote it as 'AND' (the deliberate quirk).\n"
        "legacy_profile_export.csv is the legacy field-map export; its last rule cannot be translated automatically.\n")


if __name__ == "__main__":
    write_all()
    print(f"Wrote {LEGACY_DIR}")
