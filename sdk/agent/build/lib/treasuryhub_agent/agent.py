"""TreasuryHub agent (spec 12.3): watches folders the customer's ERP already writes to and sends the files.

Modes
  direct       send to TreasuryHub only
  dual_send    send to the legacy endpoint (a folder or SFTP drop the old process reads) and a shadow copy to TreasuryHub
  shadow_only  copy to TreasuryHub for comparison; the customer's existing process does the legacy send

Behaviour
  - waits until a file stops growing before sending it
  - PGP-encrypts with the bank's published key when `pgp: true`; keeps the original filename
  - moves sent files to sent/ and failures to error/ with a .reason.txt beside them
  - pulls acknowledgements into a folder using the customer's naming convention
  - heartbeats version and mode to TreasuryHub; applies a mode pushed by the bank when remote config is allowed

Config is one YAML file, for example:

    base_url: https://th.example.test
    client_id: cli_acme_erp
    secret_file: C:/treasuryhub/secret.txt
    host_label: ACME-ERP-01
    mode: dual_send
    remote_config_allowed: true
    pgp: true
    watch:
      - folder: C:/erp/out/ach
        pattern: "AP_*.csv"
    legacy:
      folder: //legacy-gw/drop/acme        # dual_send only
    acks:
      to: C:/erp/in/acks
      naming: "{processor}_{filename}"
    interval_seconds: 10

Run:  treasuryhub-agent --config agent.yaml [--once]
Package:  pyinstaller --onefile -n treasuryhub-agent treasuryhub_agent/agent.py
"""
from __future__ import annotations

import argparse
import fnmatch
import logging
import shutil
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from treasuryhub_sdk import TreasuryHub, TreasuryHubError

VERSION = "1.0.0"
MODES = ("direct", "dual_send", "shadow_only")
log = logging.getLogger("treasuryhub-agent")


@dataclass
class Config:
    base_url: str
    client_id: str
    secret_file: str
    host_label: str = field(default_factory=socket.gethostname)
    mode: str = "direct"
    remote_config_allowed: bool = False
    pgp: bool = False
    watch: list[dict] = field(default_factory=list)
    legacy: dict = field(default_factory=dict)
    acks: dict = field(default_factory=dict)
    interval_seconds: float = 10
    settle_seconds: float = 2
    path: Path | None = None

    @classmethod
    def load(cls, path: str | Path) -> "Config":
        p = Path(path)
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        cfg = cls(**{k: v for k, v in raw.items() if k in cls.__dataclass_fields__ and k != "path"}, path=p)
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)}")
        if self.mode == "dual_send" and not self.legacy.get("folder"):
            raise ValueError("dual_send needs legacy.folder: where the legacy process picks files up")
        if not self.watch:
            raise ValueError("watch needs at least one folder")

    def save_mode(self, mode: str) -> None:
        """Persist a remotely pushed mode so a restart keeps it."""
        self.mode = mode
        if self.path:
            raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
            raw["mode"] = mode
            self.path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")


