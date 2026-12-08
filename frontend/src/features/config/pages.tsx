import { useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { History, Plus, Upload } from "lucide-react";
import { get, post, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, Select } from "@/components/ui/Form";
import { FilenamePreview, LayoutRuler } from "./Previews";
import { Confirm, Drawer, Modal, useToast } from "@/components/ui/Overlay";

type FieldSpec = { name: string; label: string; type: string; options?: string[]; required?: boolean; pattern?: string };

/* ================================================================== Table list and change requests */
export function ConfigPage() {
  const tables = useQuery({ queryKey: ["config-tables"], queryFn: () => get<any[]>("/config/tables") });
  const [status, setStatus] = useState("pending_approval");
  const changes = useQuery({ queryKey: ["config-changes", status], queryFn: () => get<any[]>("/config/changes/list", { status }) });
  return (
    <>
      <PageHeader title="Bank configuration" subtitle="Reference data and settings. Every change needs a second bank user and can take effect later." />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card title="Tables" bodyClass="">
          {tables.isLoading ? <Skeleton /> : tables.isError ? <ErrorBox error={tables.error} /> : (
            <ul>{tables.data!.map((t) => <li key={t.key}><Link to={`/config/${t.key}`} className="block border-b border-line px-4 py-3 no-underline hover:bg-surface-alt">{t.label}</Link></li>)}</ul>
          )}
        </Card>
        <Card title="Change requests" className="lg:col-span-2" bodyClass="">
          <div className="px-4 pt-3"><Tabs active={status} onChange={setStatus} tabs={[{ key: "pending_approval", label: "Waiting for approval" }, { key: "scheduled", label: "Scheduled" }, { key: "all", label: "All" }]} /></div>
          {changes.isLoading ? <Skeleton /> : (
            <SimpleTable caption="Change requests" rows={changes.data || []} empty="No change requests."
              columns={[
                { key: "created_at", header: "Requested", cell: (c) => dateTime(c.created_at) }, { key: "table_label", header: "Table" },
                { key: "key", header: "Key", cell: (c) => <span className="font-mono">{c.key}</span> }, { key: "op", header: "Change", cell: (c) => humanize(c.op) },
                { key: "effective_from", header: "Takes effect", cell: (c) => (c.effective_from ? dateTime(c.effective_from) : "When approved") },
                { key: "status", header: "Status", cell: (c) => <Badge status={c.status} /> },
              ]} />
          )}
          <p className="px-4 py-3 text-[13px] text-ink-muted">Approve or reject change requests from <Link to="/approvals">Approvals</Link>.</p>
        </Card>
      </div>
    </>
  );
}

/* ================================================================== One table */
export function ConfigTablePage() {
  const { table } = useParams();
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: ["config-tables"], queryFn: () => get<any[]>("/config/tables") });
  const [qs, setQs] = useState("");
  const [asOf, setAsOf] = useState("");
  const q = useQuery({ queryKey: ["config", table, qs, asOf], queryFn: () => get<any>(`/config/${table}`, { q: qs, as_of: asOf ? `${asOf}T00:00:00` : undefined }) });
  const [edit, setEdit] = useState<{ op: "create" | "update"; key?: string; values: Record<string, any> } | null>(null);
  const [remove, setRemove] = useState<any>(null);
  const [hist, setHist] = useState<string | null>(null);
  const [imp, setImp] = useState(false);
  const can = has("config.change");
  const tmeta = meta.data?.find((t) => t.key === table);
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const d = q.data;
  const fields: FieldSpec[] = d.fields;
  const pendingKeys = new Set(d.pending.map((p: any) => p.key));
  const fmt = (f: FieldSpec, v: any) => (v === null || v === undefined ? "" : f.type === "bool" ? (v ? "Yes" : "No") : typeof v === "object" ? JSON.stringify(v) : String(v));
  return (
    <>
      <PageHeader title={d.label} back={{ to: "/config", label: "Bank configuration" }}
        actions={can && (
          <>
            {tmeta?.bulk && <button className="btn" onClick={() => setImp(true)}><Upload size={14} aria-hidden /> Import CSV</button>}
            <button className="btn btn-primary" onClick={() => setEdit({ op: "create", values: Object.fromEntries(fields.map((f) => [f.name, f.type === "bool" ? false : f.type === "list" || f.type === "flags" ? [] : ""])) })}><Plus size={14} aria-hidden /> Add row</button>
          </>
        )} />
      {d.pending.length > 0 && <div className="mb-4"><Alert tone="info" title={`${d.pending.length} change(s) to this table are waiting for approval.`}>{d.pending.map((p: any) => `${humanize(p.op)} ${p.key}`).join(", ")}</Alert></div>}
      <Card bodyClass="">
        <div className="flex flex-wrap items-end gap-3 border-b border-line p-3">
          <input aria-label="Search" className="input !w-56" placeholder="Search" value={qs} onChange={(e) => setQs(e.target.value)} />
          <Field label="As of date" help="See the table as it was or will be."><input type="date" className="input !w-auto" value={asOf} onChange={(e) => setAsOf(e.target.value)} /></Field>
        </div>
        <SimpleTable caption={d.label} rows={d.rows} empty="No rows."
          columns={[
            ...fields.slice(0, 6).map((f) => ({ key: f.name, header: f.label, cell: (r: any) => <span className={f.name === tmeta?.key_field ? "font-mono" : ""}>{fmt(f, r.values[f.name])}</span> })),
            { key: "effective_from", header: "Since", cell: (r: any) => dateTime(r.effective_from) },
            { key: "act", header: "", cell: (r: any) => (
              <div className="flex justify-end gap-1">
                {pendingKeys.has(r.config_key) && <span className="chip tone-warn">Change pending</span>}
                <button className="btn btn-ghost btn-sm" aria-label={`History of ${r.config_key}`} onClick={() => setHist(r.config_key)}><History size={14} aria-hidden /></button>
                {can && !pendingKeys.has(r.config_key) && <button className="btn btn-sm" onClick={() => setEdit({ op: "update", key: r.config_key, values: { ...r.values } })}>Edit</button>}
                {can && !pendingKeys.has(r.config_key) && <button className="btn btn-sm" onClick={() => setRemove(r)}>Remove</button>}
              </div>
            ) },
          ]} />
      </Card>
      {d.scheduled.length > 0 && (
        <Card title="Scheduled changes" className="mt-4" bodyClass="">
          <SimpleTable caption="Scheduled" rows={d.scheduled} columns={[
            { key: "config_key", header: "Key", cell: (r: any) => <span className="font-mono">{r.config_key}</span> },
            { key: "effective_from", header: "Takes effect", cell: (r: any) => dateTime(r.effective_from) },
            { key: "values", header: "Values", cell: (r: any) => (r.deleted ? "Removed" : fields.map((f) => `${f.label}: ${fmt(f, r.values[f.name])}`).join("; ")) },
          ]} />
        </Card>
      )}
      {edit && <EditModal table={table!} fields={fields} edit={edit} onClose={() => setEdit(null)} />}
      <Confirm open={!!remove} title={`Remove ${remove?.config_key}?`} confirmLabel="Send for approval" danger reason="required" onCancel={() => setRemove(null)}
        onConfirm={async (note) => { try { const r = await post<any>(`/config/${table}/changes`, { op: "delete", key: remove.config_key, note }); toast(r.message); qc.invalidateQueries({ queryKey: ["config", table] }); } catch (e: any) { toast(e.message, "bad"); } setRemove(null); }}>
        The row stops applying once the change is approved. Its history is kept.
      </Confirm>
      <HistoryDrawer table={table!} keyName={hist} fields={fields} onClose={() => setHist(null)} canRestore={can} />
      {imp && <ImportModal table={table!} onClose={() => setImp(false)} />}
    </>
  );
}

