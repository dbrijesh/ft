import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, EyeOff, Plus, Sparkles } from "lucide-react";
import { get, post, put } from "@/lib/api/client";
import { dateTime, humanize, money, relative } from "@/lib/format";
import { Alert, Badge, Card, Empty, ErrorBox, KV, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Field, Select } from "@/components/ui/Form";
import { Drawer, useToast } from "@/components/ui/Overlay";
import { Money } from "@/components/ui/Money";
import { FlowGraph } from "@/components/flow/Flow";
import { PinnedCharts } from "@/features/assistant/pages";

/* ================================================================== My history */
export function HistoryPage() {
  const [type, setType] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const nav = useNavigate();
  return (
    <>
      <PageHeader title="My history" subtitle="Everything you did in TreasuryHub, newest first." />
      <DataTable
        id="history"
        caption="My activity"
        endpoint="/home/history"
        query={{ type, date_from: from, date_to: to }}
        toolbar={
          <>
            <label className="sr-only" htmlFor="h-type">Type</label>
            <select id="h-type" className="input !w-auto" value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">All activity</option>
              {["payments", "files", "reports", "approvals", "users", "mapping", "settings", "auth", "config"].map((t) => <option key={t} value={t}>{humanize(t)}</option>)}
            </select>
            <label className="flex items-center gap-1 text-[13px] text-ink-muted">From <input type="date" className="input !w-auto" value={from} onChange={(e) => setFrom(e.target.value)} /></label>
            <label className="flex items-center gap-1 text-[13px] text-ink-muted">To <input type="date" className="input !w-auto" value={to} onChange={(e) => setTo(e.target.value)} /></label>
          </>
        }
        onRowClick={(r) => r.link && nav(r.link)}
        empty={{ title: "No activity yet.", body: "What you do here appears in this list." }}
        columns={[
          { key: "at", header: "When", cell: (r) => <span className="whitespace-nowrap">{dateTime(r.at)}</span> },
          { key: "summary", header: "What happened" },
          { key: "action", header: "Type", cell: (r) => <span className="text-ink-muted">{humanize(r.action.split(".")[0])}</span> },
          { key: "channel", header: "Channel", hidden: true },
          { key: "outcome", header: "Result", cell: (r) => <Badge status={r.outcome === "failure" ? "failed" : "completed"} label={r.outcome === "failure" ? "Failed" : "Done"} /> },
        ]}
      />
    </>
  );
}

/* ================================================================== Dashboard */
type Dash = {
  layout: string[]; hidden: string[]; available_widgets: string[]; labels: Record<string, string>;
  widgets: Record<string, any>;
};

export function DashboardPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const q = useQuery({ queryKey: ["dashboard"], queryFn: () => get<Dash>("/home/dashboard") });
  const save = useMutation({
    mutationFn: (p: { dashboard_layout?: string[]; hidden_widgets?: string[] }) => put("/settings/preferences", { preferences: p }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["dashboard"] }),
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} onRetry={() => q.refetch()} />;
  const d = q.data!;
  const visible = d.layout.filter((w) => !d.hidden.includes(w));
  const move = (w: string, dir: -1 | 1) => {
    const l = [...d.layout];
    const i = l.indexOf(w);
    const j = i + dir;
    if (j < 0 || j >= l.length) return;
    [l[i], l[j]] = [l[j], l[i]];
    save.mutate({ dashboard_layout: l });
  };
  return (
    <>
      <PageHeader title="Dashboard" subtitle="Your day at a glance. Numbers come straight from your accounts and activity."
        actions={<button className="btn" onClick={() => setEditing(!editing)}>{editing ? "Done" : "Arrange widgets"}</button>} />
      {editing && d.hidden.length > 0 && (
        <div className="mb-4 flex flex-wrap items-center gap-2">
          <span className="text-ink-muted">Hidden:</span>
          {d.hidden.map((w) => (
            <button key={w} className="btn btn-sm" onClick={() => save.mutate({ hidden_widgets: d.hidden.filter((x) => x !== w) })}><Plus size={14} aria-hidden /> {d.labels[w]}</button>
          ))}
        </div>
      )}
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
        {visible.map((w) => (
          <Card key={w} title={d.labels[w]} className={w === "balances" ? "xl:col-span-2" : ""}
            actions={editing && (
              <>
                <button className="btn btn-ghost btn-sm" aria-label={`Move ${d.labels[w]} up`} onClick={() => move(w, -1)}><ArrowUp size={14} aria-hidden /></button>
                <button className="btn btn-ghost btn-sm" aria-label={`Move ${d.labels[w]} down`} onClick={() => move(w, 1)}><ArrowDown size={14} aria-hidden /></button>
                <button className="btn btn-ghost btn-sm" aria-label={`Hide ${d.labels[w]}`} onClick={() => save.mutate({ hidden_widgets: [...d.hidden, w] })}><EyeOff size={14} aria-hidden /></button>
              </>
            )}
            bodyClass={w === "balances" ? "" : "card-body"}>
            <Widget name={w} data={d.widgets[w]} />
          </Card>
        ))}
      </div>
      <PinnedCharts />
    </>
  );
}