class Agent:
    def __init__(self, cfg: Config, client: TreasuryHub | None = None):
        self.cfg = cfg
        self.client = client or TreasuryHub(cfg.base_url, cfg.client_id, Path(cfg.secret_file).read_text().strip(),
                                            user_agent=f"treasuryhub-agent/{VERSION}")
        self.files_sent = 0
        self._sizes: dict[Path, tuple[int, float]] = {}

    # ------------------------------------------------------------ discovery
    def ready_files(self) -> list[Path]:
        """Files that have stopped changing for settle_seconds."""
        now = time.time()
        out = []
        for w in self.cfg.watch:
            folder = Path(w["folder"])
            if not folder.exists():
                continue
            for f in sorted(folder.iterdir()):
                if not f.is_file() or not fnmatch.fnmatch(f.name, w.get("pattern", "*")) or f.name.endswith((".tmp", ".part", ".reason.txt")):
                    continue
                size = f.stat().st_size
                prev = self._sizes.get(f)
                if prev is None or prev[0] != size:
                    self._sizes[f] = (size, now)
                    if self.cfg.settle_seconds > 0:
                        continue
                elif now - prev[1] < self.cfg.settle_seconds:
                    continue
                out.append(f)
        return out

    # ------------------------------------------------------------ sending
    def send(self, f: Path) -> bool:
        mode = self.cfg.mode
        try:
            if mode == "direct":
                up = self.client.files.upload(f, pgp=self.cfg.pgp)
                if up.outcome != "accepted":
                    raise TreasuryHubError(422, up.outcome, up.message or "Refused")
            else:
                if mode == "dual_send":
                    dest = Path(self.cfg.legacy["folder"])
                    dest.mkdir(parents=True, exist_ok=True)
                    tmp = dest / (f.name + ".part")
                    shutil.copy2(f, tmp)
                    tmp.replace(dest / f.name)  # atomic rename so the legacy pickup never sees half a file
                self.client.files.shadow(f, source="agent")
        except Exception as e:  # noqa: BLE001
            self._move(f, "error", reason=str(e))
            log.error("failed %s: %s", f.name, e)
            return False
        self._move(f, "sent")
        self.files_sent += 1
        log.info("sent %s (%s)", f.name, mode)
        return True

    def _move(self, f: Path, sub: str, reason: str | None = None) -> None:
        dest = f.parent / sub
        dest.mkdir(exist_ok=True)
        target = dest / f.name
        if target.exists():
            target = dest / f"{f.stem}.{int(time.time())}{f.suffix}"
        shutil.move(str(f), target)
        if reason:
            (dest / (target.name + ".reason.txt")).write_text(reason, encoding="utf-8")
        self._sizes.pop(f, None)

    # ------------------------------------------------------------ acks and heartbeat
    def pull_acks(self) -> int:
        if not self.cfg.acks.get("to"):
            return 0
        return len(self.client.files.download_new(to=self.cfg.acks["to"], naming=self.cfg.acks.get("naming")))

    def heartbeat(self) -> dict:
        r = self.client.agent.heartbeat(sdk_kind="agent", version=VERSION, host_label=self.cfg.host_label, mode=self.cfg.mode,
                                        remote_config_allowed=self.cfg.remote_config_allowed,
                                        folders={"watch": [w["folder"] for w in self.cfg.watch], "legacy": self.cfg.legacy.get("folder"),
                                                 "acks": self.cfg.acks.get("to")}, files_sent=self.files_sent)
        desired = r.get("desired_mode")
        if desired and desired != self.cfg.mode:
            if not self.cfg.remote_config_allowed:
                log.warning("bank asked for mode %s but remote config is not allowed here", desired)
            elif desired == "dual_send" and not self.cfg.legacy.get("folder"):
                log.warning("bank asked for dual_send but no legacy folder is configured")
            else:
                log.info("mode changed by the bank: %s -> %s", self.cfg.mode, desired)
                self.cfg.save_mode(desired)
                self.heartbeat()  # report the new mode straight away
        return r

    def tick(self) -> dict:
        sent = sum(1 for f in self.ready_files() if self.send(f))
        acks = self.pull_acks()
        self.heartbeat()
        return {"sent": sent, "acks": acks, "mode": self.cfg.mode}

    def run(self) -> None:
        log.info("TreasuryHub agent %s on %s in %s mode", VERSION, self.cfg.host_label, self.cfg.mode)
        while True:
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - keep watching; the next tick retries
                log.error("tick failed: %s", e)
            time.sleep(self.cfg.interval_seconds)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="treasuryhub-agent")
    p.add_argument("--config", required=True)
    p.add_argument("--once", action="store_true", help="one pass, then exit")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    agent = Agent(Config.load(a.config))
    if a.once:
        agent.cfg.settle_seconds = 0
        print(agent.tick())
    else:
        agent.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
