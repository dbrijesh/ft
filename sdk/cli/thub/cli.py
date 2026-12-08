"""thub: TreasuryHub on the command line (spec 12.2), for scripts and schedulers on customer servers.

    thub login --base-url https://th.example.test --client-id ... --secret-file secret.txt
    thub send AP_20261204.csv --mailbox integrated-payables --pgp [--expected-count 412 --expected-total 1250000.00] [--wait]
    thub status <payment_file_id | payment reference | end-to-end id>
    thub acks pull --to ./acks [--naming "{processor}_{filename}"]
    thub map test --profile ap-export --file sample.csv
    thub map pull ap-export --as yaml        # mapping as code
    thub map push ap-export.yaml             # creates a draft version for approval

Credentials are kept in ~/.thub/config.json (the secret file path, not the secret). Exit codes: 0 ok, 1 error, 2 file has problems.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from treasuryhub_sdk import TreasuryHub, TreasuryHubError

CONFIG = Path(os.environ.get("THUB_CONFIG", Path.home() / ".thub" / "config.json"))


def _load() -> dict:
    if not CONFIG.exists():
        sys.exit("Not signed in. Run: thub login --base-url URL --client-id ID --secret-file PATH")
    return json.loads(CONFIG.read_text())


def client(cfg: dict | None = None) -> TreasuryHub:
    cfg = cfg or _load()
    secret = os.environ.get("THUB_CLIENT_SECRET") or Path(cfg["secret_file"]).read_text().strip()
    return TreasuryHub(cfg["base_url"], cfg["client_id"], secret)


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, default=str))


def cmd_login(a) -> int:
    cfg = {"base_url": a.base_url, "client_id": a.client_id, "secret_file": str(Path(a.secret_file).resolve())}
    with client(cfg) as c:
        c._auth()  # proves the credentials
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, indent=2))
    print(f"Signed in to {a.base_url} as {a.client_id}.")
    return 0


def cmd_send(a) -> int:
    with client() as c:
        up = c.files.upload(a.file, mailbox=a.mailbox, pgp=a.pgp, expected_count=a.expected_count, expected_total=a.expected_total)
        if up.outcome != "accepted":
            print(f"Refused: {up.message}", file=sys.stderr)
            return 1
        print(f"Sent {Path(a.file).name}. File id {up.payment_file_id}.")
        if a.wait:
            st = up.wait(until="validated", timeout=a.timeout)
            _print(st)
            return 2 if st.get("rejected_count") or st.get("control_breaks") else 0
    return 0


def cmd_status(a) -> int:
    with client() as c:
        ref = a.reference
        try:
            if len(ref) == 36 and ref.count("-") == 4:
                _print(c.request("GET", f"/api/sdk/files/{ref}"))
            else:
                try:
                    _print(c.payments.status(reference=ref))
                except TreasuryHubError:
                    _print(c.payments.status(end_to_end_id=ref))
        except TreasuryHubError as e:
            print(e.message, file=sys.stderr)
            return 1
    return 0


def cmd_acks_pull(a) -> int:
    with client() as c:
        saved = c.files.download_new(to=a.to, naming=a.naming)
    for p in saved:
        print(p)
    print(f"{len(saved)} acknowledgement file(s) saved.")
    return 0


def cmd_map_test(a) -> int:
    with client() as c:
        r = c.mapping.test(profile=a.profile, file=a.file)
    _print({k: r.get(k) for k in ("ok", "profile", "version", "rows", "accepted", "rejected", "fatal")})
    for i in r.get("issues", [])[:50]:
        print(f"  row {i['row']}: {i['severity']}: {i['message']}")
    return 0 if r.get("ok") else 2


def cmd_map_pull(a) -> int:
    with client() as c:
        text = c.mapping.pull(a.profile)
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
        print(f"Saved {a.out}")
    else:
        print(text)
    return 0


def cmd_map_push(a) -> int:
    with client() as c:
        r = c.mapping.push(a.file)
    print(r["message"])
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="thub", description="TreasuryHub command line tool")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("login")
    s.add_argument("--base-url", required=True)
    s.add_argument("--client-id", required=True)
    s.add_argument("--secret-file", required=True)
    s.set_defaults(fn=cmd_login)
    s = sub.add_parser("send")
    s.add_argument("file")
    s.add_argument("--mailbox", default="integrated-payables")
    s.add_argument("--pgp", action="store_true")
    s.add_argument("--expected-count", type=int)
    s.add_argument("--expected-total")
    s.add_argument("--wait", action="store_true")
    s.add_argument("--timeout", type=float, default=300)
    s.set_defaults(fn=cmd_send)
    s = sub.add_parser("status")
    s.add_argument("reference")
    s.set_defaults(fn=cmd_status)
    acks = sub.add_parser("acks").add_subparsers(dest="sub", required=True)
    s = acks.add_parser("pull")
    s.add_argument("--to", default="./acks")
    s.add_argument("--naming")
    s.set_defaults(fn=cmd_acks_pull)
    mp = sub.add_parser("map").add_subparsers(dest="sub", required=True)
    s = mp.add_parser("test")
    s.add_argument("--profile", required=True)
    s.add_argument("--file", required=True)
    s.set_defaults(fn=cmd_map_test)
    s = mp.add_parser("pull")
    s.add_argument("profile")
    s.add_argument("--as", dest="fmt", default="yaml", choices=["yaml"])
    s.add_argument("--out")
    s.set_defaults(fn=cmd_map_pull)
    s = mp.add_parser("push")
    s.add_argument("file")
    s.set_defaults(fn=cmd_map_push)
    return p


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    try:
        return a.fn(a)
    except TreasuryHubError as e:
        print(f"Error: {e.message}", file=sys.stderr)
        for f in e.field_errors:
            print(f"  {f.get('field')}: {f.get('message')}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
