# Quickstart sample files

Small, made-up files that work with the demo data, so you can try each screen in a minute. Nothing here is real: names, accounts and amounts are invented.

**Sign in as `acme.super`.** It sees every customer screen. (Locally the password is `Password1!`; on the Azure demo use the password you were given.)

## Before you start: payment dates

Payments need a **business day in the future**. The files were made for **9 December 2026**. If that date has passed, make fresh ones:

```
cd samples/quickstart
python make_samples.py
```

This rewrites every file with the next business day. Run it again whenever you like.

---

## 1. Send a payment file

**Files:** `1_send_payment_file/payments_mixed.csv` and `payments_with_mistakes.csv`

**Where:** Payments & Transfers, **Send a payment file**

1. Choose the profile **Integrated payables (CSV)**.
2. Drag `payments_mixed.csv` onto the page, or choose it.
3. Wait a moment. You should see **6 payments accepted**: two ACH, one check, one wire and two card payments.
4. Review the result, then submit it. A second person (for example `acme.approver`) approves it under **Approvals**.
5. Follow it in **Payment activity** and **Payment files**.

To see how problems are shown, send `payments_with_mistakes.csv` the same way. It has **3 payments: 1 is accepted and 2 are rejected**, one for a routing number that does not exist and one for an amount that is not a number. Each rejection names the row and the reason.

> Sending the same file twice triggers the duplicate warning. Run `make_samples.py` to get a new copy.

---

## 2. Easy switch

**File:** `2_easy_switch/my_payments_today.csv` (5 payments in an older system's layout: PayeeName, BankRouting, BankAcct, AmountUSD, PayDate, VendorNo, AcctType)

**Where:** Payments & Transfers, **Easy switch**

1. **Step 1:** pick "Our accounting or payables system creates a file".
2. **Step 2:** choose `my_payments_today.csv`.
3. **Step 3:** you should see all five needed details matched, for example *Who gets paid* is `PayeeName` and *Amount* is `AmountUSD`. Press **This looks right, tell my bank**.
4. **Step 4:** press **Practise with the file I showed**. Expect **Read 5, Ready to send 5, Need a fix 0**. Nothing is sent.
5. **Step 5:** press **I am ready**. The bank sees it on the customer's move in the Migration cockpit.

---

## 3. Moving to TreasuryHub (technical route)

**Files:** `3_moving_to_treasuryhub/`

**Where:** Payments & Transfers, **Moving to TreasuryHub**

- **Self-test:** in the card **3. Test a file**, press **Choose a file** and pick `self_test_file.csv`. Expect **5 records read**, and a note that nothing was sent.
- **Agent watch folder:** `agent_watch_folder/` holds two files named like a nightly export (`AP_20261209.csv`, `AP_20261210.csv`). Point the TreasuryHub agent at this folder (see the agent.yaml builder on the page) and copy the files in one at a time. Each one is sent as a shadow run.
- **Side by side:** `compare_side_by_side/` holds one file and the NACHA output the old platform produced from it (`AP_20261103.csv` and `.legacy.ach`). Bank staff add both to the customer's case in the **Migration cockpit** to see the field-by-field comparison.

---

## 4. Secure file transfer, lookup tables and mapping

**Files:** `4_secure_file_transfer/`

**Send a file.** Secure File Transfer, **Send files**. Choose the mailbox **General Documents**, then add `welcome_note.txt` and `vendor_list.csv` together. Each should show **passed**. Then open **Transfer history** to see them, and **Received files** for what comes back.

**Lookup table.** Secure File Transfer, **Lookup tables**, **New table**. Name it `method_codes`, press **Import from CSV**, choose `method_codes_lookup.csv`, check the five rows (ACH, CHK, WIRE, VISA, BORA) and save. Mapping profiles can now translate these codes with `lookup('method_codes', ...)`.

**Mapping practice.** Secure File Transfer, **Mapping profiles**, press **New profile** and load `payments_for_mapping.csv` as the sample. You will see its four columns (Payee, Amount, Date, Method) on the canvas, ready to connect to payment fields.

---

## 5. File vault

**File:** `5_file_vault/my_notes.txt`

**Where:** My Settings, **File vault**, **Upload a file**

Choose `my_notes.txt`. It appears in the list, and you can download or delete it. Only you can see your vault. Programs such as `.exe` and files with viruses are refused, files can be up to 25 MB, and your vault holds up to 200 MB.

---

## If something does not match

- "Not a business day" or a date error: run `python make_samples.py` for fresh dates.
- "Possible duplicate": the same file was sent in the last 30 days. Make a fresh copy with the script.
- Easy switch or Moving says your company is not moving: sign in as `acme.super`. Acme has a demo move in progress.
