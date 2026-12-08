import { useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Sparkles, Trash2, Upload } from "lucide-react";
import { del, download, get, post, put, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { date as fmtDate, dateTime, humanize, money } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { MaskedAccount, Money } from "@/components/ui/Money";
import { RunIssues, RunRecords, RunSummary, useRun } from "@/features/mapping/RunParts";

const STATUS_FILTERS = ["draft", "pending_approval", "approved", "scheduled", "queued", "acknowledged", "completed", "rejected", "returned", "failed", "cancelled"];

/* ================================================================== Activity */
export function PaymentsPage() {
  const nav = useNavigate();
  const [params] = useSearchParams();
  const { hasAny } = useAuth();
  const meta = useQuery({ queryKey: ["pay-meta"], queryFn: () => get<any>("/payments/meta") });
  const [f, setF] = useState({ type: "", status: "", date_from: "", date_to: "", q: params.get("q") || "", amount_min: "", payment_file_id: params.get("payment_file_id") || "" });
  const set = (k: string, v: string) => setF({ ...f, [k]: v });
  return (
    <>
      <PageHeader title="Payment activity" subtitle="Every payment for your company that you are allowed to see."
        actions={hasAny(["ach.payment.create", "wire.payment.create", "book.payment.create", "instant.payment.create", "check.payment.create", "card.payment.create"]) && <Link to="/payments/new" className="btn btn-primary no-underline"><Plus size={14} aria-hidden /> New payment</Link>} />
      <DataTable id="payments" caption="Payments" endpoint="/payments" exportable query={f} initialSort="-created_at"
        toolbar={
          <>
            <label className="sr-only" htmlFor="pq">Search</label>
            <input id="pq" className="input !w-48" placeholder="Reference or payee" value={f.q} onChange={(e) => set("q", e.target.value)} />
            <select aria-label="Type" className="input !w-auto" value={f.type} onChange={(e) => set("type", e.target.value)}>
              <option value="">All types</option>
              {(meta.data?.types || []).map((t: any) => <option key={t.type} value={t.type}>{t.label}</option>)}
            </select>
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => set("status", e.target.value)}>
              <option value="">All statuses</option>
              {STATUS_FILTERS.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
            <input aria-label="Payment date from" type="date" className="input !w-auto" value={f.date_from} onChange={(e) => set("date_from", e.target.value)} />
            <input aria-label="Payment date to" type="date" className="input !w-auto" value={f.date_to} onChange={(e) => set("date_to", e.target.value)} />
          </>
        }
        onRowClick={(r) => nav(`/payments/${r.id}`)}
        empty={{ title: "No payments match.", body: "Clear a filter, or create a payment." }}
        columns={[
          { key: "reference", header: "Reference", sortKey: "reference", cell: (r) => <span className="font-mono">{r.reference}</span> },
          { key: "type_label", header: "Type", sortKey: "type" },
          { key: "beneficiary", header: "Payee", cell: (r) => <span>{r.beneficiary?.name}{r.anomaly_flags?.length > 0 && <Sparkles size={12} className="ml-1 inline text-warn" aria-label="Flagged for a second look" />}</span> },
          { key: "from_account", header: "From" },
          { key: "value_date", header: "Date", sortKey: "value_date", cell: (r) => fmtDate(r.value_date) },
          { key: "amount_minor", header: "Amount", align: "right", sortKey: "amount", cell: (r) => <Money minor={r.amount_minor} currency={r.currency} /> },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <Badge status={r.status} /> },
          { key: "created_at", header: "Created", sortKey: "created_at", hidden: true, cell: (r) => dateTime(r.created_at) },
        ]} />
    </>
  );
}

