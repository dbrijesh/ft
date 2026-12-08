import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Sparkles, Trash2, Upload, Wand2 } from "lucide-react";
import { get, post, put, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { RunRecords, RunSummary, useRun } from "./RunParts";
import { loadVersionCanvas, MappingCanvas } from "./Canvas";

type FM = { target: string; expr?: string | null; const?: unknown };
type Def = {
  source: Record<string, any>; fingerprint: Record<string, any>; target: string; field_mappings: FM[]; aggregate: any; validations: any[];
  grouping: { by: string[] }; error_policy: string; control_totals: any; routing: { route_id: string | null }; defaults: Record<string, any>;
};
const EMPTY: Def = {
  source: { kind: "delimited", encoding: "utf-8", delimiter: ",", quote: '"', header_rows: 1, skip_footer_rows: 0, fixed_width_columns: [] },
  fingerprint: { required_headers: [] }, target: "canonical_payment", field_mappings: [], aggregate: null, validations: [], grouping: { by: [] },
  error_policy: "reject_rows", control_totals: null, routing: { route_id: null }, defaults: {},
};
const RULES = ["required", "routing_valid", "range", "business_day", "unique", "regex", "in", "iban_valid", "bic_valid", "max_length", "not_past"];

export function StudioPage() {
  const { id } = useParams();
  const isNew = !id;
  const nav = useNavigate();
  const qc = useQueryClient();
  const toast = useToast();
  const { has, me } = useAuth();
  const prof = useQuery({ queryKey: ["map-profile", id], queryFn: () => get<any>(`/mapping/profiles/${id}`), enabled: !isNew });
  const targets = useQuery({ queryKey: ["map-targets"], queryFn: () => get<any[]>("/mapping/targets"), staleTime: 300_000 });
  const funcs = useQuery({ queryKey: ["map-funcs"], queryFn: () => get<any[]>("/mapping/functions"), staleTime: 300_000 });
  const routes = useQuery({ queryKey: ["map-routes"], queryFn: () => get<any[]>("/mapping/routes"), staleTime: 300_000 });
  const [params] = useSearchParams();
  const focus = params.get("focus");
  const suggestExpr = params.get("suggest");
  const [tab, setTab] = useState(focus ? "canvas" : "source");
  const [canvas, setCanvas] = useState<any>(null);
  const [canvasInit, setCanvasInit] = useState<{ ready: boolean; graph: any }>({ ready: isNew, graph: null });
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [def, setDef] = useState<Def>(EMPTY);
  const [sample, setSample] = useState<any>(null);
  const [sampleId, setSampleId] = useState<string | null>(null);
  const [errs, setErrs] = useState<{ field: string; message: string }[]>([]);
  const [dirty, setDirty] = useState(false);
  const [testRunId, setTestRunId] = useState<string | null>(null);
  const [publish, setPublish] = useState(false);
  const [retire, setRetire] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const loaded = useRef(false);

  useEffect(() => {
    if (!prof.data || loaded.current) return;
    loaded.current = true;
    const p = prof.data;
    const v = p.versions.find((x: any) => x.id === (p.draft_version_id || p.current_version_id)) || p.versions[0];
    setName(p.name);
    setDesc(p.description || "");
    if (v) setDef({ ...EMPTY, ...v.definition });
    setSampleId(p.sample_file_id);
    setCanvas(null);
    if (v?.has_canvas) loadVersionCanvas(p.id, v.id).then((g) => { setCanvas(g); setCanvasInit({ ready: true, graph: g }); }).catch(() => setCanvasInit({ ready: true, graph: null }));
    else setCanvasInit({ ready: true, graph: null });
  }, [prof.data]);

  const storedSample = useQuery({ queryKey: ["map-sample", sampleId], queryFn: () => get<any>(`/mapping/samples/${sampleId}`),
    enabled: !!sampleId && !sample, staleTime: 300_000, retry: false });
  useEffect(() => { if (storedSample.data && !sample) setSample(storedSample.data); }, [storedSample.data]); // eslint-disable-line react-hooks/exhaustive-deps
  const copy = useMutation({
    mutationFn: () => post<any>(`/mapping/profiles/${id}/copy`, {}),
    onSuccess: (r) => { toast(r.message); loaded.current = false; setSample(null); nav(`/mapping/profiles/${r.id}`); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const upd = (patch: Partial<Def>) => { setDef((d) => ({ ...d, ...patch })); setDirty(true); setCanvas(null); };
  const tschema = targets.data?.find((t) => t.target === def.target);
  const headers: string[] = sample?.headers || def.fingerprint.required_headers || [];
  const canEdit = isNew ? has("mapping.profile.edit") : !!prof.data?.can_edit;

  const sniff = useMutation({
    mutationFn: (f: File) => { const fd = new FormData(); fd.append("file", f); return upload<any>("/mapping/sniff", fd); },
    onSuccess: (r) => {
      setSample(r);
      setSampleId(r.sample_file_id);
      setDef((d) => ({ ...d, source: { ...d.source, ...r.source }, fingerprint: { ...d.fingerprint, required_headers: r.headers.slice(0, 6) } }));
      setDirty(true);
      if (!name) setName(r.file_name.replace(/\.[^.]+$/, ""));
      if (r.error) toast(r.error, "bad");
    },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const suggest = useMutation({
    mutationFn: (useAi: boolean) => post<any>("/mapping/suggest", { target: def.target, headers, columns: sample?.columns || [], rows: (sample?.rows || []).slice(0, 5).map((r: any) => r.values), use_ai: useAi }),
    onSuccess: (r) => {
      const have = new Set(def.field_mappings.map((m) => m.target));
      const add = r.suggestions.filter((s: any) => !have.has(s.target)).map((s: any) => ({ target: s.target, expr: s.expr, _why: s.reason, _conf: s.confidence }));
      upd({ field_mappings: [...def.field_mappings, ...add] });
      toast(add.length ? `${add.length} suggestion(s) added${r.ai_used ? " with AI help" : ""}. Check each one.` : "No new suggestions.");
    },
  });
  const save = useMutation({
    mutationFn: () => {
      const clean = { ...def, field_mappings: def.field_mappings.map(({ target, expr, const: c }) => (expr ? { target, expr } : { target, const: c })) };
      return isNew
        ? post<any>("/mapping/profiles", { name, description: desc, definition: clean, sample_file_id: sampleId, bank_wide: me?.realm === "bank", canvas })
        : put<any>(`/mapping/profiles/${id}`, { name, description: desc, definition: clean, expected_version: prof.data?.version, canvas });
    },
    onSuccess: (r) => {
      setErrs([]);
      setDirty(false);
      toast(r.message);
      if (isNew) nav(`/mapping/profiles/${r.id}`, { replace: true });
      else { loaded.current = false; qc.invalidateQueries({ queryKey: ["map-profile", id] }); }
    },
    onError: (e: any) => { setErrs(e.fieldErrors || []); toast(e.message, "bad"); },
  });
  const test = useMutation({
    mutationFn: () => post<any>(`/mapping/profiles/${id}/test`, { sample_file_id: sampleId }),
    onSuccess: (r) => { setTestRunId(r.run_id); setTab("test"); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const pub = useMutation({
    mutationFn: (note: string) => post<any>(`/mapping/profiles/${id}/publish`, { change_note: note }),
    onSuccess: (r) => { toast(r.message); setPublish(false); loaded.current = false; qc.invalidateQueries({ queryKey: ["map-profile", id] }); },
    onError: (e: any) => { setErrs(e.fieldErrors || []); toast(e.message, "bad"); setPublish(false); },
  });

  if (!isNew && prof.isLoading) return <Skeleton rows={10} />;
  if (prof.isError) return <ErrorBox error={prof.error} />;
  const p = prof.data;
  const errFor = (prefix: string) => errs.filter((e) => e.field === prefix).map((e) => e.message).join(" ");

  return (
    <>
      <PageHeader title={isNew ? "New mapping profile" : name || "Profile"} back={{ to: "/mapping/profiles", label: "Mapping profiles" }}
        subtitle={p && <span className="inline-flex items-center gap-2"><Badge status={p.status} />{p.target_label}{dirty && <span className="chip tone-warn">Unsaved changes</span>}</span>}
        actions={canEdit && (
          <>
            {!isNew && p?.status !== "retired" && has("mapping.profile.publish") && p?.status === "published" && <button className="btn btn-ghost" onClick={() => setRetire(true)}>Retire</button>}
            {!isNew && <button className="btn" disabled={dirty || test.isPending} title={dirty ? "Save first" : undefined} onClick={() => test.mutate()}>Test with sample</button>}
            {!isNew && has("mapping.profile.publish") && p?.draft_version_id && <button className="btn" disabled={dirty} onClick={() => setPublish(true)}>Publish</button>}
            <button className="btn btn-primary" disabled={save.isPending || (!dirty && !isNew)} onClick={() => save.mutate()}>Save draft</button>
          </>
        )} />
      {!isNew && p && !canEdit && (
        <div className="mb-4"><Alert tone="info" title={p.bank_wide ? "This profile belongs to the bank, so you can look but not change it" : "You can view this profile but not change it"}>
          {p.bank_wide && has("mapping.profile.edit")
            ? <div className="flex flex-wrap items-center gap-2">Make your own copy to edit it on the form or the canvas. The bank's profile stays as it is.
                <button className="btn btn-sm btn-primary" disabled={copy.isPending} onClick={() => copy.mutate()}>Make an editable copy</button></div>
            : "Ask someone with permission to edit mapping profiles."}
        </Alert></div>
      )}
      {errs.length > 0 && <div className="mb-4"><Alert tone="bad" title="The profile has problems."><ul className="list-disc pl-5">{errs.map((e, i) => <li key={i}>{e.message}</li>)}</ul></Alert></div>}
      <Tabs active={tab} onChange={setTab} tabs={[
        { key: "source", label: "Source file" }, { key: "map", label: "Field mapping", count: def.field_mappings.length }, { key: "canvas", label: "Canvas" },
        { key: "checks", label: "Checks", count: def.validations.length }, { key: "settings", label: "Settings" },
        ...(!isNew ? [{ key: "test", label: "Test run" }, { key: "versions", label: "Versions", count: p?.versions.length }] : []),
      ]} />

      {tab === "source" && (
        <div className="space-y-4">
          <Card title="Name">
            <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Profile name" required error={errFor("name")}><input className="input" disabled={!canEdit} value={name} onChange={(e) => { setName(e.target.value); setDirty(true); }} /></Field>
              <Field label="Produces">
                <Select value={def.target} disabled={!isNew} onChange={(e) => upd({ target: e.target.value, field_mappings: [] })} options={(targets.data || []).map((t) => ({ value: t.target, label: t.label }))} />
              </Field>
              <Field label="Description" className="sm:col-span-2"><input className="input" disabled={!canEdit} value={desc} onChange={(e) => { setDesc(e.target.value); setDirty(true); }} /></Field>
            </div>
          </Card>
          <Card title="Sample file" actions={canEdit && (
            <>
              <input ref={fileRef} id="studio-sample" type="file" className="sr-only" onChange={(e) => e.target.files?.[0] && sniff.mutate(e.target.files[0])} />
              <label htmlFor="studio-sample" className="btn btn-sm cursor-pointer"><Upload size={14} aria-hidden /> {sample ? "Replace sample" : "Upload sample"}</label>
            </>
          )}>
            {!sample && <p className="text-ink-muted">{sampleId ? "A sample file is stored with this profile. Upload it again to see its columns here." : "Upload a sample file. We detect its layout and columns."}</p>}
            {sniff.isPending && <Skeleton rows={3} />}
            {sample && (
              <div className="space-y-3">
                <div className="flex flex-wrap gap-2">{sample.columns.map((c: any) => <span key={c.name} className="chip tone-neutral" title={`Example: ${c.sample}`}>{c.name} <span className="text-ink-muted">{c.type}{c.pattern ? ` ${c.pattern}` : ""}</span></span>)}</div>
                <div className="max-h-72 overflow-auto rounded-lg border border-line">
                  <table className="w-full text-[13px]">
                    <thead><tr><th className="th">Row</th>{sample.headers.map((h: string) => <th key={h} className="th">{h}</th>)}</tr></thead>
                    <tbody>{sample.rows.slice(0, 10).map((r: any) => <tr key={r.no}><td className="td num">{r.no}</td>{sample.headers.map((h: string) => <td key={h} className="td">{String(r.values[h] ?? "")}</td>)}</tr>)}</tbody>
                  </table>
                </div>
              </div>
            )}
          </Card>
          <Card title="Layout">
            <div className="grid max-w-3xl grid-cols-2 gap-3 md:grid-cols-4">
              <Field label="File kind"><Select value={def.source.kind} disabled={!canEdit} onChange={(e) => upd({ source: { ...def.source, kind: e.target.value } })} options={["delimited", "fixed_width", "excel", "json", "xml"].map((k) => ({ value: k, label: humanize(k) }))} /></Field>
              {def.source.kind === "delimited" && <Field label="Delimiter"><input className="input font-mono" maxLength={2} value={def.source.delimiter === "\t" ? "\\t" : def.source.delimiter} onChange={(e) => upd({ source: { ...def.source, delimiter: e.target.value === "\\t" ? "\t" : e.target.value } })} /></Field>}
              <Field label="Header rows"><input type="number" min={0} max={20} className="input num" value={def.source.header_rows} onChange={(e) => upd({ source: { ...def.source, header_rows: Number(e.target.value) } })} /></Field>
              <Field label="Footer rows to skip"><input type="number" min={0} max={20} className="input num" value={def.source.skip_footer_rows} onChange={(e) => upd({ source: { ...def.source, skip_footer_rows: Number(e.target.value) } })} /></Field>
              {(def.source.kind === "json" || def.source.kind === "xml") && <Field label="Record path" className="col-span-2"><input className="input font-mono" value={def.source.record_path || ""} onChange={(e) => upd({ source: { ...def.source, record_path: e.target.value } })} /></Field>}
              {def.source.kind === "excel" && <Field label="Sheet"><input className="input" value={def.source.sheet || ""} onChange={(e) => upd({ source: { ...def.source, sheet: e.target.value || null } })} /></Field>}
              <Field label="Only rows where" className="col-span-2 md:col-span-4" help="Optional expression, for example col('Type') == 'PAY'." error={errFor("source.row_filter")}>
                <input className="input font-mono" value={def.source.row_filter || ""} onChange={(e) => upd({ source: { ...def.source, row_filter: e.target.value || null } })} />
              </Field>
            </div>
            {def.source.kind === "fixed_width" && (
              <div className="mt-4">
                <div className="label">Columns</div>
                {(def.source.fixed_width_columns || []).map((c: any, i: number) => (
                  <div key={i} className="mb-2 grid max-w-xl grid-cols-7 gap-2">
                    <input aria-label="Column name" className="input col-span-3" value={c.name} onChange={(e) => { const cols = [...def.source.fixed_width_columns]; cols[i] = { ...c, name: e.target.value }; upd({ source: { ...def.source, fixed_width_columns: cols } }); }} />
                    <input aria-label="Start" type="number" className="input num col-span-2" value={c.start} onChange={(e) => { const cols = [...def.source.fixed_width_columns]; cols[i] = { ...c, start: Number(e.target.value) }; upd({ source: { ...def.source, fixed_width_columns: cols } }); }} />
                    <input aria-label="Length" type="number" className="input num col-span-1" value={c.length} onChange={(e) => { const cols = [...def.source.fixed_width_columns]; cols[i] = { ...c, length: Number(e.target.value) }; upd({ source: { ...def.source, fixed_width_columns: cols } }); }} />
                    <button className="btn btn-ghost" aria-label="Remove column" onClick={() => upd({ source: { ...def.source, fixed_width_columns: def.source.fixed_width_columns.filter((_: any, j: number) => j !== i) } })}><Trash2 size={14} aria-hidden /></button>
                  </div>
                ))}
                <button className="btn btn-sm" onClick={() => upd({ source: { ...def.source, fixed_width_columns: [...(def.source.fixed_width_columns || []), { name: `col${(def.source.fixed_width_columns || []).length + 1}`, start: 1, length: 1 }] } })}><Plus size={14} aria-hidden /> Add column</button>
              </div>
            )}
          </Card>
        </div>
      )}

      {tab === "canvas" && tschema && canvasInit.ready && (
        <MappingCanvas def={def} headers={headers} fieldPaths={tschema.fields.map((f: any) => ({ path: f.path, label: f.label }))} sampleId={sampleId}
          canEdit={canEdit} targetLabel={tschema.label} initial={canvas ?? canvasInit.graph} focus={focus} suggest={suggestExpr} funcs={funcs.data || []}
          onApply={(d, g) => { setDef({ ...EMPTY, ...d }); setCanvas(g); setDirty(true); toast("Canvas applied. Save the draft to keep it."); }} />
      )}
      {tab === "map" && tschema && (
        <MappingEditor def={def} upd={upd} tschema={tschema} headers={headers} sampleRow={sample?.rows?.[0]?.values} errs={errs} canEdit={canEdit}
          funcs={funcs.data || []} onSuggest={(ai) => suggest.mutate(ai)} suggesting={suggest.isPending} aiEnabled={!!me?.ai_enabled} />
      )}

      {tab === "checks" && tschema && (
        <Card title="Checks on each record" actions={canEdit && <button className="btn btn-sm" onClick={() => upd({ validations: [...def.validations, { rule: "required", field: tschema.fields[0].path, severity: "error" }] })}><Plus size={14} aria-hidden /> Add check</button>}>
          {def.validations.length === 0 && <p className="text-ink-muted">No extra checks. Required fields and formats are always checked.</p>}
          <div className="space-y-3">
            {def.validations.map((v, i) => {
              const set = (patch: any) => { const vs = [...def.validations]; vs[i] = { ...v, ...patch }; upd({ validations: vs }); };
              return (
                <div key={i} className="grid grid-cols-2 gap-2 rounded-lg border border-line p-3 md:grid-cols-6">
                  <Field label="Rule"><Select value={v.rule} onChange={(e) => set({ rule: e.target.value })} options={RULES.map((r) => ({ value: r, label: humanize(r) }))} /></Field>
                  <Field label="Field" className="md:col-span-2"><Select value={v.field || ""} onChange={(e) => set({ field: e.target.value })} options={tschema.fields.map((f: any) => ({ value: f.path, label: f.label }))} /></Field>
                  {v.rule === "range" && <><Field label="Min"><input className="input num" value={v.min ?? ""} onChange={(e) => set({ min: e.target.value === "" ? null : Number(e.target.value) })} /></Field><Field label="Max"><input className="input num" value={v.max ?? ""} onChange={(e) => set({ max: e.target.value === "" ? null : Number(e.target.value) })} /></Field></>}
                  {v.rule === "regex" && <Field label="Pattern" className="md:col-span-2"><input className="input font-mono" value={v.pattern || ""} onChange={(e) => set({ pattern: e.target.value })} /></Field>}
                  {v.rule === "in" && <Field label="Allowed values" help="Comma separated." className="md:col-span-2"><input className="input" value={(v.values || []).join(",")} onChange={(e) => set({ values: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} /></Field>}
                  {v.rule === "max_length" && <Field label="Length"><input className="input num" value={v.length ?? ""} onChange={(e) => set({ length: Number(e.target.value) || null })} /></Field>}
                  <Field label="If it fails"><Select value={v.severity} onChange={(e) => set({ severity: e.target.value })} options={[{ value: "error", label: "Reject the record" }, { value: "warning", label: "Warn only" }]} /></Field>
                  <Field label="Only when" className="md:col-span-3" error={errFor(`validations.${i}.when`)}><input className="input font-mono" value={v.when || ""} onChange={(e) => set({ when: e.target.value || null })} /></Field>
                  <Field label="Message" className="md:col-span-2"><input className="input" value={v.message || ""} onChange={(e) => set({ message: e.target.value || null })} /></Field>
                  <div className="flex items-end"><button className="btn btn-ghost" aria-label={`Remove check ${i + 1}`} onClick={() => upd({ validations: def.validations.filter((_, j) => j !== i) })}><Trash2 size={14} aria-hidden /></button></div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {tab === "settings" && tschema && (
        <div className="space-y-4">
          <Card title="When records fail">
            <div className="max-w-md">
              <Select value={def.error_policy} disabled={!canEdit} onChange={(e) => upd({ error_policy: e.target.value })} options={[
                { value: "reject_rows", label: "Send the good records, leave out the rejected ones" },
                { value: "hold_for_review", label: "Hold the whole file for someone to review" },
                { value: "reject_file", label: "Reject the whole file" },
              ]} />
            </div>
          </Card>
          <Card title="Control totals" actions={<Checkbox label="Check control totals" checked={!!def.control_totals} onChange={(v) => upd({ control_totals: v ? { expect_count_from: "", expect_amount_from: "", amount_is_major_units: true } : null })} />}>
            {def.control_totals ? (
              <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
                <Field label="Expected count from" help="Expression over the footer, for example footer_row.col(2)."><input className="input font-mono" value={def.control_totals.expect_count_from || ""} onChange={(e) => upd({ control_totals: { ...def.control_totals, expect_count_from: e.target.value || null } })} /></Field>
                <Field label="Expected amount from"><input className="input font-mono" value={def.control_totals.expect_amount_from || ""} onChange={(e) => upd({ control_totals: { ...def.control_totals, expect_amount_from: e.target.value || null } })} /></Field>
                <Checkbox label="The amount is in dollars, not cents" checked={def.control_totals.amount_is_major_units} onChange={(v) => upd({ control_totals: { ...def.control_totals, amount_is_major_units: v } })} />
              </div>
            ) : <p className="text-ink-muted">Not checked.</p>}
          </Card>
          <Card title="Recognise files">
            <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Required headers" help="Comma separated. Used to pick this profile automatically."><input className="input" value={(def.fingerprint.required_headers || []).join(", ")} onChange={(e) => upd({ fingerprint: { ...def.fingerprint, required_headers: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) } })} /></Field>
              <Field label="File name pattern" help="Regular expression, optional."><input className="input font-mono" value={def.fingerprint.filename_pattern || ""} onChange={(e) => upd({ fingerprint: { ...def.fingerprint, filename_pattern: e.target.value || null } })} /></Field>
            </div>
          </Card>
          <Card title="Batching and delivery">
            <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
              <Field label="Batch records by" help="Records with the same values go in one batch."><input className="input font-mono" value={def.grouping.by.join(", ")} onChange={(e) => upd({ grouping: { by: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) } })} /></Field>
              <Field label="Deliver to"><Select value={def.routing.route_id || ""} onChange={(e) => upd({ routing: { route_id: e.target.value || null } })} placeholder="Default route for this output" options={(routes.data || []).filter((r) => r.target_format === def.target || !r.target_format).map((r) => ({ value: r.id, label: r.name }))} /></Field>
            </div>
          </Card>
        </div>
      )}

      {tab === "test" && <TestPanel runId={testRunId} onRun={() => test.mutate()} busy={test.isPending} dirty={dirty} />}
      {tab === "versions" && p && <Versions p={p} />}

      <Confirm open={publish} title="Publish this version?" confirmLabel="Publish" reason="optional" busy={pub.isPending} onCancel={() => setPublish(false)} onConfirm={(note) => pub.mutate(note)}>
        Live files use the published version. If your bank requires approval, it goes to an approver first.
      </Confirm>
      {retire && p && <RetireModal p={p} onClose={() => setRetire(false)} />}
    </>
  );
}

function MappingEditor({ def, upd, tschema, headers, sampleRow, errs, canEdit, funcs, onSuggest, suggesting, aiEnabled }: {
  def: Def; upd: (p: Partial<Def>) => void; tschema: any; headers: string[]; sampleRow?: Record<string, any>; errs: { field: string; message: string }[];
  canEdit: boolean; funcs: any[]; onSuggest: (ai: boolean) => void; suggesting: boolean; aiEnabled: boolean;
}) {
  const [help, setHelp] = useState(false);
  const mapped = new Set(def.field_mappings.map((m) => m.target));
  const missing = tschema.fields.filter((f: any) => f.required && !mapped.has(f.path) && !(f.path in def.defaults) && f.path !== "payment_type");
  const unmapped = tschema.fields.filter((f: any) => !mapped.has(f.path));
  const set = (i: number, patch: Partial<FM>) => { const fm = [...def.field_mappings]; fm[i] = { ...fm[i], ...patch }; upd({ field_mappings: fm }); };
  return (
    <Card title="Field mapping" actions={
      <>
        <button className="btn btn-sm btn-ghost" onClick={() => setHelp(true)}>Functions</button>
        {canEdit && headers.length > 0 && <button className="btn btn-sm" disabled={suggesting} onClick={() => onSuggest(false)}><Wand2 size={14} aria-hidden /> Suggest</button>}
        {canEdit && headers.length > 0 && aiEnabled && <button className="btn btn-sm" disabled={suggesting} onClick={() => onSuggest(true)}><Sparkles size={14} aria-hidden /> Suggest with AI</button>}
      </>
    }>
      {missing.length > 0 && <div className="mb-3"><Alert tone="warn" title="Required fields are not mapped yet.">{missing.map((f: any) => f.label).join(", ")}</Alert></div>}
      {headers.length > 0 && <p className="mb-3 text-[13px] text-ink-muted">Columns: {headers.map((h) => <code key={h} className="mr-2">col('{h}')</code>)}</p>}
      <div className="space-y-2">
        {def.field_mappings.map((m: any, i) => {
          const f = tschema.fields.find((x: any) => x.path === m.target);
          return (
            <MappingRow key={`${m.target}-${i}`} m={m} f={f} i={i} headers={headers} sampleRow={sampleRow} canEdit={canEdit}
              err={errs.find((e) => e.field === `field_mappings.${i}.expr` || e.field === `field_mappings.${i}.target`)?.message}
              onChange={(patch) => set(i, patch)} onRemove={() => upd({ field_mappings: def.field_mappings.filter((_, j) => j !== i) })} />
          );
        })}
      </div>
      {canEdit && unmapped.length > 0 && (
        <div className="mt-3 max-w-sm">
          <Select aria-label="Add a field" value="" onChange={(e) => e.target.value && upd({ field_mappings: [...def.field_mappings, { target: e.target.value, expr: "" }] })}
            placeholder="Add a field" options={unmapped.map((f: any) => ({ value: f.path, label: `${f.label}${f.required ? " (required)" : ""}` }))} />
        </div>
      )}
      <Modal open={help} onClose={() => setHelp(false)} title="Expression functions" size="lg" footer={<button className="btn" onClick={() => setHelp(false)}>Close</button>}>
        <SimpleTable caption="Functions" rows={funcs} rowKey={(f) => f.name}
          columns={[{ key: "name", header: "Function", cell: (f) => <code>{f.name}()</code> }, { key: "returns", header: "Returns" }, { key: "doc", header: "What it does" }]} />
      </Modal>
    </Card>
  );
}

function MappingRow({ m, f, i, headers, sampleRow, canEdit, err, onChange, onRemove }: {
  m: any; f: any; i: number; headers: string[]; sampleRow?: Record<string, any>; canEdit: boolean; err?: string;
  onChange: (p: Partial<FM>) => void; onRemove: () => void;
}) {
  const [check, setCheck] = useState<{ issues: any[]; value?: unknown; error?: string } | null>(null);
  const expr = m.expr ?? "";
  // live type check and preview against the first sample row, debounced
  useEffect(() => {
    if (!expr) { setCheck(null); return; }
    const t = setTimeout(async () => {
      try {
        const c = await post<any>("/mapping/check-expr", { expr, headers });
        let value: unknown, error: string | undefined;
        if (c.ok && sampleRow) {
          const e = await post<any>("/mapping/eval-expr", { expr, row: sampleRow });
          if (e.ok) value = e.value; else error = e.error;
        }
        setCheck({ issues: c.issues, value, error });
      } catch { /* ignore while typing */ }
    }, 450);
    return () => clearTimeout(t);
  }, [expr, headers.join("|"), JSON.stringify(sampleRow)]); // eslint-disable-line react-hooks/exhaustive-deps
  const preview = useMemo(() => (check?.value === undefined ? null : typeof check.value === "object" ? JSON.stringify(check.value) : String(check.value)), [check]);
  const issues = (check?.issues || []).filter((x) => x.severity === "error" || x.severity === "warning");
  return (
    <div className="grid grid-cols-12 items-start gap-2 rounded-lg border border-line p-2">
      <div className="col-span-12 md:col-span-3">
        <div className="font-medium">{f?.label || m.target}{f?.required && <span className="text-bad"> *</span>}</div>
        <div className="text-[12px] text-ink-muted">{f?.type}{m._why && <span className="ml-1">{m._why}</span>}</div>
      </div>
      <div className="col-span-12 md:col-span-6">
        <label className="sr-only" htmlFor={`fm-${i}`}>Expression for {f?.label || m.target}</label>
        <input id={`fm-${i}`} className={`input font-mono text-[13px] ${err || issues.some((x) => x.severity === "error") ? "!border-bad" : ""}`} disabled={!canEdit}
          list={`fm-cols-${i}`} value={m.expr ?? (m.const !== undefined && m.const !== null ? JSON.stringify(m.const) : "")} onChange={(e) => onChange({ expr: e.target.value, const: undefined })} />
        <datalist id={`fm-cols-${i}`}>{headers.map((h) => <option key={h} value={`col('${h}')`} />)}</datalist>
        {err && <div className="error-text">{err}</div>}
        {issues.map((x, n) => <div key={n} className={x.severity === "error" ? "error-text" : "help text-warn"}>{x.message}</div>)}
        {check?.error && <div className="help text-warn">On the sample row: {check.error}</div>}
      </div>
      <div className="col-span-10 truncate pt-2 text-[13px] md:col-span-2" title={preview ?? undefined}>
        {preview !== null && <><span className="text-ink-muted">Sample: </span><span className="font-mono">{preview}</span></>}
      </div>
      <div className="col-span-2 flex justify-end md:col-span-1">
        {canEdit && <button className="btn btn-ghost btn-sm" aria-label={`Remove ${f?.label || m.target}`} onClick={onRemove}><Trash2 size={14} aria-hidden /></button>}
      </div>
    </div>
  );
}

function TestPanel({ runId, onRun, busy, dirty }: { runId: string | null; onRun: () => void; busy: boolean; dirty: boolean }) {
  const run = useRun(runId);
  if (!runId) return (
    <Card>
      <p className="mb-3">Run the saved draft against the sample file. Nothing is sent anywhere.</p>
      <button className="btn btn-primary" disabled={busy || dirty} onClick={onRun}>Test with sample</button>
      {dirty && <p className="help mt-2">Save your changes first.</p>}
    </Card>
  );
  if (!run.data) return <Skeleton rows={4} />;
  return (
    <div className="space-y-4">
      <Card><RunSummary run={run.data} /></Card>
      {run.data.stats?.records_out !== undefined && <RunRecords run={run.data} canFix={false} />}
    </div>
  );
}

function Versions({ p }: { p: any }) {
  const [a, setA] = useState(p.versions[1]?.id || "");
  const [b, setB] = useState(p.versions[0]?.id || "");
  const diff = useQuery({ queryKey: ["map-diff", p.id, a, b], queryFn: () => get<any>(`/mapping/profiles/${p.id}/diff`, { a, b }), enabled: !!a && !!b && a !== b });
  return (
    <div className="space-y-4">
      <Card bodyClass="">
        <SimpleTable caption="Versions" rows={p.versions}
          columns={[
            { key: "version_no", header: "Version", align: "right" }, { key: "status", header: "Status", cell: (v) => <Badge status={v.status} /> },
            { key: "change_note", header: "Note" }, { key: "created_at", header: "Created", cell: (v) => dateTime(v.created_at) },
            { key: "published_at", header: "Published", cell: (v) => dateTime(v.published_at) },
          ]} />
      </Card>
      {p.versions.length > 1 && (
        <Card title="Compare versions">
          <div className="mb-3 flex flex-wrap gap-3">
            <Field label="From"><Select value={a} onChange={(e) => setA(e.target.value)} options={p.versions.map((v: any) => ({ value: v.id, label: `Version ${v.version_no}` }))} /></Field>
            <Field label="To"><Select value={b} onChange={(e) => setB(e.target.value)} options={p.versions.map((v: any) => ({ value: v.id, label: `Version ${v.version_no}` }))} /></Field>
          </div>
          {diff.data && (diff.data.changes.length === 0 ? <p className="text-ink-muted">No differences.</p> : (
            <SimpleTable caption="Changes" rows={diff.data.changes} rowKey={(c) => c.field}
              columns={[
                { key: "field", header: "Field", cell: (c) => <code>{c.field}</code> }, { key: "kind", header: "Change", cell: (c) => humanize(c.kind) },
                { key: "before", header: "Before", cell: (c) => <code className="break-all text-[12px]">{c.before}</code> },
                { key: "after", header: "After", cell: (c) => <code className="break-all text-[12px]">{c.after}</code> },
              ]} />
          ))}
        </Card>
      )}
    </div>
  );
}

function RetireModal({ p, onClose }: { p: any; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const others = useQuery({ queryKey: ["map-profiles-pub"], queryFn: () => get<any>("/mapping/profiles", { status: "published", page_size: 50 }) });
  const [rep, setRep] = useState("");
  const [reason, setReason] = useState("");
  const go = useMutation({
    mutationFn: () => post<any>(`/mapping/profiles/${p.id}/retire`, { replacement_profile_id: rep || null, reason }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["map-profile", p.id] }); onClose(); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <Modal open onClose={onClose} title={`Retire ${p.name}?`}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-danger" onClick={() => go.mutate()} disabled={go.isPending || !reason.trim()}>Retire profile</button></>}>
      <div className="space-y-3">
        <p>Files can no longer run against it. Mailboxes that use it switch to the replacement.</p>
        <Field label="Replacement profile"><Select value={rep} onChange={(e) => setRep(e.target.value)} placeholder="None" options={(others.data?.items || []).filter((x: any) => x.id !== p.id).map((x: any) => ({ value: x.id, label: x.name }))} /></Field>
        <Field label="Reason" required><textarea className="input" rows={2} value={reason} onChange={(e) => setReason(e.target.value)} /></Field>
      </div>
    </Modal>
  );
}
