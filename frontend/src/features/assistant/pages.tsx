import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, Pin, Send, Sparkles, Trash2 } from "lucide-react";
import { del, get, post, put } from "@/lib/api/client";
import { humanize } from "@/lib/format";
import { Alert, Badge, Card, Empty, ErrorBox, Kpi, PageHeader, Skeleton } from "@/components/ui/Layout";
import { BarsChart, TrendChart } from "@/components/ui/Charts";
import { useToast } from "@/components/ui/Overlay";

export type Widget = { index?: number; tool: string; args: Record<string, any>; chart: "kpi" | "bar" | "line" | "table"; title: string; data?: any; error?: string };
type Turn = { question: string; answer?: string; widgets: Widget[]; plan_source?: string; answer_source?: string; steps?: { tool: string; title: string; args: Record<string, any>; ok: boolean }[]; pending?: boolean; failed?: string };
const CHART_LABEL: Record<string, string> = { kpi: "Number", bar: "Bar", line: "Line", table: "Table" };


/** Answer text: a lead line, "- " lines as a list, **bold**, and a muted "Note:" line. Plain text only, never HTML. */
function Bold({ text }: { text: string }) {
  return <>{text.split(/(\*\*[^*]+\*\*)/g).map((p, i) => (p.startsWith("**") && p.endsWith("**") && p.length > 4 ? <strong key={i}>{p.slice(2, -2)}</strong> : <span key={i}>{p}</span>))}</>;
}
export function AnswerText({ text }: { text: string }) {
  const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const out: React.ReactNode[] = [];
  let items: string[] = [];
  const flush = (k: number) => { if (items.length) { out.push(<ul key={`l${k}`} className="my-2 list-disc space-y-1 pl-5">{items.map((it, i) => <li key={i}><Bold text={it} /></li>)}</ul>); items = []; } };
  lines.forEach((l, i) => {
    if (/^[-*] /.test(l)) { items.push(l.slice(2)); return; }
    flush(i);
    out.push(/^note:/i.test(l) ? <p key={i} className="mt-2 rounded-md bg-surface-sunken px-3 py-2 text-[13px] text-ink-muted"><Bold text={l} /></p>
      : <p key={i} className={i === 0 ? "text-[15px]" : "mt-2"}><Bold text={l} /></p>);
  });
  flush(lines.length);
  return <div className="space-y-0">{out}</div>;
}

const fmt = (v: any) => (typeof v === "number" ? v.toLocaleString(undefined, { maximumFractionDigits: 2 }) : String(v ?? ""));

/** One assistant widget: a KPI, bar, line or table over the rows the tool returned. Shared by the assistant and the dashboard. */
export function WidgetView({ w, height = 220 }: { w: Widget; height?: number }) {
  if (w.error) return <Alert tone="warn" title="Not available">{w.error}</Alert>;
  const d = w.data || {};
  const rows: any[] = d.rows || [];
  const kpi = d.kpi && <Kpi label={d.kpi.label} value={`${fmt(d.kpi.value)}${d.kpi.unit ? " " + d.kpi.unit : ""}`}
    sub={d.kpi.pct != null ? `${d.kpi.pct > 0 ? "+" : ""}${d.kpi.pct}%` : d.kpi.sub} toneName={d.kpi.pct != null ? (d.kpi.pct >= 0 ? "ok" : "bad") : undefined} />;
  if (w.chart === "kpi") return kpi || <Empty title="No number for this question" />;
  if (!rows.length) return <Empty title="No data for this period" body={d.note || "Try a longer period."} />;
  const cols: string[] = d.columns || Object.keys(rows[0]);
  const caption = `${w.title}${d.period ? `, ${d.period[0]} to ${d.period[1]}` : ""}`;
  return (
    <div className="space-y-3">
      {kpi && <div className="max-w-xs">{kpi}</div>}
      {w.chart === "line" && d.x && d.series ? <TrendChart data={rows} x={d.x} series={d.series} height={height} caption={caption} />
        : w.chart === "bar" && d.x && d.series ? <BarsChart data={rows} x={d.x} series={d.series} height={height} caption={caption} />
        : (
          <div className="max-h-[320px] overflow-auto">
            <table className="w-full text-[13px]">
              <caption className="sr-only">{caption}</caption>
              <thead><tr>{cols.map((c) => <th key={c} className="th">{humanize(c)}</th>)}</tr></thead>
              <tbody>{rows.slice(0, 50).map((r, i) => <tr key={i}>{cols.map((c) => <td key={c} className={`td ${typeof r[c] === "number" ? "num" : ""}`}>{fmt(r[c])}</td>)}</tr>)}</tbody>
            </table>
          </div>)}
      {d.period && <p className="text-[12px] text-ink-muted">{d.period[0]} to {d.period[1]}{d.as_of ? `, balances as of ${d.as_of}` : ""}</p>}
    </div>
  );
}

