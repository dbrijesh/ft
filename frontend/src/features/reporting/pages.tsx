import { useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Play, Save, Sparkles, Trash2 } from "lucide-react";
import { del, download, get, post, put } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { date as fmtDate, dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, Empty, ErrorBox, PageHeader, Skeleton } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { Money } from "@/components/ui/Money";
import { TrendChart } from "@/components/ui/Charts";

type Acct = { id: string; label: string; currency: string; nickname: string; mask: string };
type Group = { id: string; name: string; kind: string; account_ids: string[] };
const useAccounts = () => useQuery({ queryKey: ["rep-accounts"], queryFn: () => get<{ accounts: Acct[]; groups: Group[] }>("/reporting/accounts"), staleTime: 60_000 });
const useMeta = () => useQuery({ queryKey: ["rep-meta"], queryFn: () => get<any>("/reporting/meta"), staleTime: Infinity });

function AccountPicker({ value, onChange }: { value: { group_id?: string; account_id?: string }; onChange: (v: { group_id?: string; account_id?: string }) => void }) {
  const a = useAccounts();
  return (
    <>
      <label className="sr-only" htmlFor="acct-pick">Accounts</label>
      <select id="acct-pick" className="input !w-auto max-w-xs" value={value.group_id ? `g:${value.group_id}` : value.account_id ? `a:${value.account_id}` : ""}
        onChange={(e) => {
          const v = e.target.value;
          onChange(v.startsWith("g:") ? { group_id: v.slice(2) } : v.startsWith("a:") ? { account_id: v.slice(2) } : {});
        }}>
        <option value="">All my accounts</option>
        {(a.data?.groups || []).length > 0 && <optgroup label="Groups">{a.data!.groups.map((g) => <option key={g.id} value={`g:${g.id}`}>{g.name}</option>)}</optgroup>}
        <optgroup label="Accounts">{(a.data?.accounts || []).map((x) => <option key={x.id} value={`a:${x.id}`}>{x.label}</option>)}</optgroup>
      </select>
    </>
  );
}

/* ================================================================== Balances */
export function BalancesPage() {
  const [sel, setSel] = useState<{ group_id?: string; account_id?: string }>({});
  const [chartAcct, setChartAcct] = useState<string | null>(null);
  const q = useQuery({ queryKey: ["balances", sel], queryFn: () => get<any>("/reporting/balances", { group_id: sel.group_id, account_ids: sel.account_id }) });
  const current = useMemo(() => Object.fromEntries((q.data?.current_day || []).map((r: any) => [r.account_id, r])), [q.data]);
  const first = q.data?.prior_day?.[0]?.account_id;
  const chartId = chartAcct || first;
  const hist = useQuery({ queryKey: ["bal-hist", chartId], queryFn: () => get<any[]>("/reporting/balances/history", { account_id: chartId }), enabled: !!chartId });
  return (
    <>
      <PageHeader title="Balances" subtitle={q.data?.prior_date ? `Previous business day ${fmtDate(q.data.prior_date)}${q.data.current_date ? `, current day ${fmtDate(q.data.current_date)}` : ""}.` : "Balances reported by the bank."}
        actions={<AccountPicker value={sel} onChange={setSel} />} />
      {q.isError ? <ErrorBox error={q.error} /> : q.isLoading ? <Skeleton /> : (
        <div className="space-y-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            {Object.entries(q.data.totals as Record<string, any>).map(([ccy, t]) => (
              <div key={ccy} className="card p-4">
                <div className="text-[12px] font-semibold uppercase tracking-wider text-ink-muted">Total available ({ccy})</div>
                <div className="mt-1 text-[24px] font-semibold"><Money minor={t.current_available || t.prior_available} currency={ccy} /></div>
                <div className="text-[12px] text-ink-muted">Prior day ledger <Money minor={t.prior_ledger} currency={ccy} /></div>
              </div>
            ))}
          </div>
          <Card title="By account" bodyClass="">
            <SimpleTable caption="Balances by account" rows={q.data.prior_day} rowKey={(r) => r.account_id} onRowClick={(r) => setChartAcct(r.account_id)} empty="No balances for these accounts yet."
              columns={[
                { key: "account", header: "Account" },
                { key: "opening", header: "Opening", align: "right", cell: (r) => <Money minor={r.opening} currency={r.currency} /> },
                { key: "ledger", header: "Ledger", align: "right", cell: (r) => <Money minor={r.ledger} currency={r.currency} /> },
                { key: "available", header: "Prior-day available", align: "right", cell: (r) => <Money minor={r.available} currency={r.currency} /> },
                { key: "current", header: "Current available", align: "right", cell: (r) => <Money minor={current[r.account_id]?.available} currency={r.currency} /> },
              ]} />
          </Card>
          {chartId && (
            <Card title={`30-day trend: ${q.data.prior_day.find((r: any) => r.account_id === chartId)?.account || ""}`}>
              {hist.data ? (
                <TrendChart caption="Ledger and available balance by day" x="date" data={hist.data.map((h) => ({ ...h, ledger: (h.ledger || 0) / 100, available: (h.available || 0) / 100 }))}
                  series={[{ key: "ledger", label: "Ledger" }, { key: "available", label: "Available" }]} />
              ) : <Skeleton rows={3} />}
            </Card>
          )}
        </div>
      )}
    </>
  );
}

