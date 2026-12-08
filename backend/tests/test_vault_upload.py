"""File vault: people can add their own files; unsafe or oversized ones are refused."""
from __future__ import annotations

import io


async def test_upload_to_the_vault_and_download_it_again(app, as_user):
    me = await as_user("acme.maker")
    r = await me.ok("post", "/api/settings/vault", files={"file": ("my_notes.txt", io.BytesIO(b"a private note\n"), "text/plain")})
    assert r["name"] == "my_notes.txt" and r["size"] == 15
    listing = await me.ok("get", "/api/settings/vault")
    assert "my_notes.txt" in [f["name"] for f in listing["files"]] and listing["used"] >= 15
    got = await me.get(f"/api/settings/vault/{r['id']}")
    assert got.status_code == 200 and got.content == b"a private note\n"
    # it is private to the person who added it
    other = await as_user("acme.approver")
    assert (await other.get(f"/api/settings/vault/{r['id']}")).status_code == 404


async def test_vault_refuses_programs_empty_files_and_viruses(app, as_user):
    from app.platform.storage import EICAR
    me = await as_user("acme.maker")
    assert (await me.post("/api/settings/vault", files={"file": ("setup.exe", io.BytesIO(b"MZ"), "application/octet-stream")})).status_code == 422
    assert (await me.post("/api/settings/vault", files={"file": ("empty.txt", io.BytesIO(b""), "text/plain")})).status_code == 422
    bad = await me.post("/api/settings/vault", files={"file": ("test.txt", io.BytesIO(EICAR), "text/plain")})
    assert bad.status_code == 422 and "blocked" in bad.text


def test_journey_of_an_unsubmitted_file_shows_the_road_ahead():
    from types import SimpleNamespace
    from app.modules.payables.service import journey
    pf = SimpleNamespace(file_name="payments.csv", status="review")
    j = journey(pf, [], [], [], {}, {})
    assert len(j["nodes"]) > 1 and j["nodes"][0]["label"] == "payments.csv"
    assert all(n["status"] == "pending" for n in j["nodes"][1:]) and len(j["edges"]) == len(j["nodes"]) - 1
