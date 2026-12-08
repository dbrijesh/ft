"""Easy switch: a non-technical customer shows a file, reads what was understood, practises, and tells the bank. Nothing is sent."""
from __future__ import annotations


async def _acme_case(as_user, samples_dir):
    impl = await as_user("impl1")
    comps = await impl.ok("get", "/api/bank/companies", params={"q": "ACME", "page_size": 10})
    acme = comps["items"][0]
    cases = await impl.ok("get", "/api/transition/cases")
    mine = [c for c in cases["items"] if c["company_id"] == acme["id"] and c["stage"] != "legacy_decommissioned"]
    if mine:
        return impl, mine[0]["id"]
    case = await impl.ok("post", "/api/transition/cases", json={"company_id": acme["id"], "legacy_customer_ref": "LGCY-EASY", "wave": "Wave 1"})
    lp = samples_dir / "legacy_pairs"
    first = sorted(lp.glob("AP_*.csv"))[0]
    out = first.with_name(first.stem + ".legacy.ach")
    await impl.ok("post", f"/api/transition/cases/{case['id']}/pairs", files={"input_file": (first.name, first.read_bytes()), "output_file": (out.name, out.read_bytes())})
    await impl.ok("post", f"/api/transition/cases/{case['id']}/infer", json={"save": True})
    return impl, case["id"]


async def test_easy_switch_journey(app, as_user, samples_dir):
    impl, cid = await _acme_case(as_user, samples_dir)
    me = await as_user("acme.files")
    st = await me.ok("get", "/api/switch")
    assert st["in_transition"] and [s["key"] for s in st["steps"]] == ["how", "file", "check", "practice", "ready"] and not any(s["done"] for s in st["steps"][:2])
    assert (await me.ok("put", "/api/switch/how", json={"choice": "erp_file"})) == {"ok": True}
    assert (await me.put("/api/switch/how", json={"choice": "nonsense"})).status_code == 422

    # show a file we send today: plain-language reading, no installs
    legacy = sorted((samples_dir / "legacy_pairs").glob("AP_*.csv"))[0]
    seen = await me.ok("post", "/api/switch/read-file", files={"file": (legacy.name, legacy.read_bytes() + b"\n", "text/csv")})
    labels = {f["label"]: f for f in seen["fields"]}
    assert seen["rows"] > 0 and labels["Amount"]["column"] and labels["Who gets paid"]["column"] and seen["explanation"]
    assert labels["Amount"]["confidence"] in ("Sure", "Probably", "Please check")
    junk = await me.post("/api/switch/read-file", files={"file": ("empty.csv", b"", "text/csv")})
    assert junk.status_code == 422

    # confirm the columns: it is a note to the bank, it does not change the mapping
    ok = await me.ok("post", "/api/switch/confirm-columns", json={"choices": {f["field"]: f["column"] for f in seen["fields"]}, "note": "Amount column is gross"})
    assert ok["ok"] and isinstance(ok["missing"], list)

    # practice run: nothing is sent
    pr = await me.ok("post", "/api/switch/practice")
    assert pr["nothing_sent"] is True and pr["read"] is not None and pr["explanation"]
    st = await me.ok("get", "/api/switch")
    done = {s["key"]: s["done"] for s in st["steps"]}
    assert done["how"] and done["file"] and done["check"]
    assert st["practice_runs"], "the practice run is listed"

    # questions and 'ready' reach the bank and show on the bank's case
    q = await me.post("/api/switch/contact", json={"kind": "question", "message": ""})
    assert q.status_code == 422
    await me.ok("post", "/api/switch/contact", json={"kind": "question", "message": "Can we keep our file name?"})
    await me.ok("post", "/api/switch/contact", json={"kind": "ready", "message": "Ready after month end"})
    detail = await impl.ok("get", f"/api/transition/cases/{cid}")
    ck = detail["checklist"]
    assert ck["customer_ready"]["message"] == "Ready after month end" and ck["customer_questions"][-1]["message"].startswith("Can we keep")
    assert ck["how_we_send"] == "erp_file" and ck["customer_file"]["name"] == legacy.name


async def test_easy_switch_is_for_customers_who_are_moving(app, as_user):
    bank = await as_user("rm1")
    r = await bank.get("/api/switch")
    assert r.status_code == 403, "bank users use the transition workspace"