/* ================================================================== Transactions */
export function TransactionsPage() {
  const meta = useMeta();
  const [sel, setSel] = useState<{ group_id?: string; account_id?: string }>({});
  const [f, setF] = useState({ date_from: "", date_to: "", direction: "", bai_code: "", reference: "", amount_min: "", amount_max: "", intraday: false });
  const set = (k: string, v: unknown) => setF({ ...f, [k]: v });
  return (
    <>
      <PageHeader title="Transactions" subtitle="Posted and intraday activity on your accounts." />
      <div className="card mb-3 grid grid-cols-2 gap-3 p-3 md:grid-cols-4 xl:grid-cols-8">
        <div className="col-span-2"><span className="label">Accounts</span><AccountPicker value={sel} onChange={setSel} /></div>
        <Field label="From"><input type="date" className="input" value={f.date_from} onChange={(e) => set("date_from", e.target.value)} /></Field>
        <Field label="To"><input type="date" className="input" value={f.date_to} onChange={(e) => set("date_to", e.target.value)} /></Field>
        <Field label="Direction"><Select value={f.direction} onChange={(e) => set("direction", e.target.value)} placeholder="Both" options={[{ value: "credit", label: "Credits" }, { value: "debit", label: "Debits" }]} /></Field>
        <Field label="Type"><Select value={f.bai_code} onChange={(e) => set("bai_code", e.target.value)} placeholder="Any" options={(meta.data?.bai_codes || []).map((b: any) => ({ value: b.code, label: `${b.code} ${b.description}` }))} /></Field>
        <Field label="Min amount"><input className="input num" inputMode="decimal" value={f.amount_min} onChange={(e) => set("amount_min", e.target.value)} /></Field>
        <Field label="Reference"><input className="input" value={f.reference} onChange={(e) => set("reference", e.target.value)} /></Field>
        <div className="col-span-2 flex items-end"><Checkbox label="Current day (intraday)" checked={f.intraday} onChange={(v) => set("intraday", v)} /></div>
      </div>
      <DataTable id="transactions" caption="Transactions" endpoint="/reporting/transactions" exportable initialSort="-posting_date"
        query={{ ...f, intraday: f.intraday || undefined, group_id: sel.group_id, account_id: sel.account_id }}
        empty={{ title: "No transactions match.", body: "Widen the dates or clear a filter." }}
        columns={[
          { key: "posting_date", header: "Posted", sortKey: "posting_date", cell: (r) => fmtDate(r.posting_date) },
          { key: "account", header: "Account" },
          { key: "type_description", header: "Type", cell: (r) => <span title={r.bai_type_code}>{r.type_description || r.bai_type_code}</span> },
          { key: "description", header: "Description" },
          { key: "bank_ref", header: "Bank ref", sortKey: "bank_ref", hidden: true },
          { key: "customer_ref", header: "Customer ref" },
          { key: "value_date", header: "Value date", hidden: true, cell: (r) => fmtDate(r.value_date) },
          { key: "amount", header: "Amount", align: "right", sortKey: "amount", cell: (r) => <Money minor={r.amount} currency={r.currency} /> },
        ]} />
    </>
  );
}

