import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Circle, Loader2, Sparkles, XCircle } from "lucide-react";
import { download, get, post } from "@/lib/api/client";
import { dateTime, humanize, money } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable } from "@/components/ui/DataTable";
import { Modal, useToast } from "@/components/ui/Overlay";
import { Field } from "@/components/ui/Form";

export const RUN_ACTIVE = ["queued", "detecting", "parsing", "mapping", "validating", "enriching", "writing", "delivering", "running", "retrying"];

export function useRun(id: string | null | undefined) {
  return useQuery({
    queryKey: ["run", id],
    queryFn: () => get<any>(`/mapping/runs/${id}`),
    enabled: !!id,
    refetchInterval: (q) => (q.state.data && RUN_ACTIVE.includes(q.state.data.status) ? 1500 : false),
  });
}

const STAGE_ICON = { done: CheckCircle2, failed: XCircle, running: Loader2, retrying: Loader2 } as Record<string, any>;

export function RunStages({ run }: { run: any }) {
  const stages: any[] = run.stages || [];
  if (!stages.length) return null;
  return (
    <ol className="flex flex-wrap gap-x-4 gap-y-2" aria-label="Processing stages">
      {stages.map((s) => {
        const Icon = STAGE_ICON[s.status] || Circle;
        const cls = s.status === "done" ? "text-ok" : s.status === "failed" ? "text-bad" : s.status === "skipped" ? "text-ink-muted" : "text-info";
        return (
          <li key={s.stage} className="flex items-center gap-1 text-[13px]" title={s.note || undefined}>
            <Icon size={16} aria-hidden className={`${cls} ${s.status === "running" ? "animate-spin" : ""}`} />
            <span>{humanize(s.stage)}</span>
            <span className="sr-only">: {s.status}</span>
            {s.ms !== null && s.ms !== undefined && <span className="num text-[11px] text-ink-muted">{s.ms} ms</span>}
          </li>
        );
      })}
    </ol>
  );
}

export function RunSummary({ run }: { run: any }) {
  const st = run.stats || {};
  const c = st.control || {};
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2"><Badge status={run.status} />{run.test_run && <span className="chip tone-info">Test run: nothing is sent</span>}{run.profile_name && <span className="text-ink-muted">Profile {run.profile_name}</span>}</div>
      <RunStages run={run} />
      {run.error && <Alert tone="bad" title="The file could not be processed.">{run.error}</Alert>}
      {run.status === "needs_profile" && <Alert tone="warn" title="We could not tell which profile fits this file.">Choose a profile to continue.</Alert>}
      <KV cols={4} items={[
        ["Rows read", <span className="num">{st.rows_read ?? "-"}</span>], ["Records", <span className="num">{st.records_out ?? "-"}</span>],
        ["Accepted", <span className="num text-ok">{st.accepted ?? "-"}</span>], ["Rejected", <span className={`num ${st.rejected ? "text-bad" : ""}`}>{st.rejected ?? "-"}</span>],
        ["Accepted amount", st.accepted_amount_minor !== undefined ? <span className="num">{money(st.accepted_amount_minor)}</span> : null],
        ["Control count", c.expected_count !== null && c.expected_count !== undefined ? <span className={c.count_ok ? "" : "text-bad"}>{c.expected_count} expected, {c.record_count} found</span> : "Not checked"],
        ["Control amount", c.expected_amount_minor !== null && c.expected_amount_minor !== undefined ? <span className={c.amount_ok ? "" : "text-bad"}>{money(c.expected_amount_minor)} expected, {money(c.amount_total_minor)} found</span> : "Not checked"],
        ["Started", dateTime(run.started_at || run.created_at)],
      ]} />
      {(st.totals || []).length > 0 && (
        <div className="flex flex-wrap gap-2">{st.totals.map((t: any) => <span key={t.type + t.currency} className="chip tone-neutral num">{humanize(t.type)}: {t.count}, {money(t.amount_minor, t.currency)}</span>)}</div>
      )}
      {(run.output_file_ids || []).length > 0 && (
        <div className="flex flex-wrap gap-2">
          {run.output_file_ids.map((fid: string, i: number) => <button key={fid} className="btn btn-sm" onClick={() => download(`/mapping/runs/${run.id}/outputs/${fid}`)}>Download output {i + 1}</button>)}
        </div>
      )}
    </div>
  );
}