/* ================================================================== Detail */
export function PaymentDetailPage() {
  const { id } = useParams();
  const qc = useQueryClient();
  const toast = useToast();
  const nav = useNavigate();
  const [tab, setTab] = useState("summary");
  const [action, setAction] = useState<null | "cancel" | "recall">(null);
  const q = useQuery({ queryKey: ["payment", id], queryFn: () => get<any>(`/payments/${id}`) });
  const act = useMutation({
    mutationFn: (reason: string) => post<any>(`/payments/${id}/${action}`, { reason }),
    onSuccess: (r) => { toast(r.message || "Done."); setAction(null); qc.invalidateQueries({ queryKey: ["payment", id] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const submit = useMutation({
    mutationFn: () => post<any>(`/payments/${id}/submit`),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["payment", id] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const p = q.data;
  const b = p.beneficiary || {};
  return (
    <>
      <PageHeader title={`${p.type_label} ${p.reference}`} back={{ to: "/payments", label: "Payment activity" }}
        subtitle={<span className="inline-flex items-center gap-2"><Badge status={p.status} /> {money(p.amount_minor, p.currency)} to {b.name} on {fmtDate(p.value_date)}</span>}
        actions={
          <>
            {p.can_edit && p.status === "draft" && <button className="btn btn-primary" onClick={() => submit.mutate()} disabled={submit.isPending}>Send for approval</button>}
            {p.can_recall && <button className="btn" onClick={() => setAction("recall")}>Request recall</button>}
            {p.can_cancel && <button className="btn btn-danger" onClick={() => setAction("cancel")}>Cancel payment</button>}
            {p.template_id === null && p.type !== "book" && <button className="btn btn-ghost" onClick={() => nav(`/payments/new`)}>New payment</button>}
          </>
        } />
      {p.anomaly_flags?.length > 0 && (
        <div className="mb-4"><Alert tone="warn" title="Flagged for a second look"><ul className="list-disc pl-5">{p.anomaly_flags.map((f: any, i: number) => <li key={i}>{typeof f === "string" ? f : f.reason || f.message || f.code}</li>)}</ul></Alert></div>
      )}
      {p.return_reason && <div className="mb-4"><Alert tone="bad" title="Returned">{p.return_reason}</Alert></div>}
      {p.hold_reason && p.status === "held" && <div className="mb-4"><Alert tone="warn" title="Held">{p.hold_reason}</Alert></div>}
      <Tabs tabs={[{ key: "summary", label: "Summary" }, ...(p.processor_code || p.payment_file ? [{ key: "processing", label: "Processing" }] : []),
        { key: "history", label: "History", count: p.events.length }, { key: "approvals", label: "Approvals", count: p.approvals.length },
        ...(p.entries ? [{ key: "entries", label: "Entries", count: p.entries.length }] : [])]} active={tab} onChange={setTab} />
      {tab === "summary" && (
        <Card>
          <KV items={[
            ["Reference", <span className="font-mono">{p.reference}</span>], ["Type", p.type_label], ["Status", <Badge status={p.status} />],
            ["From", p.from_account], ["To", p.to_account || b.name], ["Payee account", b.account_mask ? <MaskedAccount mask={b.account_mask} revealPath={`/payments/${p.id}/reveal`} /> : null],
            ["Routing or BIC", b.routing || b.bic], ["Bank", b.bank_name], ["Amount", <Money minor={p.amount_minor} currency={p.currency} />],
            ["Payment date", fmtDate(p.value_date)], ["Created by", p.created_by_name], ["Created", dateTime(p.created_at)],
            ...Object.entries(p.details || {}).filter(([, v]) => v !== "" && v !== null).map(([k, v]) => [humanize(k), String(v)] as [string, string]),
            ["Purpose", p.purpose], ["Bank reference", p.external_ref], ["Recall", p.recall_status && humanize(p.recall_status)],
            ["Repeats", p.recurrence?.frequency && humanize(p.recurrence.frequency)],
            ["Output file", p.output_file ? <button className="btn btn-sm" onClick={() => download(`/files/${p.output_file.id}/download`)}>{p.output_file.name}</button> : null],
          ]} />
        </Card>
      )}
      {tab === "processing" && (
        <div className="space-y-4">
          <Card title="Where this payment went">
            <KV items={[
              ["Processor", p.processor_code], ["Mode", p.mode && humanize(p.mode)], ["Status detail", p.status_detail],
              ["Processor reference", p.processor_ref && <span className="font-mono">{p.processor_ref}</span>],
              ["Fed reference", p.fed_ref && <span className="font-mono">{p.fed_ref}</span>], ["End-to-end ID", p.end_to_end_id && <span className="font-mono">{p.end_to_end_id}</span>],
              ["Payment file", p.payment_file ? <Link to={`/payables/files/${p.payment_file.id}`}>{p.payment_file.name}</Link> : null],
              ["Outbound file", p.outbound_file ? <span>{p.outbound_file.filename} <Badge status={p.outbound_file.status} /></span> : null],
              ["Sent", p.outbound_file?.sent_at && dateTime(p.outbound_file.sent_at)], ["Transport", p.outbound_file?.transport],
              ["File acknowledgement", p.outbound_file?.ack_status && <Badge status={p.outbound_file.ack_status} />],
              ["Recall", p.recall_status && humanize(p.recall_status)],
            ]} />
            {Object.keys(p.remittance || {}).length > 0 && <div className="mt-3"><div className="label">Remittance</div>
              <KV cols={3} items={Object.entries(p.remittance).filter(([, v]) => typeof v !== "object").map(([k, v]) => [humanize(k), String(v)])} /></div>}
          </Card>
          <Card title="Acknowledgements" bodyClass="">
            <SimpleTable caption="Acknowledgements for this payment" rows={p.acknowledgements || []} rowKey={(_, i) => String(i)} empty="Nothing has come back from the processor yet."
              columns={[
                { key: "at", header: "Received", cell: (a) => dateTime(a.at) }, { key: "file", header: "File" }, { key: "format", header: "Format" },
                { key: "result", header: "Result", cell: (a) => <Badge status={a.result === "accepted" ? "completed" : a.result === "rejected" ? "rejected" : "pending"} label={humanize(a.result)} /> },
                { key: "codes", header: "Codes", cell: (a) => (Array.isArray(a.codes) ? a.codes.join(", ") : a.codes ? JSON.stringify(a.codes) : "") },
                { key: "message", header: "Message" },
              ]} />
          </Card>
          {p.wire_messages && <Card title="Wire host messages" bodyClass="">
            <SimpleTable caption="Wire host messages" rows={p.wire_messages} rowKey={(_, i) => String(i)} empty="No messages yet."
              columns={[
                { key: "at", header: "When", cell: (m) => dateTime(m.at) }, { key: "direction", header: "", cell: (m) => (m.direction === "out" ? "Sent" : "Received") },
                { key: "type", header: "Message" }, { key: "summary", header: "Content", cell: (m) => <span className="font-mono text-[12px]">{m.summary}</span> },
              ]} />
          </Card>}
        </div>
      )}
      {tab === "history" && (
        <Card bodyClass="">
          <SimpleTable caption="Status history" rows={p.events} rowKey={(_, i) => String(i)}
            columns={[
              { key: "at", header: "When", cell: (e) => dateTime(e.at) },
              { key: "to", header: "Status", cell: (e) => <Badge status={e.to} /> },
              { key: "actor", header: "By" },
              { key: "reason", header: "Note" },
            ]} />
        </Card>
      )}
      {tab === "approvals" && (
        <Card>
          {p.approvals.length === 0 ? <p className="text-ink-muted">No approval was needed for this payment.</p> : p.approvals.map((a: any) => (
            <div key={a.id} className="mb-4">
              <div className="mb-1 flex items-center gap-2"><Badge status={a.status} /> <span className="num">{a.approved} of {a.required} approvals</span> <span className="text-ink-muted">sent {dateTime(a.created_at)}</span></div>
              <ul className="space-y-1">{a.decisions.map((d: any, i: number) => <li key={i}>{humanize(d.decision)} by {d.by}, {dateTime(d.at)}{d.comment && `: ${d.comment}`}</li>)}</ul>
            </div>
          ))}
        </Card>
      )}
      {tab === "entries" && (
        <Card bodyClass="">
          <SimpleTable caption="ACH entries" rows={p.entries}
            columns={[
              { key: "name", header: "Receiver" }, { key: "routing", header: "Routing", cell: (e) => <span className="font-mono">{e.routing}</span> },
              { key: "account_mask", header: "Account", cell: (e) => <span className="font-mono">{e.account_mask}</span> },
              { key: "amount_minor", header: "Amount", align: "right", cell: (e) => <Money minor={e.amount_minor} currency={p.currency} /> },
              { key: "trace", header: "Trace", cell: (e) => <span className="font-mono text-[12px]">{e.trace}</span> },
              { key: "status", header: "Status", cell: (e) => <span><Badge status={e.status} /> {e.return_code}{e.noc_code && ` NOC ${e.noc_code}`}</span> },
            ]} />
        </Card>
      )}
      <Confirm open={!!action} title={action === "cancel" ? "Cancel this payment?" : "Request a recall?"} danger={action === "cancel"}
        confirmLabel={action === "cancel" ? "Cancel payment" : "Request recall"} reason="required" busy={act.isPending}
        onCancel={() => setAction(null)} onConfirm={(r) => act.mutate(r)}>
        {action === "cancel" ? "It will not be released. This cannot be undone." : "The bank sends a recall request to the beneficiary bank. Recalls are not guaranteed."}
      </Confirm>
    </>
  );
}

/* ================================================================== Imports */
export function ImportsPage() {
  const nav = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: ["pay-meta"], queryFn: () => get<any>("/payments/meta") });
  const profiles = useQuery({ queryKey: ["sft-mailboxes"], queryFn: () => get<any>("/sft/mailboxes").catch(() => ({ profiles: [] })) });
  const list = useQuery({ queryKey: ["imports"], queryFn: () => get<any[]>("/payments/imports/list") });
  const fileRef = useRef<HTMLInputElement>(null);
  const [profileId, setProfileId] = useState("");
  const [account, setAccount] = useState("");
  const [count, setCount] = useState("");
  const [amount, setAmount] = useState("");
  const [dup, setDup] = useState<any>(null);
  const send = useMutation({
    mutationFn: (confirm: boolean) => {
      const fd = new FormData();
      fd.append("file", fileRef.current!.files![0]);
      if (profileId) fd.append("profile_id", profileId);
      if (account) fd.append("from_account_id", account);
      if (count) fd.append("control_count", count);
      if (amount) fd.append("control_amount", amount);
      if (confirm) fd.append("confirm_duplicate", "true");
      return upload<any>("/payments/imports", fd);
    },
    onSuccess: (r) => {
      if (r.outcome === "blocked") return toast(r.message, "bad");
      if (r.duplicate_of && !r.payment_file_id) return setDup(r);
      setDup(null);
      toast(r.message);
      qc.invalidateQueries({ queryKey: ["imports"] });
      nav(`/payments/imports/${r.payment_file_id}`);
    },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const payProfiles = (profiles.data?.profiles || []).filter((p: any) => ["canonical_payment", "nacha", "iso20022.pain001", "iso20022.pacs008"].includes(p.target));
  return (
    <>
      <PageHeader title="Payment imports" subtitle="Upload a file of payments. You review the result before anything is sent for approval." />
      <Card title="Upload a file" className="mb-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <Field label="File" required help="CSV, text, Excel, JSON or XML. Up to 100 MB."><input ref={fileRef} type="file" className="input" accept=".csv,.txt,.xlsx,.json,.xml" /></Field>
          <Field label="Mapping profile" help="Leave blank and we will pick the profile that fits."><Select value={profileId} onChange={(e) => setProfileId(e.target.value)} placeholder="Detect automatically" options={payProfiles.map((p: any) => ({ value: p.id, label: p.name }))} /></Field>
          <Field label="Default account to pay from"><Select value={account} onChange={(e) => setAccount(e.target.value)} placeholder="As in the file" options={(meta.data?.accounts || []).map((a: any) => ({ value: a.id, label: a.label }))} /></Field>
          <Field label="Expected number of payments" help="Optional control total."><input className="input num" inputMode="numeric" value={count} onChange={(e) => setCount(e.target.value)} /></Field>
          <Field label="Expected total amount" help="Optional control total."><input className="input num" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} /></Field>
          <div className="flex items-end"><button className="btn btn-primary" onClick={() => fileRef.current?.files?.length ? send.mutate(false) : toast("Choose a file first.", "bad")} disabled={send.isPending}><Upload size={14} aria-hidden /> Check file</button></div>
        </div>
        {dup && (
          <div className="mt-3"><Alert tone="warn" title="This file was uploaded before." action={<button className="btn btn-sm" onClick={() => send.mutate(true)}>Upload anyway</button>}>
            {dup.checks?.find((c: any) => c.check === "duplicate")?.message}
          </Alert></div>
        )}
      </Card>
      <Card title="Recent imports" bodyClass="">
        {list.isLoading ? <Skeleton /> : (
          <SimpleTable caption="Recent imports" rows={list.data || []} onRowClick={(r) => nav(`/payments/imports/${r.id}`)} empty="No imports yet."
            columns={[
              { key: "created_at", header: "Uploaded", cell: (r) => dateTime(r.created_at) },
              { key: "file_name", header: "File" },
              { key: "total_count", header: "Records", align: "right" },
              { key: "accepted_count", header: "Accepted", align: "right" },
              { key: "rejected_count", header: "Rejected", align: "right", cell: (r) => <span className={r.rejected_count ? "text-bad" : ""}>{r.rejected_count}</span> },
              { key: "total_amount", header: "Amount", align: "right", cell: (r) => <Money minor={r.total_amount} /> },
              { key: "status", header: "Status", cell: (r) => <Badge status={r.status} /> },
            ]} />
        )}
      </Card>
    </>
  );
}

export function ImportDetailPage() {
  const { id } = useParams();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const imp = useQuery({ queryKey: ["import", id], queryFn: () => get<any>(`/payments/imports/${id}`), refetchInterval: (q) => (q.state.data?.status === "mapping" ? 1500 : false) });
  const run = useRun(imp.data?.mapping_run_id);
  const [tab, setTab] = useState("records");
  const [problems, setProblems] = useState<any[] | null>(null);
  const [cancel, setCancel] = useState(false);
  const submit = useMutation({
    mutationFn: () => post<any>(`/payments/imports/${id}/submit`),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["import", id] }); nav(`/payments?q=`); },
    onError: (e: any) => { toast(e.message, "bad"); setProblems((e.extra?.problems as any[]) || null); },
  });
  if (imp.isLoading) return <Skeleton rows={8} />;
  if (imp.isError) return <ErrorBox error={imp.error} />;
  const i = imp.data;
  const reviewable = i.status === "review";
  return (
    <>
      <PageHeader title={`Import ${i.file_name}`} back={{ to: "/payments/imports", label: "Payment imports" }} subtitle={<Badge status={i.status} />}
        actions={reviewable && (
          <>
            <button className="btn" onClick={() => setCancel(true)}>Cancel import</button>
            <button className="btn btn-primary" disabled={submit.isPending || !i.accepted_count} onClick={() => submit.mutate()}>
              Send {i.accepted_count} payments for approval
            </button>
          </>
        )} />
      {i.rejected_count > 0 && reviewable && <div className="mb-4"><Alert tone="warn" title={`${i.rejected_count} record(s) were rejected.`}>Fix them below, or send the accepted payments and leave the rejected ones out.</Alert></div>}
      {problems && <div className="mb-4"><Alert tone="bad" title="Some records cannot become payments.">{problems.slice(0, 5).map((p, n) => <div key={n}>Row {p.rows?.join(", ")}: {p.message}</div>)}</Alert></div>}
      {run.data && <Card className="mb-4"><RunSummary run={run.data} /></Card>}
      {run.data && (
        <>
          <Tabs tabs={[{ key: "records", label: "Records" }, { key: "issues", label: "All issues", count: run.data.stats?.issues }]} active={tab} onChange={setTab} />
          {tab === "records" ? <RunRecords run={run.data} canFix={reviewable} /> : <RunIssues runId={run.data.id} />}
        </>
      )}
      <Confirm open={cancel} title="Cancel this import?" confirmLabel="Cancel import" danger onCancel={() => setCancel(false)}
        onConfirm={async () => { const r = await post<any>(`/payments/imports/${id}/cancel`); toast(r.message); setCancel(false); qc.invalidateQueries({ queryKey: ["import", id] }); }}>
        No payments are created from this file.
      </Confirm>
    </>
  );
}

/* ================================================================== Templates */
export function TemplatesPage() {
  const q = useQuery({ queryKey: ["templates"], queryFn: () => get<any[]>("/payments/templates/list") });
  const meta = useQuery({ queryKey: ["pay-meta"], queryFn: () => get<any>("/payments/meta") });
  const nav = useNavigate();
  const [edit, setEdit] = useState<any>(null);
  return (
    <>
      <PageHeader title="Payment templates" subtitle="Reusable payments. Locked fields cannot be changed when the template is used. Changes need approval."
        actions={<button className="btn btn-primary" onClick={() => setEdit({ name: "", type: "ach", fields: { beneficiary: {} }, locked_fields: [] })}><Plus size={14} aria-hidden /> New template</button>} />
      <Card bodyClass="">
        {q.isLoading ? <Skeleton /> : (
          <SimpleTable caption="Templates" rows={q.data || []} empty="No templates yet."
            columns={[
              { key: "name", header: "Name" }, { key: "type_label", header: "Type" },
              { key: "payee", header: "Payee", cell: (t) => t.fields?.beneficiary?.name || "" },
              { key: "amount", header: "Amount", align: "right", cell: (t) => t.fields?.amount_minor ? <Money minor={t.fields.amount_minor} /> : "" },
              { key: "locked_fields", header: "Locked", cell: (t) => t.locked_fields.map(humanize).join(", ") },
              { key: "expires_on", header: "Expires", cell: (t) => fmtDate(t.expires_on) },
              { key: "status", header: "Status", cell: (t) => <Badge status={t.status} /> },
              { key: "act", header: "", cell: (t) => (
                <div className="flex justify-end gap-1">
                  {t.status === "active" && <button className="btn btn-sm" onClick={() => nav(`/payments/new?template=${t.id}`)}>Use</button>}
                  {t.status !== "pending_approval" && <button className="btn btn-sm" onClick={() => setEdit(t)}>Edit</button>}
                </div>
              ) },
            ]} />
        )}
      </Card>
      {edit && <TemplateModal tpl={edit} accounts={meta.data?.accounts || []} types={meta.data?.types || []} onClose={() => setEdit(null)} />}
    </>
  );
}

function TemplateModal({ tpl, accounts, types, onClose }: { tpl: any; accounts: any[]; types: any[]; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [t, setT] = useState({ ...tpl, fields: { beneficiary: {}, ...tpl.fields } });
  const [errs, setErrs] = useState<Record<string, string>>({});
  const setField = (k: string, v: any) => setT({ ...t, fields: { ...t.fields, [k]: v } });
  const setBen = (k: string, v: any) => setT({ ...t, fields: { ...t.fields, beneficiary: { ...t.fields.beneficiary, [k]: v } } });
  const save = useMutation({
    mutationFn: () => (t.id ? put<any>(`/payments/templates/${t.id}`, t) : post<any>("/payments/templates", t)),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["templates"] }); onClose(); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); },
  });
  const lock = (k: string, v: boolean) => setT({ ...t, locked_fields: v ? [...t.locked_fields, k] : t.locked_fields.filter((x: string) => x !== k) });
  return (
    <Modal open onClose={onClose} title={t.id ? `Edit ${tpl.name}` : "New template"} size="lg"
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Send for approval</button></>}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <Field label="Name" required error={errs.name}><input className="input" value={t.name} onChange={(e) => setT({ ...t, name: e.target.value })} /></Field>
        <Field label="Type"><Select value={t.type} disabled={!!t.id} onChange={(e) => setT({ ...t, type: e.target.value })} options={types.filter((x) => x.can_create && x.type !== "book").map((x) => ({ value: x.type, label: x.label }))} /></Field>
        <Field label="Pay from"><Select value={t.fields.from_account_id || ""} onChange={(e) => setField("from_account_id", e.target.value)} placeholder="Choose when used" options={accounts.map((a) => ({ value: a.id, label: a.label }))} /></Field>
        <Field label="Amount" help="Leave blank to enter when used."><input className="input num" inputMode="decimal" defaultValue={t.fields.amount_minor ? (t.fields.amount_minor / 100).toFixed(2) : ""} onChange={(e) => setField("amount_minor", e.target.value ? Math.round(parseFloat(e.target.value.replace(/,/g, "")) * 100) : undefined)} /></Field>
        <Field label="Payee name"><input className="input" value={t.fields.beneficiary.name || ""} onChange={(e) => setBen("name", e.target.value)} /></Field>
        {t.type === "wire_intl" ? (
          <>
            <Field label="IBAN"><input className="input font-mono" value={t.fields.beneficiary.iban || ""} onChange={(e) => setBen("iban", e.target.value.toUpperCase())} /></Field>
            <Field label="BIC"><input className="input font-mono" value={t.fields.beneficiary.bic || ""} onChange={(e) => setBen("bic", e.target.value.toUpperCase())} /></Field>
          </>
        ) : (
          <>
            <Field label="Routing number"><input className="input font-mono" value={t.fields.beneficiary.routing || ""} onChange={(e) => setBen("routing", e.target.value.replace(/\D/g, ""))} /></Field>
            <Field label="Account number"><input className="input font-mono" value={t.fields.beneficiary.account || ""} onChange={(e) => setBen("account", e.target.value)} /></Field>
          </>
        )}
        <Field label="Expires on"><input type="date" className="input" value={t.expires_on || ""} onChange={(e) => setT({ ...t, expires_on: e.target.value || null })} /></Field>
        <fieldset className="sm:col-span-2">
          <legend className="label">Lock these fields</legend>
          <div className="flex flex-wrap gap-4">
            {[["beneficiary", "Payee"], ["amount_minor", "Amount"], ["from_account_id", "Pay-from account"], ["sec_code", "SEC code"]].map(([k, l]) => <Checkbox key={k} label={l} checked={t.locked_fields.includes(k)} onChange={(v) => lock(k, v)} />)}
          </div>
        </fieldset>
      </div>
    </Modal>
  );
}

