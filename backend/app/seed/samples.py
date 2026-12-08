"""The six synthetic sample files (spec 15), their mapping profiles, and a deterministic harness that
produces samples/expected/ (used as regression fixtures by the tests).

Run:  python -m app.seed.samples        (rewrites samples/ and samples/expected/)
"""
from __future__ import annotations

import csv
import io
import json
from datetime import date, datetime
from pathlib import Path

from app.core.config import REPO_DIR
from app.formats.iso20022 import iban_checksum
from app.formats.nacha import aba_check_digit

SAMPLES = REPO_DIR / "samples"
EXPECTED = SAMPLES / "expected"
FIXED_TODAY = date(2026, 12, 3)
FIXED_CREATED = datetime(2026, 12, 3, 9, 30, 0)


def aba(first8: str) -> str:
    return first8 + aba_check_digit(first8)


R1, R2, R3 = aba("50100000"), aba("50200000"), aba("50300000")
BAD_ROUTING = "50100000" + str((int(aba_check_digit("50100000")) + 1) % 10)


def iban(country: str, bban: str) -> str:
    return f"{country}{iban_checksum(country, bban)}{bban}"


# ------------------------------------------------------------------------------- files
def ap_vendor_payments() -> bytes:
    rows = [
        ["V1001", "Northwind Supply", "$12,450.00", "02/10/2027", "ACH", R1, "4401002001", "", "100 Market Street", "Austin", "TX", "78701", "INV-5001;INV-5002"],
        ["V1002", "Contoso Parts", "$3,210.55", "02/10/2027", "ACH", R2, "4401002002", "", "22 Harbor Road", "Denver", "CO", "80202", "INV-5003"],
        ["V1003", "Fabrikam Packaging", "$1,099.99", "02/10/2027", "CHK", "", "", "50011", "8 Elm Avenue", "Boston", "MA", "02108", "INV-5004"],
        ["V1004", "Tailspin Freight", "$27,800.00", "02/11/2027", "ACH", R3, "4401002004", "", "640 Runway Drive", "Omaha", "NE", "68102", "INV-5005;INV-5006;INV-5007"],
        ["V1005", "Litware Office", "$845.20", "02/11/2027", "CHK", "", "", "50012", "17 Pine Street", "Tampa", "FL", "33602", "INV-5008"],
        ["V1006", "Proseware Labs", "$5,600.00", "02/12/2027", "ACH", R1, "4401002006", "", "3 Lab Court", "Austin", "TX", "78702", "INV-5009"],
    ]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method", "Routing", "Account", "Check No", "Address", "City", "State", "Zip", "Invoice"])
    w.writerows(rows)
    return buf.getvalue().encode()


def payroll_fixed_width() -> bytes:
    emps = [("E0001", "AVERY STONE", R1, "7700100001", 245_000, "C"), ("E0002", "JORDAN BLAKE", R2, "7700100002", 198_750, "C"),
            ("E0003", "MORGAN REYES", R3, "7700100003", 312_040, "S"), ("E0004", "CASEY NGUYEN", R1, "7700100004", 187_500, "C"),
            ("E0005", "PAT LOWE", R2, "7700100005", 224_410, "C")]
    lines = ["H" + "ACME MANUFACTURING".ljust(30) + "20270212" + "PAYROLL".ljust(10) + " " * 71]
    for eid, name, rt, acct, amt, typ in emps:
        lines.append("D" + eid.ljust(10) + name.ljust(22) + rt + acct.ljust(17) + str(amt).rjust(12, "0") + typ + "20270212" + " " * 40)
    total = sum(e[4] for e in emps)
    lines.append("T" + str(len(emps)).rjust(6, "0") + str(total).rjust(15, "0") + " " * 98)
    for ln in lines:
        assert len(ln) == 120, (len(ln), ln)
    return ("\n".join(lines) + "\n").encode()


