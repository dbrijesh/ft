"""Transition kit units: importers, inference, comparator and parity rules."""
from __future__ import annotations

from app.modules.transition import compare as C
from app.modules.transition import importers as I
from app.modules.transition.infer import infer
from app.seed.legacy import example_pairs, input_csv, legacy_nacha, legacy_rows


def test_xml_importer():
    xml = b"""<map delimiter=","><field source="Payee" target="Payee Name" rule="TRIM"/><field source="Amt" target="Amount" rule="TO CENTS"/>
    <field source="When" target="Value Date" rule="DATE MM/DD/YYYY"/><field source="X" target="Amount" rule="ROUND(X*1.1)"/></map>"""
    assert I.detect_importer("m.xml", xml) == "xml_map"
    r = I.import_xml_map(xml)
    assert [m["target"] for m in r.field_mappings] == ["creditor.name", "amount_minor", "requested_date"]
    assert r.untranslated[0]["rule"] == "ROUND(X*1.1)"
    assert I.needs_review_nodes(r.untranslated)[0]["data"]["needs_review"]


def test_fixed_width_sheet_importer():
    sheet = b"Field,Start,Length,Target,Rule\nNAME,1,22,Receiver Name,TRIM UPPER\nABA,23,9,Routing,PAD LEFT 9\nAMT,32,10,,\n"
    assert I.detect_importer("layout.csv", sheet) == "fixed_width_sheet"
    r = I.import_fixed_width_sheet(sheet)
    assert r.source["kind"] == "fixed_width" and len(r.source["fixed_width_columns"]) == 3
    assert r.field_mappings[1]["expr"] == "pad_left(trim(col('ABA')), 9, '0')"


def test_inference_finds_quirk_and_confidence_grows_with_pairs():
    pairs = [(i, o) for _, i, o in example_pairs()]
    one = infer(pairs[:1], input_name="a.csv")
    five = infer(pairs, input_name="a.csv")
    assert {f["target"]: f for f in five["fields"]}["creditor.name"]["proven_on"] == 29
    assert five["records"] > one["records"]


def test_comparator_rules():
    from datetime import date, datetime
    rows = legacy_rows(4, 7, date(2026, 11, 20), False)
    a = legacy_nacha(rows, datetime(2026, 11, 20, 6, 0))
    b = legacy_nacha(rows, datetime(2026, 11, 19, 9, 0))
    r = C.compare(a, b)
    assert r["verdict"] == "mismatch" and r["issues"][0]["field"] == "header.file_creation_date"
    r = C.compare(a, b, [{"rule": "ignore_field", "config": {"field": "header.file_creation_date"}, "reason": "own clock"}])
    assert r["verdict"] == "explained" and r["score"] == 100.0
    rows2 = [list(x) for x in rows]
    rows2[0][0] = rows2[0][0].lower() + "  "
    c = legacy_nacha(rows2, datetime(2026, 11, 20, 6, 0))
    assert C.compare(a, c)["score"] == 100.0  # legacy upper-cases already
    rows3 = [list(x) for x in rows]
    rows3[1][3] = f"{float(rows3[1][3]) + 0.01:.2f}"
    d = C.compare(a, legacy_nacha(rows3, datetime(2026, 11, 20, 6, 0)))
    assert d["hard_ok"] is False and any(i["field"] == "entry.amount" for i in d["issues"])
    assert C.readiness([{"hard_ok": True, "score": 100}] * 3 + [{"hard_ok": False, "score": 90}], 3)["ready"]
    assert not C.readiness([{"hard_ok": False, "score": 100}] + [{"hard_ok": True, "score": 100}] * 5, 3)["ready"]
    assert input_csv(rows).startswith(b"PayeeName")