/* ================================================================== Beneficiaries */
export function BeneficiariesPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [qs, setQs] = useState("");
  const q = useQuery({ queryKey: ["beneficiaries", qs], queryFn: () => get<any[]>("/payments/beneficiaries/list", { q: qs }) });
  const [form, setForm] = useState<any>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => post<any>("/payments/beneficiaries", form),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["beneficiaries"] }); setForm(null); setErrs({}); },
    onError: (e: Error) => setErrs(fieldErrors(e)),
  });
  const verify = useMutation({ mutationFn: (id: string) => post<any>(`/payments/beneficiaries/${id}/verify`), onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["beneficiaries"] }); } });
  return (
    <>
      <PageHeader title="Beneficiaries" subtitle="Saved payees. Verify new payees by calling them back on a number you already hold."
        actions={has("payments.beneficiary.manage") && <button className="btn btn-primary" onClick={() => setForm({ name: "", country: "US", address: {} })}><Plus size={14} aria-hidden /> Add beneficiary</button>} />
      <Card bodyClass="">
        <div className="border-b border-line p-3"><input aria-label="Search beneficiaries" className="input max-w-xs" placeholder="Search by name" value={qs} onChange={(e) => setQs(e.target.value)} /></div>
        {q.isLoading ? <Skeleton /> : (
          <SimpleTable caption="Beneficiaries" rows={q.data || []} empty="No beneficiaries yet."
            columns={[
              { key: "name", header: "Name" }, { key: "account_mask", header: "Account", cell: (b) => <span className="font-mono">{b.account_mask}</span> },
              { key: "routing_or_bic", header: "Routing or BIC", cell: (b) => <span className="font-mono">{b.routing_or_bic}</span> },
              { key: "bank_name", header: "Bank" }, { key: "country", header: "Country" },
              { key: "first_paid_at", header: "First paid", cell: (b) => b.first_paid_at ? fmtDate(b.first_paid_at) : <span className="chip tone-info">New payee</span> },
              { key: "verified_status", header: "Verified", cell: (b) => <Badge status={b.verified_status === "verified" ? "verified" : "pending"} label={b.verified_status === "verified" ? "Verified" : "Not verified"} /> },
              { key: "act", header: "", cell: (b) => has("payments.beneficiary.manage") && b.verified_status !== "verified" && <button className="btn btn-sm" onClick={() => verify.mutate(b.id)}>Mark verified</button> },
            ]} />
        )}
      </Card>
      <Modal open={!!form} onClose={() => setForm(null)} title="Add beneficiary" size="lg"
        footer={<><button className="btn" onClick={() => setForm(null)}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Save beneficiary</button></>}>
        {form && (
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Name" required error={errs.name} className="sm:col-span-2"><input className="input" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} data-autofocus /></Field>
            <Field label="Routing number" error={errs.routing} help="For US banks."><input className="input font-mono" value={form.routing || ""} onChange={(e) => setForm({ ...form, routing: e.target.value.replace(/\D/g, "") })} /></Field>
            <Field label="Account number" error={errs.account}><input className="input font-mono" value={form.account || ""} onChange={(e) => setForm({ ...form, account: e.target.value })} /></Field>
            <Field label="BIC" error={errs.bic} help="For banks outside the US."><input className="input font-mono" value={form.bic || ""} onChange={(e) => setForm({ ...form, bic: e.target.value.toUpperCase() })} /></Field>
            <Field label="IBAN" error={errs.iban}><input className="input font-mono" value={form.iban || ""} onChange={(e) => setForm({ ...form, iban: e.target.value.toUpperCase() })} /></Field>
            <Field label="Address" className="sm:col-span-2"><input className="input" value={form.address.line1 || ""} onChange={(e) => setForm({ ...form, address: { ...form.address, line1: e.target.value } })} /></Field>
            <Field label="City"><input className="input" value={form.address.city || ""} onChange={(e) => setForm({ ...form, address: { ...form.address, city: e.target.value } })} /></Field>
            <Field label="Country"><input className="input" maxLength={2} value={form.country} onChange={(e) => setForm({ ...form, country: e.target.value.toUpperCase() })} /></Field>
          </div>
        )}
      </Modal>
    </>
  );
}