def intl_wires() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["Batch", "Prepared by", "Count"])
    ws.append(["IW-2027-02", "Treasury desk", 4])
    w2 = wb.create_sheet("Wires")
    w2.append(["Reference", "Beneficiary", "IBAN", "BIC", "Amount", "Currency", "Value Date", "Charges", "Purpose", "Country", "City"])
    data = [("IW-001", "Synthetische Lieferant GmbH", iban("DE", "ZZBK00000000123456"), "ZZDEDEFFXXX", 48250.00, "EUR", "2027-02-10", "SHA", "Supplier invoice 7781", "DE", "Frankfurt"),
            ("IW-002", "Example Components Ltd", iban("GB", "ZZBK00000000654321"), "ZZGBGB2LXXX", 12999.50, "GBP", "2027-02-10", "OUR", "Components Q1", "GB", "London"),
            ("IW-003", "Fournisseur Fictif SARL", iban("FR", "ZZBK00000000111222"), "ZZFRFRPPXXX", 7300.00, "EUR", "2027-02-11", "SHA", "Consulting fees", "FR", "Paris"),
            ("IW-004", "Voorbeeld Logistiek BV", iban("NL", "ZZBK00000000333444"), "ZZNLNL2AXXX", 15420.75, "EUR", "2027-02-11", "BEN", "Freight February", "NL", "Rotterdam")]
    for r in data:
        w2.append(list(r))
    buf = io.BytesIO()
    wb.properties.created = FIXED_CREATED
    wb.properties.modified = FIXED_CREATED
    wb.save(buf)
    return buf.getvalue()


def payables_json() -> bytes:
    doc = {"batch": {"id": "AP-2027-0210", "company": "ACME", "currency": "USD"},
           "payees": [
               {"payee_id": "NW01", "name": "Northwind Supply", "routing": R1, "account": "5501000001", "pay_date": "2027-02-10",
                "invoices": [{"number": "N-100", "amount": 1200.00}, {"number": "N-101", "amount": 845.50}, {"number": "N-102", "amount": 2000.00}]},
               {"payee_id": "CP02", "name": "Contoso Parts", "routing": R2, "account": "5501000002", "pay_date": "2027-02-10",
                "invoices": [{"number": "C-200", "amount": 3999.99}]},
               {"payee_id": "SL03", "name": "Synthetische Lieferant GmbH", "bic": "ZZDEDEFFXXX", "iban": iban("DE", "ZZBK00000000123456"),
                "pay_date": "2027-02-11", "invoices": [{"number": "S-300", "amount": 10000.00}, {"number": "S-301", "amount": 2500.00}]},
           ]}
    return (json.dumps(doc, indent=2) + "\n").encode()


def issued_checks() -> bytes:
    rows = [["Account", "Check Number", "Amount", "Issue Date", "Payee", "Void"],
            ["Operating", "50011", "1099.99", "02/01/2027", "Fabrikam Packaging", "N"],
            ["Operating", "50012", "845.20", "02/01/2027", "Litware Office", "N"],
            ["Operating", "50013", "2500.00", "02/02/2027", "Wingtip Media", "N"],
            ["Operating", "50014", "310.00", "02/02/2027", "Coho Materials", "Y"],
            ["Operating", "50015", "12000.00", "02/03/2027", "Alpine Services", "N"]]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode()


def bad_payments() -> bytes:
    rows = [["Payment ID", "Payee", "Amount", "Pay Date", "Routing", "Account"],
            ["B-001", "Valid Vendor One", "1,000.00", "02/10/2027", R1, "8800000001"],
            ["B-002", "Bad Checksum Co", "250.00", "02/10/2027", BAD_ROUTING, "8800000002"],
            ["B-003", "Missing Amount LLC", "", "02/10/2027", R2, "8800000003"],
            ["B-004", "Weekend Payee", "75.00", "02/13/2027", R1, "8800000004"],
            ["B-005", "Duplicate Ref Inc", "90.00", "02/10/2027", R3, "8800000005"],
            ["B-005", "Duplicate Ref Two", "91.00", "02/10/2027", R3, "8800000006"],
            ["B-006", "Wrong Date Format", "60.00", "2027-02-10", R1, "8800000007"],
            ["TRAILER", "", "9999.99", "", "", ""]]
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue().encode()


