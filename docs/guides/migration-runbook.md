---
title: Migration runbook
audience: bank
summary: For bank implementation specialists. How to move one customer from the legacy platform to TreasuryHub with the migration cockpit, the visual mapping canvas and shadow runs.
---

# Migration runbook

For implementation specialists (sign in as `impl1` or `impl2` in the test environment). The customer's side of the same journey is
in the guide *Moving to TreasuryHub*.

Everything is in **System → Migration cockpit**.

## The stages

| Stage | It means | It moves on when |
|---|---|---|
| Discovered | The case exists | You add the first legacy artefact or example pair |
| Artefacts collected | You have the legacy profile and example files | A mapping is imported or inferred |
| Profiles built | A draft mapping profile exists | The customer's agent or SDK checks in |
| Connected | The customer can send files | The first shadow file arrives |
| Shadow running | Files are compared | The readiness rule is met (for example 10 files in a row) |
| Parity reached | Ready to switch | Two people approve the cutover |
| Cutover approved / Live | Files go to TreasuryHub for real | After a quiet period, decommission |
| Legacy decommissioned | Done | |

## Step by step

### 1. Open a case

Migration cockpit → **Open a migration case**. Pick the company, enter the legacy customer reference (for example `LGCY-ACME-01`), the wave
and the target cutover date. One open case per company.

### 2. Collect artefacts

On the case, **Build** tab:

1. **Import the legacy profile export**: upload the legacy platform's mapping export (the CSV with *Source Column, Target Field, Rule*).
   Rules that translate become mapping steps. Rules that cannot be translated become a dashed amber *Expression* node on the canvas
   that says *needs review*.
2. **Example pairs**: for each sample, choose the customer's input file and the file the legacy platform produced from it. Three to
   five pairs covering different payment types are enough. Test data lives in `samples/legacy_pairs/`.
3. **Infer the mapping from N pair(s)**: TreasuryHub works out each field from the pairs and reports confidence per field. Any field that did not
   reproduce every example gets a *needs review* note on the canvas, listing the records it missed.

The first example input becomes the profile's sample file, so the canvas shows live values from real data.

### 3. Review the mapping on the canvas

Mapping profiles → the customer's profile → **Canvas** tab.

- Columns from the sample file are on the left, the target fields on the right, and the steps in between.
- Each node shows its live value for the selected sample row. Each target field shows how many sample rows map without errors.
- Dashed amber nodes need review. Select one to see what it needs. For a note, the side panel shows the records the rule missed,
  for example *expected LEE AND PARK LOGISTICS, got LEE & PARK LOGISTICS*.

To edit:

- **Add a step**: Expression, Constant, Format, Convert or Combine from the toolbar.
- **Connect**: drag from a column or a node's right edge to an input. A field takes one connection; a new one replaces the old.
- **Remove a connection**: select it and press Delete.
- **Change a step**: select it, then change the function and arguments in the side panel.
- **Undo** (Ctrl+Z) and **Tidy layout** help while you work.
- **Apply to the profile** turns the canvas into the profile's rules, then **Save draft**.

If the canvas is read-only, a banner says why. Bank-wide profiles can only be changed by the bank. A customer can use **Make an
editable copy**. Publishing always needs a second person to approve.

### 4. Connect the customer

Send the customer to *Moving to TreasuryHub*. Their IT team downloads the agent and builds `agent.yaml` there. When the agent
checks in, the **Overview** tab lists it under connections, with its mode. You can push a mode change (for example `dual_send`) if
the customer allowed remote configuration.

### 5. Shadow runs and differences

Each file the agent sends in `dual_send` is processed in shadow and compared with the legacy output for the same file.

- **Shadow runs** tab: each run's verdict (*match*, *explained*, *mismatch*, *error*).
- Open a mismatched run: hard checks (record count, totals, hash) first, then each field that differs, side by side.
- **Explain** on an issue classifies it (for example *ampersand written as AND*) and suggests a fix.
  **Try it on the canvas** opens the canvas with the field focused and the suggested expression ready to connect.
- **Open differences** groups issues across runs, so you fix a cause once.
- **Rules**: when a difference is acceptable (a file creation timestamp, trailing spaces), add a parity rule with a reason. Rules are
  audited and shown on every run they apply to.

After fixing the mapping, choose **Run every file again with the current draft**; the streak counts files in a row that meet the readiness rule.

### 6. Cutover

When the case reaches *Parity reached*, choose **Request cutover**. A second person approves it in Approvals. On approval:

- the route switches to live, and the customer's agent is told to use `direct` mode;
- the customer's files are processed for real from then on.

**Request rollback** switches the route back to legacy at once, also with approval. Use it if a live file fails in a way the shadow
period did not show.

### 7. Decommission

After an agreed quiet period, move the case to *Legacy decommissioned* and ask the customer to remove the legacy folder from their
agent configuration.

## Checklist before cutover

- [ ] Every *needs review* node is resolved or marked as reviewed
- [ ] The readiness rule is met (streak shown on the case)
- [ ] Each parity rule has a reason the customer has agreed to
- [ ] The customer's agent shows `remote_config_allowed`, or their IT team is ready to change the mode by hand
- [ ] Acknowledgement delivery preferences are set (Payables → Acknowledgements → Delivery preferences)
- [ ] The cutover date is agreed and written on the case
