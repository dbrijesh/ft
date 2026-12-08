import { useRef, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, ShieldCheck, Upload } from "lucide-react";
import { get, post, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, Kpi, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, Select } from "@/components/ui/Form";
import { Confirm, Drawer, Modal, useToast } from "@/components/ui/Overlay";
import { BarsChart } from "@/components/ui/Charts";

/* ================================================================== Audit */
export function AuditPage() {
  const { has } = useAuth();
  const toast = useToast();
  const [f, setF] = useState({ q: "", action: "", actor: "", outcome: "", channel: "", date_from: "", date_to: "", correlation_id: "" });
  const [open, setOpen] = useState<any>(null);
  const verify = useMutation({
    mutationFn: () => post<any>("/ops/audit/verify"),
    onSuccess: (r) => toast(r.ok ? `The audit chain is intact (${r.checked ?? r.count ?? "all"} events checked).` : `The audit chain is broken at event ${r.broken_at}.`, r.ok ? "ok" : "bad"),
  });
  const set = (k: string, v: string) => setF({ ...f, [k]: v });
  return (
    <>
      <PageHeader title="Audit log" subtitle="Every change, sign-in and export. Events are chained so tampering can be detected."
        actions={<button className="btn" disabled={verify.isPending} onClick={() => verify.mutate()}><ShieldCheck size={14} aria-hidden /> Verify chain</button>} />
      <DataTable id="ops-audit" caption="Audit events" endpoint="/ops/audit" exportable={has("ops.audit.export")} query={f} initialSort="-seq"
        toolbar={
          <>
            <input aria-label="Search summary" className="input !w-48" placeholder="Search summary" value={f.q} onChange={(e) => set("q", e.target.value)} />
            <input aria-label="Action" className="input !w-40 font-mono" placeholder="Action, e.g. payment" value={f.action} onChange={(e) => set("action", e.target.value)} />
            <input aria-label="Correlation ID" className="input !w-40 font-mono" placeholder="Correlation ID" value={f.correlation_id} onChange={(e) => set("correlation_id", e.target.value)} />
            <select aria-label="Outcome" className="input !w-auto" value={f.outcome} onChange={(e) => set("outcome", e.target.value)}><option value="">All outcomes</option><option value="success">Success</option><option value="failure">Failure</option></select>
            <select aria-label="Channel" className="input !w-auto" value={f.channel} onChange={(e) => set("channel", e.target.value)}><option value="">All channels</option>{["web", "api", "job"].map((c) => <option key={c} value={c}>{humanize(c)}</option>)}</select>
            <input aria-label="From date" type="date" className="input !w-auto" value={f.date_from} onChange={(e) => set("date_from", e.target.value)} />
            <input aria-label="To date" type="date" className="input !w-auto" value={f.date_to} onChange={(e) => set("date_to", e.target.value)} />
          </>
        }
        onRowClick={setOpen}
        columns={[
          { key: "seq", header: "#", sortKey: "seq", align: "right", cell: (e) => <span className="num">{e.seq}</span> },
          { key: "occurred_at", header: "When", sortKey: "occurred_at", cell: (e) => dateTime(e.occurred_at) },
          { key: "actor", header: "Who", cell: (e) => e.actor || "System" },
          { key: "action", header: "Action", sortKey: "action", cell: (e) => <code className="text-[12px]">{e.action}</code> },
          { key: "summary", header: "Summary" },
          { key: "channel", header: "Channel", hidden: true },
          { key: "outcome", header: "Outcome", cell: (e) => <Badge status={e.outcome === "failure" ? "failed" : "completed"} label={humanize(e.outcome)} /> },
        ]} />
      <Drawer open={!!open} onClose={() => setOpen(null)} title={open ? `Event ${open.seq}` : ""}>
        {open && (
          <div className="space-y-3 text-[13px]">
            <dl className="grid grid-cols-3 gap-2">
              {[["When", dateTime(open.occurred_at)], ["Who", open.actor || "System"], ["Realm", open.actor_realm], ["Channel", open.channel], ["Action", open.action],
                ["Entity", `${open.entity_type || ""} ${open.entity_id || ""}`], ["Company", open.company_id], ["On behalf of", open.on_behalf_company_id], ["Reason", open.reason],
                ["Address", open.ip], ["Correlation", open.correlation_id], ["Hash", open.hash]].map(([k, v]) => (
                <div key={k as string} className="contents"><dt className="text-ink-muted">{k}</dt><dd className="col-span-2 break-all">{v || "-"}</dd></div>
              ))}
            </dl>
            {open.link && <Link to={open.link} className="btn btn-sm no-underline">Open the record</Link>}
            {open.before && <div><div className="label">Before</div><pre className="max-h-64 overflow-auto rounded bg-surface-sunken p-2 text-[12px]">{JSON.stringify(open.before, null, 2)}</pre></div>}
            {open.after && <div><div className="label">After</div><pre className="max-h-64 overflow-auto rounded bg-surface-sunken p-2 text-[12px]">{JSON.stringify(open.after, null, 2)}</pre></div>}
          </div>
        )}
      </Drawer>
    </>
  );
}