def ap_mixed_payables() -> bytes:
    """One ERP file holding all five payment types (spec J03): ACH, check, domestic wire, VISA and BORA card payments."""
    hdr = ["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method", "Rec Ind", "Routing", "Account", "Check No", "Address", "City", "State",
           "Zip", "Invoice", "Memo"]
    d = "12/16/2026"
    rows = [
        ["V2001", "Northwind Supply", "$4,250.00", d, "ACH", "", R1, "4401003001", "", "100 Market Street", "Austin", "TX", "78701", "INV-7001;INV-7002", ""],
        ["V2002", "Contoso Parts", "$1,980.40", d, "ACH", "", R2, "4401003002", "", "22 Harbor Road", "Denver", "CO", "80202", "INV-7003", ""],
        ["V2003", "Fabrikam Packaging", "$612.75", d, "CHK", "", "", "", "60101", "8 Elm Avenue", "Boston", "MA", "02108", "INV-7004;INV-7005", "February packaging"],
        ["V2004", "Tailspin Freight", "$38,400.00", d, "WIRE", "", R3, "4401003004", "", "640 Runway Drive", "Omaha", "NE", "68102", "INV-7006", "Freight for Q1"],
        ["V2005", "Litware Office", "$2,315.10", d, "VISA", "V", "", "", "", "17 Pine Street", "Tampa", "FL", "33602", "INV-7007", ""],
        ["V2006", "Proseware Labs", "$7,700.00", d, "VISA", "V", "", "", "", "3 Lab Court", "Austin", "TX", "78702", "INV-7008;INV-7009", ""],
        ["V2007", "Wingtip Media", "$940.00", d, "BORA", "B", "", "", "", "9 Studio Lane", "Denver", "CO", "80203", "INV-7010", ""],
        ["V2008", "Blue Yonder Shipping", "$15,060.00", d, "BORA", "B", "", "", "", "12 Dock Street", "Boston", "MA", "02110", "INV-7011", ""],
    ]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(hdr)
    w.writerows(rows)
    return buf.getvalue().encode()


def bad_payables() -> bytes:
    """One clear defect per row (spec J05)."""
    hdr = ["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method", "Rec Ind", "Routing", "Account", "Check No", "Address", "City", "State",
           "Zip", "Invoice", "Memo"]
    d = "12/16/2026"
    rows = [
        ["V3001", "Valid Vendor", "$100.00", d, "ACH", "", R1, "8800001001", "", "1 Main Street", "Austin", "TX", "78701", "INV-1", ""],
        ["V3002", "Bad Routing Co", "$100.00", d, "ACH", "", BAD_ROUTING, "8800001002", "", "2 Main Street", "Austin", "TX", "78701", "INV-2", ""],
        ["V3003", "No Amount LLC", "", d, "ACH", "", R2, "8800001003", "", "3 Main Street", "Austin", "TX", "78701", "INV-3", ""],
        ["V3004", "Weekend Payee", "$75.00", "12/19/2026", "ACH", "", R1, "8800001004", "", "4 Main Street", "Austin", "TX", "78701", "INV-4", ""],
        ["V3005", "No Check Number", "$60.00", d, "CHK", "", "", "", "", "5 Main Street", "Austin", "TX", "78701", "INV-5", ""],
        ["V3006", "Unknown Indicator", "$55.00", d, "VISA", "Q", "", "", "", "6 Main Street", "Austin", "TX", "78701", "INV-6", ""],
    ]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(hdr)
    w.writerows(rows)
    return buf.getvalue().encode()


FILES = {"ap_vendor_payments.csv": ap_vendor_payments, "ap_mixed_payables.csv": ap_mixed_payables, "bad_payables.csv": bad_payables, "payroll_fixed_width.txt": payroll_fixed_width, "intl_wires.xlsx": intl_wires,
         "payables.json": payables_json, "issued_checks.csv": issued_checks, "bad_payments.csv": bad_payments}


# ------------------------------------------------------------------------------- profiles
def _m(target: str, expr: str | None = None, const=None) -> dict:
    return {"target": target, "expr": expr} if expr is not None else {"target": target, "const": const}


