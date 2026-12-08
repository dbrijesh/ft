import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { get, post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { RunIssues, RunRecords, RunSummary, TriagePanel, useRun } from "./RunParts";

/* ================================================================== Profiles */
export function ProfilesPage() {
  const nav = useNavigate();
  const { has } = useAuth();
  const [f, setF] = useState({ q: "", status: "", target: "" });
  const targets = useQuery({ queryKey: ["map-targets"], queryFn: () => get<any[]>("/mapping/targets"), staleTime: 300_000 });
  return (
    <>
      <PageHeader title="Mapping profiles" subtitle="How each kind of file is read, mapped and checked. Published versions are used for live files."
        actions={has("mapping.profile.edit") && <Link to="/mapping/profiles/new" className="btn btn-primary no-underline"><Plus size={14} aria-hidden /> New profile</Link>} />
      <DataTable id="map-profiles" caption="Mapping profiles" endpoint="/mapping/profiles" query={f} initialSort="name"
        toolbar={
          <>
            <input aria-label="Search" className="input !w-48" placeholder="Name" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>{["draft", "pending_approval", "published", "retired"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
            <select aria-label="Output" className="input !w-auto" value={f.target} onChange={(e) => setF({ ...f, target: e.target.value })}>
              <option value="">All outputs</option>{(targets.data || []).map((t) => <option key={t.target} value={t.target}>{t.label}</option>)}
            </select>
          </>
        }
        onRowClick={(r) => nav(`/mapping/profiles/${r.id}`)}
        empty={{ title: "No profiles.", body: "Create one from a sample file." }}
        columns={[
          { key: "name", header: "Name", sortKey: "name" },
          { key: "source_kind", header: "Reads", cell: (r) => humanize(r.source_kind) },
          { key: "target_label", header: "Produces" },
          { key: "bank_wide", header: "Owner", cell: (r) => (r.bank_wide ? "Bank" : "Your company") },
          { key: "updated_at", header: "Changed", sortKey: "updated_at", cell: (r) => dateTime(r.updated_at) },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <Badge status={r.status} /> },
        ]} />
    </>
  );
}

/* ================================================================== Run detail */
export function RunPage() {
  const { id } = useParams();
  const { has, me } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const run = useRun(id);
  const [tab, setTab] = useState("records");
  const [cancel, setCancel] = useState(false);
  const [rerun, setRerun] = useState(false);
  const profiles = useQuery({ queryKey: ["map-profiles-pub"], queryFn: () => get<any>("/mapping/profiles", { status: "published", page_size: 50 }), enabled: rerun });
  const [pick, setPick] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["run", id] });
  const confirm = useMutation({ mutationFn: () => post<any>(`/mapping/runs/${id}/confirm`), onSuccess: (r) => { toast(r.message || "Sent."); refresh(); }, onError: (e: Error) => toast(e.message, "bad") });
  const doRerun = useMutation({
    mutationFn: () => post<any>(`/mapping/runs/${id}/rerun`, { profile_id: pick || undefined, reason: "Re-run from run page" }),
    onSuccess: (r) => { toast(r.message || "Re-run started."); setRerun(false); if (r.run_id) window.location.assign(`/mapping/runs/${r.run_id}`); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (run.isLoading) return <Skeleton rows={8} />;
  if (run.isError) return <ErrorBox error={run.error} />;
  const r = run.data;
  const bank = me?.realm === "bank";
  const canAct = has("mapping.profile.run") || has("sft.file.send") || has("positivepay.issue.manage") || bank;
  return (
    <>
      <PageHeader title={`File run ${r.input_name}`} back={{ to: bank ? "/ops/file-loads" : "/sft/transfers", label: bank ? "File loads" : "Sent files" }}
        subtitle={r.profile_name ? `Profile ${r.profile_name}${r.profile_version_no ? `, version ${r.profile_version_no}` : ""}` : undefined}
        actions={
          <>
            {canAct && ["failed", "review", "completed", "rejected"].includes(r.status) && <button className="btn" onClick={() => setRerun(true)}>Run again</button>}
            {canAct && r.status === "review" && <button className="btn" onClick={() => setCancel(true)}>Cancel</button>}
            {r.can_confirm && canAct && <button className="btn btn-primary" disabled={confirm.isPending} onClick={() => confirm.mutate()}>Confirm and send</button>}
          </>
        } />
      <Card className="mb-4"><RunSummary run={r} /></Card>
      {r.status === "failed" && <div className="mb-4"><TriagePanel runId={r.id} /></div>}
      {r.deliveries?.length > 0 && (
        <Card title="Deliveries" className="mb-4" bodyClass="">
          <SimpleTable caption="Delivery attempts" rows={r.deliveries}
            columns={[
              { key: "attempt_no", header: "Attempt", align: "right" }, { key: "at", header: "When", cell: (d) => dateTime(d.at) },
              { key: "status", header: "Result", cell: (d) => <Badge status={d.status} /> }, { key: "response", header: "Response" },
              { key: "next_retry_at", header: "Next try", cell: (d) => dateTime(d.next_retry_at) },
            ]} />
        </Card>
      )}
      {r.stats?.records_out !== undefined && (
        <>
          <Tabs tabs={[{ key: "records", label: "Records" }, { key: "issues", label: "Issues", count: r.stats?.issues }, { key: "lineage", label: "Lineage" }]} active={tab} onChange={setTab} />
          {tab === "records" && <RunRecords run={r} canFix={r.status === "review" && canAct} />}
          {tab === "issues" && <RunIssues runId={r.id} />}
          {tab === "lineage" && (
            <DataTable id="run-lineage" caption="Lineage" endpoint={`/mapping/runs/${r.id}/lineage`} exportable={false} empty={{ title: "No lineage recorded." }}
              columns={[{ key: "output", header: "Output record", cell: (l) => <span className="font-mono">{l.output}</span> }, { key: "source_rows", header: "From source rows", cell: (l) => l.source_rows.join(", ") }]} />
          )}
        </>
      )}
      <Confirm open={cancel} title="Cancel this run?" confirmLabel="Cancel run" danger reason="optional" onCancel={() => setCancel(false)}
        onConfirm={async (reason) => { try { const x = await post<any>(`/mapping/runs/${id}/cancel`, { reason }); toast(x.message || "Run cancelled."); } catch (e: any) { toast(e.message, "bad"); } setCancel(false); refresh(); }}>
        Nothing from this file will be sent.
      </Confirm>
      <Modal open={rerun} onClose={() => setRerun(false)} title="Run the file again"
        footer={<><button className="btn" onClick={() => setRerun(false)}>Cancel</button><button className="btn btn-primary" onClick={() => doRerun.mutate()} disabled={doRerun.isPending}>Run again</button></>}>
        <p className="mb-3">The same file is read again. Use a different profile if the first one did not fit.</p>
        <Field label="Profile"><Select value={pick} onChange={(e) => setPick(e.target.value)} placeholder="Same profile, latest published version" options={(profiles.data?.items || []).map((p: any) => ({ value: p.id, label: p.name }))} /></Field>
      </Modal>
    </>
  );
}

/* ================================================================== Lookups */
export function LookupsPage() {
  const { has, me } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["lookups"], queryFn: () => get<any[]>("/mapping/lookups") });
  const [edit, setEdit] = useState<any>(null);
  const can = has("mapping.lookup.manage");
  const save = useMutation({
    mutationFn: () => post<any>("/mapping/lookups", { name: edit.name, rows: edit.rows.filter((r: any) => r.key !== "" || r.value !== ""), bank_wide: edit.bank_wide }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["lookups"] }); setEdit(null); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <>
      <PageHeader title="Lookup tables" subtitle="Key and value lists that mapping expressions read with lookup('table', key). Every save keeps the previous version."
        actions={can && <button className="btn btn-primary" onClick={() => setEdit({ name: "", rows: [{ key: "", value: "" }], bank_wide: false, isNew: true })}><Plus size={14} aria-hidden /> New table</button>} />
      <Card bodyClass="">
        {q.isLoading ? <Skeleton /> : q.isError ? <ErrorBox error={q.error} /> : (
          <SimpleTable caption="Lookup tables" rows={q.data || []} empty="No lookup tables yet."
            columns={[
              { key: "name", header: "Name", cell: (t) => <span className="font-mono">{t.name}</span> },
              { key: "rows", header: "Rows", align: "right", cell: (t) => t.rows.length },
              { key: "bank_wide", header: "Owner", cell: (t) => (t.bank_wide ? "Bank" : "Your company") },
              { key: "versions", header: "Version", align: "right" },
              { key: "updated_at", header: "Changed", cell: (t) => dateTime(t.updated_at) },
              { key: "act", header: "", cell: (t) => can && (!t.bank_wide || me?.realm === "bank") && <button className="btn btn-sm" onClick={() => setEdit({ ...t, rows: t.rows.map((r: any) => ({ ...r })) })}>Edit</button> },
            ]} />
        )}
      </Card>
      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit?.isNew ? "New lookup table" : `Edit ${edit?.name}`} size="lg"
        footer={<><button className="btn" onClick={() => setEdit(null)}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Save table</button></>}>
        {edit && (
          <div className="space-y-3">
            {edit.isNew && <Field label="Name" required help="Letters, numbers and underscores."><input className="input font-mono" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} data-autofocus /></Field>}
            {edit.isNew && me?.realm === "bank" && <Checkbox label="Bank-wide: every company can use it" checked={edit.bank_wide} onChange={(v) => setEdit({ ...edit, bank_wide: v })} />}
            <table className="w-full">
              <thead><tr><th className="th">Key</th><th className="th">Value</th><th className="th"><span className="sr-only">Remove</span></th></tr></thead>
              <tbody>
                {edit.rows.map((r: any, i: number) => (
                  <tr key={i}>
                    <td className="td"><input aria-label={`Key ${i + 1}`} className="input font-mono" value={r.key} onChange={(e) => { const rows = [...edit.rows]; rows[i] = { ...r, key: e.target.value }; setEdit({ ...edit, rows }); }} /></td>
                    <td className="td"><input aria-label={`Value ${i + 1}`} className="input" value={typeof r.value === "object" ? JSON.stringify(r.value) : r.value ?? ""} onChange={(e) => { const rows = [...edit.rows]; rows[i] = { ...r, value: e.target.value }; setEdit({ ...edit, rows }); }} /></td>
                    <td className="td"><button className="btn btn-ghost btn-sm" aria-label={`Remove row ${i + 1}`} onClick={() => setEdit({ ...edit, rows: edit.rows.filter((_: any, j: number) => j !== i) })}><Trash2 size={14} aria-hidden /></button></td>
                  </tr>
                ))}
              </tbody>
            </table>
            <button className="btn btn-sm" onClick={() => setEdit({ ...edit, rows: [...edit.rows, { key: "", value: "" }] })}><Plus size={14} aria-hidden /> Add row</button>
            <label className="btn btn-sm cursor-pointer">Import from CSV
              <input type="file" accept=".csv,.txt" className="sr-only" aria-label="Import lookup rows from a CSV file" onChange={async (e) => {
                const f = e.target.files?.[0]; e.target.value = ""; if (!f) return;
                const lines = (await f.text()).split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
                const rows = lines.map((l) => { const i = l.indexOf(","); return i < 0 ? { key: l, value: "" } : { key: l.slice(0, i).trim().replace(/^"|"$/g, ""), value: l.slice(i + 1).trim().replace(/^"|"$/g, "") }; })
                  .filter((r, i) => !(i === 0 && r.key.toLowerCase() === "key" && r.value.toLowerCase() === "value"));
                setEdit((cur: any) => ({ ...cur, rows: [...cur.rows.filter((r: any) => r.key !== "" || r.value !== ""), ...rows] }));
                toast(`${rows.length} rows added. Check them, then save.`);
              }} />
            </label>
            {edit.history?.length > 0 && <Alert tone="info">{edit.history.length} earlier version(s) are kept in the history.</Alert>}
          </div>
        )}
      </Modal>
    </>
  );
}