/* ================================================================== Channel audit */
export function ChannelAuditPage() {
  const [days, setDays] = useState(14);
  const q = useQuery({ queryKey: ["channel-audit", days], queryFn: () => get<any>("/ops/channel-audit", { days }) });
  return (
    <>
      <PageHeader title="Channel activity" subtitle="Activity by channel, with failed sign-in spikes."
        actions={<select aria-label="Period" className="input !w-auto" value={days} onChange={(e) => setDays(Number(e.target.value))}>{[7, 14, 30, 90].map((d) => <option key={d} value={d}>Last {d} days</option>)}</select>} />
      {q.isLoading ? <Skeleton rows={6} /> : q.isError ? <ErrorBox error={q.error} /> : (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
            <Kpi label="Web" value={q.data.totals.web || 0} /><Kpi label="API" value={q.data.totals.api || 0} /><Kpi label="Jobs" value={q.data.totals.job || 0} />
            <Kpi label="Failed sign-in spikes" value={q.data.failed_login_spikes.length} toneName={q.data.failed_login_spikes.length ? "bad" : undefined} />
          </div>
          {q.data.failed_login_spikes.length > 0 && <Alert tone="warn" title="Unusual failed sign-ins">On {q.data.failed_login_spikes.join(", ")}.</Alert>}
          <Card title="Events per day"><BarsChart caption="Events per day by channel" data={q.data.series} x="date" series={[{ key: "web", label: "Web" }, { key: "api", label: "API" }, { key: "job", label: "Jobs" }]} /></Card>
          <Card title="Failed sign-ins per day"><BarsChart caption="Failed sign-ins per day" data={q.data.series} x="date" series={[{ key: "failed_logins", label: "Failed sign-ins" }]} height={160} /></Card>
        </div>
      )}
    </>
  );
}

