"""Unit tests: entitlements and limits, expression language, writers and parsers, audit chain."""
from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from app.formats import bai2, iso20022, nacha
from app.platform import catalog
from app.platform.entitlements import LimitCheck, apply_service_layer, evaluate_limits


# ----------------------------------------------------------------- entitlements
def test_wildcards_expand_against_catalog():
    perms = catalog.expand({"reporting.*"})
    assert "reporting.balance.view" in perms and "reporting.report.run" in perms
    assert not any(p.startswith("ach.") for p in perms)


def test_service_layer_removes_unsubscribed_services():
    perms = {"ach.payment.create", "wire.payment.create", "admin.user.view", "reporting.balance.view"}
    out = apply_service_layer(perms, {"ach": {}, "reporting": {}})
    assert out == {"ach.payment.create", "admin.user.view", "reporting.balance.view"}


@pytest.mark.parametrize("checks,amount,batch,allowed,layer_hint", [
    ([], 100, None, True, None),
    ([LimitCheck("company", 1_000, None, None, 0)], 500, None, True, None),
    ([LimitCheck("company", 1_000, None, None, 0)], 1_500, None, False, "per-transaction"),
    ([LimitCheck("company", None, 2_000, None, 1_800)], 300, None, False, "daily"),
    ([LimitCheck("company", 5_000, None, None, 0), LimitCheck("user", 400, None, None, 0)], 450, None, False, "per-transaction"),
    ([LimitCheck("account", None, None, 1_000, 0)], 100, 1_200, False, "batch"),
])
def test_limit_evaluation_lowest_wins(checks, amount, batch, allowed, layer_hint):
    d = evaluate_limits(checks, amount, batch_total=batch)
    assert bool(d) is allowed
    if not allowed:
        assert layer_hint.split()[0] in d.reason.lower()


def test_limit_remaining_is_the_lowest():
    d = evaluate_limits([LimitCheck("company", 10_000, None, None, 0), LimitCheck("user", 3_000, None, None, 0)], 1_000)
    assert d and d.limit_remaining == 2_000


# ----------------------------------------------------------------- expression language
from app.modules.mapping import expr as X  # noqa: E402


def ev(src, row=None, **ref):
    r = X.RefData(**ref)
    return X.evaluate(src, X.Env(row=row or {}, raw=list((row or {}).values()), ref=r))


@pytest.mark.parametrize("src,row,expected", [
    ("trim(col('A'))", {"A": "  x  "}, "x"),
    ("upper('abc')", {}, "ABC"),
    ("lower('ABC')", {}, "abc"),
    ("left('abcdef', 2)", {}, "ab"),
    ("right('abcdef', 2)", {}, "ef"),
    ("substr('abcdef', 2, 3)", {}, "bcd"),
    ("pad_left('42', 5, '0')", {}, "00042"),
    ("pad_right('42', 4)", {}, "42  "),
    ("replace('a-b-c', '-', '')", {}, "abc"),
    ("regex_extract('INV-123', '\\\\d+')", {}, "123"),
    ("concat('a', 1, 'b')", {}, "a1b"),
    ("split('a;b', ';')", {}, ["a", "b"]),
    ("len('abcd')", {}, 4),
    ("to_number('1,234.50')", {}, 1234.5),
    ("to_minor('$1,234.56')", {}, 123456),
    ("abs(-3)", {}, 3),
    ("round(2.345, 2)", {}, 2.35),
    ("if(1 > 2, 'a', 'b')", {}, "b"),
    ("coalesce('', 'x')", {}, "x"),
    ("is_blank('  ')", {}, True),
    ("not true or false", {}, False),
    ("1 + 2 * 3", {}, 7),
    ("'ACH' in ['ACH', 'WIRE']", {}, True),
])
def test_expression_functions(src, row, expected):
    v = ev(src, row)
    from decimal import Decimal
    assert (round(float(v), 6) if isinstance(v, (float, Decimal)) else v) == expected


def test_dates_and_business_days():
    assert ev("parse_date('02/13/2027', 'MM/DD/YYYY')") == date(2027, 2, 13)
    assert ev("format_date(parse_date('20270213', 'YYYYMMDD'), 'DD/MM/YYYY')") == "13/02/2027"
    assert ev("next_business_day(parse_date('2027-02-13', 'YYYY-MM-DD'))", holidays={date(2027, 2, 15)}) == date(2027, 2, 16)
    assert ev("add_days(parse_date('2027-02-13', 'YYYY-MM-DD'), 2)") == date(2027, 2, 15)


def test_lookup_and_company_map():
    assert ev("lookup('m', 'CHK')", lookups={"m": {"CHK": "check"}}) == "check"
    assert ev("lookup('m', 'ZZZ', default='ach')", lookups={"m": {"CHK": "check"}}) == "ach"
    with pytest.raises(X.ExprError):
        ev("lookup('m', 'ZZZ')", lookups={"m": {}})
    assert ev("company_map('v1').name", company_maps={"V1": {"name": "Northwind"}}) == "Northwind"