/* ================================================================== Report runner */
function ReportView({ rep }: { rep: any }) {
  if (!rep) return null;
  if (!rep.rows.length) return <Empty title="The report has no rows." body="There is no activity for these accounts and dates." />;
  return (
    <SimpleTable caption={rep.title} rows={rep.rows} rowKey={(_, i) => String(i)}
      columns={rep.columns.map((c: any) => ({
        key: c.key, header: c.label, align: c.money ? "right" : undefined,
        cell: (r: any) => c.money ? <Money minor={r[c.key]} currency={r.currency || "USD"} /> : /date/.test(c.key) ? fmtDate(r[c.key]) : String(r[c.key] ?? ""),
      }))} />
  );
}

export function ReportsPage() {
  const meta = useMeta();
  const toast = useToast();
  const [type, setType] = useState("prior_day_balance");
  const [sel, setSel] = useState<{ group_id?: string; account_id?: string }>({});
  const [day, setDay] = useState("");
  const [pageSize, setPageSize] = useState(20);
  const [page, setPage] = useState(1);
  const [saveOpen, setSaveOpen] = useState(false);
  const criteria = { group_id: sel.group_id, account_ids: sel.account_id ? [sel.account_id] : undefined, date: day || undefined };
  const run = useMutation({ mutationFn: (fmt: string) => post<any>("/reporting/run", { report_type: type, criteria, format: fmt, page, page_size: pageSize }) });
  useEffect(() => { if (run.data?.report) run.mutate("screen"); }, [page, pageSize]); // eslint-disable-line react-hooks/exhaustive-deps
  const fileRun = async (fmt: string) => {
    try {
      const r = await post<any>("/reporting/run", { report_type: type, criteria, format: fmt });
      toast(r.message);
      await download(`/files/${r.file_id}/download`, "GET", r.file_name);
    } catch (e: any) { toast(e.message, "bad"); }
  };
  const rep = run.data?.report;
  const pages = rep ? Math.max(1, Math.ceil(rep.total_rows / pageSize)) : 1;
  return (
    <>
      <PageHeader title="Standard reports" subtitle="Run a report on screen or download it. Downloads also go to your file vault." />
      <div className="card mb-4 flex flex-wrap items-end gap-3 p-3">
        <Field label="Report" className="min-w-[14rem]"><Select value={type} onChange={(e) => setType(e.target.value)} options={(meta.data?.report_types || []).filter((t: any) => t.key !== "report_plus").map((t: any) => ({ value: t.key, label: t.label }))} /></Field>
        <div><span className="label">Accounts</span><AccountPicker value={sel} onChange={setSel} /></div>
        <Field label="Date"><input type="date" className="input" value={day} onChange={(e) => setDay(e.target.value)} /></Field>
        <button className="btn btn-primary" onClick={() => { setPage(1); run.mutate("screen"); }} disabled={run.isPending}><Play size={14} aria-hidden /> Run report</button>
        <div className="flex gap-1">
          {["pdf", "csv", "xlsx", "bai2"].map((f) => <button key={f} className="btn btn-sm" onClick={() => fileRun(f)}><Download size={12} aria-hidden /> {f.toUpperCase()}</button>)}
        </div>
        <button className="btn btn-ghost btn-sm" onClick={() => setSaveOpen(true)}><Save size={14} aria-hidden /> Save as my report</button>
      </div>
      {run.isError && <ErrorBox error={run.error} />}
      {rep && (
        <Card title={rep.title} actions={<span className="text-[13px] text-ink-muted">As of {fmtDate(rep.as_of)}. {rep.total_rows} rows.</span>} bodyClass="">
          <ReportView rep={rep} />
          <div className="flex items-center justify-end gap-2 px-3 py-2 text-[13px] text-ink-muted">
            Rows <select className="input !min-h-0 !w-auto !py-1" value={pageSize} onChange={(e) => { setPageSize(Number(e.target.value)); setPage(1); }}>{[10, 20, 50].map((n) => <option key={n}>{n}</option>)}</select>
            <button className="btn btn-sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>Previous</button>
            <span className="num">Page {page} of {pages}</span>
            <button className="btn btn-sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>Next</button>
          </div>
        </Card>
      )}
      <SaveReportModal open={saveOpen} onClose={() => setSaveOpen(false)} reportType={type} criteria={criteria} columns={[]} />
    </>
  );
}