/* ================================================================== File loads */
export function FileLoadsPage() {
  const nav = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const { has } = useAuth();
  const [kind, setKind] = useState("runs");
  const [f, setF] = useState({ q: "", status: "" });
  const [reprocess, setReprocess] = useState<any>(null);
  const statuses: Record<string, string[]> = {
    runs: ["failed", "review", "needs_profile", "delivered", "completed", "rejected", "cancelled"],
    transfers: ["scanned", "mapped", "validated", "delivered", "acknowledged", "failed", "blocked"],
    bai: ["loaded", "failed", "partial"],
  };
  return (
    <>
      <PageHeader title="File loads" subtitle="Every file that came in or went out, and where it stopped." />
      <Tabs active={kind} onChange={(k) => { setKind(k); setF({ q: "", status: "" }); }} tabs={[{ key: "runs", label: "Mapping runs" }, { key: "transfers", label: "Transfers" }, { key: "bai", label: "BAI2 loads" }]} />
      <DataTable key={kind} id={`ops-loads-${kind}`} caption="File loads" endpoint="/ops/file-loads" query={{ kind, ...f }} initialSort="-created_at"
        toolbar={
          <>
            {kind !== "bai" && <input aria-label="Search" className="input !w-56" placeholder="File name or correlation ID" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />}
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}><option value="">All statuses</option>{statuses[kind].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</select>
          </>
        }
        onRowClick={kind === "runs" ? (r) => nav(`/mapping/runs/${r.id}`) : kind === "transfers" ? (r) => r.mapping_run_id && nav(`/mapping/runs/${r.mapping_run_id}`) : undefined}
        columns={kind === "bai" ? [
          { key: "started_at", header: "Started", sortKey: "created_at", cell: (b) => dateTime(b.started_at) }, { key: "file_name", header: "File" },
          { key: "kind", header: "Kind", cell: (b) => humanize(b.kind) }, { key: "as_of_date", header: "As of" },
          { key: "accounts", header: "Accounts", align: "right" }, { key: "transactions", header: "Transactions", align: "right" },
          { key: "status", header: "Status", sortKey: "status", cell: (b) => <span><Badge status={b.status} />{b.error && <span className="ml-1 text-[12px] text-bad">{b.error}</span>}</span> },
          { key: "act", header: "", cell: (b) => has("ops.fileload.reprocess") && b.status !== "loaded" && <button className="btn btn-sm" onClick={(e) => { e.stopPropagation(); setReprocess(b); }}>Reprocess</button> },
        ] : kind === "transfers" ? [
          { key: "created_at", header: "When", sortKey: "created_at", cell: (t) => dateTime(t.created_at) }, { key: "company", header: "Company" },
          { key: "reference", header: "Reference", cell: (t) => <span className="font-mono">{t.reference}</span> }, { key: "file_name", header: "File", sortKey: "file_name" },
          { key: "direction", header: "Direction", cell: (t) => (t.direction === "inbound" ? "From client" : "To client") },
          { key: "status", header: "Status", sortKey: "status", cell: (t) => <span><Badge status={t.status} />{t.status_reason && <span className="ml-1 text-[12px] text-ink-muted">{t.status_reason}</span>}</span> },
        ] : [
          { key: "created_at", header: "When", sortKey: "created_at", cell: (r) => dateTime(r.created_at) }, { key: "company", header: "Company" },
          { key: "input_name", header: "File", sortKey: "input_name" }, { key: "purpose", header: "Purpose", cell: (r) => humanize(r.purpose) },
          { key: "records", header: "Records", align: "right", cell: (r) => r.stats?.records_out ?? "" },
          { key: "rejected", header: "Rejected", align: "right", cell: (r) => <span className={r.stats?.rejected ? "text-bad" : ""}>{r.stats?.rejected ?? ""}</span> },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <span><Badge status={r.status} />{r.error && <span className="ml-1 block max-w-xs truncate text-[12px] text-bad" title={r.error}>{r.error}</span>}</span> },
          { key: "correlation_id", header: "Correlation", hidden: true, cell: (r) => <span className="font-mono text-[12px]">{r.correlation_id}</span> },
        ]} />
      <Confirm open={!!reprocess} title={`Reprocess ${reprocess?.file_name}?`} confirmLabel="Reprocess" reason="required" onCancel={() => setReprocess(null)}
        onConfirm={async (reason) => { try { const r = await post<any>(`/ops/bai/${reprocess.id}/reprocess`, { reason }); toast(r.message); qc.invalidateQueries({ queryKey: ["/ops/file-loads"] }); } catch (e: any) { toast(e.message, "bad"); } setReprocess(null); }}>
        The file is loaded again. Balances and transactions it already loaded are replaced, not duplicated.
      </Confirm>
    </>
  );
}

