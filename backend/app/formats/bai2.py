"""BAI2 parser and writer: record types 01, 02, 03, 16, 88, 49, 98, 99 (spec 10.8).

Control rules checked on parse:
  49 account control total = sum of amounts on the 03 and 16 records; record count includes 03..49
  98 group control total   = sum of 49 totals; record count includes 02..98
  99 file control total    = sum of 98 totals; record count includes 01..99
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime

SUMMARY_TYPES = {"010": "opening", "015": "ledger", "040": "opening_available", "045": "available", "060": "current_available",
                 "901": "collected", "100": "total_credits", "400": "total_debits"}
BALANCE_CODE = {"opening": "010", "closing": "015", "ledger": "015", "available": "045", "collected": "901"}


class Bai2Error(ValueError):
    pass


@dataclass
class Txn:
    type_code: str
    amount: int
    bank_ref: str = ""
    customer_ref: str = ""
    text: str = ""
    funds_type: str = "Z"


@dataclass
class AccountBlock:
    account_number: str
    currency: str
    summaries: dict[str, int] = field(default_factory=dict)  # type code -> amount (signed allowed for balances)
    transactions: list[Txn] = field(default_factory=list)


@dataclass
class Bai2File:
    sender: str
    receiver: str
    created: datetime
    file_id: str
    as_of_date: date
    as_of_time: str = ""
    originator: str = ""
    group_status: str = "1"
    as_of_modifier: str = "2"  # 1 interim previous-day, 2 final previous-day, 3 interim same-day, 4 final same-day
    accounts: list[AccountBlock] = field(default_factory=list)


def is_credit(type_code: str) -> bool:
    return 100 <= int(type_code) <= 399


def is_debit(type_code: str) -> bool:
    n = int(type_code)
    return 400 <= n <= 699


def _amt(v: int) -> str:
    return str(v)


def write(f: Bai2File) -> bytes:
    lines: list[str] = []
    lines.append(f"01,{f.sender},{f.receiver},{f.created:%y%m%d},{f.created:%H%M},{f.file_id},,,2/")
    grp_start = len(lines)
    lines.append(f"02,{f.receiver},{f.originator or f.sender},{f.group_status},{f.as_of_date:%y%m%d},{f.as_of_time},,{f.as_of_modifier}/")
    group_total = 0
    for a in f.accounts:
        acct_start = len(lines)
        parts = ["03", a.account_number, a.currency]
        acct_total = 0
        for code, amount in a.summaries.items():
            parts += [code, _amt(amount), "", ""]
            acct_total += amount
        lines.append(",".join(parts) + "/")
        for t in a.transactions:
            text = t.text.replace("/", " ")
            if text:
                lines.append(f"16,{t.type_code},{t.amount},{t.funds_type},{t.bank_ref},{t.customer_ref},{text}")
            else:
                lines.append(f"16,{t.type_code},{t.amount},{t.funds_type},{t.bank_ref},{t.customer_ref},/")
            acct_total += t.amount
        count = len(lines) - acct_start + 1
        lines.append(f"49,{_amt(acct_total)},{count}/")
        group_total += acct_total
    gcount = len(lines) - grp_start + 1
    lines.append(f"98,{_amt(group_total)},{len(f.accounts)},{gcount}/")
    fcount = len(lines) + 1
    lines.append(f"99,{_amt(group_total)},1,{fcount}/")
    return ("\n".join(lines) + "\n").encode("ascii", errors="replace")


def _fields(rec: str) -> list[str]:
    rec = rec.rstrip()
    if rec.endswith("/"):
        rec = rec[:-1]
    return rec.split(",")


def _int(s: str, what: str, line: int) -> int:
    s = s.strip()
    if s == "":
        return 0
    try:
        return int(s)
    except ValueError:
        raise Bai2Error(f"Line {line}: {what} {s!r} is not a whole number.")


def parse(data: bytes) -> Bai2File:
    text = data.decode("ascii", errors="replace")
    raw = [ln.rstrip("\r") for ln in text.split("\n") if ln.strip()]
    # merge continuation records (88) into their parent, remembering physical line counts
    logical: list[tuple[int, str, int]] = []  # (line_no, content, physical_records)
    for i, ln in enumerate(raw, start=1):
        if ln.startswith("88,"):
            if not logical:
                raise Bai2Error(f"Line {i}: continuation record with nothing to continue.")
            ln0, prev, n = logical[-1]
            prev_body = prev[:-1] if prev.endswith("/") else prev
            logical[-1] = (ln0, prev_body + "," + ln[3:], n + 1)
        else:
            logical.append((i, ln, 1))
    if not logical or not logical[0][1].startswith("01,"):
        raise Bai2Error("Line 1: file header record (01) missing.")
    f = None
    acct: AccountBlock | None = None
    acct_total = acct_records = 0
    group_total = group_records = 0
    file_total = 0
    group_accounts = 0
    total_records = 0
    groups = 0
    for line_no, rec, phys in logical:
        total_records += phys
        code = rec[:2]
        flds = _fields(rec)
        if code == "01":
            f = Bai2File(sender=flds[1], receiver=flds[2], created=datetime.strptime(flds[3] + (flds[4] or "0000"), "%y%m%d%H%M"),
                         file_id=flds[5], as_of_date=date.today())
        elif code == "02":
            groups += 1
            group_total = 0
            group_records = phys
            group_accounts = 0
            f.originator = flds[2]
            f.group_status = flds[3]
            try:
                f.as_of_date = datetime.strptime(flds[4], "%y%m%d").date()
            except ValueError:
                raise Bai2Error(f"Line {line_no}: as-of date {flds[4]!r} is not YYMMDD.")
            f.as_of_time = flds[5] if len(flds) > 5 else ""
            f.as_of_modifier = flds[7] if len(flds) > 7 else ""
        elif code == "03":
            acct = AccountBlock(account_number=flds[1], currency=flds[2] or "USD")
            acct_total = 0
            acct_records = phys
            group_records += phys
            group_accounts += 1
            rest = flds[3:]
            i = 0
            while i + 1 < len(rest):
                tc = rest[i].strip()
                if tc == "":
                    break
                amount = _int(rest[i + 1], "Amount", line_no)
                acct.summaries[tc] = amount
                acct_total += amount
                funds = rest[i + 3].strip() if i + 3 < len(rest) else ""
                i += 4
                if funds in ("S",):
                    i += 3
                elif funds == "V":
                    i += 2
                elif funds == "D":
                    n = _int(rest[i] if i < len(rest) else "0", "Distribution count", line_no)
                    i += 1 + 2 * n
        elif code == "16":
            if acct is None:
                raise Bai2Error(f"Line {line_no}: transaction detail outside an account.")
            tc = flds[1]
            amount = _int(flds[2], "Amount", line_no)
            funds = flds[3] if len(flds) > 3 else ""
            idx = 4
            if funds == "S":
                idx += 3
            elif funds == "V":
                idx += 2
            elif funds == "D":
                n = _int(flds[idx], "Distribution count", line_no)
                idx += 1 + 2 * n
            bank_ref = flds[idx] if len(flds) > idx else ""
            cust_ref = flds[idx + 1] if len(flds) > idx + 1 else ""
            txt = ",".join(flds[idx + 2:]) if len(flds) > idx + 2 else ""
            acct.transactions.append(Txn(tc, amount, bank_ref, cust_ref, txt.strip(), funds or "Z"))
            acct_total += amount
            acct_records += phys
            group_records += phys
        elif code == "49":
            if acct is None:
                raise Bai2Error(f"Line {line_no}: account trailer without an account.")
            acct_records += phys
            group_records += phys
            ctl, cnt = _int(flds[1], "Account control total", line_no), _int(flds[2], "Record count", line_no)
            if ctl != acct_total:
                raise Bai2Error(f"Line {line_no}: account {acct.account_number[-4:]} control total {ctl} does not match the sum of its amounts ({acct_total}).")
            if cnt != acct_records:
                raise Bai2Error(f"Line {line_no}: account {acct.account_number[-4:]} record count {cnt} does not match {acct_records}.")
            f.accounts.append(acct)
            group_total += acct_total
            acct = None
        elif code == "98":
            group_records += phys
            ctl, n_acc, cnt = (_int(flds[1], "Group control total", line_no), _int(flds[2], "Account count", line_no),
                               _int(flds[3], "Record count", line_no))
            if ctl != group_total:
                raise Bai2Error(f"Line {line_no}: group control total {ctl} does not match the account totals ({group_total}).")
            if n_acc != group_accounts:
                raise Bai2Error(f"Line {line_no}: group says {n_acc} accounts but has {group_accounts}.")
            if cnt != group_records:
                raise Bai2Error(f"Line {line_no}: group record count {cnt} does not match {group_records}.")
            file_total += group_total
        elif code == "99":
            ctl, n_grp, cnt = (_int(flds[1], "File control total", line_no), _int(flds[2], "Group count", line_no),
                               _int(flds[3], "Record count", line_no))
            if ctl != file_total:
                raise Bai2Error(f"Line {line_no}: file control total {ctl} does not match the group totals ({file_total}).")
            if n_grp != groups:
                raise Bai2Error(f"Line {line_no}: file says {n_grp} groups but has {groups}.")
            if cnt != total_records:
                raise Bai2Error(f"Line {line_no}: file record count {cnt} does not match {total_records}.")
            return f
        else:
            raise Bai2Error(f"Line {line_no}: unknown record type {code!r}.")
    raise Bai2Error("File trailer record (99) missing.")