_METHOD = "upper(trim(col('Method')))"
MIXED_PROFILE = {
    "source": {"kind": "delimited", "delimiter": ",", "header_rows": 1},
    "fingerprint": {"required_headers": ["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method", "Rec Ind"], "filename_pattern": "(?i)^(?!bad_)"},
    "target": "canonical_payment",
    "field_mappings": [
        {"target": "payment_type", "expr": f"lookup('method_codes', {_METHOD}, default='ach')"},
        {"target": "debtor_account_ref", "const": "Operating"},
        {"target": "amount_minor", "expr": "to_minor(col('Amount'))"},
        {"target": "requested_date", "expr": "parse_date(col('Pay Date'), 'MM/DD/YYYY')"},
        {"target": "creditor.name", "expr": "trim(col('Vendor Name'))"},
        {"target": "creditor.routing", "expr": "trim(col('Routing'))"},
        {"target": "creditor.account", "expr": "trim(col('Account'))"},
        {"target": "creditor.address.line1", "expr": "trim(col('Address'))"},
        {"target": "creditor.address.city", "expr": "trim(col('City'))"},
        {"target": "creditor.address.state", "expr": "trim(col('State'))"},
        {"target": "creditor.address.postal", "expr": "trim(col('Zip'))"},
        {"target": "creditor.address.country", "const": "US"},
        {"target": "ach.individual_id", "expr": "trim(col('Vendor ID'))"},
        {"target": "check.check_number", "expr": "trim(col('Check No'))"},
        {"target": "check.memo", "expr": "trim(col('Memo'))"},
        {"target": "wire.obi", "expr": "trim(col('Memo'))"},
        {"target": "record_indicator", "expr": "trim(col('Rec Ind'))"},
        {"target": "card.network", "expr": f"if({_METHOD} == 'BORA', 'bora', if({_METHOD} == 'VISA', 'visa', ''))"},
        {"target": "remittance.invoice_numbers", "expr": "split(col('Invoice'), ';')"},
        {"target": "end_to_end_id", "expr": "concat('IP-', trim(col('Vendor ID')))"},
    ],
    "validations": [
        {"rule": "required", "fields": ["creditor.name", "amount_minor", "requested_date"]},
        {"rule": "range", "field": "amount_minor", "min": 1},
        {"rule": "routing_valid", "field": "creditor.routing", "when": "payment_type == 'ach' or payment_type == 'wire_domestic'"},
        {"rule": "required", "field": "creditor.account", "when": "payment_type == 'ach' or payment_type == 'wire_domestic'"},
        {"rule": "required", "field": "check.check_number", "when": "payment_type == 'check'"},
        {"rule": "required", "field": "record_indicator", "when": "payment_type == 'card'"},
        {"rule": "business_day", "field": "requested_date"},
        {"rule": "unique", "fields": ["end_to_end_id"]},
    ],
    "grouping": {"by": ["payment_type"]},
    "error_policy": "reject_rows",
}

