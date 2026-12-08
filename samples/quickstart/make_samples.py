"""Writes the quickstart sample files with fresh dates. All names, accounts and amounts are made up.

Run from this folder:   python make_samples.py
Run it again whenever the payment dates in the files have passed (payments need a business day in the future).

For a specific payment date, give it after the command; the files go in their own folder, for_YYYY-MM-DD:
    python make_samples.py 2026-12-10
"""
import csv
import random
import shutil
import sys
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
LEGACY = HERE.parent / "legacy_pairs"
NL = chr(10)


def next_business_day(d: date) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d


def write_csv(path: Path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator=NL)
        w.writerow(header)
        w.writerows(rows)


def main(on: date | None = None):
    pay = on or next_business_day(date.today())
    if pay.weekday() >= 5:
        raise SystemExit(f"{pay} is a weekend. Choose a business day.")
    out = HERE / f"for_{pay.isoformat()}" if on else HERE
    tag = pay.strftime("%m%d")
    # --- 1. Send a payment file: the "Integrated payables (CSV)" layout, one file with ACH, check, wire and card payments
    mdy = pay.strftime("%m/%d/%Y")
    rows = [
        ("V2001", "Northwind Supply", "$4,250.00", mdy, "ACH", "", "501000004", "4401003001", "", "100 Market Street", "Austin", "TX", "78701", f"INV-{tag}01;INV-{tag}02", ""),
        ("V2002", "Contoso Parts", "$1,980.40", mdy, "ACH", "", "502000003", "4401003002", "", "22 Harbor Road", "Denver", "CO", "80202", f"INV-{tag}03", ""),
        ("V2003", "Fabrikam Packaging", "$612.75", mdy, "CHK", "", "", "", f"7{tag}1", "8 Elm Avenue", "Boston", "MA", "02108", f"INV-{tag}04", "Packaging"),
        ("V2004", "Tailspin Freight", "$38,400.00", mdy, "WIRE", "", "503000002", "4401003004", "", "640 Runway Drive", "Omaha", "NE", "68102", f"INV-{tag}05", "Freight"),
        ("V2005", "Litware Office", "$2,315.10", mdy, "VISA", "V", "", "", "", "17 Pine Street", "Tampa", "FL", "33602", f"INV-{tag}06", ""),
        ("V2007", "Wingtip Media", "$940.00", mdy, "BORA", "B", "", "", "", "9 Studio Lane", "Denver", "CO", "80203", f"INV-{tag}07", ""),
    ]
    head = ["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method", "Rec Ind", "Routing", "Account", "Check No", "Address", "City", "State", "Zip", "Invoice", "Memo"]
    write_csv(out / "1_send_payment_file" / "payments_mixed.csv", head, rows)
    # a file with deliberate mistakes, to see how problems are reported
    bad = [list(r) for r in rows[:3]]
    bad[0][6] = "123456789"            # routing number that does not exist
    bad[1][2] = "not an amount"        # amount that is not a number
    write_csv(out / "1_send_payment_file" / "payments_with_mistakes.csv", head, bad)

    # --- 2. Easy switch: a file in an older system's layout (the layout set up for the Acme demo company)
    legacy_head = ["PayeeName", "BankRouting", "BankAcct", "AmountUSD", "PayDate", "VendorNo", "AcctType"]
    legacy_rows = [
        ("Northwind Supply", "501000004", "7791576603", "4250.00", pay.isoformat(), "VN1001", "C"),
        ("Contoso Parts", "502000003", "7727391743", "1980.40", pay.isoformat(), "VN1002", "C"),
        ("Wingtip Media", "501000004", "7785680335", "940.00", pay.isoformat(), "VN1003", "S"),
        ("Blue Yonder Shipping", "503000002", "7798016294", "15060.00", pay.isoformat(), "VN1004", "S"),
        ("Coho Materials", "503000002", "7720104196", "3275.55", pay.isoformat(), "VN1005", "C"),
    ]
    write_csv(out / "2_easy_switch" / "my_payments_today.csv", legacy_head, legacy_rows)

    # --- 3. Moving to TreasuryHub: the same layout for the self-test, a legacy output to compare with, and files for the agent's watch folder
    mv = out / "3_moving_to_treasuryhub"
    write_csv(mv / "self_test_file.csv", legacy_head, legacy_rows)
    (mv / "compare_side_by_side").mkdir(parents=True, exist_ok=True)
    for name in ("AP_20261103.csv", "AP_20261103.legacy.ach"):
        shutil.copy(LEGACY / name, mv / "compare_side_by_side" / name)
    for i, d in enumerate((pay, next_business_day(pay)), start=1):
        r = [(n, ro, ac, f"{float(a) + i * 10:.2f}", d.isoformat(), v, t) for n, ro, ac, a, _, v, t in legacy_rows[:3]]
        write_csv(mv / "agent_watch_folder" / f"AP_{d.strftime('%Y%m%d')}.csv", legacy_head, r)

    # --- 4. Secure file transfer, mapping lookups and the file vault
    sft = out / "4_secure_file_transfer"
    sft.mkdir(parents=True, exist_ok=True)
    (sft / "welcome_note.txt").write_text("Hello from Acme Manufacturing." + NL + "This is a sample text file for TreasuryHub secure file transfer." + NL
                                          + "Nothing in it is real." + NL, encoding="utf-8")
    write_csv(sft / "vendor_list.csv", ["Vendor ID", "Vendor Name", "City", "State"],
              [("V2001", "Northwind Supply", "Austin", "TX"), ("V2002", "Contoso Parts", "Denver", "CO"), ("V2003", "Fabrikam Packaging", "Boston", "MA")])
    write_csv(sft / "method_codes_lookup.csv", ["key", "value"],
              [("ACH", "ach"), ("CHK", "check"), ("WIRE", "wire"), ("VISA", "card"), ("BORA", "card")])
    write_csv(sft / "payments_for_mapping.csv", ["Payee", "Amount", "Date", "Method"],
              [("Northwind Supply", "4250.00", pay.isoformat(), "ACH"), ("Contoso Parts", "1980.40", pay.isoformat(), "ACH"), ("Tailspin Freight", "38400.00", pay.isoformat(), "WIRE")])
    (out / "5_file_vault").mkdir(exist_ok=True)
    (out / "5_file_vault" / "my_notes.txt").write_text("A private note kept in my file vault." + NL + "Created " + date.today().isoformat() + NL, encoding="utf-8")
    random.seed(0)
    print("Wrote sample files with payment date", pay.isoformat(), "in", out)


if __name__ == "__main__":
    main(date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else None)