function SaveReportModal({ open, onClose, reportType, criteria, columns }: { open: boolean; onClose: () => void; reportType: string; criteria: any; columns: string[] }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState("");
  const [shared, setShared] = useState(false);
  const save = useMutation({
    mutationFn: () => post<{ message: string }>("/reporting/definitions", { name, report_type: reportType, criteria, columns, shared }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["definitions"] }); onClose(); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <Modal open={open} onClose={onClose} title="Save report" size="sm"
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={name.trim().length < 2 || save.isPending} onClick={() => save.mutate()}>Save report</button></>}>
      <div className="space-y-3">
        <Field label="Name" required><input className="input" value={name} onChange={(e) => setName(e.target.value)} data-autofocus /></Field>
        <Checkbox label="Share with others in my company" checked={shared} onChange={setShared} />
      </div>
    </Modal>
  );
}

/* ================================================================== Report builder (Report Plus) */
export function BuilderPage() {
  const meta = useMeta();
  const [dataset, setDataset] = useState<"transactions" | "balances">("transactions");
  const [sel, setSel] = useState<{ group_id?: string; account_id?: string }>({});
  const [c, setC] = useState({ date_from: "", date_to: "", direction: "", amount_min: "", group_by: "", sort: "" });
  const allCols: Record<string, string> = dataset === "transactions" ? meta.data?.transaction_columns || {} : meta.data?.balance_columns || {};
  const [cols, setCols] = useState<string[]>(["posting_date", "account", "type_description", "amount"]);
  const [saveOpen, setSaveOpen] = useState(false);
  useEffect(() => setCols(dataset === "transactions" ? ["posting_date", "account", "type_description", "amount"] : ["as_of_date", "account", "ledger", "available"]), [dataset]);
  const criteria = { ...Object.fromEntries(Object.entries(c).filter(([, v]) => v)), dataset, group_id: sel.group_id, account_ids: sel.account_id ? [sel.account_id] : undefined };
  const prev = useMutation({ mutationFn: () => post<any>("/reporting/preview", { dataset, criteria, columns: cols }) });
  return (
    <>
      <PageHeader title="Report builder" subtitle="Choose data, filters and columns. Preview shows the first 50 rows." />
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-[22rem_1fr]">
        <Card title="Definition">
          <div className="space-y-3">
            <Field label="Data"><Select value={dataset} onChange={(e) => setDataset(e.target.value as any)} options={[{ value: "transactions", label: "Transactions" }, { value: "balances", label: "Balances" }]} /></Field>
            <div><span className="label">Accounts</span><AccountPicker value={sel} onChange={setSel} /></div>
            <div className="grid grid-cols-2 gap-2">
              <Field label="From"><input type="date" className="input" value={c.date_from} onChange={(e) => setC({ ...c, date_from: e.target.value })} /></Field>
              <Field label="To"><input type="date" className="input" value={c.date_to} onChange={(e) => setC({ ...c, date_to: e.target.value })} /></Field>
            </div>
            {dataset === "transactions" && (
              <>
                <Field label="Direction"><Select value={c.direction} onChange={(e) => setC({ ...c, direction: e.target.value })} placeholder="Both" options={[{ value: "credit", label: "Credits" }, { value: "debit", label: "Debits" }]} /></Field>
                <Field label="Minimum amount"><input className="input num" value={c.amount_min} onChange={(e) => setC({ ...c, amount_min: e.target.value })} /></Field>
              </>
            )}
            <Field label="Group by"><Select value={c.group_by} onChange={(e) => setC({ ...c, group_by: e.target.value })} placeholder="No grouping" options={[{ value: "account", label: "Account" }, { value: "type_description", label: "Type" }, { value: "posting_date", label: "Date" }]} /></Field>
            <fieldset>
              <legend className="label">Columns</legend>
              <div className="grid grid-cols-2 gap-1">
                {Object.entries(allCols).map(([k, l]) => <Checkbox key={k} label={l} checked={cols.includes(k)} onChange={(v) => setCols(v ? [...cols, k] : cols.filter((x) => x !== k))} />)}
              </div>
            </fieldset>
            <div className="flex gap-2">
              <button className="btn btn-primary" onClick={() => prev.mutate()} disabled={prev.isPending}>Preview</button>
              <button className="btn" onClick={() => setSaveOpen(true)}><Save size={14} aria-hidden /> Save</button>
            </div>
          </div>
        </Card>
        <Card title="Preview" bodyClass="">
          {prev.isError ? <div className="p-4"><ErrorBox error={prev.error} /></div> : prev.data ? <ReportView rep={prev.data} /> : <Empty title="No preview yet." body="Choose a definition and select Preview." />}
        </Card>
      </div>
      <SaveReportModal open={saveOpen} onClose={() => setSaveOpen(false)} reportType="report_plus" criteria={criteria} columns={cols} />
    </>
  );
}