PROFILES: dict[str, dict] = {
    "ap_mixed_payables.csv": {"name": "Integrated payables (CSV)", "description": "One ERP file with ACH, checks, wires and VISA and BORA card payments.",
                              "definition": MIXED_PROFILE},
    "bad_payables.csv": {"name": "Integrated payables, test defects (CSV)", "description": "Same layout as integrated payables; used to show rejects.",
                         "definition": {**MIXED_PROFILE, "fingerprint": {**MIXED_PROFILE["fingerprint"], "filename_pattern": "(?i)^bad_"}}},
    "ap_vendor_payments.csv": {
        "name": "ERP accounts payable (CSV)", "description": "Vendor payments from the ERP AP export: ACH and checks.",
        "definition": {
            "source": {"kind": "delimited", "delimiter": ",", "header_rows": 1},
            "fingerprint": {"required_headers": ["Vendor ID", "Vendor Name", "Amount", "Pay Date", "Method"]},
            "target": "canonical_payment",
            "field_mappings": [
                _m("payment_type", "lookup('method_codes', upper(trim(col('Method'))), default='ach')"),
                _m("debtor_account_ref", const="Operating"),
                _m("amount_minor", "to_minor(col('Amount'))"),
                _m("requested_date", "parse_date(col('Pay Date'), 'MM/DD/YYYY')"),
                _m("creditor.name", "trim(col('Vendor Name'))"),
                _m("creditor.routing", "trim(col('Routing'))"),
                _m("creditor.account", "trim(col('Account'))"),
                _m("creditor.address.line1", "trim(col('Address'))"),
                _m("creditor.address.city", "trim(col('City'))"),
                _m("creditor.address.state", "trim(col('State'))"),
                _m("creditor.address.postal", "trim(col('Zip'))"),
                _m("creditor.address.country", const="US"),
                _m("ach.individual_id", "trim(col('Vendor ID'))"),
                _m("check.check_number", "trim(col('Check No'))"),
                _m("remittance.invoice_numbers", "split(col('Invoice'), ';')"),
                _m("end_to_end_id", "concat('AP-', trim(col('Vendor ID')))"),
            ],
            "validations": [
                {"rule": "required", "fields": ["creditor.name", "amount_minor", "requested_date"]},
                {"rule": "range", "field": "amount_minor", "min": 1},
                {"rule": "routing_valid", "field": "creditor.routing", "when": "payment_type == 'ach'"},
                {"rule": "required", "field": "creditor.account", "when": "payment_type == 'ach'"},
                {"rule": "required", "field": "check.check_number", "when": "payment_type == 'check'"},
                {"rule": "business_day", "field": "requested_date"},
                {"rule": "unique", "fields": ["end_to_end_id"]},
            ],
            "grouping": {"by": ["payment_type"]},
            "error_policy": "reject_rows",
        }},
    "payroll_fixed_width.txt": {
        "name": "Payroll fixed width (120)", "description": "Payroll file with header and trailer; produces a NACHA PPD file.",
        "definition": {
            "source": {"kind": "fixed_width", "header_rows": 1, "skip_footer_rows": 1, "record_prefix": "D",
                       "fixed_width_columns": [{"name": "rec", "start": 1, "length": 1}, {"name": "emp_id", "start": 2, "length": 10},
                                               {"name": "name", "start": 12, "length": 22}, {"name": "routing", "start": 34, "length": 9},
                                               {"name": "account", "start": 43, "length": 17}, {"name": "amount", "start": 60, "length": 12},
                                               {"name": "acct_type", "start": 72, "length": 1}, {"name": "pay_date", "start": 73, "length": 8}]},
            "fingerprint": {"filename_pattern": "(?i)payroll"},
            "target": "nacha",
            "field_mappings": [
                _m("payment_type", const="ach"),
                _m("debtor_account_ref", const="Payroll"),
                _m("amount_minor", "to_number(col('amount'))"),
                _m("requested_date", "parse_date(col('pay_date'), 'YYYYMMDD')"),
                _m("creditor.name", "trim(col('name'))"),
                _m("creditor.routing", "col('routing')"),
                _m("creditor.account", "trim(col('account'))"),
                _m("ach.sec_code", const="PPD"),
                _m("ach.transaction_code", "if(col('acct_type') == 'S', '32', '22')"),
                _m("ach.individual_id", "trim(col('emp_id'))"),
                _m("ach.entry_description", const="PAYROLL"),
            ],
            "validations": [{"rule": "routing_valid", "field": "creditor.routing"}, {"rule": "range", "field": "amount_minor", "min": 1}],
            "control_totals": {"expect_count_from": "to_number(substr(footer_row.col(1), 2, 6))",
                               "expect_amount_from": "to_number(substr(footer_row.col(1), 8, 15))", "amount_is_major_units": False},
            "error_policy": "reject_file",
        }},
    "intl_wires.xlsx": {
        "name": "International wires (Excel)", "description": "Wires sheet with IBAN, BIC, charges and purpose; produces pain.001.",
        "definition": {
            "source": {"kind": "excel", "sheet": "Wires", "header_rows": 1},
            "fingerprint": {"required_headers": ["Beneficiary", "IBAN", "BIC", "Charges"]},
            "target": "iso20022.pain001",
            "field_mappings": [
                _m("payment_type", const="wire_intl"),
                _m("debtor_account_ref", const="Operating"),
                _m("amount_minor", "to_minor(col('Amount'))"),
                _m("currency", "upper(trim(col('Currency')))"),
                _m("requested_date", "parse_date(col('Value Date'), 'YYYY-MM-DD')"),
                _m("creditor.name", "trim(col('Beneficiary'))"),
                _m("creditor.iban", "replace(trim(col('IBAN')), ' ', '')"),
                _m("creditor.bic", "upper(trim(col('BIC')))"),
                _m("creditor.address.country", "upper(trim(col('Country')))"),
                _m("creditor.address.city", "trim(col('City'))"),
                _m("wire.charges", "upper(trim(col('Charges')))"),
                _m("wire.purpose", "trim(col('Purpose'))"),
                _m("end_to_end_id", "trim(col('Reference'))"),
            ],
            "validations": [{"rule": "iban_valid", "field": "creditor.iban"}, {"rule": "bic_valid", "field": "creditor.bic"},
                            {"rule": "in", "field": "wire.charges", "values": ["OUR", "SHA", "BEN"]},
                            {"rule": "unique", "fields": ["end_to_end_id"]}],
            "error_policy": "reject_rows",
        }},
    "payables.json": {
        "name": "Payables JSON (invoices per payee)", "description": "Sums invoices into one payment per payee; remittance lists invoice numbers.",
        "definition": {
            "source": {"kind": "json", "record_path": "$.payees[*].invoices[*]"},
            "fingerprint": {"filename_pattern": "(?i)payables.*\\.json$"},
            "target": "canonical_payment",
            "field_mappings": [
                _m("debtor_account_ref", const="Operating"),
                _m("amount_minor", "to_minor(col('amount'))"),
                _m("requested_date", "parse_date(col('$parent.pay_date'), 'YYYY-MM-DD')"),
                _m("creditor.name", "col('$parent.name')"),
                _m("creditor.routing", "coalesce(col('$parent.routing'), '')"),
                _m("creditor.account", "coalesce(col('$parent.account'), '')"),
                _m("creditor.iban", "coalesce(col('$parent.iban'), '')"),
                _m("creditor.bic", "coalesce(col('$parent.bic'), '')"),
                _m("end_to_end_id", "concat('PAY-', col('$parent.payee_id'))"),
                _m("remittance.invoice_numbers", "split(col('number'), ',')"),
            ],
            "aggregate": {"by": ["end_to_end_id"], "fields": {"amount_minor": "sum_group('amount_minor')",
                                                              "remittance.invoice_numbers": "collect_group('remittance.invoice_numbers')"}},
            "grouping": {"by": ["payment_type"]},
            "error_policy": "reject_rows",
        }},
    "issued_checks.csv": {
        "name": "Positive pay issue file (CSV)", "description": "Issued and voided checks for positive pay.",
        "definition": {
            "source": {"kind": "delimited", "header_rows": 1},
            "fingerprint": {"required_headers": ["Check Number", "Amount", "Issue Date", "Void"]},
            "target": "positivepay.issue",
            "field_mappings": [
                _m("account", "trim(col('Account'))"),
                _m("check_number", "trim(col('Check Number'))"),
                _m("amount_minor", "to_minor(col('Amount'))"),
                _m("issue_date", "parse_date(col('Issue Date'), 'MM/DD/YYYY')"),
                _m("payee", "trim(col('Payee'))"),
                _m("void", "upper(trim(col('Void'))) == 'Y'"),
            ],
            "validations": [{"rule": "required", "fields": ["check_number", "amount_minor"]}, {"rule": "unique", "fields": ["check_number"]}],
            "error_policy": "reject_rows",
        }},
    "bad_payments.csv": {
        "name": "Generic payments CSV (strict)", "description": "Strict validation profile used with bad_payments.csv.",
        "definition": {
            "source": {"kind": "delimited", "header_rows": 1, "skip_footer_rows": 1},
            "fingerprint": {"required_headers": ["Payment ID", "Payee", "Amount", "Pay Date", "Routing", "Account"]},
            "target": "nacha",
            "field_mappings": [
                _m("debtor_account_ref", const="Operating"),
                _m("amount_minor", "to_minor(col('Amount'))"),
                _m("requested_date", "parse_date(col('Pay Date'), 'MM/DD/YYYY')"),
                _m("creditor.name", "trim(col('Payee'))"),
                _m("creditor.routing", "trim(col('Routing'))"),
                _m("creditor.account", "trim(col('Account'))"),
                _m("end_to_end_id", "trim(col('Payment ID'))"),
            ],
            "validations": [{"rule": "required", "fields": ["amount_minor", "requested_date"]},
                            {"rule": "routing_valid", "field": "creditor.routing"},
                            {"rule": "business_day", "field": "requested_date"},
                            {"rule": "unique", "fields": ["end_to_end_id"]}],
            "control_totals": {"expect_amount_from": "to_number(replace(footer_row.col(3), ',', ''))", "amount_is_major_units": True},
            "error_policy": "hold_for_review",
        }},
}


