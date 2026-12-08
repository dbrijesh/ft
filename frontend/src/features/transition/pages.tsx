/* Transition kit (spec 12): migration cockpit, case page, shadow-run diff view, and the customer's "Moving to TreasuryHub" page. */
import { useRef, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, CheckCircle2, Download, FlaskConical, Play, RefreshCw, Sparkles, Trash2, Upload } from "lucide-react";
import { ApiError, download, get, post, upload, del, put } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { date, dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, Empty, ErrorBox, KV, Kpi, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { BarsChart, TrendChart } from "@/components/ui/Charts";
import { statusColor } from "@/components/flow/Flow";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong. Try again.");
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "-" : `${v.toFixed(v === 100 ? 0 : 2)}%`);
const VERDICT: Record<string, string> = { match: "completed", explained: "completed", mismatch: "failed", error: "failed", waiting: "pending" };

function Stepper({ stages, index }: { stages: { code: string; label: string }[]; index: number }) {
  return (
    <ol className="flex flex-wrap gap-1" aria-label="Migration stages">
      {stages.map((s, i) => (
        <li key={s.code} aria-current={i === index ? "step" : undefined}
          className={`rounded px-2 py-1 text-[12px] ${i < index ? "bg-brand-50 text-ink" : i === index ? "bg-brand-500 font-semibold text-white" : "bg-surface-sunken text-ink-muted"}`}>
          {i < index && <CheckCircle2 size={12} className="mr-1 inline" aria-hidden />}{s.label}
        </li>
      ))}
    </ol>
  );
}

/* ================================================================== Cockpit */
export function CockpitPage() {
  const nav = useNavigate();
  const { has } = useAuth();
  const [wave, setWave] = useState("");
  const [create, setCreate] = useState(false);
  const meta = useQuery({ queryKey: ["transition-meta"], queryFn: () => get<any>("/transition/meta") });
  const q = useQuery({ queryKey: ["transition-cases", wave], queryFn: () => get<any>("/transition/cases", wave ? { wave } : undefined), refetchInterval: 30_000 });
  if (q.isLoading || meta.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const stages = meta.data.stages as { code: string; label: string }[];
  const items = q.data.items as any[];
  const r = q.data.report;
  return (
    <>
      <PageHeader title="Migration cockpit" subtitle="Customers moving from the legacy platform: where each one is, and what blocks parity."
        actions={<>
          <select aria-label="Wave" className="input !w-auto" value={wave} onChange={(e) => setWave(e.target.value)}>
            <option value="">All waves</option>{r.waves.map((w: any) => <option key={w.wave} value={w.wave}>{w.wave} ({w.cases})</option>)}</select>
          {has("transition.manage") && <button className="btn btn-primary" onClick={() => setCreate(true)}>Open a migration case</button>}
        </>} />
      <div className="mb-4 grid grid-cols-2 gap-4 md:grid-cols-4">
        <Kpi label="Cases" value={items.length} />
        <Kpi label="Shadow running" value={items.filter((c) => c.stage === "shadow_running").length} />
        <Kpi label="Parity reached" value={items.filter((c) => c.stage === "parity_reached").length} toneName="ok" />
        <Kpi label="Live" value={items.filter((c) => ["live", "legacy_decommissioned"].includes(c.stage)).length} toneName="ok" />
      </div>
      {items.length === 0 ? <Card><Empty title="No migration cases yet" body="Open a case for each customer moving from the legacy platform." /></Card> : (
        <div className="mb-4 overflow-x-auto">
          <div className="grid min-w-[1100px] gap-2" style={{ gridTemplateColumns: `repeat(${stages.length}, minmax(0, 1fr))` }}>
            {stages.map((s) => {
              const col = items.filter((c) => c.stage === s.code);
              return (
                <section key={s.code} aria-label={s.label} className="rounded-md bg-surface-sunken p-2">
                  <h3 className="mb-2 text-[12px] font-semibold text-ink-muted">{s.label} <span className="num">({col.length})</span></h3>
                  <div className="space-y-2">
                    {col.map((c) => (
                      <button key={c.id} onClick={() => nav(`/transition/${c.id}`)} className="block w-full rounded border border-line bg-white p-2 text-left text-[12px] hover:border-brand-400"
                        style={{ borderLeft: `4px solid ${statusColor(c.readiness.ready ? "done" : c.stage === "shadow_running" ? "partial" : "pending")}` }}>
                        <div className="font-semibold">{c.company}</div>
                        <div className="text-ink-muted">{c.legacy_customer_ref} · {c.wave}</div>
                        {["shadow_running", "parity_reached"].includes(c.stage) && <div className="mt-1">Parity streak {c.readiness.streak} of {c.readiness.needed}</div>}
                        {c.connections.length > 0 && <div className="mt-1 text-ink-muted">{c.connections.map((x: any) => `${x.sdk_kind} ${humanize(x.mode)}`).join(", ")}</div>}
                        {c.pending_action && <div className="mt-1 text-warn">{humanize(c.pending_action)} waiting for approval</div>}
                      </button>
                    ))}
                  </div>
                </section>
              );
            })}
          </div>
        </div>
      )}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card title="Average days per stage">
          <BarsChart caption="Average days per stage" data={r.stages.map((s: any) => ({ stage: s.label, days: s.avg_days ?? 0 }))} x="stage" series={[{ key: "days", label: "Days" }]} height={200} />
        </Card>
        <Card title="Parity blockers by cause" bodyClass="">
          <SimpleTable caption="Parity blockers" rows={r.blockers} rowKey={(b: any) => b.cause} empty="Nothing is blocking parity." columns={[
            { key: "cause", header: "Cause" }, { key: "cases", header: "Cases", align: "right" }]} />
        </Card>
      </div>
      <NewCaseModal open={create} onClose={() => setCreate(false)} onCreated={(id) => nav(`/transition/${id}`)} />
    </>
  );
}

function NewCaseModal({ open, onClose, onCreated }: { open: boolean; onClose: () => void; onCreated: (id: string) => void }) {
  const [v, setV] = useState({ company_id: "", legacy_customer_ref: "", wave: "Wave 1", target_cutover_date: "" });
  const comps = useQuery({ queryKey: ["bank-companies-all"], queryFn: () => get<any>("/bank/companies", { page_size: 50 }), enabled: open });
  const m = useMutation({ mutationFn: () => post<any>("/transition/cases", { ...v, target_cutover_date: v.target_cutover_date || null }), onSuccess: (r) => onCreated(r.id) });
  const errs = fieldErrors(m.error);
  return (
    <Modal open={open} onClose={onClose} title="Open a migration case"
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={m.isPending || !v.company_id} onClick={() => m.mutate()}>Open case</button></>}>
      <div className="space-y-3">
        {m.isError && !Object.keys(errs).length && <ErrorBox error={m.error} />}
        <Field label="Company" required><Select value={v.company_id} onChange={(e) => setV({ ...v, company_id: e.target.value })}
          options={[{ value: "", label: "Choose a company" }, ...(comps.data?.items || []).map((c: any) => ({ value: c.id, label: `${c.display_name} (${c.company_code})` }))]} /></Field>
        <Field label="Legacy customer reference" required error={errs.legacy_customer_ref}><input className="input" value={v.legacy_customer_ref} onChange={(e) => setV({ ...v, legacy_customer_ref: e.target.value })} /></Field>
        <Field label="Wave"><input className="input" value={v.wave} onChange={(e) => setV({ ...v, wave: e.target.value })} /></Field>
        <Field label="Planned cutover date"><input className="input" type="date" value={v.target_cutover_date} onChange={(e) => setV({ ...v, target_cutover_date: e.target.value })} /></Field>
      </div>
    </Modal>
  );
}