/* ================================================================== Company maps */
export function CompanyMapsPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["company-maps"], queryFn: () => get<any[]>("/payments/company-maps/list") });
  const bens = useQuery({ queryKey: ["beneficiaries", ""], queryFn: () => get<any[]>("/payments/beneficiaries/list") });
  const [form, setForm] = useState<any>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => post<any>("/payments/company-maps", form),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["company-maps"] }); setForm(null); },
    onError: (e: Error) => setErrs(fieldErrors(e)),
  });
  return (
    <>
      <PageHeader title="Company maps" subtitle="Map the payee IDs in your files to saved beneficiaries. Mapping profiles use them through company_map()."
        actions={<button className="btn btn-primary" onClick={() => setForm({ external_company_id: "", beneficiary_id: "", description: "" })}><Plus size={14} aria-hidden /> Add map</button>} />
      <Card bodyClass="">
        {q.isLoading ? <Skeleton /> : (
          <SimpleTable caption="Company maps" rows={q.data || []} empty="No maps yet."
            columns={[
              { key: "external_company_id", header: "ID in your file", cell: (m) => <span className="font-mono">{m.external_company_id}</span> },
              { key: "ben", header: "Beneficiary", cell: (m) => `${m.beneficiary.name} ${m.beneficiary.account_mask}` },
              { key: "description", header: "Note" },
              { key: "act", header: "", cell: (m) => <button className="btn btn-ghost btn-sm" aria-label={`Remove ${m.external_company_id}`} onClick={async () => { await del(`/payments/company-maps/${m.id}`); qc.invalidateQueries({ queryKey: ["company-maps"] }); toast("Map removed."); }}><Trash2 size={14} aria-hidden /></button> },
            ]} />
        )}
      </Card>
      <Modal open={!!form} onClose={() => setForm(null)} title="Add company map"
        footer={<><button className="btn" onClick={() => setForm(null)}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Save map</button></>}>
        {form && (
          <div className="space-y-3">
            <Field label="ID in your file" required error={errs.external_company_id}><input className="input font-mono" value={form.external_company_id} onChange={(e) => setForm({ ...form, external_company_id: e.target.value })} data-autofocus /></Field>
            <Field label="Beneficiary" required error={errs.beneficiary_id}><Select value={form.beneficiary_id} onChange={(e) => setForm({ ...form, beneficiary_id: e.target.value })} placeholder="Choose" options={(bens.data || []).map((b) => ({ value: b.id, label: `${b.name} ${b.account_mask}` }))} /></Field>
            <Field label="Note"><input className="input" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} /></Field>
          </div>
        )}
      </Modal>
    </>
  );
}
