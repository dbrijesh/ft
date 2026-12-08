"""Canvas compile/decompile (spec 11.5): lossless round trip for every sample profile and for hand-made graphs."""
from __future__ import annotations

import pytest

from app.modules.mapping.compile_graph import GraphError, compile_graph, decompile, normalize, normalize_expr
from app.modules.mapping.schemas import ProfileDefinition
from app.seed.samples import PROFILES


def _clean(d: dict) -> dict:
    """Compare through the schema so defaults (None vs missing) do not count as differences."""
    return ProfileDefinition.model_validate(normalize(d)).model_dump(mode="json")


@pytest.mark.parametrize("name", list(PROFILES))
def test_round_trip_sample_profiles(name):
    d = ProfileDefinition.model_validate(PROFILES[name]["definition"]).model_dump(mode="json")
    g = decompile(d)
    back = compile_graph(g, d)
    assert _clean(back) == _clean(d)


def test_function_chain_becomes_nodes_not_expression():
    d = {"source": {"kind": "delimited"}, "target": "canonical_payment",
         "field_mappings": [{"target": "payment_type", "expr": "lookup('method_codes', upper(trim(col('Method'))), default='ach')"}]}
    g = decompile(d)
    types = sorted(n["type"] for n in g["nodes"])
    assert types == ["format", "format", "lookup", "source", "target"]
    assert "Method" in next(n for n in g["nodes"] if n["id"] == "source")["data"]["columns"]
    assert compile_graph(g, d)["field_mappings"][0]["expr"] == "lookup('method_codes', upper(trim(col('Method'))), default='ach')"


def test_arithmetic_is_kept_as_expression_with_column_refs():
    d = {"source": {"kind": "delimited"}, "target": "canonical_payment",
         "field_mappings": [{"target": "amount_minor", "expr": "to_number(col('Net')) * 100 + 5"}]}
    g = decompile(d)
    x = next(n for n in g["nodes"] if n["type"] == "expression")
    assert x["data"]["expr"] == "to_number(col('Net')) * 100 + 5"
    assert any(e["target"] == x["id"] and e["targetHandle"] == "ref" for e in g["edges"])
    assert compile_graph(g, d)["field_mappings"][0]["expr"] == x["data"]["expr"]


def test_hand_built_graph_compiles():
    g = {"nodes": [{"id": "source", "type": "source", "data": {"columns": ["Amt", "Name"]}},
                   {"id": "m", "type": "convert", "data": {"fn": "to_minor", "args": [{"input": 0}], "kwargs": {}}},
                   {"id": "x", "type": "expression", "data": {"expr": "concat('ACME-', $in0)"}},
                   {"id": "k", "type": "constant", "data": {"value": "USD"}},
                   {"id": "target", "type": "target", "data": {"order": []}}],
         "edges": [{"source": "source", "sourceHandle": "col:Amt", "target": "m", "targetHandle": "in0"},
                   {"source": "m", "sourceHandle": "out", "target": "target", "targetHandle": "field:amount_minor"},
                   {"source": "source", "sourceHandle": "col:Name", "target": "x", "targetHandle": "in0"},
                   {"source": "x", "sourceHandle": "out", "target": "target", "targetHandle": "field:end_to_end_id"},
                   {"source": "k", "sourceHandle": "out", "target": "target", "targetHandle": "field:currency"}]}
    out = compile_graph(g, {"source": {"kind": "delimited"}, "target": "canonical_payment"})
    fm = {m["target"]: m for m in out["field_mappings"]}
    assert fm["amount_minor"]["expr"] == "to_minor(col('Amt'))"
    assert fm["end_to_end_id"]["expr"] == "concat('ACME-', (col('Name')))"
    assert fm["currency"]["const"] == "USD"
    ProfileDefinition.model_validate(out)


def test_loop_and_empty_input_are_refused():
    g = {"nodes": [{"id": "a", "type": "format", "data": {"fn": "trim", "args": [{"input": 0}]}},
                   {"id": "b", "type": "format", "data": {"fn": "upper", "args": [{"input": 0}]}},
                   {"id": "target", "type": "target", "data": {}}],
         "edges": [{"source": "a", "sourceHandle": "out", "target": "b", "targetHandle": "in0"},
                   {"source": "b", "sourceHandle": "out", "target": "a", "targetHandle": "in0"},
                   {"source": "b", "sourceHandle": "out", "target": "target", "targetHandle": "field:creditor.name"}]}
    with pytest.raises(GraphError, match="loop"):
        compile_graph(g, {})
    g["edges"] = g["edges"][2:]
    with pytest.raises(GraphError, match="empty input"):
        compile_graph(g, {})


@pytest.mark.parametrize("src", ["a + b * c", "(a + b) * c", "not (a and b) or c", "x - (y - z)", "col('A').account", "-to_number(col('x'))",
                                 "if(col('T') == 'S', '32', '22')", "col('a') in ['X', 'Y']", "split(col('I'), ';')[0]", r"'it\'s'"])
def test_printer_is_stable(src):
    once = normalize_expr(src)
    assert normalize_expr(once) == once


def test_live_values_on_sample_rows(samples_dir):
    from app.modules.mapping import expr as X
    from app.modules.mapping.compile_graph import live_values
    d = ProfileDefinition.model_validate(PROFILES["ap_mixed_payables.csv"]["definition"]).model_dump(mode="json")
    g = decompile(d)
    ref = X.RefData()
    ref.lookups["method_codes"] = {"ACH": "ach", "CHK": "check", "WIRE": "wire_domestic", "VISA": "card", "BORA": "card"}
    out = live_values(g, d, (samples_dir / "ap_mixed_payables.csv").read_bytes(), ref, row_index=0)
    assert out["rows"] == 8
    amt = out["fields"]["amount_minor"]
    assert amt["ok"] == 8 and amt["value"] == 425000 and amt["type"] == "number" and not amt["type_mismatch"]
    assert out["fields"]["requested_date"]["type"] == "date"
    lk = next(n for n in g["nodes"] if n["type"] == "lookup")
    assert out["nodes"][lk["id"]]["out"] == "ach"
    assert out["nodes"][lk["id"]]["in"]["in0"] == "ACH", "value entering the lookup is shown"