function Widget({ name, data }: { name: string; data: any }) {
  if (!data) return <Empty title="No data." />;
  if (name === "navigation")
    return data.most_used.length ? (
      <ul className="grid grid-cols-1 gap-1 sm:grid-cols-2">
        {data.most_used.map((m: any) => <li key={m.path}><Link to={m.path}>{m.label}</Link></li>)}
      </ul>
    ) : <p className="text-ink-muted">The pages you use most will appear here.</p>;
  if (name === "messages")
    return data.items.length ? (
      <ul className="space-y-2">
        {data.items.map((m: any) => (
          <li key={m.id} className="flex justify-between gap-2">
            {m.link ? <Link to={m.link}>{m.title}</Link> : <span>{m.title}</span>}
            <span className="shrink-0 text-[12px] text-ink-muted">{relative(m.created_at)}</span>
          </li>
        ))}
      </ul>
    ) : <p className="text-ink-muted">No messages. Announcements from the bank appear here.</p>;
  if (name === "actions")
    return data.items.length ? (
      <ul className="space-y-2">
        {data.items.map((a: any) => (
          <li key={a.key} className="flex items-center justify-between">
            <Link to={a.link}>{a.label}</Link><span className="chip tone-warn num">{a.count}</span>
          </li>
        ))}
      </ul>
    ) : <p className="text-ink-muted">Nothing needs your attention.</p>;
  if (name === "balances")
    return (
      <SimpleTable caption="Balances by account" rows={data.rows} rowKey={(r) => r.account_id}
        empty="No accounts to show."
        columns={[
          { key: "account", header: "Account" },
          { key: "prior_available", header: `Prior day${data.prior_date ? ` (${data.prior_date})` : ""}`, align: "right", cell: (r) => <Money minor={r.prior_available} currency={r.currency} /> },
          { key: "current_available", header: "Current available", align: "right", cell: (r) => <Money minor={r.current_available} currency={r.currency} /> },
        ]} />
    );
  if (name === "payments")
    return data.by_status.length ? (
      <SimpleTable caption="Payments today by status" rows={data.by_status} rowKey={(r) => r.status}
        columns={[
          { key: "status", header: "Status", cell: (r) => <Badge status={r.status} /> },
          { key: "count", header: "Count", align: "right" },
          { key: "amount_minor", header: "Amount", align: "right", cell: (r) => <Money minor={r.amount_minor} /> },
        ]} />
    ) : <p className="text-ink-muted">No payments today.</p>;
  if (name === "payables")
    return data.nodes.length > 1 ? (
      <FlowGraph caption="Today's payment files by payment type" height={220} nodeWidth={190}
        nodes={data.nodes.map((n: any) => ({ id: n.id, type: n.type, label: n.label, status: n.status,
          sub: n.type === "lane" ? `${n.data.count} payments, ${money(n.data.total)}` : `${n.data.items} payments, ${money(n.data.total)}` }))} edges={data.edges} />
    ) : <p className="text-ink-muted">No payment files today. <Link to="/payables/files">See earlier files</Link></p>;
  if (name === "acks")
    return (
      <div className="space-y-2">
        <KV cols={3} items={[["Acknowledged", <span className="num">{data.accepted}</span>], ["Waiting", <span className="num">{data.pending}</span>],
          ["Rejected", <span className={`num ${data.rejected ? "text-bad" : ""}`}>{data.rejected}</span>]]} />
        <p className="text-[12px] text-ink-muted">Files from the last {data.days} days{data.with_errors ? `; ${data.with_errors} accepted with errors` : ""}. <Link to="/payables/acks">Open acknowledgements</Link></p>
      </div>
    );
  if (name === "files")
    return (
      <div className="space-y-3">
        <KV cols={3} items={[["Sent (7 days)", <span className="num">{data.sent}</span>], ["Received", <span className="num">{data.received}</span>],
          ["Failed", <span className={`num ${data.failed ? "text-bad" : ""}`}>{data.failed}</span>]]} />
        {data.failures.map((f: any) => <Alert key={f.id} tone="bad" title={<Link to={f.link}>{f.file_name}</Link>}>{f.reason}</Alert>)}
      </div>
    );
  return null;
}