/* ================================================================== Jobs */
export function JobsPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["ops-jobs"], queryFn: () => get<any[]>("/ops/jobs"), refetchInterval: 15_000 });
  const [act, setAct] = useState<{ job: any; kind: "run" | "pause" } | null>(null);
  const [runs, setRuns] = useState<any>(null);
  const go = useMutation({
    mutationFn: (reason: string) => post<any>(`/ops/jobs/${act!.job.code}/${act!.kind}`, { reason }),
    onSuccess: (r) => { toast(r.message || (r.paused ? "Job paused." : "Job resumed."), r.status === "failed" ? "bad" : "ok"); setAct(null); qc.invalidateQueries({ queryKey: ["ops-jobs"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const can = has("ops.jobs.run");
  return (
    <>
      <PageHeader title="Scheduled jobs" subtitle="Background work such as statements, cut-offs and retries." />
      <Card bodyClass="">
        <SimpleTable caption="Jobs" rows={q.data || []} rowKey={(j) => j.code} onRowClick={setRuns}
          columns={[
            { key: "name", header: "Job", cell: (j) => <div><div className="font-medium">{j.name}</div><div className="text-[12px] text-ink-muted">{j.description}</div></div> },
            { key: "schedule", header: "Schedule", cell: (j) => <code className="text-[12px]">{j.cron || (j.interval_seconds ? `every ${j.interval_seconds}s` : "manual")}</code> },
            { key: "last_run_at", header: "Last run", cell: (j) => <span>{dateTime(j.last_run_at)} {j.last_status && <Badge status={j.last_status} />}</span> },
            { key: "next_run_at", header: "Next run", cell: (j) => (j.paused ? <Badge status="paused" /> : dateTime(j.next_run_at)) },
            { key: "act", header: "", cell: (j) => can && (
              <div className="flex justify-end gap-1" onClick={(e) => e.stopPropagation()}>
                <button className="btn btn-sm" onClick={() => setAct({ job: j, kind: "run" })}><Play size={14} aria-hidden /> Run now</button>
                <button className="btn btn-sm" onClick={() => setAct({ job: j, kind: "pause" })}>{j.paused ? <><Play size={14} aria-hidden /> Resume</> : <><Pause size={14} aria-hidden /> Pause</>}</button>
              </div>
            ) },
          ]} />
      </Card>
      <Confirm open={!!act} title={act?.kind === "run" ? `Run ${act?.job.name} now?` : `${act?.job.paused ? "Resume" : "Pause"} ${act?.job.name}?`}
        confirmLabel={act?.kind === "run" ? "Run now" : act?.job.paused ? "Resume" : "Pause"} reason="required" busy={go.isPending} onCancel={() => setAct(null)} onConfirm={(r) => go.mutate(r)}>
        The action and your reason are recorded.
      </Confirm>
      <Drawer open={!!runs} onClose={() => setRuns(null)} title={runs ? `${runs.name} runs` : ""} width="max-w-3xl">
        {runs && (
          <DataTable id="job-runs" caption="Runs" endpoint={`/ops/jobs/${runs.code}/runs`} exportable={false}
            columns={[
              { key: "started_at", header: "Started", cell: (r) => dateTime(r.started_at) }, { key: "trigger", header: "Trigger", cell: (r) => humanize(r.trigger) },
              { key: "status", header: "Status", cell: (r) => <Badge status={r.status} /> },
              { key: "log", header: "Log", cell: (r) => <span className="text-[12px]">{r.error || r.log}</span> },
            ]} />
        )}
      </Drawer>
    </>
  );
}

/* ================================================================== Tokens */
export function TokensPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const [qs, setQs] = useState("");
  const [add, setAdd] = useState<{ serial: string; reason: string } | null>(null);
  const [act, setAct] = useState<{ d: any; action: string; login_id: string; reason: string } | null>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const refresh = () => qc.invalidateQueries({ queryKey: ["/ops/tokens"] });
  const create = useMutation({ mutationFn: () => post<any>("/ops/tokens", add), onSuccess: () => { toast("Token added."); setAdd(null); refresh(); }, onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); } });
  const go = useMutation({
    mutationFn: () => post<any>(`/ops/tokens/${act!.d.id}`, { action: act!.action, login_id: act!.login_id || null, reason: act!.reason }),
    onSuccess: (r) => { toast(`Token is now ${humanize(r.status).toLowerCase()}.`); setAct(null); refresh(); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); },
  });
  return (
    <>
      <PageHeader title="Token administration" subtitle="Hardware tokens and authenticator apps." actions={<button className="btn btn-primary" onClick={() => setAdd({ serial: "", reason: "" })}>Add hardware token</button>} />
      <DataTable id="ops-tokens" caption="Tokens" endpoint="/ops/tokens" query={{ q: qs }} exportable={false}
        toolbar={<input aria-label="Search" className="input !w-56" placeholder="Serial or user" value={qs} onChange={(e) => setQs(e.target.value)} />}
        columns={[
          { key: "type", header: "Type", cell: (d) => (d.type === "totp" ? "Authenticator app" : humanize(d.type)) }, { key: "serial", header: "Serial", cell: (d) => <span className="font-mono">{d.serial}</span> },
          { key: "user", header: "User", cell: (d) => (d.user ? `${d.user.name} (${d.user.login_id})` : "") }, { key: "assigned_at", header: "Assigned", cell: (d) => dateTime(d.assigned_at) },
          { key: "last_used_at", header: "Last used", cell: (d) => dateTime(d.last_used_at) }, { key: "status", header: "Status", cell: (d) => <Badge status={d.status} /> },
          { key: "act", header: "", cell: (d) => (
            <select aria-label={`Action for ${d.serial || d.type}`} className="input !w-auto" value="" onChange={(e) => { setErrs({}); e.target.value && setAct({ d, action: e.target.value, login_id: "", reason: "" }); }}>
              <option value="">Action</option>
              {d.type === "hardware" && d.status === "unassigned" && <option value="assign">Assign</option>}
              <option value="reset">Reset</option>
              {d.status === "locked" ? <option value="unlock">Unlock</option> : <option value="lock">Lock</option>}
            </select>
          ) },
        ]} />
      <Modal open={!!add} onClose={() => setAdd(null)} title="Add hardware token"
        footer={<><button className="btn" onClick={() => setAdd(null)}>Cancel</button><button className="btn btn-primary" disabled={create.isPending} onClick={() => create.mutate()}>Add token</button></>}>
        {add && <div className="space-y-3">
          <Field label="Serial" required error={errs.serial}><input className="input font-mono" value={add.serial} onChange={(e) => setAdd({ ...add, serial: e.target.value })} data-autofocus /></Field>
          <Field label="Reason" required error={errs.reason}><input className="input" value={add.reason} onChange={(e) => setAdd({ ...add, reason: e.target.value })} /></Field>
        </div>}
      </Modal>
      <Modal open={!!act} onClose={() => setAct(null)} title={act ? `${humanize(act.action)} token ${act.d.serial || ""}` : ""}
        footer={<><button className="btn" onClick={() => setAct(null)}>Cancel</button><button className="btn btn-primary" disabled={go.isPending || !act?.reason.trim()} onClick={() => go.mutate()}>{humanize(act?.action || "")}</button></>}>
        {act && <div className="space-y-3">
          {act.action === "assign" && <Field label="User login ID" required error={errs.login_id}><input className="input font-mono" value={act.login_id} onChange={(e) => setAct({ ...act, login_id: e.target.value })} /></Field>}
          <Field label="Reason" required error={errs.reason}><input className="input" value={act.reason} onChange={(e) => setAct({ ...act, reason: e.target.value })} /></Field>
        </div>}
      </Modal>
    </>
  );
}

/* ================================================================== Undeliverable */
export function UndeliverablePage() {
  const toast = useToast();
  const qc = useQueryClient();
  const [qs, setQs] = useState("");
  const [clear, setClear] = useState<any>(null);
  return (
    <>
      <PageHeader title="Undeliverable addresses" subtitle="Email addresses and phone numbers that bounced. We stop sending to them until cleared." />
      <DataTable id="ops-undeliverable" caption="Undeliverable addresses" endpoint="/ops/undeliverable" query={{ q: qs }} initialSort="-last_seen"
        toolbar={<input aria-label="Search" className="input !w-56" placeholder="Address" value={qs} onChange={(e) => setQs(e.target.value)} />}
        empty={{ title: "No undeliverable addresses." }}
        columns={[
          { key: "address", header: "Address", sortKey: "address" }, { key: "channel", header: "Channel", sortKey: "channel", cell: (u) => humanize(u.channel) },
          { key: "reason", header: "Why" }, { key: "first_seen", header: "First bounced", cell: (u) => dateTime(u.first_seen) },
          { key: "last_seen", header: "Last bounced", sortKey: "last_seen", cell: (u) => dateTime(u.last_seen) },
          { key: "act", header: "", cell: (u) => <button className="btn btn-sm" onClick={() => setClear(u)}>Clear</button> },
        ]} />
      <Confirm open={!!clear} title={`Send to ${clear?.address} again?`} confirmLabel="Clear" reason="required" onCancel={() => setClear(null)}
        onConfirm={async (reason) => { try { const r = await post<any>(`/ops/undeliverable/${clear.id}/clear`, { reason }); toast(r.message); qc.invalidateQueries({ queryKey: ["/ops/undeliverable"] }); } catch (e: any) { toast(e.message, "bad"); } setClear(null); }}>
        Only clear it if the address was fixed.
      </Confirm>
    </>
  );
}

/* ================================================================== Ops upload */
export function OpsUploadPage() {
  const toast = useToast();
  const fileRef = useRef<HTMLInputElement>(null);
  const [kind, setKind] = useState("bai");
  const [reason, setReason] = useState("");
  const [dup, setDup] = useState(false);
  const [result, setResult] = useState<any>(null);
  const send = useMutation({
    mutationFn: () => {
      const fd = new FormData();
      fd.append("file", fileRef.current!.files![0]);
      fd.append("kind", kind);
      fd.append("reason", reason);
      if (dup) fd.append("confirm_duplicate", "true");
      return upload<any>("/ops/upload", fd);
    },
    onSuccess: (r) => { setResult(r); toast(r.message, r.status === "failed" || r.outcome === "blocked" ? "bad" : "ok"); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <>
      <PageHeader title="Upload a file" subtitle="Load a BAI2 file, check presentments or ACH returns by hand. Every upload needs a reason." />
      <Card>
        <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Kind of file"><Select value={kind} onChange={(e) => setKind(e.target.value)} options={[{ value: "bai", label: "BAI2 balances and transactions" }, { value: "presentment", label: "Check presentments (CSV)" }, { value: "returns", label: "ACH returns and NOCs (CSV)" }]} /></Field>
          <Field label="File" required><input ref={fileRef} type="file" className="input" /></Field>
          <Field label="Reason" required className="sm:col-span-2"><input className="input" value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Ticket or reason for the manual load" /></Field>
          <Checkbox label="Load it even if the same file was loaded before" checked={dup} onChange={setDup} />
        </div>
        <div className="mt-4 flex justify-end"><button className="btn btn-primary" disabled={send.isPending || !reason.trim()} onClick={() => fileRef.current?.files?.length ? send.mutate() : toast("Choose a file first.", "bad")}><Upload size={14} aria-hidden /> Upload</button></div>
      </Card>
      {result && (
        <Card title="Result" className="mt-4">
          <Alert tone={result.status === "failed" || result.outcome === "blocked" ? "bad" : "ok"} title={result.message} />
          {result.checks && <ul className="mt-3 space-y-1 text-[13px]">{result.checks.filter((c: any) => c.check !== "sha512").map((c: any) => <li key={c.check}>{c.ok ? "Passed" : "Failed"}: {c.message}</li>)}</ul>}
        </Card>
      )}
    </>
  );
}
