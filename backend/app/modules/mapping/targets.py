"""Target formats: the canonical fields each one needs (drives the mapping studio and suggestions)."""
from __future__ import annotations

PAYMENT_FIELDS: list[dict] = [
    {"path": "payment_type", "type": "text", "group": "Payment", "label": "Payment type",
     "help": "ach, wire_domestic, wire_intl, instant, book, check or card",
     "synonyms": ["method", "pay method", "payment method", "type", "pay type", "payment type", "rail"]},
    {"path": "debtor_account_ref", "type": "text", "group": "Payment", "label": "From account",
     "synonyms": ["from account", "debit account", "source account", "funding account", "account", "debtor account", "acct"]},
    {"path": "amount_minor", "type": "number", "group": "Payment", "label": "Amount (minor units)",
     "synonyms": ["amount", "amt", "payment amount", "net amount", "total", "pay amount", "value", "net pay"]},
    {"path": "currency", "type": "text", "group": "Payment", "label": "Currency", "synonyms": ["currency", "ccy", "cur", "currency code"]},
    {"path": "requested_date", "type": "date", "group": "Payment", "label": "Requested date",
     "synonyms": ["pay date", "payment date", "value date", "date", "effective date", "settlement date", "due date", "execution date"]},
    {"path": "creditor.name", "type": "text", "group": "Payee", "label": "Payee name",
     "synonyms": ["payee", "vendor name", "beneficiary", "beneficiary name", "name", "supplier", "employee name", "creditor", "payee name", "vendor"]},
    {"path": "creditor.account", "type": "text", "group": "Payee", "label": "Payee account",
     "synonyms": ["account number", "beneficiary account", "bank account", "acct no", "account no", "payee account", "dda"]},
    {"path": "creditor.routing", "type": "text", "group": "Payee", "label": "Payee routing (ABA)",
     "synonyms": ["routing", "routing number", "aba", "aba number", "transit", "rtn", "bank routing"]},
    {"path": "creditor.bic", "type": "text", "group": "Payee", "label": "Payee BIC", "synonyms": ["bic", "swift", "swift code", "bic code"]},
    {"path": "creditor.iban", "type": "text", "group": "Payee", "label": "Payee IBAN", "synonyms": ["iban", "iban number"]},
    {"path": "creditor.address.line1", "type": "text", "group": "Payee address", "label": "Address line 1", "synonyms": ["address", "address 1", "street", "address line 1"]},
    {"path": "creditor.address.city", "type": "text", "group": "Payee address", "label": "City", "synonyms": ["city", "town"]},
    {"path": "creditor.address.state", "type": "text", "group": "Payee address", "label": "State", "synonyms": ["state", "province", "region"]},
    {"path": "creditor.address.postal", "type": "text", "group": "Payee address", "label": "Postal code", "synonyms": ["zip", "postal code", "postcode", "zip code"]},
    {"path": "creditor.address.country", "type": "text", "group": "Payee address", "label": "Country", "synonyms": ["country", "country code", "ctry"]},
    {"path": "ach.sec_code", "type": "text", "group": "ACH", "label": "SEC code", "synonyms": ["sec", "sec code", "entry class"]},
    {"path": "ach.transaction_code", "type": "text", "group": "ACH", "label": "Transaction code", "synonyms": ["transaction code", "tran code", "txn code"]},
    {"path": "ach.entry_description", "type": "text", "group": "ACH", "label": "Company entry description", "synonyms": ["entry description", "batch description", "description"]},
    {"path": "ach.individual_id", "type": "text", "group": "ACH", "label": "Individual ID", "synonyms": ["employee id", "individual id", "id number", "vendor id"]},
    {"path": "ach.addenda", "type": "text", "group": "ACH", "label": "Addenda", "synonyms": ["addenda", "remittance"]},
    {"path": "wire.charges", "type": "text", "group": "Wire", "label": "Charges (OUR/SHA/BEN)", "synonyms": ["charges", "charge code", "charge bearer", "fees"]},
    {"path": "wire.purpose", "type": "text", "group": "Wire", "label": "Purpose", "synonyms": ["purpose", "payment purpose", "reason", "obi"]},
    {"path": "wire.intermediary_bic", "type": "text", "group": "Wire", "label": "Intermediary BIC", "synonyms": ["intermediary", "intermediary bic", "correspondent"]},
    {"path": "wire.obi", "type": "text", "group": "Wire", "label": "Originator to beneficiary info", "synonyms": ["obi", "originator to beneficiary", "wire memo"]},
    {"path": "record_indicator", "type": "text", "group": "Card", "label": "Record indicator",
     "help": "Tells TreasuryHub which card program the row belongs to", "synonyms": ["record indicator", "rec ind", "record type", "indicator"]},
    {"path": "card.network", "type": "text", "group": "Card", "label": "Card network (visa or bora)", "synonyms": ["network", "card network", "card type"]},
    {"path": "card.buyer_id", "type": "text", "group": "Card", "label": "Buyer ID", "synonyms": ["buyer id", "buyer", "payer id"]},
    {"path": "card.supplier_id", "type": "text", "group": "Card", "label": "Supplier ID", "synonyms": ["supplier id", "supplier number", "vendor number"]},
    {"path": "check.check_number", "type": "text", "group": "Check", "label": "Check number", "synonyms": ["check number", "check no", "cheque number", "chk no", "check #"]},
    {"path": "check.memo", "type": "text", "group": "Check", "label": "Memo", "synonyms": ["memo", "note", "description"]},
    {"path": "remittance.invoice_numbers", "type": "list", "group": "Remittance", "label": "Invoice numbers",
     "synonyms": ["invoice", "invoice number", "invoice no", "invoices", "inv"]},
    {"path": "remittance.free_text", "type": "text", "group": "Remittance", "label": "Remittance text", "synonyms": ["remittance info", "reference", "description", "memo", "details"]},
    {"path": "end_to_end_id", "type": "text", "group": "Payment", "label": "End-to-end ID",
     "synonyms": ["reference", "ref", "end to end id", "payment id", "transaction id", "e2e id", "id"]},
]