function FieldInput({ f, value, onChange }: { f: FieldSpec; value: any; onChange: (v: any) => void }) {
  switch (f.type) {
    case "bool": return <Checkbox label={f.label} checked={!!value} onChange={onChange} />;
    case "int": return <input type="number" className="input num" value={value ?? ""} onChange={(e) => onChange(e.target.value === "" ? null : Number(e.target.value))} />;
    case "date": return <input type="date" className="input" value={value || ""} onChange={(e) => onChange(e.target.value)} />;
    case "time": return <input type="time" className="input" value={value || ""} onChange={(e) => onChange(e.target.value)} />;
    case "datetime": return <input type="datetime-local" className="input" value={(value || "").slice(0, 16)} onChange={(e) => onChange(e.target.value || null)} />;
    case "select": return <Select value={value || ""} onChange={(e) => onChange(e.target.value)} placeholder="Choose" options={(f.options || []).map((o) => ({ value: o, label: humanize(o) }))} />;
    case "list": return <input className="input" value={(value || []).join(", ")} onChange={(e) => onChange(e.target.value.split(",").map((s) => s.trim()).filter(Boolean))} />;
    case "flags": return (
      <div className="flex flex-wrap gap-3">{(f.options || []).map((o) => {
        const cur = value || {};
        const on = Array.isArray(cur) ? cur.includes(o) : !!cur[o];
        return <Checkbox key={o} label={humanize(o)} checked={on} onChange={(v) => onChange(Array.isArray(cur) ? (v ? [...cur, o] : cur.filter((x: string) => x !== o)) : { ...cur, [o]: v })} />;
      })}</div>
    );
    case "json": return <textarea className="input font-mono text-[13px]" rows={3} value={typeof value === "string" ? value : JSON.stringify(value ?? null)} onChange={(e) => { try { onChange(JSON.parse(e.target.value)); } catch { onChange(e.target.value); } }} />;
    default: return <input className="input" value={value ?? ""} onChange={(e) => onChange(e.target.value)} />;
  }
}

