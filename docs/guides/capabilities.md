---
title: What TreasuryHub does, in plain words
audience: both
summary: Every capability in a sentence or two, who uses it, and how to explain it to someone else.
---

# What TreasuryHub does, in plain words

TreasuryHub is the website a bank gives its business customers to **see their money, send payments, exchange files, and keep it all safe and approved**. It also gives the bank's own staff the tools to run it behind the scenes.

Think of it as two doors into one building: **customers** (a company's finance team) come in one door, and **bank staff** come in the other. Everyone sees only what their role allows.

*All data here is made up, and the banks, payment networks and processors are simulated. Nothing real moves.*

## The big picture in one minute

1. A company **logs in** and sees what needs attention today.
2. It **checks balances and transactions**, and gets reports.
3. It **sends payments** (typed in, or as a file from its accounting system). Payments above a limit, or sensitive ones, need a **second person to approve**.
4. TreasuryHub **converts the files** into whatever each payment network needs, **sends them**, and **tracks every payment** until the bank confirms.
5. Everything anyone does is **written to a tamper-evident log**.
6. Companies already using an older system can **switch over safely**, testing in parallel first.

## For customers (a company's finance team)

### See your money
- **Balances and transactions.** Yesterday's closing balance, today's activity so far, and every transaction, by account. *In one line: your bank statement, live and searchable.*
- **Standard reports.** Ready-made reports such as previous day balances and detail, and a morning summary of positions, payments due and exceptions.
- **Report builder.** Pick the columns, filters, grouping and totals, preview, and save. *Like a pivot table over your bank data.*
- **Saved and scheduled reports.** Run a report every morning and have it delivered by email, to your file vault, or to your systems. Failed runs retry and alert you.
- **Account groups.** Bundle accounts, for example "all collections accounts", and use the bundle everywhere.
- **Ask your accounts.** Type a question in plain English and get a report you can review and run.

### Send money
- **Create a payment.** A short guided form for each type: ACH, wire, book transfer between your own accounts, check, and commercial card. The form checks as you type.
- **Send a payment file.** Upload one file with a mix of payment types. It is read, checked, split by type, and each part is sent the way its network needs.
- **Templates.** Saved payments with locked fields, so a regular supplier payment cannot be changed by mistake.
- **Beneficiaries.** A saved list of people and companies you pay. **Company maps** translate your own vendor codes into those beneficiaries.
- **Payment activity.** Every payment with its status, history, approvals and bank reference. For uploaded files, a **picture of the file's journey** from upload to the outgoing file.
- **Acknowledgements.** The bank's receipts for your files, sent back to you in the format you chose, with returns and rejections explained.
- **Duplicate and anomaly warnings.** It warns when a payment looks like one you already made, or is unusual for that payee.

### Stay in control
- **Approvals (dual control).** The person who creates a payment can never be the one who approves it. Limits decide when approval is needed.
- **Limits.** Maximum amounts per user, per account and per payment type.
- **Positive pay.** You tell the bank which checks you issued. When a check shows up that does not match (wrong amount, not on the list, already paid), you get an **exception** and decide to **pay or return** it before the deadline.
- **Users, roles and approvals for access changes.** Company administrators add people, give them roles, and a second administrator approves the change.

### Exchange files securely
- **Send files and Received files.** Drag and drop documents to the bank or to partners, and pick up what comes back. Every transfer is virus-scanned and logged.
- **Many ways in.** Website upload, a small desktop program, secure FTP (SFTP), encrypted FTP, and an API for developers.
- **Mapping profiles and lookup tables.** A **visual canvas** where you drag boxes to say "this column in my file is that field in the bank's file". You test it on a real sample, see each step's live value, and publish it. *Like building a wiring diagram instead of writing code.* Lookup tables are small translation lists, such as your payment method codes.
- **File vault.** Your personal store for reports and received files, with retention rules.

### Your own space
- **My history.** What you did and when. **Alert subscriptions.** Choose which events notify you by email or text. **API clients and devices.** Credentials for developers, and your sign-in security devices.
- **Dashboard.** A summary of what needs you, with balances, approvals waiting, positive pay decisions due, and files needing attention. **Arrange widgets** to your taste.

## The assistant and guidance (everyone)

- **Treasury assistant.** Ask in plain words, such as "compare what we paid out this week with last week and who the biggest vendor was". With an AI key it works like an analyst: it looks at your data several times, then answers in a few sentences with charts. Without a key it still answers common questions. It only reads, never changes anything, and sees only what your role allows. **Pin** any chart to your dashboard so it refreshes every time.
- **Guides.** Step-by-step help for each job, inside the app.
- **Help on every screen** and a **search** box to jump anywhere.

## Moving from an older system

TreasuryHub is built so customers can change over **without a big-bang risk**.

- **Easy switch (for non-technical people).** Five steps in the browser, no software to install: say how you send payments today, show us one file, check we read the columns right, do a **practice run that sends nothing**, then tell the bank you are ready.
- **Moving to TreasuryHub (for IT teams).** The technical route: download the agent, Python or TypeScript kit, or a command-line tool; build the agent's settings file; connect by API or SFTP; side-by-side testing.
- **Shadow runs and parity.** Your real files are processed in parallel on TreasuryHub, and the result is **compared field by field with what your old system produced**. When enough consecutive files match, you are ready.
- **Switch-over and switch-back.** The change of route needs a second approver at the bank, and can be reversed during a safety window.
- **Migration cockpit (bank).** Shows every customer's stage, readiness and open differences, wave by wave.

## For bank staff

### Onboard and support customers
- **Companies and onboarding.** A guided setup: profile, accounts, services, payment settings, approvals. **User lookup** finds any user fast.
- **Roles for the bank side.** Relationship managers, operations analysts, implementation specialists, administrators, security officers and auditors each see only their tools.
- **View as a customer** for support, read-only and always logged with a reason.

### Run the day
- **File load events.** Every file in or out, with each stage and timing, and the journey picture. Reprocess or cancel.
- **Outbound files and Transport monitor.** What was built for each processor, the last send and receipt, failures, and the processing window.
- **Message monitor.** The wire messaging queues: depth, oldest message, and replay of failed messages.
- **Wire end of day.** A board of wires not yet confirmed. The day can only close when it is empty.
- **Unmatched acknowledgements.** Receipts that matched nothing, linked by hand or dismissed with a reason.
- **Scheduled events.** All background jobs, with run now and pause. **File upload** for staff to load inbound files with all safety checks.
- **Undeliverable list and Token administration.** Blocked email, SMS and fax addresses, and security devices.

### Configure the platform
- **Bank configuration.** The routing directory, processors and where each payment type goes, transports, processing windows and cut-offs, holidays, vendor profiles and filename rules, encryption keys with expiry tracking, card programs, fixed file layouts, and service packages.
- **Payables routing.** A diagram of payment types, processors and transports. A change that would break a live route is blocked and tells you what depends on it.
- **Dual control, effective dates and restore.** Every configuration change needs a second person, takes effect on a chosen date, and can be undone.

### Watch and prove
- **Audit service.** Search every action by person, company, action, entity or date. A **chain check** proves nothing was altered. Export available.
- **Channel audit.** Activity by channel, and spikes in failed sign-ins.
- **Announcements.** Messages shown to customers.

## Safety built in everywhere

- **Roles and entitlements.** Every action checks who you are and what you may do. Nothing is hidden only in the screen.
- **Two sets of eyes.** Sensitive actions, such as payments, users and bank settings, need a second person.
- **Audit log.** Append-only and chained, so tampering is detectable.
- **Safe files.** Every file is virus-scanned, hashed, checked for duplicates, and encrypted where the network needs it.
- **Sign-in protection.** Passwords, optional second factor, lockout after repeated failures, one active session per person, automatic sign-out when idle.
- **Private by design.** Account numbers are masked. The AI sees masked data, and only sizes and timings are logged.
- **AI is optional.** Every AI feature has a plain rule-based fallback. The AI suggests and explains; a person always confirms.

## Payment types in one line each

| Type | What it is | How it travels |
|---|---|---|
| ACH | Batch bank transfers, such as payroll and supplier payments | A standard bank file per cut-off window |
| Wire | Same-day, high-value, final | Real-time messages, with status and a Fed reference |
| Book transfer | Move money between your own accounts at the bank | Immediate, inside the bank |
| Check | Paper checks printed and mailed for you | A check file, and the issue list feeds positive pay |
| Commercial card | Pay suppliers onto a company card | A card file sent as it arrives |

## Quick answers for when someone asks

- **Who is it for?** Finance teams at business customers, and the bank staff who serve them.
- **What problem does it solve?** One safe place to see cash, send any type of payment, and track it to the end, instead of several systems and emailed spreadsheets.
- **Why is it safe?** Roles, two-person approvals, virus-scanned and encrypted files, and a tamper-evident log.
- **Do I need to be technical?** No. Everything above works in a browser. Developers have extra tools if they want them.
- **How do customers switch from the old system?** Show one file, practise with nothing sent, compare side by side, then switch with approval, and switch back if needed.
- **Where does AI help?** Explaining results, suggesting file mappings, answering questions about your data, and flagging unusual payments. It never acts on its own.
- **Is this real money?** No. This environment uses made-up data and simulated banks and processors.