/** Records with inline fixes for rejected rows (spec 10.7). */
export function RunRecords({ run, canFix }: { run: any; canFix: boolean }) {
  const [tab, setTab] = useState(run.stats?.rejected ? "rejected" : "all");
  const [fix, setFix] = useState<any>(null);
  return (
    <>
      <Tabs tabs={[{ key: "rejected", label: "Rejected", count: run.stats?.rejected ?? 0 }, { key: "warning", label: "Warnings", count: run.stats?.warnings ?? 0 }, { key: "all", label: "All records", count: run.stats?.records_out ?? 0 }]} active={tab} onChange={setTab} />
      <DataTable id={`run-records-${tab}`} caption="Mapped records" endpoint={`/mapping/runs/${run.id}/records`} query={{ status: tab === "all" ? undefined : tab, _v: run.stats?.rejected }}
        rowKey={(r) => r.ref} empty={{ title: tab === "rejected" ? "No rejected records." : "No records." }}
        columns={[
          { key: "rows", header: "Row", cell: (r) => <span className="num">{r.rows.join(", ")}</span> },
          { key: "status", header: "Status", cell: (r) => <Badge status={r.status === "warning" ? "warning" : r.status} /> },
          { key: "who", header: "Payee", cell: (r) => r.record.creditor?.name || r.record.payee || r.record.check_number || "" },
          { key: "amount", header: "Amount", align: "right", cell: (r) => r.record.amount_minor !== undefined ? money(r.record.amount_minor, r.record.currency || "USD") : "" },
          { key: "issues", header: "Issues", cell: (r) => <ul className="space-y-0.5">{r.issues.map((i: any, n: number) => <li key={n} className={i.severity === "error" ? "text-bad" : "text-warn"}>{i.message}</li>)}</ul> },
          { key: "act", header: "", cell: (r) => canFix && r.status === "rejected" && r.source && <button className="btn btn-sm" onClick={() => setFix(r)}>Fix</button> },
        ]} />
      {fix && <FixModal run={run} rec={fix} onClose={() => setFix(null)} />}
    </>
  );
}

function FixModal({ run, rec, onClose }: { run: any; rec: any; onClose: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [vals, setVals] = useState<Record<string, any>>({ ...rec.source });
  const bad = new Set(rec.issues.map((i: any) => i.column).filter(Boolean));
  const save = useMutation({
    mutationFn: () => post<any>(`/mapping/runs/${run.id}/fix`, { fixes: [{ row: rec.rows[0], values: vals }] }),
    onSuccess: (r) => {
      const res = r.results?.[0];
      if (res?.status === "rejected") toast(`Row ${rec.rows[0]} still has problems: ${res.issues.join(" ")}`, "bad");
      else { toast(r.message || `Row ${rec.rows[0]} fixed.`); onClose(); }
      qc.invalidateQueries({ queryKey: ["run", run.id] });
      qc.invalidateQueries({ queryKey: [`/mapping/runs/${run.id}/records`] });
      qc.invalidateQueries({ queryKey: ["import"] });
    },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <Modal open onClose={onClose} title={`Fix row ${rec.rows[0]}`} size="lg"
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Check and save</button></>}>
      <div className="mb-3 space-y-1">{rec.issues.map((i: any, n: number) => <Alert key={n} tone={i.severity === "error" ? "bad" : "warn"}>{i.message}</Alert>)}</div>
      <p className="mb-3 text-ink-muted">Edit the values from the file. Only this row is checked again.</p>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {Object.entries(vals).filter(([, v]) => typeof v !== "object" || v === null).map(([k, v]) => (
          <Field key={k} label={k}>
            <input className={`input ${bad.has(k) ? "!border-bad" : ""}`} value={v ?? ""} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} />
          </Field>
        ))}
      </div>
    </Modal>
  );
}

export function RunIssues({ runId }: { runId: string }) {
  return (
    <DataTable id="run-issues" caption="Issues" endpoint={`/mapping/runs/${runId}/issues`} exportable={false} initialSort="source_row"
      empty={{ title: "No issues." }}
      columns={[
        { key: "row", header: "Row", sortKey: "source_row", cell: (r) => r.row ?? "File" },
        { key: "severity", header: "Severity", sortKey: "severity", cell: (r) => <Badge status={r.severity === "error" ? "failed" : "warning"} label={humanize(r.severity)} /> },
        { key: "rule", header: "Rule", sortKey: "rule", cell: (r) => humanize(r.rule) },
        { key: "column", header: "Column" },
        { key: "message", header: "Message" },
        { key: "original_value", header: "Value", cell: (r) => <span className="font-mono text-[13px]">{r.original_value}</span> },
      ]} />
  );
}

export function TriagePanel({ runId }: { runId: string }) {
  const q = useQuery({ queryKey: ["triage", runId], queryFn: () => get<any>(`/mapping/runs/${runId}/triage`) });
  if (q.isLoading) return <Skeleton rows={3} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const t = q.data;
  return (
    <Card title={<span className="inline-flex items-center gap-1"><Sparkles size={14} aria-hidden /> What went wrong</span>} actions={<span className="chip tone-neutral">{t.source === "ai" ? "Suggested by AI" : "Suggested by rules"}</span>}>
      <p>{t.summary}</p>
      {t.groups?.length > 0 && <ul className="mt-2 list-disc pl-5">{t.groups.map((g: any, i: number) => <li key={i}>{g.count} x {humanize(g.rule)}{g.column ? ` in ${g.column}` : ""}{g.example ? `. ${g.example}` : ""}</li>)}</ul>}
      {t.suggestions?.length > 0 && <div className="mt-3"><div className="label">Suggestions</div><ul className="list-disc pl-5">{t.suggestions.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul></div>}
    </Card>
  );
}