async def load_profiles(session, company_id: str | None = None) -> dict[str, str]:
    """Create the sample profiles as published, bank-wide profiles (seed). Returns file name -> profile id."""
    from app.core.db import utcnow
    from app.modules.mapping.models import MappingProfile, MappingProfileVersion
    from app.modules.mapping.schemas import ProfileDefinition
    out = {}
    for fname, p in PROFILES.items():
        defn = ProfileDefinition.model_validate(p["definition"])
        prof = MappingProfile(company_id=company_id, name=p["name"], description=p["description"], source_kind=defn.source.kind,
                              target_format=defn.target, status="published")
        session.add(prof)
        await session.flush()
        v = MappingProfileVersion(profile_id=prof.id, version_no=1, definition_json=defn.model_dump(mode="json"), status="published",
                                  published_at=utcnow(), change_note="Sample profile")
        session.add(v)
        await session.flush()
        prof.current_version_id = v.id
        await attach_sample(session, prof, fname)
        out[fname] = prof.id
    return out


async def attach_sample(session, prof, fname: str) -> None:
    """Keep the synthetic sample with the profile, so the studio and canvas show live values (and copies inherit it)."""
    from app.platform.storage import store_bytes
    f = SAMPLES / fname
    if prof.sample_file_id or not f.is_file():
        return
    sf = await store_bytes(session, f.read_bytes(), fname, owner_scope="bank", company_id=None, kind="sample")
    prof.sample_file_id = sf.id