function ChartSwitch({ w, onChange }: { w: Widget; onChange: (c: Widget["chart"]) => void }) {
  return (
    <div className="flex gap-1" role="group" aria-label="Chart type">
      {(["bar", "line", "table", "kpi"] as const).map((c) => (
        <button key={c} className={`btn btn-sm ${w.chart === c ? "btn-primary" : "btn-ghost"}`} aria-pressed={w.chart === c} onClick={() => onChange(c)}>{CHART_LABEL[c]}</button>
      ))}
    </div>
  );
}

export function AssistantPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const meta = useQuery({ queryKey: ["assistant-tools"], queryFn: () => get<any>("/assistant/tools") });
  const [turns, setTurns] = useState<Turn[]>([]);
  const [q, setQ] = useState("");
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [turns.length]);

  const ask = useMutation({
    mutationFn: (question: string) => post<any>("/assistant/ask", {
      question, history: turns.filter((t) => !t.pending && !t.failed).slice(-4).map((t) => ({ question: t.question, widgets: t.widgets.map(({ data, ...r }) => r) })),
    }),
    onMutate: (question) => setTurns((t) => [...t, { question, widgets: [], pending: true }]),
    onSuccess: (r) => setTurns((t) => [...t.slice(0, -1), r]),
    onError: (e: Error) => setTurns((t) => [...t.slice(0, -1), { ...t[t.length - 1], pending: false, failed: e.message }]),
  });
  const pin = useMutation({
    mutationFn: (w: Widget) => post<any>("/assistant/dashboard", { tool: w.tool, args: w.args, chart: w.chart, title: w.title }),
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["assistant-dash"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const setChart = (ti: number, wi: number, c: Widget["chart"]) =>
    setTurns((ts) => ts.map((t, i) => (i !== ti ? t : { ...t, widgets: t.widgets.map((w, j) => (j === wi ? { ...w, chart: c } : w)) })));
  const submit = (text: string) => { const s = text.trim(); if (s.length < 2 || ask.isPending) return; setQ(""); ask.mutate(s); };

  if (meta.isLoading) return <Skeleton rows={6} />;
  if (meta.isError) return <ErrorBox error={meta.error} onRetry={() => meta.refetch()} />;
  const m = meta.data;
  return (
    <>
      <PageHeader title="Treasury assistant" subtitle="Ask about your balances, cash flow, payments and files in plain words. You get charts you can pin to your dashboard."
        actions={<Link className="btn" to="/dashboard">Open my dashboard</Link>} />
      <div className="mb-4"><Alert tone="info" title={m.ai ? "Agent mode is on" : "Running without AI"}>
        {m.ai ? "The AI works like an analyst: it looks at your data with read-only tools, as many times as it needs, then answers. Figures always come from your own data, with your access rights, and nothing is changed."
          : "No AI key is configured, so a rule-based planner reads your question. Common questions work the same way. Figures come from your own data and nothing is changed."}
      </Alert></div>
      {m.tools.length === 0 ? <Empty title="Nothing to ask about yet" body="Your role has no data the assistant can read." /> : (
        <div className="space-y-4">
          {turns.length === 0 && (
            <Card title="Try one of these">
              <div className="flex flex-wrap gap-2">
                {m.examples.map((e: string) => <button key={e} className="btn btn-sm" onClick={() => submit(e)}><Sparkles size={14} aria-hidden /> {e}</button>)}
                <button className="btn btn-sm" onClick={() => submit("Build me a dashboard")}><Sparkles size={14} aria-hidden /> Build me a dashboard</button>
              </div>
              <p className="mt-3 text-[13px] text-ink-muted">You can follow up, for example "make it a line", "only debits" or "now the last 90 days".
                I can read: {m.tools.map((t: any) => t.title.toLowerCase()).join(", ")}.</p>
            </Card>
          )}
          {turns.map((t, ti) => (
            <div key={ti} className="space-y-3" aria-live={ti === turns.length - 1 ? "polite" : undefined}>
              <div className="ml-auto w-fit max-w-[80%] rounded-lg bg-brand-50 px-3 py-2 text-[14px]">{t.question}</div>
              {t.pending && <Skeleton rows={3} />}
              {t.failed && <Alert tone="bad" title="That did not work">{t.failed}</Alert>}
              {t.answer && (
                <div className="max-w-3xl rounded-lg border border-line bg-white p-4 text-[14px]">
                  <AnswerText text={t.answer} />
                  <div className="mt-2"><Badge toneName="neutral" label={t.plan_source === "agent" ? "Agent" : t.plan_source === "ai" ? "AI" : "Rules"} /></div>
                </div>
              )}
              {!!t.steps?.length && (
                <details className="max-w-3xl text-[13px] text-ink-muted">
                  <summary className="cursor-pointer">How I got this ({t.steps.length} {t.steps.length === 1 ? "lookup" : "lookups"})</summary>
                  <ol className="mt-1 list-decimal space-y-0.5 pl-5">
                    {t.steps.map((st, i) => (
                      <li key={i}>{st.title}{Object.keys(st.args).length > 0 && ": " + Object.entries(st.args).map(([k, v]) => `${k.replace(/_/g, " ")} ${v}`).join(", ")}{!st.ok && " (not available to you)"}</li>
                    ))}
                  </ol>
                </details>
              )}
              <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                {t.widgets.map((w, wi) => (
                  <Card key={wi} title={w.title} actions={!w.error && <div className="flex flex-wrap items-center gap-2">
                    <ChartSwitch w={w} onChange={(c) => setChart(ti, wi, c)} />
                    <button className="btn btn-sm" onClick={() => pin.mutate(w)} disabled={pin.isPending}><Pin size={14} aria-hidden /> Pin to dashboard</button>
                  </div>}>
                    <WidgetView w={w} />
                  </Card>
                ))}
              </div>
            </div>
          ))}
          <div ref={end} />
          <form className="sticky bottom-0 flex gap-2 border-t border-line bg-white py-3" onSubmit={(e) => { e.preventDefault(); submit(q); }}>
            <label htmlFor="ask" className="sr-only">Ask the assistant</label>
            <input id="ask" className="input flex-1" placeholder="For example: how did our balance move over the last 30 days" value={q} maxLength={500}
              onChange={(e) => setQ(e.target.value)} autoComplete="off" />
            <button className="btn btn-primary" disabled={ask.isPending || q.trim().length < 2}><Send size={14} aria-hidden /> Ask</button>
            {turns.length > 0 && <button type="button" className="btn btn-ghost" onClick={() => setTurns([])}>Start over</button>}
          </form>
        </div>
      )}
    </>
  );
}

/** Charts pinned from the assistant, re-run on every visit with fresh data. Shown on the dashboard. */
export function PinnedCharts() {
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["assistant-dash"], queryFn: () => get<{ widgets: Widget[] }>("/assistant/dashboard") });
  const done = { onSuccess: () => qc.invalidateQueries({ queryKey: ["assistant-dash"] }), onError: (e: Error) => toast(e.message, "bad") };
  const unpin = useMutation({ mutationFn: (i: number) => del(`/assistant/dashboard/${i}`), ...done });
  const move = useMutation({ mutationFn: ({ i, to }: { i: number; to: number }) => put(`/assistant/dashboard/${i}`, { to }), ...done });
  if (q.isLoading || q.isError) return null;
  const ws = q.data!.widgets;
  return (
    <section aria-labelledby="pinned-h" className="mt-6">
      <div className="mb-3 flex items-center justify-between">
        <h2 id="pinned-h" className="text-[16px] font-semibold">My charts</h2>
        <Link className="btn btn-sm" to="/assistant"><Sparkles size={14} aria-hidden /> Ask the assistant</Link>
      </div>
      {ws.length === 0 ? <Empty title="No charts pinned yet" body="Ask the treasury assistant a question and pin the answer here." /> : (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          {ws.map((w, i) => (
            <Card key={i} title={w.title} actions={<div className="flex gap-1">
              <button className="btn btn-ghost btn-sm" aria-label={`Move ${w.title} earlier`} disabled={i === 0} onClick={() => move.mutate({ i, to: i - 1 })}><ArrowLeft size={14} aria-hidden /></button>
              <button className="btn btn-ghost btn-sm" aria-label={`Move ${w.title} later`} disabled={i === ws.length - 1} onClick={() => move.mutate({ i, to: i + 1 })}><ArrowRight size={14} aria-hidden /></button>
              <button className="btn btn-ghost btn-sm" aria-label={`Remove ${w.title}`} onClick={() => unpin.mutate(i)}><Trash2 size={14} aria-hidden /></button>
            </div>}>
              <WidgetView w={w} />
            </Card>
          ))}
        </div>
      )}
    </section>
  );
}