/* ================================================================== Saved reports and schedules */
export function SavedReportsPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const { has } = useAuth();
  const q = useQuery({ queryKey: ["definitions"], queryFn: () => get<any>("/reporting/definitions") });
  const [result, setResult] = useState<any>(null);
  const [sched, setSched] = useState<any>(null);
  const [delId, setDelId] = useState<string | null>(null);
  const runDef = async (id: string, fmt: string) => {
    try {
      const r = await post<any>(`/reporting/definitions/${id}/run`, { format: fmt, page_size: 50 });
      if (fmt === "screen") setResult(r.report);
      else { toast(r.message); await download(`/files/${r.file_id}/download`, "GET", r.file_name); }
      qc.invalidateQueries({ queryKey: ["definitions"] });
    } catch (e: any) { toast(e.message, "bad"); }
  };
  if (q.isLoading) return <Skeleton />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const d = q.data;
  return (
    <>
      <PageHeader title="My reports" subtitle="Saved reports, their schedules and recent runs." />
      <div className="space-y-4">
        <Card title="Saved reports" bodyClass="">
          <SimpleTable caption="Saved reports" rows={d.definitions} empty="No saved reports. Save one from Standard reports or the Report builder."
            columns={[
              { key: "name", header: "Name" },
              { key: "report_label", header: "Type" },
              { key: "shared", header: "Shared", cell: (r) => r.shared ? "Yes" : "No" },
              { key: "schedules", header: "Schedules", cell: (r) => d.schedules.filter((s: any) => s.definition_id === r.id).map((s: any) => <div key={s.id} className="text-[13px]">{humanize(s.frequency)} to {humanize(s.delivery_channel)}, next {dateTime(s.next_run_at)} {s.last_status && <Badge status={s.last_status} />}</div>) },
              { key: "act", header: "", cell: (r) => (
                <div className="flex flex-wrap justify-end gap-1">
                  <button className="btn btn-sm" onClick={() => runDef(r.id, "screen")}>Run</button>
                  <button className="btn btn-sm" onClick={() => runDef(r.id, "pdf")}>PDF</button>
                  <button className="btn btn-sm" onClick={() => runDef(r.id, "csv")}>CSV</button>
                  {has("reporting.schedule.manage") && <button className="btn btn-sm" onClick={() => setSched(r)}>Schedule</button>}
                  {r.mine && <button className="btn btn-ghost btn-sm" aria-label={`Delete ${r.name}`} onClick={() => setDelId(r.id)}><Trash2 size={14} aria-hidden /></button>}
                </div>
              ) },
            ]} />
        </Card>
        {result && <Card title={result.title} actions={<button className="btn btn-sm" onClick={() => setResult(null)}>Close</button>} bodyClass=""><ReportView rep={result} /></Card>}
        <Card title="Recent runs" bodyClass="">
          <SimpleTable caption="Recent report runs" rows={d.recent_runs} empty="No runs yet."
            columns={[
              { key: "started_at", header: "When", cell: (r) => dateTime(r.started_at) },
              { key: "report_type", header: "Report", cell: (r) => humanize(r.report_type) },
              { key: "format", header: "Format", cell: (r) => r.format.toUpperCase() },
              { key: "row_count", header: "Rows", align: "right" },
              { key: "status", header: "Status", cell: (r) => <Badge status={r.status} /> },
              { key: "file", header: "", cell: (r) => r.output_file_id && <button className="btn btn-sm" onClick={() => download(`/files/${r.output_file_id}/download`)}>Download</button> },
            ]} />
        </Card>
      </div>
      <ScheduleModal def={sched} onClose={() => setSched(null)} />
      <Confirm open={!!delId} title="Delete this report?" confirmLabel="Delete report" danger onCancel={() => setDelId(null)}
        onConfirm={async () => { await del(`/reporting/definitions/${delId}`); setDelId(null); toast("Report deleted. Its schedules were removed too."); qc.invalidateQueries({ queryKey: ["definitions"] }); }}>
        Its schedules are deleted as well. Files already delivered stay in the vault.
      </Confirm>
    </>
  );
}