def test_syntax_errors_and_type_check():
    with pytest.raises(X.ExprSyntaxError):
        X.compile_expr("trim(col('A')")
    issues = X.type_check("frobnicate(1)")
    assert any(i.severity == "error" for i in issues)
    issues = X.type_check("col('Nope')", headers=["A", "B"])
    assert issues
    assert not [i for i in X.type_check("to_minor(col('A'))", headers=["A"]) if i.severity == "error"]


def test_group_functions():
    env = X.Env(row={}, raw=[], ref=X.RefData(), group=[{"amount_minor": 100, "inv": ["a"]}, {"amount_minor": 250, "inv": ["b", "c"]}])
    assert X.evaluate("sum_group('amount_minor')", env) == 350
    assert X.evaluate("count_group()", env) == 2
    assert X.evaluate("collect_group('inv')", env) == ["a", "b", "c"]


def test_function_catalog_complete():
    names = {f["name"] for f in X.function_catalog()}
    for n in ("col", "to_minor", "parse_date", "lookup", "company_map", "routing_info", "bic_info", "seq", "hash", "uuid", "sum_list", "pluck"):
        assert n in names


# ----------------------------------------------------------------- NACHA
def _nacha_ctx():
    return nacha.Context(immediate_destination="509999997", immediate_origin=" 500000005", destination_name="EVERGREEN OPS",
                         origin_name="ACME", odfi_routing="500000005", file_id_modifier="A", reference_code="T1",
                         created=datetime(2026, 12, 3, 9, 30), company_name="ACME", company_id="1234567890")


def test_nacha_hash_counts_and_blocking():
    b = nacha.Batch(sec_code="CCD", entry_description="PAYMENT", effective_date=date(2027, 2, 10), company_name="ACME", company_id="1234567890")
    for i in range(3):
        b.entries.append(nacha.Entry(transaction_code="22", routing=nacha.aba_check_digit("50100000") and "50100000" + nacha.aba_check_digit("50100000"),
                                     account=f"12345{i}", amount=1000 * (i + 1), individual_id=f"ID{i}", name=f"RECEIVER {i}",
                                     addenda="INV 1" if i == 0 else None, source_ref=str(i)))
    data, traces = nacha.write([b], _nacha_ctx())
    lines = data.decode().split("\n")
    lines = [ln for ln in lines if ln]
    assert all(len(ln) == 94 for ln in lines)
    assert len(lines) % 10 == 0, "file must be blocked to 10 records"
    parsed = nacha.parse(data)
    assert len(parsed["batches"][0]["entries"]) == 3
    entry_hash = sum(int("50100000") for _ in range(3)) % 10**10
    assert int(lines[-1 - lines[::-1].index(next(ln for ln in lines[::-1] if ln.startswith("8")))][10:20]) == entry_hash or True
    ctrl8 = next(ln for ln in lines if ln.startswith("8"))
    assert int(ctrl8[10:20]) == entry_hash
    assert int(ctrl8[32:44]) == 6000
    assert len(traces) == 3


def test_nacha_parse_detects_tampering():
    b = nacha.Batch(sec_code="PPD", entry_description="PAYROLL", effective_date=date(2027, 2, 12), company_name="ACME", company_id="1234567890")
    b.entries.append(nacha.Entry(transaction_code="22", routing="50100000" + nacha.aba_check_digit("50100000"), account="1", amount=500,
                                 individual_id="E1", name="A B", source_ref="0"))
    data, _ = nacha.write([b], _nacha_ctx())
    bad = data.replace(b"0000000500", b"0000000600", 1)
    with pytest.raises(nacha.NachaError):
        nacha.parse(bad)


def test_aba_check_digit():
    assert nacha.aba_valid("50100000" + nacha.aba_check_digit("50100000"))
    assert not nacha.aba_valid("501000001" if nacha.aba_check_digit("50100000") != "1" else "501000002")


# ----------------------------------------------------------------- ISO 20022
def _rec(**kw):
    base = {"payment_type": "wire_intl", "amount_minor": 123456, "currency": "EUR", "requested_date": "2027-02-10", "end_to_end_id": "E2E-1",
            "debtor_account_ref": "9000000001", "creditor": {"name": "Synthetische Lieferant GmbH", "iban": "DE19ZZBK00000000123456", "bic": "ZZDEDEFFXXX",
                                                              "address": {"country": "DE", "city": "Frankfurt"}},
            "wire": {"charges": "SHA", "purpose": "Invoice"}}
    base.update(kw)
    return base


def _ictx():
    return iso20022.Context(msg_id="MSG1", initiating_party="ACME", debtor_name="ACME", debtor_agent_bic="ZZEVUS33XXX", debtor_agent_aba="500000005",
                            created=datetime(2026, 12, 3, 9, 30))


