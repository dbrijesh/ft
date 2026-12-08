"""Reopened profiles keep every sample column; customers can copy a bank-wide profile to edit it; migration profiles get a real sample."""
from __future__ import annotations

import io


async def test_reopened_profile_reads_its_sample_again(app, as_user, samples_dir):
    ba = await as_user("bankadmin1")
    data = (samples_dir / "ap_mixed_payables.csv").read_bytes() + b"\n"  # unique bytes, so later duplicate checks are not affected
    sn = await ba.ok("post", "/api/mapping/sniff", files={"file": ("ap_mixed_payables.csv", io.BytesIO(data), "text/csv")})
    again = await ba.ok("get", f"/api/mapping/samples/{sn['sample_file_id']}")
    assert again["headers"] == sn["headers"] and len(again["headers"]) == 15
    assert again["rows"][0]["values"]["Vendor Name"] == "Northwind Supply"
    r = await ba.get("/api/mapping/samples/does-not-exist")
    assert r.status_code == 404


async def test_customer_copies_a_bank_wide_profile(app, as_user):
    files = await as_user("acme.files")
    lst = await files.ok("get", "/api/mapping/profiles", params={"page_size": 50})
    bank = next(p for p in lst["items"] if p["name"] == "Integrated payables (CSV)")
    p = await files.ok("get", f"/api/mapping/profiles/{bank['id']}")
    assert p["bank_wide"] and p["can_edit"] is False
    cp = await files.ok("post", f"/api/mapping/profiles/{bank['id']}/copy", json={})
    mine = await files.ok("get", f"/api/mapping/profiles/{cp['id']}")
    assert mine["can_edit"] is True and not mine["bank_wide"] and mine["name"] == "Copy of Integrated payables (CSV)"
    src_v = next(v for v in p["versions"] if v["id"] == (p["current_version_id"] or p["draft_version_id"]))
    assert mine["versions"][0]["definition"]["field_mappings"] == src_v["definition"]["field_mappings"]
    assert mine["sample_file_id"] == p["sample_file_id"]


async def test_migration_profile_gets_a_sample_with_every_column(app, as_user, samples_dir):
    impl = await as_user("impl2")
    comps = await impl.ok("get", "/api/bank/companies", params={"page_size": 20})
    cases = await impl.ok("get", "/api/transition/cases")
    taken = {c["company_id"] for c in cases["items"] if c["stage"] != "legacy_decommissioned"}
    comp = next(c for c in comps["items"] if c["id"] not in taken)
    case = await impl.ok("post", "/api/transition/cases", json={"company_id": comp["id"], "legacy_customer_ref": "LGCY-SAMPLE", "wave": "Wave 9"})
    lp = samples_dir / "legacy_pairs"
    first = sorted(lp.glob("AP_*.csv"))[0]
    out = first.with_name(first.stem + ".legacy.ach")
    await impl.ok("post", f"/api/transition/cases/{case['id']}/pairs", files={"input_file": (first.name, first.read_bytes()), "output_file": (out.name, out.read_bytes())})
    await impl.ok("post", f"/api/transition/cases/{case['id']}/infer", json={"save": True})
    d = await impl.ok("get", f"/api/transition/cases/{case['id']}")
    prof = await impl.ok("get", f"/api/mapping/profiles/{d['profile']['id']}")
    assert prof["sample_file_id"], "the first example input becomes the sample"
    smp = await impl.ok("get", f"/api/mapping/samples/{prof['sample_file_id']}")
    assert "AcctType" in smp["headers"]


async def test_bank_user_sees_company_lookups_on_the_canvas(app, as_user, samples_dir):
    """Live values for a bank user use the lookup tables of the company that owns the sample file."""
    files, ba = await as_user("acme.files"), await as_user("bankadmin1")
    await files.ok("post", "/api/mapping/lookups", json={"name": "acme_only_codes", "rows": [{"key": "ACH", "value": "ach"}]})
    data = (samples_dir / "ap_mixed_payables.csv").read_bytes() + b"\n"  # unique bytes, so later duplicate checks are not affected
    sn = await files.ok("post", "/api/mapping/sniff", files={"file": ("ap_mixed_payables.csv", io.BytesIO(data), "text/csv")})
    base = {"source": sn["source"], "target": "canonical_payment", "field_mappings": [{"target": "payment_type", "const": "ach"}]}
    g = await ba.ok("post", "/api/mapping/canvas/decompile", json={"definition": base, "columns": sn["headers"]})
    g["nodes"].append({"id": "lk", "type": "lookup", "position": {"x": 0, "y": 0},
                       "data": {"fn": "lookup", "args": [{"literal": "'acme_only_codes'"}, {"literal": "'ACH'"}], "kwargs": {}}})
    lv = await ba.ok("post", "/api/mapping/canvas/live", json={"canvas": g, "base": base, "sample_file_id": sn["sample_file_id"]})
    assert lv["nodes"]["lk"].get("out") == "ach", lv["nodes"]["lk"]


async def test_copied_profile_with_conditional_checks_compiles_and_saves(app, as_user):
    """Validation conditions use output fields (payment_type == 'ach'); the canvas and the form must accept them."""
    files = await as_user("acme.files")
    lst = await files.ok("get", "/api/mapping/profiles", params={"page_size": 50})
    bank = next(p for p in lst["items"] if p["name"] == "Integrated payables (CSV)")
    cp = await files.ok("post", f"/api/mapping/profiles/{bank['id']}/copy", json={"name": "Acme payables, conditional checks"})
    p = await files.ok("get", f"/api/mapping/profiles/{cp['id']}")
    d = p["versions"][0]["definition"]
    assert any(v.get("when") and "payment_type" in v["when"] for v in d["validations"])
    g = await files.ok("post", "/api/mapping/canvas/decompile", json={"definition": d, "columns": d["fingerprint"]["required_headers"]})
    comp = await files.ok("post", "/api/mapping/canvas/compile", json={"canvas": g, "base": d})
    assert comp["ok"], comp["errors"]
    upd = await files.ok("put", f"/api/mapping/profiles/{cp['id']}", json={"definition": comp["definition"], "canvas": g, "change_note": "Edited on the canvas"})
    assert upd["version_no"] >= 1
    # a real unknown name is still caught
    bad = {**d, "validations": d["validations"] + [{"rule": "required", "field": "amount_minor", "when": "no_such_field == 1", "severity": "error"}]}
    r = await files.put(f"/api/mapping/profiles/{cp['id']}", json={"definition": bad, "change_note": "Bad condition"})
    assert r.status_code == 422 and "no_such_field" in r.text
