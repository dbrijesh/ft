/* Bank configuration aids (spec 10): live preview of the next filenames for a vendor profile, and a ruler view of a fixed layout. */
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { post } from "@/lib/api/client";

function useDebounced<T>(v: T, ms = 400): T {
  const [d, setD] = useState(v);
  useEffect(() => { const t = setTimeout(() => setD(v), ms); return () => clearTimeout(t); }, [v, ms]);
  return d;
}

export function FilenamePreview({ label, pattern, profileName }: { label: string; pattern: string; profileName: string }) {
  const p = useDebounced(pattern), n = useDebounced(profileName);
  const q = useQuery({ queryKey: ["fn-preview", p, n], queryFn: () => post<any>("/config/preview/filename", { pattern: p, profile_name: n }), enabled: !!p });
  if (!p) return null;
  return (
    <div className="rounded border border-line bg-surface-alt p-2 text-[13px]" aria-live="polite">
      <div className="label">{label}</div>
      {q.data?.problems?.length ? <ul className="error-text list-disc pl-5">{q.data.problems.map((m: string, i: number) => <li key={i}>{m}</li>)}</ul>
        : <ul className="font-mono text-[12px]">{(q.data?.examples || []).map((x: string) => <li key={x}>{x}</li>)}</ul>}
    </div>
  );
}

const SPAN_COLORS = ["#ddf4db", "#e6eefb", "#fcefd6", "#f3e5f5", "#e0f2f1"];

export function LayoutRuler({ layout }: { layout: any }) {
  const [rtype, setRtype] = useState("detail");
  const l = useDebounced(layout);
  const ok = l && typeof l === "object";
  const q = useQuery({ queryKey: ["layout-ruler", JSON.stringify(l), rtype], queryFn: () => post<any>("/config/preview/layout", { layout: l, record_type: rtype }), enabled: ok });
  if (!ok) return <p className="help sm:col-span-2">The ruler appears when the record types are valid JSON.</p>;
  const r = q.data;
  const width: number = r?.width || 0;
  const tens = Array.from({ length: Math.ceil(width / 10) }, (_, i) => String((i + 1) * 10).padStart(10, " ")).join("");
  return (
    <div className="space-y-2 rounded border border-line bg-surface-alt p-2 sm:col-span-2">
      <div className="flex items-center justify-between">
        <span className="label !mb-0">Ruler</span>
        {r?.record_types?.length > 0 && <select aria-label="Record type" className="input !w-auto" value={rtype} onChange={(e) => setRtype(e.target.value)}>
          {r.record_types.map((t: string) => <option key={t} value={t}>{t}</option>)}</select>}
      </div>
      {r?.problems?.length > 0 && <ul className="error-text list-disc pl-5">{r.problems.map((m: string, i: number) => <li key={i}>{m}</li>)}</ul>}
      {r?.line !== undefined && <>
        <div className="overflow-x-auto">
          <pre className="m-0 text-[12px] leading-5 text-ink-muted" aria-hidden>{tens}</pre>
          <pre className="m-0 text-[12px] leading-5" aria-label={`Sample ${rtype} line, ${width} characters`}>
            {r.fields.map((f: any, i: number) => <span key={f.name + f.start} title={`${f.name}: ${f.start} to ${f.end} (${f.length}), ${f.format}`}
              style={{ background: SPAN_COLORS[i % SPAN_COLORS.length] }}>{f.text}</span>)}
          </pre>
        </div>
        <table className="w-full text-[12px]">
          <caption className="sr-only">Field positions</caption>
          <thead><tr><th className="th">Field</th><th className="th text-right">Start</th><th className="th text-right">End</th><th className="th text-right">Length</th><th className="th">Format</th></tr></thead>
          <tbody>{r.fields.map((f: any, i: number) => (
            <tr key={f.name + f.start}><td className="td"><span className="mr-1 inline-block h-2.5 w-2.5 rounded-sm align-middle" style={{ background: SPAN_COLORS[i % SPAN_COLORS.length] }} aria-hidden />{f.name}</td>
              <td className="td num text-right">{f.start}</td><td className="td num text-right">{f.end}</td><td className="td num text-right">{f.length}</td><td className="td">{f.format}</td></tr>))}</tbody>
        </table>
      </>}
    </div>
  );
}
