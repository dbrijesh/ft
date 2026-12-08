"""J09 Visual mapping (spec v2): build a profile on the canvas from ap_mixed_payables.csv with suggestions, a lookup node and a split-by-type
node; live values visible; test run; publish with approval; edit; the diff shows the change; table view and canvas stay in sync."""
from __future__ import annotations

import io


def _norm(fms: list[dict]) -> dict:
    return {m["target"]: (m.get("expr"), m.get("const")) for m in fms}


async def test_j09_visual_mapping(app, as_user, samples_dir):
    ba, ba2 = await as_user("bankadmin1"), await as_user("bankadmin2")
    data = (samples_dir / "ap_mixed_payables.csv").read_bytes()
    sn = await ba.ok("post", "/api/mapping/sniff", files={"file": ("ap_mixed_payables.csv", io.BytesIO(data), "text/csv")})
    headers = sn["headers"]
    assert "Method" in headers and "Vendor Name" in headers

    # suggestions start the canvas
    sug = await ba.ok("post", "/api/mapping/suggest", json={"target": "canonical_payment", "headers": headers, "columns": sn["columns"],
                                                            "rows": [r["values"] for r in sn["rows"]], "use_ai": False})
    keep = [{"target": s["target"], "expr": s["expr"]} for s in sug["suggestions"]
            if s["target"] in ("amount_minor", "creditor.name", "requested_date")]
    assert len(keep) == 3, sug["suggestions"]
    base = {"source": sn["source"], "target": "canonical_payment",
            "field_mappings": keep + [{"target": "debtor_account_ref", "const": "Operating"}],
            "validations": [{"rule": "required", "fields": ["creditor.name", "amount_minor"]}], "error_policy": "reject_rows"}
    graph = await ba.ok("post", "/api/mapping/canvas/decompile", json={"definition": base, "columns": headers})
    src = next(n for n in graph["nodes"] if n["type"] == "source")
    assert "Method" in src["data"]["columns"]

    # a lookup node turns the method code into the payment type, and a split node groups by type
    graph["nodes"].append({"id": "lk", "type": "lookup", "position": {"x": 300, "y": 500},
                           "data": {"fn": "lookup", "args": [{"literal": "'method_codes'"}, {"input": 0}], "kwargs": {"default": "'ach'"}}})
    graph["nodes"].append({"id": "sp", "type": "split", "position": {"x": 900, "y": 600}, "data": {"by": ["payment_type"]}})
    graph["edges"] += [{"id": "x1", "source": "source", "sourceHandle": "col:Method", "target": "lk", "targetHandle": "in0"},
                       {"id": "x2", "source": "lk", "sourceHandle": "out", "target": "target", "targetHandle": "field:payment_type"}]
    tgt = next(n for n in graph["nodes"] if n["type"] == "target")
    tgt["data"]["order"].append("payment_type")

    # live values on the sample: the first row is ACH, the third a check
    live = await ba.ok("post", "/api/mapping/canvas/live", json={"canvas": graph, "base": base, "sample_file_id": sn["sample_file_id"], "row_index": 0})
    assert live["rows"] == 8
    assert live["nodes"]["lk"]["out"] == "ach", live["nodes"]["lk"]
    assert live["fields"]["payment_type"]["ok"] == 8
    assert live["fields"]["creditor.name"]["value"] == "Northwind Supply"
    methods = set()
    for i in range(8):
        lv = await ba.ok("post", "/api/mapping/canvas/live", json={"canvas": graph, "base": base, "sample_file_id": sn["sample_file_id"], "row_index": i})
        methods.add(lv["nodes"]["lk"]["out"])
    assert {"ach", "check", "wire_domestic", "card"} <= methods, methods

    # a broken node is reported on the node, not as a failure of the whole canvas
    bad = {**graph, "nodes": graph["nodes"] + [{"id": "oops", "type": "expression", "position": {"x": 0, "y": 0}, "data": {"expr": "upper("}}]}
    lv = await ba.ok("post", "/api/mapping/canvas/live", json={"canvas": bad, "base": base, "sample_file_id": sn["sample_file_id"]})
    assert "error" in lv["nodes"]["oops"] and lv["nodes"]["lk"]["out"] == "ach"

    # compile the canvas into a profile definition
    comp = await ba.ok("post", "/api/mapping/canvas/compile", json={"canvas": graph, "base": base})
    assert comp["ok"], comp["errors"]
    defn = comp["definition"]
    assert defn["grouping"]["by"] == ["payment_type"]
    pt = next(m for m in defn["field_mappings"] if m["target"] == "payment_type")
    assert pt["expr"].startswith("lookup('method_codes'")

    # a canvas that cannot compile says why
    unc = {**graph, "nodes": graph["nodes"] + [{"id": "e0", "type": "expression", "position": {"x": 0, "y": 0}, "data": {"expr": "$in0"}}],
           "edges": [e for e in graph["edges"] if e["id"] != "x2"] + [{"id": "x3", "source": "e0", "sourceHandle": "out", "target": "target",
                                                                     "targetHandle": "field:payment_type"}]}
    r = await ba.ok("post", "/api/mapping/canvas/compile", json={"canvas": unc, "base": base})
    assert not r["ok"] and "$in0" in r["errors"][0]["message"]

    created = await ba.ok("post", "/api/mapping/profiles", json={"name": "J09 canvas profile", "definition": defn, "sample_file_id": sn["sample_file_id"],
                                                                 "bank_wide": True, "canvas": graph})
    pid, v1 = created["id"], created["version_id"]
    stored = await ba.ok("get", f"/api/mapping/profiles/{pid}/versions/{v1}/canvas")
    assert stored["stored"] and any(n["id"] == "lk" for n in stored["canvas"]["nodes"]), "the canvas layout is kept with the version"

    # test run on the sample: every payment type comes through
    tr = await ba.ok("post", f"/api/mapping/profiles/{pid}/test", json={})
    run = await ba.ok("get", f"/api/mapping/runs/{tr['run_id']}")
    assert run["stats"]["records_out"] == 8, run["stats"]

    # publish needs a second person
    pub = await ba.ok("post", f"/api/mapping/profiles/{pid}/publish", json={"change_note": "Built on the canvas"})
    assert pub["status"] == "pending_approval"
    r = await ba.post(f"/api/approvals/{pub['request_id']}/decide", json={"decision": "approve"})
    assert r.status_code in (403, 409)
    await ba2.ok("post", f"/api/approvals/{pub['request_id']}/decide", json={"decision": "approve"})
    assert (await ba.ok("get", f"/api/mapping/profiles/{pid}"))["status"] == "published"

    # edit on the canvas: pay from payroll instead
    g2 = stored["canvas"]
    const = next(n for n in g2["nodes"] if n["type"] == "constant" and n["data"]["value"] == "Operating")
    const["data"]["value"] = "Payroll"
    comp2 = await ba.ok("post", "/api/mapping/canvas/compile", json={"canvas": g2, "base": defn})
    assert comp2["ok"], comp2["errors"]
    upd = await ba.ok("put", f"/api/mapping/profiles/{pid}", json={"definition": comp2["definition"], "canvas": g2, "change_note": "Pay from payroll"})
    assert upd["version_no"] == 2
    d = await ba.ok("get", f"/api/mapping/profiles/{pid}/diff?a={v1}&b={upd['version_id']}")
    ch = next(c for c in d["changes"] if c["field"] == "debtor_account_ref")
    assert "Operating" in ch["before"] and "Payroll" in ch["after"]

    # table view and canvas stay in sync: the form's definition decompiles to a canvas that compiles back to the same rules
    p = await ba.ok("get", f"/api/mapping/profiles/{pid}")
    draft = next(v for v in p["versions"] if v["id"] == upd["version_id"])
    g3 = await ba.ok("post", "/api/mapping/canvas/decompile", json={"definition": draft["definition"], "columns": headers})
    back = await ba.ok("post", "/api/mapping/canvas/compile", json={"canvas": g3, "base": draft["definition"]})
    assert back["ok"]
    assert _norm(back["definition"]["field_mappings"]) == _norm(draft["definition"]["field_mappings"])
    assert back["definition"]["grouping"] == draft["definition"]["grouping"]