# ------------------------------------------------------------------------------- deterministic harness
def harness_context():
    from app.modules.mapping import engine
    from app.modules.mapping import expr as X
    from app.platform.calendar import is_business_day  # noqa: F401
    from app.seed.generator import US_HOLIDAYS
    ref = X.RefData(today=FIXED_TODAY)
    ref.lookups["method_codes"] = {"ACH": "ach", "CHK": "check", "CHECK": "check", "WIRE": "wire_domestic", "IWIRE": "wire_intl",
                                   "VISA": "card", "BORA": "card"}
    for r in (R1, R2, R3):
        ref.routing[r] = {"bank_name": "Synthetic bank " + r[:3], "ach": True, "fedwire": True}
    ref.holidays = {date.fromisoformat(d) for yr in US_HOLIDAYS.values() for d, _ in yr}
    ectx = engine.EnrichContext(run_short="SAMPLE01", company_id="sample")
    for nick, num in (("Operating", "9000000001"), ("Payroll", "9000000002")):
        info = {"id": f"acct-{nick.lower()}", "mask": "••••" + num[-4:], "number": num}
        for k in (nick, nick.lower(), num):
            ectx.accounts[k] = info
    return ref, ectx


def run_sample(fname: str, data: bytes | None = None):
    from app.formats import registry
    from app.modules.mapping import engine
    from app.modules.mapping.schemas import ProfileDefinition
    ref, ectx = harness_context()
    defn = ProfileDefinition.model_validate(PROFILES[fname]["definition"])
    res = engine.process(data if data is not None else FILES[fname](), defn, ref, ectx, {})
    accepted = [r.record for r in res.records if r.status != "rejected"]
    wctx = registry.WriteContext(run_id="00000000-0000-0000-0000-00000000samp", profile_version=1,
                                 bank={"name": "Evergreen Commercial Bank", "short_name": "Evergreen", "routing_number": aba("50000000"),
                                       "immediate_origin": " " + aba("50000000"), "immediate_destination": aba("50999999"), "bic": "ZZEVUS33XXX"},
                                 company={"name": "Acme Manufacturing", "code": "ACME", "ach_company_id": "1234567890"},
                                 file_seq=0, layouts={}, created=FIXED_CREATED, grouping=defn.grouping.by)
    outs = registry.write_target(defn.target, accepted, wctx) if accepted else []
    return res, outs


def summary_of(res) -> dict:
    return {"rows_read": res.rows_read, "records": len(res.records), "accepted": sum(1 for r in res.records if r.status != "rejected"),
            "rejected": sum(1 for r in res.records if r.status == "rejected"), "control": res.control, "fatal": res.fatal,
            "issues": sorted({f"row {i.row}: {i.rule}" for r in res.records for i in r.issues} | {f"file: {i.rule}" for i in res.file_issues})}


def build(write_expected: bool = True) -> dict:
    SAMPLES.mkdir(exist_ok=True)
    EXPECTED.mkdir(exist_ok=True)
    (SAMPLES / "profiles").mkdir(exist_ok=True)
    report = {}
    for fname, fn in FILES.items():
        (SAMPLES / fname).write_bytes(fn())
        (SAMPLES / "profiles" / (fname.rsplit(".", 1)[0] + ".profile.json")).write_text(json.dumps(PROFILES[fname], indent=2))
        res, outs = run_sample(fname)
        summ = summary_of(res)
        report[fname] = summ
        if write_expected:
            stem = fname.rsplit(".", 1)[0]
            (EXPECTED / f"{stem}.summary.json").write_text(json.dumps(summ, indent=2, default=str) + "\n")
            for o in outs:
                (EXPECTED / f"{stem}__{o.name}").write_bytes(o.data)
    return report


if __name__ == "__main__":
    print(json.dumps(build(), indent=2, default=str))
