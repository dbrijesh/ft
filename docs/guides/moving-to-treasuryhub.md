---
title: Moving to TreasuryHub
audience: client
summary: For customers. How your company moves its payment files from the old platform to TreasuryHub, step by step, and how to use the agent, the SDKs and the self-test.
---

# Moving to TreasuryHub

This guide is for companies moving from the bank's old file platform to TreasuryHub. Your files, filenames and folders stay the
same. Your bank does most of the work. Your part is to connect a computer that sends files, test with real files, and run both
platforms side by side until the results match.

You will find everything in **Payments & Payables → Moving to TreasuryHub**.

## Who does what

| Person | Role in TreasuryHub | What they do |
|---|---|---|
| Company administrator | Company administrator | Creates the API client (credentials) and watches progress |
| IT team | Client IT integrator | Installs the agent or SDK, builds the configuration, runs tests |
| Accounts payable team | Payment maker and approver | Carries on as today; checks acknowledgements after the switch |
| Bank implementation specialist | (bank) | Imports your old mapping, compares results, fixes differences, plans the switch |

## The journey

The page shows seven steps. The one you are on is highlighted and each finished step gets a tick.

1. Get your API credentials
2. Install the agent or an SDK
3. Test a sample file
4. Run side by side
5. Reach parity
6. Switch over
7. Retire the old connection

### Step 1. Get your API credentials

Done by the company administrator.

1. Go to **My Settings → API clients and devices**.
2. Choose **New API client**. Give it a name such as *ERP agent* and select the file upload and acknowledgement scopes.
3. Copy the secret when it is shown. It is shown once. Hand it to your IT team in person or through your password manager.
4. A second administrator may need to approve the client, depending on your company's rules.

Never email the secret, and never put it inside a configuration file. It lives in its own file, `secret.txt`, on the computer that
sends files.

### Step 2. Install the agent or an SDK

Done by the IT team. In **1. Download** on the Moving page, pick the package that fits how you send files today.

| Today you… | Download | Why |
|---|---|---|
| Drop files into a folder that the old platform picks up | **TreasuryHub agent** | It watches the same folder; nothing changes in your ERP |
| Upload files from your own code | **Python SDK** or **TypeScript SDK** | Upload, track status and read acknowledgements from code |
| Run scheduled scripts | **Command line tool (thub)** | One command per file, with exit codes for your scheduler |
| Have staff upload files by hand on your intranet | **Upload widget** | A drop zone for your own intranet page |
| Connect by SFTP | Nothing to install | Change the host name to the one shown under *What changes for you*. Your key and folders stay the same |

Every package is a zip file with an `INSTALL.txt`.

#### Installing the agent

1. Install Python 3.10 or later on the computer that runs your ERP export (Windows or Linux).
2. Unzip `treasuryhub-agent.zip` and, in that folder, run:

   ```
   pip install ./python ./agent
   ```

3. Build the configuration on the Moving page (step 2 below) and save it as `agent.yaml` in the same folder.
4. Put the API client secret, and nothing else, in `secret.txt` next to `agent.yaml`.
5. Try one pass:

   ```
   treasuryhub-agent --config agent.yaml --once
   ```

6. Run it permanently: on Windows with Task Scheduler (*At startup*) or NSSM; on Linux with a systemd unit whose `ExecStart` is
   `treasuryhub-agent --config /etc/treasuryhub/agent.yaml`.

Within a minute the computer appears under **Your connections** on the Moving page, with its version and mode.

#### Building the agent configuration

In **2. Build the agent configuration** on the Moving page:

| Field | What to enter |
|---|---|
| Computer name | A name your bank will recognise, for example *ACME-ERP-01* |
| Mode | **Dual send** to start with (see below) |
| Folder your ERP writes payment files to | The export folder used today |
| File name pattern | For example `AP_*.csv`; only matching files are sent |
| Folder your current platform picks files up from | Where the old platform reads files today (dual send only) |
| Folder for acknowledgements | Where TreasuryHub's acknowledgements should land |
| Let the bank change the mode on switch-over day | Leave ticked so the switch needs nobody on site |

Choose **Build agent.yaml**, then **Save agent.yaml**. The file already has your API client ID and the TreasuryHub address.

The three modes:

| Mode | Where each file goes | When |
|---|---|---|
| `dual_send` | To the old platform as usual, and to TreasuryHub in shadow | From the start until switch-over |
| `shadow_only` | Only to TreasuryHub in shadow | For testing on a copy of the folder |
| `direct` | Only to TreasuryHub | From the switch-over date |