/* ================================================================== Approvals */
export function ApprovalsPage() {
  const [tab, setTab] = useState("pending");
  const [open, setOpen] = useState<string | null>(null);
  const [sel, setSel] = useState<any[]>([]);
  const qc = useQueryClient();
  const toast = useToast();
  const bulk = useMutation({
    mutationFn: (decision: string) => post<{ done: number; failed: { id: string; reason: string }[]; total_minor: number }>("/approvals/bulk", { ids: sel.map((s) => s.id), decision }),
    onSuccess: (r) => {
      toast(`${r.done} decided${r.failed.length ? `, ${r.failed.length} could not be: ${r.failed[0].reason}` : "."}`, r.failed.length ? "bad" : "ok");
      qc.invalidateQueries({ queryKey: ["/approvals"] });
      setSel([]);
    },
  });
  return (
    <>
      <PageHeader title="Approvals" subtitle="Items other people sent for approval. You cannot approve your own." />
      <Tabs tabs={[{ key: "pending", label: "Waiting for me" }, { key: "mine", label: "Sent by me" }, { key: "all", label: "All decided" }]} active={tab} onChange={setTab} />
      <DataTable
        id={`approvals-${tab}`}
        caption="Approval requests"
        endpoint="/approvals"
        query={tab === "pending" ? { status: "pending" } : tab === "mine" ? { mine: true, status: "all" } : { status: "all" }}
        selectable={tab === "pending"}
        onSelectionChange={setSel}
        toolbar={tab === "pending" && sel.length > 0 && (
          <>
            <span className="text-ink-muted">{sel.length} selected</span>
            <button className="btn btn-primary btn-sm" onClick={() => bulk.mutate("approve")} disabled={bulk.isPending}>Approve selected</button>
            <button className="btn btn-sm" onClick={() => bulk.mutate("reject")} disabled={bulk.isPending}>Reject selected</button>
          </>
        )}
        onRowClick={(r) => setOpen(r.id)}
        empty={{ title: tab === "pending" ? "Nothing to approve." : "No requests.", body: tab === "pending" ? "When someone sends an item for your approval it appears here." : undefined }}
        columns={[
          { key: "created_at", header: "Sent", cell: (r) => dateTime(r.created_at) },
          { key: "action_label", header: "Type" },
          { key: "summary", header: "Summary", cell: (r) => (
            <span>{r.summary}{r.anomaly_flags?.length > 0 && <span className="chip tone-warn ml-2"><Sparkles size={12} aria-hidden /> {r.anomaly_flags.length} to check</span>}</span>
          ) },
          { key: "amount_minor", header: "Amount", align: "right", cell: (r) => r.amount_minor ? <Money minor={r.amount_minor} currency={r.currency || "USD"} /> : "" },
          { key: "maker_name", header: "Maker" },
          { key: "progress", header: "Approvals", cell: (r) => <span className="num">{r.approved_count} of {r.required_count}</span> },
          { key: "status", header: "Status", cell: (r) => <Badge status={r.status} /> },
          { key: "expires_at", header: "Expires", hidden: true, cell: (r) => dateTime(r.expires_at) },
        ]}
      />
      {open && <ApprovalDrawer id={open} onClose={() => setOpen(null)} />}
    </>
  );
}