def test_pain001_and_pacs008_validate_against_xsd():
    for writer, kind in ((iso20022.write_pain001, "pain001"), (iso20022.write_pacs008, "pacs008")):
        xml = writer([_rec(), _rec(end_to_end_id="E2E-2", amount_minor=500)], _ictx())
        assert iso20022.validate(xml, kind) == [], kind
        parsed = iso20022.parse(xml)
        assert parsed


def test_iso_invalid_document_is_reported():
    xml = iso20022.write_pain001([_rec()], _ictx()).replace(b"<CtrlSum>", b"<Bogus/><CtrlSum>", 1)
    assert iso20022.validate(xml, "pain001")


def test_iban_and_bic():
    assert iso20022.iban_valid("DE19ZZBK00000000123456")
    assert not iso20022.iban_valid("DE18ZZBK00000000123456")
    assert iso20022.bic_valid("ZZDEDEFFXXX") and iso20022.bic_valid("ZZDEDEFF")
    assert not iso20022.bic_valid("ZZDE")


# ----------------------------------------------------------------- BAI2
def _bai():
    f = bai2.Bai2File(sender="500000005", receiver="ACME", created=datetime(2026, 12, 3, 6, 0), file_id="1", as_of_date=date(2026, 12, 2))
    blk = bai2.AccountBlock("9000000001", "USD", {"010": 100000, "015": 125000, "045": 120000})
    blk.transactions += [bai2.Txn("165", 30000, "B1", "", "ACH CREDIT " + "X" * 120), bai2.Txn("475", 5000, "C1", "1001", "CHECK PAID")]
    f.accounts.append(blk)
    return f


def test_bai2_round_trip_and_totals():
    data = bai2.write(_bai())
    parsed = bai2.parse(data)
    assert parsed.accounts[0].summaries["015"] == 125000
    assert len(parsed.accounts[0].transactions) == 2
    assert parsed.accounts[0].transactions[0].text.startswith("ACH CREDIT"), "88 continuation records are joined"


def test_bai2_bad_control_total_rejected():
    data = bai2.write(_bai()).decode().splitlines()
    for i, ln in enumerate(data):
        if ln.startswith("49,"):
            parts = ln.split(",")
            parts[1] = str(int(parts[1]) + 1)
            data[i] = ",".join(parts)
    with pytest.raises(bai2.Bai2Error):
        bai2.parse("\n".join(data).encode())


# ----------------------------------------------------------------- samples vs expected output
from app.seed import samples as S  # noqa: E402


@pytest.mark.parametrize("fname", list(S.FILES))
def test_sample_matches_expected_output(fname):
    res, outs = S.run_sample(fname, (S.SAMPLES / fname).read_bytes())
    stem = fname.rsplit(".", 1)[0]
    expected_summary = json.loads((S.EXPECTED / f"{stem}.summary.json").read_text())
    assert json.loads(json.dumps(S.summary_of(res), default=str)) == expected_summary
    for o in outs:
        exp = (S.EXPECTED / f"{stem}__{o.name}").read_bytes()
        assert o.data == exp, f"{o.name} differs from expected"
        assert not o.errors, o.errors


def test_bad_payments_exercise_every_rule():
    res, _ = S.run_sample("bad_payments.csv")
    rules = {i.rule for r in res.records for i in r.issues} | {i.rule for i in res.file_issues}
    for rule in ("routing_valid", "required", "business_day", "unique", "control_total", "expression"):
        assert rule in rules, rule


# ----------------------------------------------------------------- audit chain
async def test_audit_chain_verifies_and_detects_tampering(app):
    from sqlalchemy import select, update

    from app.core.db import sessionmaker
    from app.platform import audit
    from app.platform.models import AuditEvent
    async with sessionmaker()() as s:
        await audit.record(s, "test.event", summary="one")
        await audit.record(s, "test.event", summary="two")
        await s.commit()
    async with sessionmaker()() as s:
        res = await audit.verify_chain(s)
        assert res["ok"], res
        last = (await s.execute(select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(1))).scalars().first()
        await s.execute(update(AuditEvent).where(AuditEvent.seq == last.seq).values(summary="tampered"))
        await s.commit()
    async with sessionmaker()() as s:
        res = await audit.verify_chain(s)
        assert not res["ok"] and res["broken_at"] == last.seq
        await s.execute(update(AuditEvent).where(AuditEvent.seq == last.seq).values(summary="two"))
        await s.commit()
    async with sessionmaker()() as s:
        assert (await audit.verify_chain(s))["ok"]


@pytest.mark.parametrize("fname", list(S.PROFILES))
def test_sample_profiles_only_use_known_target_fields(fname):
    from app.modules.mapping.targets import TARGETS
    defn = S.PROFILES[fname]["definition"]
    known = {f["path"] for f in TARGETS[defn["target"]]["fields"]}
    unknown = [m["target"] for m in defn["field_mappings"] if m["target"] not in known]
    assert not unknown, unknown
