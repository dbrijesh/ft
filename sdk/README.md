# TreasuryHub SDKs and tools

| Folder | What it is | Install |
|---|---|---|
| `python/` | Python SDK `treasuryhub-sdk` | `pip install ./python` |
| `cli/` | `thub` command line tool (uses the Python SDK) | `pip install ./python ./cli` |
| `agent/` | Folder-watching agent, modes `direct`, `dual_send`, `shadow_only` | `pip install ./python ./agent` |
| `typescript/` | TypeScript SDK `@treasuryhub/sdk` | `npm install && npm run build` |
| `widget/` | `<treasuryhub-upload>` web component | copy `treasuryhub-upload.js` |

All of them use OAuth client credentials. Create a client in TreasuryHub under Settings, API clients, with the scopes
`ip.file.upload`, `ip.file.view`, `ip.ack.view`, plus `mapping.profile.view` and `mapping.profile.edit` for mapping as
code, and `settings.sdk.manage` for the agent heartbeat.

## Python

```python
from treasuryhub_sdk import TreasuryHub
client = TreasuryHub("https://th.example.test", client_id, client_secret)
upload = client.files.upload("AP_20261204.csv", pgp=True, expected_count=412, expected_total="1250000.00")
upload.wait(until="validated")
client.payments.status(end_to_end_id="INV-2291")
client.mapping.test(profile="ap-export", file="sample.csv")
```

Writes carry an `Idempotency-Key` that stays the same across retries. Plain uploads send a SHA-512 checksum that the bank
verifies. With `pgp=True` the file is encrypted to the bank's published key, and the bank verifies the checksum after
decrypting it. `verify_webhook(body, header, secret)` checks acknowledgement webhooks.

## thub

```
thub login --base-url https://th.example.test --client-id th_xxx --secret-file secret.txt
thub send AP_20261204.csv --pgp --wait          # exit code 2 when rows were rejected or control totals break
thub status PMT-000123
thub acks pull --to ./acks --naming "{processor}_{filename}"
thub map pull ap-export --out ap-export.yaml
thub map push ap-export.yaml                    # arrives as a draft; publishing still needs approval
```

## Agent

See `agent/agent.example.yaml`. Build a single executable with
`pyinstaller --onefile -n treasuryhub-agent agent/treasuryhub_agent/agent.py`.
The agent sends a heartbeat with its version and mode. When the customer sets `remote_config_allowed: true`, the
migration cockpit can switch the mode, for example to `direct` at cutover or back to `dual_send` on rollback.

## Widget

See `widget/example.html`. The page's backend issues a short-lived token (see `widget/token_endpoint_example.py`), so
the client secret never reaches the browser. Add the page's origin to the bank's allowed origins (`FRONTEND_ORIGIN`,
comma-separated) so the browser can call the API.