export function ApprovalDrawer({ id, onClose }: { id: string; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [comment, setComment] = useState("");
  const q = useQuery({ queryKey: ["approval", id], queryFn: () => get(`/approvals/${id}`) });
  const decide = useMutation({
    mutationFn: (decision: string) => post<{ message: string }>(`/approvals/${id}/decide`, { decision, comment }),
    onSuccess: (r) => {
      toast(r.message);
      qc.invalidateQueries({ queryKey: ["/approvals"] });
      qc.invalidateQueries({ queryKey: ["notifications"] });
      onClose();
    },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const r = q.data;
  return (
    <Drawer open onClose={onClose} title={r ? r.action_label : "Approval"}
      footer={r?.can_decide && (
        <>
          <button className="btn" disabled={decide.isPending} onClick={() => (comment.trim() ? decide.mutate("reject") : toast("Add a comment saying why you are rejecting it.", "bad"))}>Reject</button>
          <button className="btn btn-primary" disabled={decide.isPending} onClick={() => decide.mutate("approve")}>Approve</button>
        </>
      )}>
      {!r ? <Skeleton /> : (
        <div className="space-y-4">
          <div className="flex items-center gap-2"><Badge status={r.status} /><span className="text-ink-muted">Reference {r.id.slice(0, 8).toUpperCase()}</span></div>
          <p>{r.summary}</p>
          <KV cols={2} items={[
            ["Maker", r.maker_name], ["Sent", dateTime(r.created_at)],
            ["Amount", r.amount_minor ? money(r.amount_minor, r.currency || "USD") : null], ["Approvals", `${r.approved_count} of ${r.required_count}`],
            ["Expires", dateTime(r.expires_at)],
          ]} />
          {r.anomaly_flags?.length > 0 && (
            <Alert tone="warn" title="Worth a second look">
              <ul className="list-disc pl-5">{r.anomaly_flags.map((f: any, i: number) => <li key={i}>{typeof f === "string" ? f : f.reason || f.message || f.code}</li>)}</ul>
            </Alert>
          )}
          {r.payload && (
            <details className="rounded-lg border border-line p-3">
              <summary className="cursor-pointer font-medium">What is being approved</summary>
              <dl className="mt-2 space-y-1 text-[13px]">
                {Object.entries(r.payload).map(([k, v]) => (
                  <div key={k} className="grid grid-cols-3 gap-2"><dt className="text-ink-muted">{humanize(k)}</dt><dd className="col-span-2 break-words">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd></div>
                ))}
              </dl>
            </details>
          )}
          {r.link && <Link to={r.link}>Open the item</Link>}
          <div>
            <h3 className="mb-2 text-[14px]">Decisions</h3>
            {r.decisions.length ? (
              <ul className="space-y-1">{r.decisions.map((d: any, i: number) => <li key={i}><Badge status={d.decision === "approve" ? "approved" : "rejected"} label={humanize(d.decision)} /> {d.approver}, {dateTime(d.decided_at)}{d.comment && `: ${d.comment}`}</li>)}</ul>
            ) : <p className="text-ink-muted">No decisions yet.</p>}
          </div>
          {r.can_decide ? (
            <Field label="Comment" help="Required when you reject."><textarea className="input" rows={3} value={comment} onChange={(e) => setComment(e.target.value)} /></Field>
          ) : r.status === "pending" && r.cannot_decide_reason && <Alert tone="info">{r.cannot_decide_reason}</Alert>}
        </div>
      )}
    </Drawer>
  );
}

export { Select };
