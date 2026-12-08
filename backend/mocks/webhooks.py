"""In-process receiver for mock:// webhook URLs (transport tests and customer acknowledgement pushes)."""
from __future__ import annotations

import json
from datetime import datetime

from mocks import base


def receive(url: str, filename: str, data: bytes, meta: dict) -> int:
    if "fail" in url:
        return 503
    d = base.data_dir("mocks", "webhooks", url.removeprefix("mock://").replace("/", "_") or "default")
    (d / filename).write_bytes(data)
    (d / (filename + ".meta.json")).write_text(json.dumps({**meta, "received_at": datetime.now().isoformat()}, default=str))
    return 200