/* ================================================================== Case page */
export function CaseDetailPage() {
  const { id } = useParams();
  const { has, me } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [tab, setTab] = useState("overview");
  const [switchAsk, setSwitchAsk] = useState<"cutover" | "rollback" | null>(null);
  const meta = useQuery({ queryKey: ["transition-meta"], queryFn: () => get<any>("/transition/meta") });
  const q = useQuery({ queryKey: ["transition-case", id], queryFn: () => get<any>(`/transition/cases/${id}`), refetchInterval: 15_000 });
  const refresh = () => qc.invalidateQueries({ queryKey: ["transition-case", id] });
  const sw = useMutation({
    mutationFn: ({ action, reason }: { action: string; reason: string }) => post<any>(`/transition/cases/${id}/${action}`, { reason }),
    onSuccess: (r) => { toast(r.message, "ok"); setSwitchAsk(null); refresh(); },
    onError: (e) => { toast(errText(e), "bad"); setSwitchAsk(null); },
  });
  if (q.isLoading || meta.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const c = q.data;
  const manage = has("transition.manage");
  const rd = c.readiness;
  return (
    <>
      <PageHeader title={c.company} back={{ to: "/transition", label: "Migration cockpit" }}
        subtitle={<>{c.legacy_customer_ref} · {c.wave} · route <strong>{humanize(c.route)}</strong>{c.target_cutover_date && <> · cutover planned {date(c.target_cutover_date)}</>}</>}
        actions={has("transition.cutover") && <>
          {c.route !== "live" && <button className="btn btn-primary" disabled={!rd.ready || !!c.pending_action} title={!rd.ready ? "Parity is not reached yet" : undefined}
            onClick={() => setSwitchAsk("cutover")}>Request cutover</button>}
          {c.route === "live" && <button className="btn btn-danger" disabled={!!c.pending_action} onClick={() => setSwitchAsk("rollback")}>Request rollback</button>}
        </>} />
      <div className="mb-4"><Stepper stages={meta.data.stages} index={c.stage_index} /></div>
      {c.pending_request && <div className="mb-4"><Alert tone="warn" title={`${humanize(c.pending_action)} is waiting for approval`}>
        {c.pending_request.maker_id === me?.user.id ? "Another person with approval rights must approve it." : <Link to="/approvals">Open approvals</Link>}</Alert></div>}
      {c.route === "live" && c.rollback_until && <div className="mb-4"><Alert tone="info" title="Live on TreasuryHub">Rollback to the legacy route is possible until {date(c.rollback_until)}.</Alert></div>}
      <Tabs active={tab} onChange={setTab} tabs={[{ key: "overview", label: "Overview" }, { key: "build", label: "Profile and artefacts" },
        { key: "runs", label: "Shadow runs", count: c.runs.length }, { key: "diffs", label: "Open differences", count: c.open_differences.length },
        { key: "rules", label: "Parity rules", count: c.rules.length }]} />
      {tab === "overview" && <Overview c={c} manage={manage} onSaved={refresh} />}
      {tab === "build" && <Build c={c} manage={manage} onSaved={refresh} importers={meta.data.importers} />}
      {tab === "runs" && <Runs c={c} manage={manage} onSaved={refresh} />}
      {tab === "diffs" && <OpenDiffs c={c} />}
      {tab === "rules" && <Rules c={c} manage={manage} onSaved={refresh} fields={meta.data.comparable_fields} kinds={meta.data.rule_kinds} />}
      <Confirm open={!!switchAsk} title={switchAsk === "cutover" ? `Cut ${c.company} over to TreasuryHub` : `Roll ${c.company} back to the legacy platform`}
        confirmLabel={switchAsk === "cutover" ? "Send for approval" : "Send rollback for approval"} danger={switchAsk === "rollback"} reason="required" busy={sw.isPending}
        onCancel={() => setSwitchAsk(null)} onConfirm={(reason) => sw.mutate({ action: switchAsk!, reason })}>
        {switchAsk === "cutover"
          ? <>Routes switch from shadow to live, and agents that allow remote configuration move to direct mode. A rollback route is recorded for 30 days. Another person must approve.</>
          : <>The customer goes back to the legacy route and TreasuryHub returns to shadow. {c.in_flight.length} payment(s) in flight stay on TreasuryHub and are not sent twice. Another person must approve.</>}
      </Confirm>
    </>
  );
}

function Overview({ c, manage, onSaved }: { c: any; manage: boolean; onSaved: () => void }) {
  const toast = useToast();
  const [rule, setRule] = useState(c.readiness_rule);
  const save = useMutation({ mutationFn: (body: any) => put(`/transition/cases/${c.id}`, body), onSuccess: () => { toast("Saved.", "ok"); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  const mode = useMutation({ mutationFn: ({ iid, m }: any) => post<any>(`/transition/installations/${iid}/mode`, { mode: m }), onSuccess: (r) => { toast(r.message, "ok"); onSaved(); },
    onError: (e) => toast(errText(e), "bad") });
  const rd = c.readiness;
  const CHECK = { contacts_confirmed: "Customer contacts confirmed", keys_imported: "SSH and PGP keys imported", rollback_route_tested: "Rollback route tested",
    customer_informed: "Customer told the cutover date" } as Record<string, string>;
  return (
    <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
      <Card title="Readiness" className="lg:col-span-2">
        <div className="mb-3 flex items-center gap-3">
          <Badge status={rd.ready ? "completed" : "pending"} label={rd.ready ? "Ready for cutover" : "Not ready"} />
          <span>{rd.streak} of {rd.needed} consecutive files at 100% counts and totals and at least {rd.field_parity_min}% field parity.</span>
        </div>
        <TrendChart caption="Parity per file" data={c.trend.map((t: any) => ({ file: t.input_name.replace(/\.csv$/i, ""), parity: t.parity_score ?? 0 }))} x="file"
          series={[{ key: "parity", label: "Field parity %" }]} height={200} />
        {manage && <div className="mt-3 flex flex-wrap items-end gap-2">
          <Field label="Consecutive files"><input className="input !w-24" type="number" min={1} max={60} value={rule.consecutive_files} onChange={(e) => setRule({ ...rule, consecutive_files: Number(e.target.value) })} /></Field>
          <Field label="Minimum field parity %"><input className="input !w-24" type="number" step="0.1" min={90} max={100} value={rule.field_parity_min} onChange={(e) => setRule({ ...rule, field_parity_min: Number(e.target.value) })} /></Field>
          <button className="btn" onClick={() => save.mutate({ readiness_rule: rule })}>Save rule</button>
        </div>}
      </Card>
      {(c.checklist.how_we_send || c.checklist.customer_file || c.checklist.customer_ready || c.checklist.customer_questions?.length > 0) && (
        <Card title="From the customer (Easy switch)">
          <div className="space-y-2 text-[14px]">
            {c.checklist.how_we_send && <p>Sends payments today: <strong>{humanize(c.checklist.how_we_send)}</strong>.</p>}
            {c.checklist.customer_file && <p>Showed us <strong>{c.checklist.customer_file.name}</strong> ({c.checklist.customer_file.rows} payments).</p>}
            {c.checklist.customer_mapping?.confirmed_at && (
              <div>
                <p>Confirmed these columns{c.checklist.customer_mapping.note ? `, with the note "${c.checklist.customer_mapping.note}"` : ""}:</p>
                <ul className="list-disc pl-5 text-[13px]">
                  {Object.entries(c.checklist.customer_mapping.fields || {}).map(([k, v]) => <li key={k}>{humanize(k.replace(/[._]/g, " "))}: {v ? `"${String(v)}"` : "not in their file"}</li>)}
                </ul>
              </div>
            )}
            {c.checklist.customer_questions?.map((x: any, i: number) => <p key={i}>Question: "{x.message}"</p>)}
            {c.checklist.customer_ready && <Alert tone="ok" title="The customer says they are ready">{c.checklist.customer_ready.message || "No message."}</Alert>}
          </div>
        </Card>
      )}
      <Card title="Cutover checklist">
        <div className="space-y-2">{Object.entries(CHECK).map(([k, label]) => (
          <Checkbox key={k} label={label} checked={!!c.checklist[k]} disabled={!manage} onChange={(v) => save.mutate({ checklist: { [k]: v } })} />))}</div>
      </Card>
      <Card title="Connections" className="lg:col-span-2" bodyClass="">
        <SimpleTable caption="Agent and SDK installations" rows={c.connections} empty="No agent or SDK has reported in yet." columns={[
          { key: "sdk_kind", header: "Kind", cell: (i: any) => humanize(i.sdk_kind) }, { key: "host_label", header: "Host" }, { key: "version", header: "Version" },
          { key: "mode", header: "Mode", cell: (i: any) => <>{humanize(i.mode)}{i.desired_mode && <span className="text-ink-muted"> (changing to {humanize(i.desired_mode)})</span>}</> },
          { key: "last_seen_at", header: "Last seen", cell: (i: any) => <span className={i.connected ? "" : "text-bad"}>{dateTime(i.last_seen_at)}</span> },
          { key: "act", header: "", cell: (i: any) => manage && i.sdk_kind === "agent" && i.remote_config_allowed ? (
            <select aria-label={`Change mode of ${i.host_label}`} className="input !w-auto" value="" onChange={(e) => e.target.value && mode.mutate({ iid: i.id, m: e.target.value })}>
              <option value="">Push a mode</option>{["direct", "dual_send", "shadow_only"].filter((m) => m !== i.mode).map((m) => <option key={m} value={m}>{humanize(m)}</option>)}</select>
          ) : null }]} />
        <div className="px-4 py-2 text-[12px] text-ink-muted">Channels: {c.channels.map((e: any) => `${e.name} (${humanize(e.status)})`).join(", ") || "none"}</div>
      </Card>
      <Card title="History">
        <ol className="space-y-1 text-[12px]">{[...c.stage_history].reverse().slice(0, 12).map((h: any, i: number) => (
          <li key={i}><span className="text-ink-muted">{dateTime(h.at)}</span> {humanize(h.to)}{h.note && <span className="text-ink-muted">: {h.note}</span>}</li>))}</ol>
      </Card>
      {c.route === "live" && c.in_flight.length > 0 && <Card title="Payments in flight" className="lg:col-span-3" bodyClass="">
        <SimpleTable caption="Payments in flight" rows={c.in_flight} columns={[{ key: "reference", header: "Reference", cell: (p: any) => <Link to={`/payments/${p.id}`}>{p.reference}</Link> },
          { key: "payment_type", header: "Type", cell: (p: any) => humanize(p.payment_type) }, { key: "status", header: "Status", cell: (p: any) => <Badge status={p.status} /> }]} />
      </Card>}
    </div>
  );
}

function FilePick({ label, onPick, accept, busy }: { label: string; onPick: (f: File) => void; accept?: string; busy?: boolean }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <button className="btn btn-sm" disabled={busy} onClick={() => ref.current?.click()}><Upload size={14} aria-hidden /> {label}</button>
      <input ref={ref} type="file" className="hidden" accept={accept} aria-label={label} onChange={(e) => { const f = e.target.files?.[0]; if (f) onPick(f); e.target.value = ""; }} />
    </>
  );
}

function Build({ c, manage, onSaved, importers }: { c: any; manage: boolean; onSaved: () => void; importers: string[] }) {
  const toast = useToast();
  const [kind, setKind] = useState("sample_input");
  const [importer, setImporter] = useState("");
  const [pairIn, setPairIn] = useState<File | null>(null);
  const [inference, setInference] = useState<any>(null);
  const [imported, setImported] = useState<any>(null);
  const fd = (o: Record<string, string | File>) => { const f = new FormData(); Object.entries(o).forEach(([k, v]) => f.append(k, v)); return f; };
  const art = useMutation({ mutationFn: (f: File) => upload<any>(`/transition/cases/${c.id}/artifacts`, fd({ kind, file: f })), onSuccess: (r) => { toast(r.message || "Added.", "ok"); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  const imp = useMutation({ mutationFn: (f: File) => upload<any>(`/transition/cases/${c.id}/import-profile`, fd(importer ? { importer, file: f } : { file: f })),
    onSuccess: (r) => { setImported(r); toast(`Imported ${r.translated} rules.`, "ok"); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  const pair = useMutation({ mutationFn: (out: File) => upload<any>(`/transition/cases/${c.id}/pairs`, fd({ input_file: pairIn!, output_file: out })),
    onSuccess: () => { toast("Example pair added.", "ok"); setPairIn(null); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  const infer = useMutation({ mutationFn: () => post<any>(`/transition/cases/${c.id}/infer`, { save: true }), onSuccess: (r) => { setInference(r); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  return (
    <div className="space-y-4">
      <Card title="Mapping profile" actions={c.profile && <Link className="btn btn-sm no-underline" to={`/mapping/profiles/${c.profile.id}`}>Open on the canvas <ArrowRight size={14} aria-hidden /></Link>}>
        {c.profile ? <KV cols={3} items={[["Profile", c.profile.name], ["Status", <Badge key="s" status={c.profile.status} />], ["Draft waiting", c.profile.draft_version_id ? "Yes" : "No"]]} />
          : <p className="text-ink-muted">No profile yet. Import the legacy export, or infer one from example pairs.</p>}
      </Card>
      {manage && <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Card title="Import the legacy profile export">
          <p className="mb-2 text-ink-muted">CSV field-map sheets, XML map exports and fixed-width layout sheets. Rules that cannot be translated appear on the canvas marked "needs review".</p>
          <div className="flex items-end gap-2">
            <Field label="Export shape"><Select value={importer} onChange={(e) => setImporter(e.target.value)} options={[{ value: "", label: "Detect it" }, ...importers.map((i) => ({ value: i, label: humanize(i) }))]} /></Field>
            <FilePick label="Choose the export" onPick={(f) => imp.mutate(f)} busy={imp.isPending} />
          </div>
          {imported && <div className="mt-3 space-y-2">
            <Alert tone={imported.untranslated.length ? "warn" : "ok"} title={`${imported.translated} rules translated, ${imported.untranslated.length} need review`} />
            {imported.untranslated.length > 0 && <SimpleTable caption="Rules that need review" rows={imported.untranslated} rowKey={(_r: any, i) => String(i)} columns={[
              { key: "legacy_target", header: "Legacy field" }, { key: "rule", header: "Rule", cell: (u: any) => <code className="text-[12px]">{u.rule}</code> }, { key: "reason", header: "Why" }]} />}
          </div>}
        </Card>
        <Card title="Example pairs">
          <p className="mb-2 text-ink-muted">A legacy input file and the output the legacy platform produced from it. More pairs give higher confidence.</p>
          <div className="flex flex-wrap items-center gap-2">
            {!pairIn ? <FilePick label="1. Choose the input file" onPick={setPairIn} /> : <>
              <span className="chip tone-ok">{pairIn.name}</span><FilePick label="2. Choose its legacy output" onPick={(f) => pair.mutate(f)} busy={pair.isPending} />
              <button className="btn btn-ghost btn-sm" onClick={() => setPairIn(null)}>Start again</button></>}
            <button className="btn btn-primary btn-sm" disabled={!c.pairs.length || infer.isPending} onClick={() => infer.mutate()}><FlaskConical size={14} aria-hidden /> Infer the mapping from {c.pairs.length} pair(s)</button>
          </div>
          {c.pairs.length > 0 && <ul className="mt-2 text-[12px] text-ink-muted">{c.pairs.map((p: any) => <li key={p.id}>{p.label}</li>)}</ul>}
        </Card>
      </div>}
      {inference && <Card title={`Inferred mapping: ${inference.overall_confidence}% overall, proven on ${inference.records} records in ${inference.files} files`} bodyClass="">
        {inference.unexplained.length > 0 && <div className="p-3"><Alert tone="warn" title="Fields it could not explain">{inference.unexplained.join(", ")}</Alert></div>}
        <SimpleTable caption="Field confidence" rows={inference.fields} rowKey={(f: any) => f.target} columns={[
          { key: "target", header: "Field", cell: (f: any) => <code className="text-[12px]">{f.target}</code> },
          { key: "rule", header: "Rule found", cell: (f: any) => f.expr ? <code className="text-[12px]">{f.expr}</code> : f.const !== null ? <span>Constant {String(f.const)}</span> : <span className="text-bad">Not explained</span> },
          { key: "confidence", header: "Confidence", align: "right", cell: (f: any) => <span className={f.confidence < 100 ? "text-warn" : ""}>{f.confidence}%</span> },
          { key: "proven_on", header: "Proven on", align: "right", cell: (f: any) => `${f.proven_on} of ${f.total}` },
          { key: "failing", header: "Example it missed", cell: (f: any) => f.failing?.[0] ? <span className="text-[12px]">expected <code>{f.failing[0].expected}</code>, got <code>{f.failing[0].got}</code></span> : "" }]} />
      </Card>}
      <Card title="Legacy artefacts" actions={manage && <div className="flex items-center gap-2">
        <select aria-label="Artefact kind" className="input !w-auto" value={kind} onChange={(e) => setKind(e.target.value)}>
          {["sample_input", "legacy_output", "filename_convention", "channel_config", "legacy_profile_export"].map((k) => <option key={k} value={k}>{humanize(k)}</option>)}</select>
        <FilePick label="Add" onPick={(f) => art.mutate(f)} busy={art.isPending} /></div>} bodyClass="">
        <SimpleTable caption="Legacy artefacts" rows={c.artifacts} empty="Nothing collected yet." columns={[
          { key: "kind", header: "Kind", cell: (a: any) => humanize(a.kind) }, { key: "file_name", header: "File" }, { key: "notes", header: "Notes" },
          { key: "created_at", header: "Added", cell: (a: any) => dateTime(a.created_at) }]} />
      </Card>
    </div>
  );
}

function Runs({ c, manage, onSaved }: { c: any; manage: boolean; onSaved: () => void }) {
  const nav = useNavigate();
  const toast = useToast();
  const [legacy, setLegacy] = useState<File | null>(null);
  const run = useMutation({
    mutationFn: (f: File) => { const d = new FormData(); d.append("file", f); if (legacy) d.append("legacy_output", legacy); return upload<any>(`/transition/cases/${c.id}/shadow`, d); },
    onSuccess: (r) => { toast(`Shadow run of ${r.input_name}: ${humanize(r.verdict)}.`, r.verdict === "error" || r.verdict === "mismatch" ? "bad" : "ok"); setLegacy(null); onSaved(); },
    onError: (e) => toast(errText(e), "bad"),
  });
  const all = useMutation({ mutationFn: () => post<any>(`/transition/cases/${c.id}/rerun-all`), onSuccess: (r) => { toast(`Ran ${r.items.length} file(s) again. Streak ${r.readiness.streak} of ${r.readiness.needed}.`, "ok"); onSaved(); },
    onError: (e) => toast(errText(e), "bad") });
  return (
    <Card title="Shadow runs" actions={manage && <div className="flex flex-wrap items-center gap-2">
      <FilePick label={legacy ? `Legacy output: ${legacy.name}` : "Legacy output (optional)"} onPick={setLegacy} />
      <FilePick label="Run a customer file in shadow" onPick={(f) => run.mutate(f)} busy={run.isPending} />
      <button className="btn btn-sm" disabled={all.isPending || !c.runs.length} onClick={() => all.mutate()}><RefreshCw size={14} aria-hidden /> Run every file again with the current draft</button>
    </div>} bodyClass="">
      <p className="px-4 pt-3 text-[12px] text-ink-muted">Shadow runs build the outbound file and stop. Nothing is sent to the processors.</p>
      <SimpleTable caption="Shadow runs" rows={c.runs} empty="No shadow runs yet." onRowClick={(r: any) => nav(`/transition/${c.id}/runs/${r.id}`)} columns={[
        { key: "input_name", header: "Customer file" }, { key: "business_date", header: "Business date", cell: (r: any) => date(r.business_date) },
        { key: "source", header: "Came from", cell: (r: any) => humanize(r.source) },
        { key: "verdict", header: "Verdict", cell: (r: any) => <Badge status={VERDICT[r.verdict]} label={humanize(r.verdict)} /> },
        { key: "parity_score", header: "Field parity", align: "right", cell: (r: any) => pct(r.parity_score) },
        { key: "hard_checks_ok", header: "Counts and totals", cell: (r: any) => r.hard_checks_ok === null ? "-" : r.hard_checks_ok ? "Match" : <span className="text-bad">Differ</span> },
        { key: "top_issue", header: "Main difference", cell: (r: any) => r.error || r.top_issue || "" },
        { key: "created_at", header: "Run", cell: (r: any) => dateTime(r.created_at) }]} />
    </Card>
  );
}

function OpenDiffs({ c }: { c: any }) {
  const latest = c.runs.find((r: any) => r.issue_count > 0);
  return (
    <Card title="Open differences in the last ten files" bodyClass="">
      <SimpleTable caption="Open differences" rows={c.open_differences} rowKey={(d: any) => d.field} empty="No open differences. Accepted differences are listed under parity rules." columns={[
        { key: "label", header: "Field" }, { key: "files", header: "Files", align: "right" }, { key: "records", header: "Records", align: "right" },
        { key: "example", header: "Example", cell: (d: any) => d.example ? <span className="text-[12px]">legacy <code>{String(d.example.legacy)}</code>, TreasuryHub <code>{String(d.example.new)}</code></span> : "" },
        { key: "go", header: "", cell: (d: any) => <div className="flex gap-1">
          {latest && <Link className="btn btn-sm no-underline" to={`/transition/${c.id}/runs/${latest.id}?field=${d.field}`}>See the diff</Link>}
          {d.canonical && c.profile && <Link className="btn btn-sm no-underline" to={`/mapping/profiles/${c.profile.id}?focus=${d.canonical}`}>Open on the canvas</Link>}</div> }]} />
    </Card>
  );
}

function Rules({ c, manage, onSaved, fields, kinds }: { c: any; manage: boolean; onSaved: () => void; fields: any[]; kinds: string[] }) {
  const toast = useToast();
  const [v, setV] = useState({ rule: "ignore_field", field: "header.file_creation_date", reason: "", amount: "", how: "upper_strip" });
  const add = useMutation({ mutationFn: () => post<any>(`/transition/cases/${c.id}/rules`, { rule: v.rule, field: v.field, reason: v.reason,
    amount: v.rule === "tolerance" ? Number(v.amount) : undefined, how: v.rule === "normalise" ? v.how : undefined }),
    onSuccess: (r) => { toast(r.message, "ok"); setV({ ...v, reason: "" }); onSaved(); }, onError: (e) => toast(errText(e), "bad") });
  const rm = useMutation({ mutationFn: (rid: string) => del(`/transition/cases/${c.id}/rules/${rid}`), onSuccess: () => { toast("Rule removed. Runs were compared again.", "ok"); onSaved(); } });
  const errs = fieldErrors(add.error);
  return (
    <div className="space-y-4">
      <Card title="Accepted differences" bodyClass="">
        <p className="px-4 pt-3 text-[12px] text-ink-muted">These differences are left out of the parity score and listed separately on each run. Amounts, routing and account numbers can never be ignored.</p>
        <SimpleTable caption="Parity rules" rows={c.rules} columns={[
          { key: "rule", header: "Rule", cell: (r: any) => humanize(r.rule) }, { key: "field", header: "Field", cell: (r: any) => fields.find((f) => f.field === r.config.field)?.label || r.config.field },
          { key: "reason", header: "Reason" },
          { key: "rm", header: "", cell: (r: any) => manage ? <button className="btn btn-ghost btn-sm" aria-label="Remove rule" onClick={() => rm.mutate(r.id)}><Trash2 size={14} aria-hidden /></button> : null }]} />
      </Card>
      {manage && <Card title="Add a rule">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-4">
          <Field label="Rule"><Select value={v.rule} onChange={(e) => setV({ ...v, rule: e.target.value })} options={kinds.map((k) => ({ value: k, label: humanize(k) }))} /></Field>
          <Field label="Field"><Select value={v.field} onChange={(e) => setV({ ...v, field: e.target.value })} options={fields.map((f) => ({ value: f.field, label: f.label }))} /></Field>
          {v.rule === "tolerance" && <Field label="Tolerance"><input className="input" type="number" value={v.amount} onChange={(e) => setV({ ...v, amount: e.target.value })} /></Field>}
          {v.rule === "normalise" && <Field label="Normalise by"><Select value={v.how} onChange={(e) => setV({ ...v, how: e.target.value })}
            options={["upper_strip", "digits_only", "strip_leading_zeros", "alnum"].map((h) => ({ value: h, label: humanize(h) }))} /></Field>}
          <Field label="Reason" error={errs.reason} className="md:col-span-2"><input className="input" value={v.reason} onChange={(e) => setV({ ...v, reason: e.target.value })} placeholder="Why this difference is acceptable" /></Field>
        </div>
        {add.isError && !Object.keys(errs).length && <div className="mt-2"><ErrorBox error={add.error} /></div>}
        <div className="mt-3"><button className="btn btn-primary" disabled={add.isPending} onClick={() => add.mutate()}>Add rule</button></div>
      </Card>}
    </div>
  );
}

/* ================================================================== Shadow run diff view */
export function RunDetailPage() {
  const { id, rid } = useParams();
  const params = new URLSearchParams(location.search);
  const [focus, setFocus] = useState<string | null>(params.get("field"));
  const [onlyDiff, setOnlyDiff] = useState(true);
  const q = useQuery({ queryKey: ["shadow-run", rid], queryFn: () => get<any>(`/transition/cases/${id}/runs/${rid}`) });
  const cs = useQuery({ queryKey: ["transition-case", id], queryFn: () => get<any>(`/transition/cases/${id}`) });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const r = q.data;
  const d = r.diff || {};
  const issues = (d.issues || []) as any[];
  const records = ((d.records || []) as any[]).filter((x) => !onlyDiff || x.differ.length);
  const profileId = cs.data?.profile?.id;
  const ENTRY = ["transaction_code", "routing", "account", "amount", "individual_id", "name", "addenda"];
  return (
    <>
      <PageHeader title={`Shadow run of ${r.input_name}`} back={{ to: `/transition/${id}`, label: "Migration case" }}
        subtitle={<>{dateTime(r.created_at)} · <Badge status={VERDICT[r.verdict]} label={humanize(r.verdict)} /> · field parity {pct(r.parity_score)}</>}
        actions={<>
          {["input", "legacy", "new"].map((w) => (w !== "legacy" || r.legacy_output_file_id) && (w !== "new" || r.new_output_file_id) &&
            <button key={w} className="btn btn-sm" onClick={() => download(`/transition/cases/${id}/runs/${rid}/download/${w}`)}><Download size={14} aria-hidden /> {({ input: "Customer file", legacy: "Legacy output", new: "TreasuryHub output" } as any)[w]}</button>)}
        </>} />
      {r.error && <div className="mb-4"><Alert tone="bad" title="The run failed">{r.error}</Alert></div>}
      {r.verdict === "waiting" && <div className="mb-4"><Alert tone="info" title="Waiting for the legacy output">Drop the legacy platform's output for this file on the case page. It is matched by file name.</Alert></div>}
      {d.hard && <div className="mb-4 grid grid-cols-1 gap-4 md:grid-cols-3">
        {Object.entries(d.hard as Record<string, any>).map(([k, v]) => <Kpi key={k} label={humanize(k)} value={v.ok ? "Match" : "Differ"} toneName={v.ok ? "ok" : "bad"}
          sub={`Legacy ${v.legacy}, TreasuryHub ${v.new}`} />)}
      </div>}
      {issues.length > 0 && <Card title="Differences grouped by field" className="mb-4">
        <div className="space-y-3">{issues.map((i) => <IssueRow key={i.field} caseId={id!} runId={rid!} issue={i} profileId={profileId} focused={focus === i.field} onFocus={() => setFocus(i.field)} />)}</div>
      </Card>}
      {(d.ignored || []).length > 0 && <Card title="Accepted differences (not scored)" className="mb-4">
        <ul className="text-[13px]">{d.ignored.map((g: any) => <li key={g.field}><code className="text-[12px]">{g.field}</code>: {g.reason}</li>)}</ul></Card>}
      {d.records && <Card title="Records side by side" actions={<Checkbox label="Only records with differences" checked={onlyDiff} onChange={setOnlyDiff} />} bodyClass="">
        <div className="overflow-auto">
          <table className="w-full border-collapse text-[12px]">
            <caption className="sr-only">Legacy and TreasuryHub records side by side; differing fields are marked</caption>
            <thead><tr><th className="th">#</th><th className="th">Side</th>{ENTRY.map((k) => <th key={k} className="th">{humanize(k)}</th>)}</tr></thead>
            <tbody>
              {records.map((x) => ["legacy", "new"].map((side) => (
                <tr key={`${x.index}-${side}`} className={side === "new" ? "border-b border-line" : ""}>
                  {side === "legacy" && <td className="td" rowSpan={2}>{x.index}</td>}
                  <td className="td text-ink-muted">{side === "legacy" ? "Legacy" : "TreasuryHub"}</td>
                  {ENTRY.map((k) => {
                    const differ = x.differ.includes(`entry.${k}`);
                    const val = x[side]?.[k];
                    return <td key={k} className={`td font-mono ${differ ? "bg-bad-bg font-semibold" : ""} ${focus === `entry.${k}` ? "outline outline-2 outline-brand-400" : ""}`}
                      aria-label={differ ? `${humanize(k)} differs: ${val}` : undefined}>{val === null || val === undefined ? "" : String(val)}</td>;
                  })}
                </tr>
              )))}
              {!records.length && <tr><td className="td text-ink-muted" colSpan={ENTRY.length + 2}>No records to show.</td></tr>}
            </tbody>
          </table>
        </div>
      </Card>}
    </>
  );
}

function IssueRow({ caseId, runId, issue, profileId, focused, onFocus }: { caseId: string; runId: string; issue: any; profileId?: string; focused: boolean; onFocus: () => void }) {
  const [ex, setEx] = useState<any>(null);
  const explain = useMutation({ mutationFn: () => get<any>(`/transition/cases/${caseId}/runs/${runId}/explain`, { field: issue.field }), onSuccess: setEx });
  return (
    <div className={`rounded border p-3 ${focused ? "border-brand-400" : "border-line"}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <button className="text-left font-semibold" onClick={onFocus}>{issue.label} <span className="font-normal text-ink-muted">differs on {issue.differ} of {issue.compared} records</span></button>
        <div className="flex gap-1">
          <button className="btn btn-sm" disabled={explain.isPending} onClick={() => explain.mutate()}><Sparkles size={14} aria-hidden /> Explain</button>
          {issue.canonical && profileId && <Link className="btn btn-sm no-underline" to={`/mapping/profiles/${profileId}?focus=${issue.canonical}`}>Open on the canvas</Link>}
        </div>
      </div>
      <ul className="mt-1 text-[12px]">{issue.examples.slice(0, 3).map((e: any, i: number) => (
        <li key={i}>{e.record}: legacy <code>{String(e.legacy)}</code>, TreasuryHub <code>{String(e.new)}</code></li>))}</ul>
      {ex && <div className="mt-2"><Alert tone="info" title={ex.source === "ai" ? "AI explanation. Check before you change the mapping." : "What the rules see"}>
        <p>{ex.explanation}</p>
        {ex.suggested_expr && <p className="mt-1">Suggested expression for <code>{ex.node}</code>: <code className="break-all">{ex.suggested_expr}</code></p>}
        {ex.suggested_expr && profileId && <Link className="btn btn-sm mt-2 no-underline" to={`/mapping/profiles/${profileId}?focus=${ex.node}&suggest=${encodeURIComponent(ex.suggested_expr)}`}>
          <Play size={14} aria-hidden /> Try it on the canvas</Link>}
      </Alert></div>}
    </div>
  );
}

/* ================================================================== Customer: Moving to TreasuryHub */
export function MovingPage() {
  const toast = useToast();
  const { has } = useAuth();
  const [result, setResult] = useState<any>(null);
  const [cfg, setCfg] = useState({ host_label: "ERP-SERVER-01", mode: "dual_send", watch_folder: "C:/ERP/export", pattern: "*.csv",
    legacy_folder: "C:/ERP/legacy_pickup", acks_folder: "C:/ERP/acks", remote_config_allowed: true });
  const [yamlOut, setYamlOut] = useState<any>(null);
  const q = useQuery({ queryKey: ["moving"], queryFn: () => get<any>("/moving") });
  const test = useMutation({ mutationFn: (f: File) => { const d = new FormData(); d.append("file", f); return upload<any>("/moving/self-test", d); },
    onSuccess: (r) => { setResult(r); q.refetch(); }, onError: (e) => toast(errText(e), "bad") });
  const build = useMutation({ mutationFn: () => post<any>("/moving/agent-config", cfg), onSuccess: setYamlOut, onError: (e) => toast(errText(e), "bad") });
  const dl = (path: string, name: string) => download(path, "GET", name).catch((e) => toast(errText(e), "bad"));
  const saveYaml = () => {
    const url = URL.createObjectURL(new Blob([yamlOut.yaml], { type: "text/yaml" }));
    const a = document.createElement("a"); a.href = url; a.download = "agent.yaml"; document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const m = q.data;
  if (!m.in_transition) return (<><PageHeader title="Moving to TreasuryHub" /><Card><Empty title="Your company is already on TreasuryHub" body="There is nothing to move." /></Card></>);
  const canTech = has("settings.sdk.manage") || has("settings.api.manage") || has("ip.file.upload");
  const set = (k: string, v: any) => { setCfg((c) => ({ ...c, [k]: v })); setYamlOut(null); };
  const current = m.journey.find((j: any) => j.current);
  return (
    <>
      <PageHeader title="Moving to TreasuryHub" subtitle={m.target_cutover_date ? `Planned switch-over: ${date(m.target_cutover_date)}.` : "Your bank will agree the switch-over date with you."}
        help={<p>Seven steps, from API credentials to retiring the old connection. The full guide, with the agent, SDK and command line
          instructions, is in <Link to="/guides/moving-to-treasuryhub">Guides, Moving to TreasuryHub</Link>.</p>} />
      <div className="mb-4"><Stepper stages={m.stages} index={m.stage_index} /></div>
      <div className="mb-4"><Alert tone="info" title="Not technical?">Use <Link to="/switch">Easy switch</Link>. It has five plain steps in your browser and nothing to install. This page is for your developers.</Alert></div>
      <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
        <Card title="Your journey" className="xl:col-span-2" actions={<Link className="btn btn-sm no-underline" to="/guides/moving-to-treasuryhub">Read the full guide</Link>}>
          {current && <p className="mb-3 text-[14px]">Next: <strong>{current.title}</strong>.</p>}
          <ol className="space-y-3">
            {m.journey.map((j: any, i: number) => (
              <li key={j.code} className={`flex gap-3 rounded-md border p-3 ${j.current ? "border-brand-500 bg-brand-50" : "border-line"}`} aria-current={j.current ? "step" : undefined}>
                <span className={`mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-full text-[12px] font-semibold ${j.done ? "bg-brand-500 text-white" : "border border-line-strong"}`}>
                  {j.done ? <CheckCircle2 size={14} aria-label="Done" /> : i + 1}
                </span>
                <div>
                  <div className="font-medium">{j.title} {j.done && <span className="sr-only">(done)</span>}</div>
                  <p className="text-[13px] text-ink-muted">{j.how}</p>
                  {j.link && !j.done && <Link className="btn btn-sm mt-2 no-underline" to={j.link}>{j.link_label} <ArrowRight size={14} aria-hidden /></Link>}
                </div>
              </li>
            ))}
          </ol>
        </Card>
        <div className="space-y-4">
          <Card title="Side-by-side results">
            <Kpi label="Files in a row that match" value={`${m.readiness.streak ?? 0} of ${m.readiness.needed ?? 10}`} toneName={m.readiness.ready ? "ok" : undefined} />
            {m.blockers.length > 0 && <div className="mt-3"><div className="label mb-1">Differences your bank is working on</div>
              <ul className="ml-4 list-disc text-[13px]">{m.blockers.map((b: any) => <li key={b.cause}>{b.cause} ({b.files} files)</li>)}</ul></div>}
          </Card>
          <Card title="What changes for you">
            <ul className="ml-4 list-disc space-y-1 text-[13px]">{m.what_changes.map((w: string, i: number) => <li key={i}>{w}</li>)}</ul>
            {m.planned_note && <p className="mt-2 text-ink-muted">{m.planned_note}</p>}
          </Card>
        </div>
        <Card title="1. Download" className="xl:col-span-3" bodyClass="">
          <SimpleTable caption="Downloads" rows={m.downloads} rowKey={(d: any) => d.kind} columns={[
            { key: "label", header: "Package" }, { key: "for", header: "Use it when" },
            { key: "kind", header: "", cell: (d: any) => <button className="btn btn-sm" onClick={() => dl(`/moving/downloads/${d.kind}`, `treasuryhub-${d.kind}.zip`)}><Download size={14} aria-hidden /> Download</button> }]} />
          <p className="px-4 py-2 text-[12px] text-ink-muted">Each package has an INSTALL.txt with the steps. The agent package also has an agent.yaml filled in for your company.</p>
        </Card>
        <Card title="2. Build the agent configuration" className="xl:col-span-2">
          {!canTech ? <p className="text-ink-muted">Your IT team does this step.</p> : (
            <form className="grid grid-cols-1 gap-3 md:grid-cols-2" onSubmit={(e) => { e.preventDefault(); build.mutate(); }}>
              <Field label="Computer name" help="Shown to your bank so they know which server is sending."><input className="input" value={cfg.host_label} onChange={(e) => set("host_label", e.target.value)} /></Field>
              <Field label="Mode"><Select value={cfg.mode} onChange={(e) => set("mode", e.target.value)}
                options={[{ value: "dual_send", label: "Dual send (start here)" }, { value: "shadow_only", label: "Shadow only (testing)" }, { value: "direct", label: "Direct (after switch-over)" }]} /></Field>
              <Field label="Folder your ERP writes payment files to"><input className="input" value={cfg.watch_folder} onChange={(e) => set("watch_folder", e.target.value)} /></Field>
              <Field label="File name pattern" help="For example AP_*.csv"><input className="input" value={cfg.pattern} onChange={(e) => set("pattern", e.target.value)} /></Field>
              {cfg.mode === "dual_send" && <Field label="Folder your current platform picks files up from"><input className="input" value={cfg.legacy_folder} onChange={(e) => set("legacy_folder", e.target.value)} /></Field>}
              <Field label="Folder for acknowledgements"><input className="input" value={cfg.acks_folder} onChange={(e) => set("acks_folder", e.target.value)} /></Field>
              <div className="md:col-span-2"><Checkbox label="Let the bank change the mode on switch-over day" checked={cfg.remote_config_allowed} onChange={(v: boolean) => set("remote_config_allowed", v)} /></div>
              <div className="md:col-span-2"><button className="btn btn-primary" disabled={build.isPending}>Build agent.yaml</button></div>
            </form>
          )}
          {yamlOut && <div className="mt-4 space-y-2">
            {!yamlOut.has_client && <Alert tone="warn" title="No API client yet">Create one under My Settings, API clients and devices, then build again. The file has a placeholder for now.</Alert>}
            <p className="text-[13px] text-ink-muted">{yamlOut.mode_help}</p>
            <pre className="max-h-[280px] overflow-auto rounded-md bg-surface-alt p-3 text-[12px]" aria-label="agent.yaml">{yamlOut.yaml}</pre>
            <div className="flex gap-2"><button className="btn" onClick={saveYaml}><Download size={14} aria-hidden /> Save agent.yaml</button>
              <button className="btn btn-ghost" onClick={() => navigator.clipboard?.writeText(yamlOut.yaml).then(() => toast("Copied."))}>Copy</button></div>
            <p className="text-[12px] text-ink-muted">Put your API client secret in secret.txt next to agent.yaml. Then run treasuryhub-agent --config agent.yaml --once to try it.</p>
          </div>}
        </Card>
        <Card title="3. Test a file">
          <p className="mb-2 text-[13px] text-ink-muted">Send a real file from your ERP. TreasuryHub reads and checks it exactly as it will after the switch, and sends nothing to the processors.</p>
          {has("ip.file.upload") || has("settings.sdk.manage") ? <FilePick label="Choose a file" onPick={(f) => test.mutate(f)} busy={test.isPending} />
            : <p className="text-ink-muted">Ask your administrator or IT team to run the test.</p>}
          <button className="btn btn-ghost btn-sm mt-2" onClick={() => dl("/moving/sample", "sample.csv")}><Download size={14} aria-hidden /> No file to hand? Get an example</button>
          {result && <div className="mt-3"><Alert tone={result.error || result.rejected ? "warn" : "ok"} title={result.message}>
            {result.issues?.length > 0 && <ul className="ml-4 list-disc">{result.issues.slice(0, 5).map((i: any, k: number) => <li key={k}>Row {i.row}: {i.message}</li>)}</ul>}
          </Alert></div>}
        </Card>
        <Card title="Your connections" className="xl:col-span-3" bodyClass="" actions={<Link className="btn btn-sm no-underline" to="/settings/devices">API credentials</Link>}>
          <SimpleTable caption="Connections" rows={m.connections} empty="No agent or SDK has connected yet. It appears here within a minute of starting." columns={[
            { key: "sdk_kind", header: "Kind", cell: (i: any) => humanize(i.sdk_kind) }, { key: "host_label", header: "Computer" }, { key: "version", header: "Version" },
            { key: "mode", header: "Mode", cell: (i: any) => humanize(i.mode) }, { key: "last_seen_at", header: "Last seen", cell: (i: any) => dateTime(i.last_seen_at) }]} />
          {m.api_clients.length > 0 && <p className="px-4 py-2 text-[12px] text-ink-muted">API clients: {m.api_clients.map((a: any) => `${a.name} (${a.client_id})`).join(", ")}</p>}
        </Card>
      </div>
    </>
  );
}