*In shadow* means TreasuryHub reads, maps and checks the file and builds the processor files, but sends nothing. Your payments still
go through the old platform.

#### Using the Python SDK

```python
from treasuryhub_sdk import TreasuryHub

client = TreasuryHub("https://th.example.test", "th_your_client_id", open("secret.txt").read().strip())
upload = client.files.upload("AP_20261204.csv", expected_count=412, expected_total="1250000.00")
upload.wait(until="validated")                         # raises if rows were rejected
client.payments.status(end_to_end_id="INV-2291")       # where is this payment now
for ack in client.acks.list():                         # acknowledgements from processors
    print(ack)
client.mapping.test(profile="ap-export", file="sample.csv")   # dry run of a mapping
```

Uploads retry safely: each carries an idempotency key, so a retry never creates a second file. Add `pgp=True` to encrypt the file
to the bank's key.

#### Using the command line tool

```
pip install ./python ./cli
thub login --base-url https://th.example.test --client-id th_xxx --secret-file secret.txt
thub send AP_20261204.csv --wait          # exit code 2 if rows were rejected or control totals do not match
thub status PMT-000123
thub acks pull --to ./acks --naming "{processor}_{filename}"
thub map test --profile ap-export --file sample.csv
```

### Step 3. Test a sample file

In **3. Test a file**, choose a real file your ERP produced. TreasuryHub reads and checks it exactly as it will after the switch,
and sends nothing. You see how many records it read and any rows it could not use, with the reason.

No file to hand? **Get an example** downloads a synthetic file in your old layout.

If rows are rejected, look at the reason first. *Missing column* usually means the export has changed. *Invalid routing number*
usually means the data itself is wrong. Tell your bank about anything you do not understand.

### Step 4. Run side by side

Start the agent in `dual_send` mode. From now on, each file your ERP writes:

- goes to the old platform exactly as before, so your payments are not affected;
- goes to TreasuryHub in shadow, and the bank compares TreasuryHub's output with the old platform's output for the same file.

**Side-by-side results** on the Moving page shows how many files in a row matched. Usually 10 matching files in a row are needed.

### Step 5. Reach parity

Your bank looks at every difference. **Differences your bank is working on** lists them, for example *Payee name: & written as
AND*. Most are fixed by the bank in the mapping. Some are differences you agree to accept, such as a different file creation time.
You do not need to do anything unless the bank asks you about a difference.

When enough files in a row match, the stepper moves to *Parity reached*.

### Step 6. Switch over

Your bank agrees the date with you, and two people at the bank approve the switch. On the day:

- If you left *Let the bank change the mode* ticked, the agent changes itself to `direct` mode at its next check-in. You will see
  the new mode under **Your connections**.
- If not, change `mode: direct` in `agent.yaml`, remove the `legacy` section, and restart the agent.

From then on, check **Payments & Payables → Payment files** for each file's journey, and **Acknowledgements** for what each
processor accepted. If something goes wrong the bank can switch you back to the old platform straight away (rollback). Your
files are not lost: the agent keeps sending to whichever platform is live.

### Step 7. Retire the old connection

After a quiet period with no problems, the bank closes your old platform. Remove the old pickup folder from `agent.yaml` and
delete any scripts that copied files to it.

## Questions people ask

**Do our file layouts have to change?** No. The bank maps your current layout. If you later want to change it, your IT team can
edit the mapping on the visual canvas (Mapping profiles → your profile → Canvas). Changes are published only after someone
else approves them.

**Can we keep using SFTP?** Yes. Change the host name; your key and folders stay the same.

**What happens if the agent is offline?** Files wait in the folder and are sent when it is back. Nothing is lost or sent twice.

**Who can see our files?** People at your company with the right roles, and the bank staff who support you. Every action is
recorded in the audit log.

## Try the agent with the sample files

The agent is a small program on your own computer that watches a folder; there is no agents folder inside the website. Create a working folder with `watch`, `legacy_drop` and `acks` inside it, download the agent package from card 1, create an API client (My Settings, Devices and access) with the scopes `ip.file.upload`, `ip.file.view`, `ip.ack.view` and `settings.sdk.manage`, put its secret alone in `secret.txt`, set `mode: shadow_only` in `agent.yaml`, run `pip install ./python ./agent`, copy the sample `AP_*.csv` files into `watch`, and run `treasuryhub-agent --config agent.yaml --once`. The full steps are in `samples/quickstart/README.md`.