function ScheduleModal({ def, onClose }: { def: any; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [s, setS] = useState({ frequency: "business_days", cron: "", delivery_channel: "file_vault", format: "pdf", emails: "", url: "" });
  const save = useMutation({
    mutationFn: () => post<{ message: string }>("/reporting/schedules", {
      definition_id: def.id, frequency: s.frequency, cron: s.cron || undefined, delivery_channel: s.delivery_channel, format: s.format,
      recipients: s.delivery_channel === "email" ? { emails: s.emails.split(/[,\s]+/).filter(Boolean) } : s.delivery_channel === "webhook" ? { url: s.url } : {},
    }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["definitions"] }); onClose(); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <Modal open={!!def} onClose={onClose} title={`Schedule ${def?.name || ""}`}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Save schedule</button></>}>
      <div className="grid grid-cols-2 gap-3">
        <Field label="How often"><Select value={s.frequency} onChange={(e) => setS({ ...s, frequency: e.target.value })} options={[{ value: "daily", label: "Every day" }, { value: "business_days", label: "Business days" }, { value: "weekly", label: "Weekly" }, { value: "monthly", label: "Monthly" }, { value: "cron", label: "Custom (cron)" }]} /></Field>
        {s.frequency === "cron" ? <Field label="Cron expression" help="Minute hour day month weekday, in UTC."><input className="input font-mono" value={s.cron} onChange={(e) => setS({ ...s, cron: e.target.value })} /></Field> : <div />}
        <Field label="Format"><Select value={s.format} onChange={(e) => setS({ ...s, format: e.target.value })} options={["pdf", "csv", "xlsx", "bai2"].map((f) => ({ value: f, label: f.toUpperCase() }))} /></Field>
        <Field label="Deliver to"><Select value={s.delivery_channel} onChange={(e) => setS({ ...s, delivery_channel: e.target.value })} options={[{ value: "file_vault", label: "My file vault" }, { value: "email", label: "Email (link only)" }, { value: "sft", label: "Secure file transfer" }, { value: "webhook", label: "Webhook" }]} /></Field>
        {s.delivery_channel === "email" && <Field label="Email addresses" className="col-span-2" help="We send a link to sign in, never the file."><input className="input" value={s.emails} onChange={(e) => setS({ ...s, emails: e.target.value })} /></Field>}
        {s.delivery_channel === "webhook" && <Field label="Webhook URL" className="col-span-2"><input className="input" value={s.url} onChange={(e) => setS({ ...s, url: e.target.value })} /></Field>}
      </div>
    </Modal>
  );
}