function EditModal({ table, fields, edit, onClose }: { table: string; fields: FieldSpec[]; edit: { op: string; key?: string; values: Record<string, any> }; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [values, setValues] = useState(edit.values);
  const [when, setWhen] = useState("");
  const [note, setNote] = useState("");
  const [errs, setErrs] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => post<any>(`/config/${table}/changes`, { op: edit.op, key: edit.key, values, effective_from: when ? new Date(when).toISOString() : null, note }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["config", table] }); onClose(); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); },
  });
  return (
    <Modal open onClose={onClose} title={edit.op === "create" ? "Add row" : `Edit ${edit.key}`} size="lg"
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>Send for approval</button></>}>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {fields.map((f) => (
          f.type === "bool" ? <div key={f.name} className="sm:col-span-2"><FieldInput f={f} value={values[f.name]} onChange={(v) => setValues({ ...values, [f.name]: v })} /></div> : (
            <Field key={f.name} label={f.label} required={f.required} error={errs[f.name] || errs[`values.${f.name}`]} className={f.type === "json" || f.type === "flags" ? "sm:col-span-2" : ""}>
              <FieldInput f={f} value={values[f.name]} onChange={(v) => setValues({ ...values, [f.name]: v })} />
            </Field>
          )
        ))}
        {table === "vendor_profiles" && <>
          <FilenamePreview label="Next payment filenames" pattern={values.filename_pay_pattern || ""} profileName={values.profile_name || ""} />
          <FilenamePreview label="Next acknowledgement filenames" pattern={values.filename_ack_pattern || ""} profileName={values.profile_name || ""} />
        </>}
        {table === "fixed_layouts" && <LayoutRuler layout={values.record_types_json} />}
        <Field label="Takes effect" help="Leave blank to apply as soon as it is approved."><input type="datetime-local" className="input" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
        <Field label="Note for the approver"><input className="input" value={note} onChange={(e) => setNote(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}

function HistoryDrawer({ table, keyName, fields, onClose, canRestore }: { table: string; keyName: string | null; fields: FieldSpec[]; onClose: () => void; canRestore: boolean }) {
  const toast = useToast();
  const q = useQuery({ queryKey: ["config-hist", table, keyName], queryFn: () => get<any[]>(`/config/${table}/history/${encodeURIComponent(keyName!)}`), enabled: !!keyName });
  const restore = async (r: any) => {
    try { const x = await post<any>(`/config/${table}/changes`, { op: "restore", key: keyName, restore_row_id: r.id, note: "Restore earlier version" }); toast(x.message); }
    catch (e: any) { toast(e.message, "bad"); }
  };
  return (
    <Drawer open={!!keyName} onClose={onClose} title={`History of ${keyName}`} width="max-w-2xl">
      {q.isLoading ? <Skeleton /> : (
        <ol className="space-y-3">
          {(q.data || []).map((r) => (
            <li key={r.id} className="rounded-lg border border-line p-3">
              <div className="mb-1 flex items-center justify-between text-[13px]">
                <span>{dateTime(r.effective_from)}{r.effective_to ? ` to ${dateTime(r.effective_to)}` : " onward"}{r.deleted && <span className="ml-1 chip tone-neutral">Removed</span>}</span>
                {canRestore && r.effective_to && !r.deleted && <button className="btn btn-sm" onClick={() => restore(r)}>Restore this version</button>}
              </div>
              <dl className="grid grid-cols-3 gap-1 text-[13px]">{fields.map((f) => <div key={f.name} className="contents"><dt className="text-ink-muted">{f.label}</dt><dd className="col-span-2 break-all">{typeof r.values[f.name] === "object" ? JSON.stringify(r.values[f.name]) : String(r.values[f.name] ?? "")}</dd></div>)}</dl>
              {r.change_note && <p className="mt-1 text-[12px] text-ink-muted">{r.change_note}</p>}
            </li>
          ))}
        </ol>
      )}
    </Drawer>
  );
}

function ImportModal({ table, onClose }: { table: string; onClose: () => void }) {
  const toast = useToast();
  const ref = useRef<HTMLInputElement>(null);
  const [when, setWhen] = useState("");
  const [res, setRes] = useState<any>(null);
  const go = useMutation({
    mutationFn: () => { const fd = new FormData(); fd.append("file", ref.current!.files![0]); if (when) fd.append("effective_from", `${when}T00:00:00`); return upload<any>(`/config/${table}/import`, fd); },
    onSuccess: (r) => { setRes(r); toast(r.message, r.errors.length ? "bad" : "ok"); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <Modal open onClose={onClose} title="Import rows from CSV" footer={<><button className="btn" onClick={onClose}>Close</button><button className="btn btn-primary" disabled={go.isPending} onClick={() => ref.current?.files?.length ? go.mutate() : toast("Choose a file first.", "bad")}>Import</button></>}>
      <div className="space-y-3">
        <p>The first line must hold the column names. Each line becomes a change request for approval.</p>
        <Field label="CSV file" required><input ref={ref} type="file" accept=".csv" className="input" /></Field>
        <Field label="Takes effect on"><input type="date" className="input" value={when} onChange={(e) => setWhen(e.target.value)} /></Field>
        {res?.errors?.length > 0 && <Alert tone="bad" title="Some lines were not imported."><ul>{res.errors.slice(0, 10).map((e: any) => <li key={e.line}>Line {e.line}: {e.message}</li>)}</ul></Alert>}
      </div>
    </Modal>
  );
}
