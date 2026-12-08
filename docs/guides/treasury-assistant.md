---
title: Treasury assistant
audience: both
summary: Ask about balances, cash flow, payments, files and migrations in plain words, get charts, and pin them to your dashboard.
---

# Treasury assistant

**Dashboard → Treasury assistant**. Ask a question in plain words. The assistant picks the right data, draws a chart and answers in
a sentence. Pin any chart to your dashboard, where it refreshes with new data every time you open it.

The assistant only reads. It cannot make payments, approve anything or change settings. It sees exactly what your role allows:
someone without balance rights gets no balance charts.

## Questions you can ask

| Ask something like | You get |
|---|---|
| What is our available balance by account? | Bar chart per account, with the total |
| How has our total balance moved over the last 30 days? | Line chart and the change, as an amount and a percentage |
| Show credits and debits by day for the last 2 weeks | Bars per day and the net flow |
| Who did we pay the most this month? | Table of the largest counterparties |
| Payments by status this week | Counts and amounts per status (or *by type*, *by day*) |
| Where are the payment files we uploaded? | Each recent file and how many payments are done, in flight or failed |
| Which processors have acknowledged our files? | Accepted, waiting and rejected per processor |
| Build me a dashboard | Several charts at once |

Bank users can also ask about **outbound files by processor** and **migrations by stage**.

## Follow-up questions

The assistant remembers the last few questions, so you can refine the answer:

- *make it a line* or *as a table*
- *now the last 90 days*
- *only debits*
- *top 5*

You can also switch the chart type with the Bar, Line, Table and Number buttons above each chart.

## Your dashboard

**Pin to dashboard** adds the chart to **My charts** at the bottom of the Dashboard page. Pinned charts keep their question, not
their numbers, so they always show current data. Use the arrows to reorder them and the bin to remove one. You can pin up to 12.

## Agent mode (with AI)

If the bank has configured an AI service, the assistant works like an analyst. It looks at your data with read-only tools, **as many
times as it needs** (up to five rounds), and then answers in a few sentences with charts. For example, *compare what we paid out last
week with the week before, and who is the biggest vendor* makes it look at two periods and the vendor list, and then explain the
difference. A badge says **Agent**, and **How I got this** under the answer lists each lookup it made.

It can also find individual transactions (*debits over 5,000 dollars this month*) and list individual payments (*wires waiting for
approval*). It only reads. It never creates, approves or changes anything, and it sees only what your role allows: asking for data
you may not see returns "You do not have access to this data".

Amounts reach the AI as numbers; account numbers appear as the last four digits, and emails and IBANs are masked. Only the sizes and
timings of requests are logged.

## Without AI

A rule-based planner handles the common questions; the badge says **Rules**. It understands periods (*last 2 weeks*, *this month*),
directions (*credits*, *debits*), *top N* and *by status/type/day*. If the AI service is slow or unavailable, the assistant falls back
to it automatically.

In both cases the numbers come straight from TreasuryHub's own data. The AI chooses what to look up and words the answer; it does not
make up figures.