/* ================================================================== Transaction groups */
export function GroupsPage() {
  const a = useAccounts();
  const qc = useQueryClient();
  const toast = useToast();
  const [edit, setEdit] = useState<{ id?: string; name: string; account_ids: string[] } | null>(null);
  const save = useMutation({
    mutationFn: () => (edit!.id ? put(`/reporting/groups/${edit!.id}`, edit) : post("/reporting/groups", edit)),
    onSuccess: () => { toast("Group saved."); qc.invalidateQueries({ queryKey: ["rep-accounts"] }); setEdit(null); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <>
      <PageHeader title="Account groups" subtitle="Group accounts to filter balances, transactions and reports." actions={<button className="btn btn-primary" onClick={() => setEdit({ name: "", account_ids: [] })}>New group</button>} />
      <Card bodyClass="">
        {a.isLoading ? <Skeleton /> : (
          <SimpleTable caption="Account groups" rows={a.data?.groups || []} empty="No groups yet."
            columns={[
              { key: "name", header: "Name" },
              { key: "kind", header: "Kind", cell: (r) => r.kind === "bank_group" ? "Set by the bank" : "Mine" },
              { key: "n", header: "Accounts", align: "right", cell: (r) => r.account_ids.length },
              { key: "act", header: "", cell: (r) => r.kind !== "bank_group" && (
                <div className="flex justify-end gap-1">
                  <button className="btn btn-sm" onClick={() => setEdit({ id: r.id, name: r.name, account_ids: r.account_ids })}>Edit</button>
                  <button className="btn btn-ghost btn-sm" aria-label={`Delete ${r.name}`} onClick={async () => { await del(`/reporting/groups/${r.id}`); qc.invalidateQueries({ queryKey: ["rep-accounts"] }); toast("Group deleted."); }}><Trash2 size={14} aria-hidden /></button>
                </div>
              ) },
            ]} />
        )}
      </Card>
      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit?.id ? "Edit group" : "New group"}
        footer={<><button className="btn" onClick={() => setEdit(null)}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={!edit?.name.trim() || save.isPending}>Save group</button></>}>
        {edit && (
          <div className="space-y-3">
            <Field label="Name" required><input className="input" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} data-autofocus /></Field>
            <fieldset className="max-h-72 space-y-1 overflow-y-auto">
              <legend className="label">Accounts</legend>
              {(a.data?.accounts || []).map((x) => <Checkbox key={x.id} label={x.label} checked={edit.account_ids.includes(x.id)} onChange={(v) => setEdit({ ...edit, account_ids: v ? [...edit.account_ids, x.id] : edit.account_ids.filter((i) => i !== x.id) })} />)}
            </fieldset>
          </div>
        )}
      </Modal>
    </>
  );
}

/* ================================================================== Ask your accounts */
export function AskPage() {
  const [question, setQuestion] = useState("");
  const [plan, setPlan] = useState<any>(null);
  const ask = useMutation({ mutationFn: () => post<any>("/ai/ask", { question }), onSuccess: setPlan });
  const run = useMutation({ mutationFn: () => post<any>("/ai/ask/run", { report_type: plan.report_type, criteria: plan.criteria }) });
  return (
    <>
      <PageHeader title="Ask your accounts" subtitle="Ask in plain words. You see the exact query before anything runs." />
      <Card>
        <form className="flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); if (question.trim()) { run.reset(); ask.mutate(); } }}>
          <label htmlFor="ask" className="sr-only">Question</label>
          <input id="ask" className="input flex-1" placeholder="For example: debits over 10k on Operating last 7 days" value={question} onChange={(e) => setQuestion(e.target.value)} />
          <button className="btn btn-primary" disabled={ask.isPending}><Sparkles size={14} aria-hidden /> Ask</button>
        </form>
        {ask.isError && <div className="mt-3"><ErrorBox error={ask.error} /></div>}
      </Card>
      {plan && (
        <Card title="Proposed query" className="mt-4" actions={<Badge toneName={plan.source === "ai" ? "info" : "neutral"} label={plan.source === "ai" ? "Suggested by AI" : "Suggested by rules"} />}>
          <p className="mb-3">{plan.summary}</p>
          <div className="mb-3 flex flex-wrap gap-2">
            <span className="chip tone-neutral font-display">{humanize(plan.report_type)}</span>
            {Object.entries(plan.criteria).map(([k, v]) => <span key={k} className="chip tone-neutral font-display">{humanize(k)}: {Array.isArray(v) ? `${v.length} account(s)` : String(v)}</span>)}
          </div>
          <div className="flex gap-2">
            <button className="btn btn-primary" onClick={() => run.mutate()} disabled={run.isPending}>Accept and run</button>
            <button className="btn" onClick={() => { setPlan(null); run.reset(); }}>Reject</button>
          </div>
        </Card>
      )}
      {run.isError && <div className="mt-4"><ErrorBox error={run.error} /></div>}
      {run.data && <Card title={run.data.title} className="mt-4" bodyClass="">{run.data.rows ? <ReportView rep={run.data} /> : <Alert tone="info">No results.</Alert>}</Card>}
    </>
  );
}