POSITIVE_PAY_FIELDS: list[dict] = [
    {"path": "account", "type": "text", "group": "Issue", "label": "Account", "synonyms": ["account", "account number", "acct", "bank account"]},
    {"path": "check_number", "type": "text", "group": "Issue", "label": "Check number", "synonyms": ["check number", "check no", "check #", "serial", "chk"]},
    {"path": "amount_minor", "type": "number", "group": "Issue", "label": "Amount (minor units)", "synonyms": ["amount", "check amount", "amt"]},
    {"path": "issue_date", "type": "date", "group": "Issue", "label": "Issue date", "synonyms": ["issue date", "date", "check date", "issued"]},
    {"path": "payee", "type": "text", "group": "Issue", "label": "Payee", "synonyms": ["payee", "name", "pay to", "vendor"]},
    {"path": "void", "type": "bool", "group": "Issue", "label": "Void", "synonyms": ["void", "status", "void flag", "voided"]},
]

BAI_FIELDS: list[dict] = [
    {"path": "account", "type": "text", "group": "Account", "label": "Account", "synonyms": ["account", "account number"]},
    {"path": "as_of_date", "type": "date", "group": "Account", "label": "As-of date", "synonyms": ["date", "as of", "posting date"]},
    {"path": "type_code", "type": "text", "group": "Item", "label": "BAI type code", "synonyms": ["type code", "bai code", "code"]},
    {"path": "amount_minor", "type": "number", "group": "Item", "label": "Amount", "synonyms": ["amount", "amt"]},
    {"path": "bank_ref", "type": "text", "group": "Item", "label": "Bank reference", "synonyms": ["bank ref", "reference"]},
    {"path": "customer_ref", "type": "text", "group": "Item", "label": "Customer reference", "synonyms": ["customer ref", "cust ref"]},
    {"path": "text", "type": "text", "group": "Item", "label": "Text", "synonyms": ["description", "text", "memo"]},
]

DOCUMENT_FIELDS: list[dict] = [
    {"path": "document_type", "type": "text", "group": "Document", "label": "Document type", "synonyms": ["type", "document type"]},
    {"path": "reference", "type": "text", "group": "Document", "label": "Reference", "synonyms": ["reference", "ref", "id"]},
    {"path": "description", "type": "text", "group": "Document", "label": "Description", "synonyms": ["description", "notes"]},
]

TARGETS: dict[str, dict] = {
    "canonical_payment": {"label": "Canonical payment (internal JSON)", "fields": PAYMENT_FIELDS,
                          "required": ["amount_minor", "requested_date", "creditor.name"], "record_type": "payment"},
    "nacha": {"label": "NACHA (ACH)", "fields": PAYMENT_FIELDS, "record_type": "payment",
              "required": ["amount_minor", "requested_date", "creditor.name", "creditor.account", "creditor.routing"]},
    "iso20022.pain001": {"label": "ISO 20022 pain.001 (credit transfer initiation)", "fields": PAYMENT_FIELDS, "record_type": "payment",
                         "required": ["amount_minor", "requested_date", "creditor.name"]},
    "iso20022.pacs008": {"label": "ISO 20022 pacs.008 (interbank credit transfer)", "fields": PAYMENT_FIELDS, "record_type": "payment",
                         "required": ["amount_minor", "requested_date", "creditor.name"]},
    "checkprint": {"label": "Check print vendor file", "fields": PAYMENT_FIELDS, "record_type": "payment",
                   "required": ["amount_minor", "requested_date", "creditor.name", "check.check_number"]},
    "positivepay.issue": {"label": "Positive pay issue file", "fields": POSITIVE_PAY_FIELDS, "record_type": "check_issue",
                          "required": ["account", "check_number", "amount_minor", "issue_date"]},
    "bai2": {"label": "BAI2 (balance and transaction reporting)", "fields": BAI_FIELDS, "record_type": "bai",
             "required": ["account", "type_code", "amount_minor"]},
    "canonical_document": {"label": "Document pass-through", "fields": DOCUMENT_FIELDS, "record_type": "document", "required": []},
}


def target_schema(target: str) -> dict:
    t = TARGETS[target]
    req = set(t["required"])
    return {"target": target, "label": t["label"], "record_type": t["record_type"],
            "fields": [{**f, "required": f["path"] in req} for f in t["fields"]]}


def field_type(target: str, path: str) -> str:
    for f in TARGETS[target]["fields"]:
        if f["path"] == path:
            return f["type"]
    return "any"
