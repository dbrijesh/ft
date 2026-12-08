/* Easy switch: moving to TreasuryHub for people who are not technical. Five plain steps in the browser; nothing to install. */
import { useRef, useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FileUp, MessageCircle, Send, Sparkles } from "lucide-react";
import { ApiError, get, post, put, upload } from "@/lib/api/client";
import { dateTime } from "@/lib/format";
import { Alert, Badge, Card, Empty, ErrorBox, PageHeader, Skeleton } from "@/components/ui/Layout";
import { Field, Select } from "@/components/ui/Form";
import { useToast } from "@/components/ui/Overlay";

const errText = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong. Try again.");

function Step({ n, title, done, active, children }: { n: number; title: string; done: boolean; active: boolean; children: React.ReactNode }) {
  return (
    <section aria-labelledby={`step-${n}`} className={`rounded-lg border p-4 ${active ? "border-brand-500 bg-white" : "border-line bg-surface-sunken/40"}`}>
      <div className="flex items-center gap-3">
        <span className={`flex h-7 w-7 shrink-0 items-center justify-center rounded-full text-[13px] font-semibold ${done ? "bg-brand-500 text-white" : "border border-line-strong"}`}>
          {done ? <CheckCircle2 size={16} aria-label="Done" /> : n}
        </span>
        <h2 id={`step-${n}`} className="text-[16px] font-semibold">{title}</h2>
        {done && <Badge toneName="ok" label="Done" />}
      </div>
      <div className="mt-3 pl-10">{children}</div>
    </section>
  );
}

function Explain({ text, source }: { text: string; source?: string }) {
  return (
    <div className="rounded-md bg-brand-50 p-3 text-[14px]">
      <p>{text}</p>
      {source === "ai" && <p className="mt-1 text-[12px] text-ink-muted"><Sparkles size={12} className="mr-1 inline" aria-hidden />Written by the AI from your file. Check it against your own records.</p>}
    </div>
  );
}

function FilePick({ label, busy, onFile, hint }: { label: string; busy?: boolean; onFile: (f: File) => void; hint?: string }) {
  const ref = useRef<HTMLInputElement>(null);
  const [over, setOver] = useState(false);
  return (
    <div onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
      onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files?.[0]; if (f) onFile(f); }}
      className={`flex flex-col items-center gap-2 rounded-lg border-2 border-dashed p-6 text-center ${over ? "border-brand-500 bg-brand-50" : "border-line-strong"}`}>
      <FileUp size={24} className="text-ink-muted" aria-hidden />
      <p className="text-[14px]">Drag a file here, or</p>
      <button className="btn btn-primary" disabled={busy} onClick={() => ref.current?.click()}>{busy ? "Reading your file..." : label}</button>
      <input ref={ref} type="file" className="sr-only" aria-label={label} onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ""; }} />
      {hint && <p className="text-[12px] text-ink-muted">{hint}</p>}
    </div>
  );
}

export function SwitchPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["switch"], queryFn: () => get<any>("/switch") });
  const [found, setFound] = useState<any>(null);
  const [choices, setChoices] = useState<Record<string, string>>({});
  const [note, setNote] = useState("");
  const [practice, setPractice] = useState<any>(null);
  const [question, setQuestion] = useState("");
  const [readyMsg, setReadyMsg] = useState("");
  const refresh = () => qc.invalidateQueries({ queryKey: ["switch"] });
  const bad = (e: unknown) => toast(errText(e), "bad");

  const how = useMutation({ mutationFn: (choice: string) => put<any>("/switch/how", { choice }), onSuccess: refresh, onError: bad });
  const read = useMutation({
    mutationFn: (f: File) => { const d = new FormData(); d.append("file", f); return upload<any>("/switch/read-file", d); },
    onSuccess: (r) => { setFound(r); setPractice(null); setChoices(Object.fromEntries(r.fields.map((f: any) => [f.field, f.column || ""]))); refresh(); }, onError: bad });
  const confirm = useMutation({
    mutationFn: () => post<any>("/switch/confirm-columns", { choices: Object.fromEntries(Object.entries(choices).map(([k, v]) => [k, v || null])), note }),
    onSuccess: (r) => { toast(r.missing.length ? `Saved. Still missing: ${r.missing.join(", ").toLowerCase()}.` : "Saved. Your bank can see your choices.", r.missing.length ? "bad" : "ok"); refresh(); }, onError: bad });
  const run = useMutation({
    mutationFn: (f?: File) => { const d = new FormData(); if (f) d.append("file", f); return upload<any>("/switch/practice", d); },
    onSuccess: (r) => { setPractice(r); refresh(); }, onError: bad });
  const contact = useMutation({
    mutationFn: (v: { kind: string; message: string }) => post<any>("/switch/contact", v),
    onSuccess: (r, v) => { toast(r.message, "ok"); if (v.kind === "question") setQuestion(""); refresh(); }, onError: bad });

  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const m = q.data;
  if (!m.in_transition) return (<><PageHeader title="Easy switch" /><Card><Empty title="Your company is not moving right now" body="When your bank starts your move, the steps appear here." /></Card></>);
  const done = Object.fromEntries(m.steps.map((s: any) => [s.key, s.done]));
  const firstOpen = m.steps.find((s: any) => !s.done)?.key;
  const fileInfo = found || (m.file ? { name: m.file.name, rows: m.file.rows } : null);
  const savedMapping = m.mapping?.confirmed_at;
  const mapped = m.mapping?.fields || {};
  return (
    <>
      <PageHeader title="Easy switch" subtitle={m.target_cutover_date ? `Planned switch-over: ${m.target_cutover_date}.` : "Your bank will agree the switch-over date with you."}
        help={<p>Five steps, all in your browser. If you would rather have your developers connect your systems, use <Link to="/moving">Moving to TreasuryHub</Link>.</p>} />
      <div className="mb-4">
        <Alert tone="info" title="No software to install">
          You show us a payment file you already send. We tell you in plain words what we understood, and you try it out. Nothing is sent to the bank during
          practice, and nothing changes in your accounts until you and your bank agree to switch. {m.ai ? "The AI helps explain results." : ""}
        </Alert>
      </div>
      <div className="max-w-4xl space-y-4">
        <Step n={1} title="Tell us how you send payments today" done={done.how} active={firstOpen === "how"}>
          <div className="space-y-2" role="radiogroup" aria-label="How you send payments today">
            {m.how_options.map((o: any) => (
              <label key={o.code} className={`flex cursor-pointer items-center gap-2 rounded-md border p-3 text-[14px] ${m.how === o.code ? "border-brand-500 bg-brand-50" : "border-line"}`}>
                <input type="radio" name="how" checked={m.how === o.code} onChange={() => how.mutate(o.code)} /> {o.label}
              </label>
            ))}
          </div>
          {m.how === "typed" && <p className="mt-2 text-[13px] text-ink-muted">You can keep typing payments in TreasuryHub under Create payment, or put them in a spreadsheet and send that as a file. For the steps below, use a spreadsheet of a few payments.</p>}
          {m.how === "erp_file" && <p className="mt-2 text-[13px] text-ink-muted">Pick one file your system created recently. A file with a few payments is fine.</p>}
        </Step>

        <Step n={2} title="Show us a file you send today" done={done.file} active={firstOpen === "file"}>
          <p className="mb-3 text-[14px]">Choose a payment file from your computer: a spreadsheet or CSV you upload today, or the file your accounting system creates.
            We read it here and show you what we found. Use a file with made-up or real payees, as you prefer. It stays inside your TreasuryHub company.</p>
          {m.can_upload ? <FilePick label="Choose a payment file" busy={read.isPending} onFile={(f) => read.mutate(f)} hint="CSV, Excel or text files up to 25 MB." />
            : <Alert tone="warn" title="You need permission to send files">Ask your administrator for file upload access, or ask them to do this step.</Alert>}
          {fileInfo && !found && <p className="mt-3 text-[14px]"><CheckCircle2 size={14} className="mr-1 inline text-ok" aria-hidden />We have read <strong>{fileInfo.name}</strong>{fileInfo.rows ? ` (${fileInfo.rows} payments)` : ""}.</p>}
        </Step>

        <Step n={3} title="Check that we read it correctly" done={done.check} active={firstOpen === "check"}>
          {!found && !savedMapping && <p className="text-[14px] text-ink-muted">Show us a file in step 2 first.</p>}
          {!found && savedMapping && (
            <ul className="space-y-1 text-[14px]">
              {Object.entries(mapped).filter(([, v]) => v).map(([k, v]) => <li key={k}><strong>{k.replace(/[._]/g, " ")}</strong>: column "{String(v)}"</li>)}
            </ul>
          )}
          {found && (
            <div className="space-y-3">
              <Explain text={found.explanation} source={found.explanation_source} />
              <p className="text-[13px] text-ink-muted">We found {found.rows} payments{found.total_amount !== null && found.total_amount !== undefined ? `, adding up to ${found.total_amount.toLocaleString(undefined, { minimumFractionDigits: 2 })}` : ""}. Each line says which column of your file holds that detail.</p>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-[14px]">
                  <thead><tr className="border-b border-line text-[12px] uppercase text-ink-muted"><th className="py-2 pr-3">What we need</th><th className="pr-3">Your column</th><th className="pr-3">Example from your file</th><th>How sure</th></tr></thead>
                  <tbody>
                    {found.fields.map((f: any) => (
                      <tr key={f.field} className="border-b border-line align-middle">
                        <td className="py-2 pr-3">{f.label}{f.required && <span className="text-ink-muted"> (needed)</span>}</td>
                        <td className="pr-3">
                          <Select aria-label={`Column for ${f.label}`} value={choices[f.field] || ""} onChange={(e) => setChoices((c) => ({ ...c, [f.field]: e.target.value }))}
                            options={found.columns.map((h: string) => ({ value: h, label: h }))} placeholder="Not in my file" />
                        </td>
                        <td className="pr-3 text-ink-muted">{(choices[f.field] && f.column === choices[f.field]) ? f.example || "-" : "-"}</td>
                        <td>{f.confidence && choices[f.field] === f.column ? <Badge toneName={f.confidence === "Sure" ? "ok" : f.confidence === "Probably" ? "info" : "warn"} label={f.confidence} /> : <span className="text-ink-muted">-</span>}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {found.other_columns.length > 0 && <p className="text-[13px] text-ink-muted">Columns we did not need: {found.other_columns.join(", ")}.</p>}
              <Field label="Anything your bank should know about this file? (optional)"><textarea className="input min-h-[64px]" value={note} onChange={(e) => setNote(e.target.value)} maxLength={500} /></Field>
              <button className="btn btn-primary" onClick={() => confirm.mutate()} disabled={confirm.isPending}>This looks right, tell my bank</button>
              <p className="text-[12px] text-ink-muted">This does not change your setup. Your bank reads your choices and sets up the matching for you.</p>
            </div>
          )}
        </Step>

        <Step n={4} title="Do a practice run" done={done.practice} active={firstOpen === "practice"}>
          <p className="mb-3 text-[14px]">We run your file through your company's setup, the same way real payments will go, and tell you what would happen. <strong>Nothing is sent.</strong></p>
          <div className="flex flex-wrap items-center gap-3">
            <button className="btn btn-primary" disabled={!m.file || run.isPending || !m.can_upload} onClick={() => run.mutate(undefined)}>{run.isPending ? "Running..." : m.file ? "Practise with the file I showed" : "Show a file first"}</button>
            <span className="text-[13px] text-ink-muted">or</span>
            <PracticeOther disabled={run.isPending || !m.can_upload} onFile={(f) => run.mutate(f)} />
          </div>
          {practice && (
            <div className="mt-4 space-y-3">
              <Explain text={practice.explanation} source={practice.explanation_source} />
              <p className="text-[14px]">Read: <strong>{practice.read ?? 0}</strong> · Ready to send: <strong>{practice.ready ?? 0}</strong> · Need a fix: <strong>{practice.need_fixing ?? 0}</strong></p>
              {practice.problems.length > 0 && (
                <ul className="list-disc space-y-1 pl-5 text-[14px]">
                  {practice.problems.map((p: any, i: number) => <li key={i}>Row {p.row}, {String(p.field).replace(/[._]/g, " ")}: {p.message}</li>)}
                </ul>
              )}
              {practice.problems.length > 0 && <p className="text-[13px] text-ink-muted">Fix these in your file and practise again, or ask your bank below.</p>}
            </div>
          )}
          {m.practice_runs.length > 0 && !practice && <p className="mt-3 text-[13px] text-ink-muted">Earlier practice runs: {m.practice_runs.map((r: any) => `${r.input_name} (${r.accepted ?? 0} ready, ${dateTime(r.created_at)})`).join("; ")}.</p>}
        </Step>

        <Step n={5} title="Tell your bank you are ready" done={done.ready} active={firstOpen === "ready"}>
          {m.ready ? (
            <p className="text-[14px]"><CheckCircle2 size={14} className="mr-1 inline text-ok" aria-hidden />Your bank has been told{m.ready.message ? `: "${m.ready.message}"` : ""}. They will agree the switch-over day with you. Until then, keep sending files the way you do today.</p>
          ) : (
            <>
              <p className="mb-3 text-[14px]">When the practice run looks right and you are happy, tell your bank. They check your results, agree a day with you, and switch you over. Switching needs a second person at the bank to approve, and they can switch you back.</p>
              <Field label="Message for your bank (optional)"><input className="input" value={readyMsg} onChange={(e) => setReadyMsg(e.target.value)} maxLength={300} placeholder="For example: ready after month end" /></Field>
              <button className="btn btn-primary mt-2" disabled={!done.file || contact.isPending} onClick={() => contact.mutate({ kind: "ready", message: readyMsg })}><Send size={14} aria-hidden /> I am ready</button>
            </>
          )}
        </Step>

        <Card title="Have a question?" actions={<MessageCircle size={16} aria-hidden />}>
          <p className="mb-2 text-[14px]">Ask your bank's implementation team. They see it on your move and reply by email.</p>
          <div className="flex flex-wrap gap-2">
            <input className="input min-w-[260px] flex-1" aria-label="Your question" value={question} onChange={(e) => setQuestion(e.target.value)} maxLength={800} placeholder="For example: can we keep our file name?" />
            <button className="btn" disabled={contact.isPending} onClick={() => contact.mutate({ kind: "question", message: question })}>Send question</button>
          </div>
          {m.questions.length > 0 && <p className="mt-2 text-[12px] text-ink-muted">Sent: {m.questions.map((x: any) => `"${x.message}"`).join(", ")}</p>}
        </Card>
      </div>
    </>
  );
}

function PracticeOther({ onFile, disabled }: { onFile: (f: File) => void; disabled?: boolean }) {
  const ref = useRef<HTMLInputElement>(null);
  return (
    <>
      <button className="btn" disabled={disabled} onClick={() => ref.current?.click()}>Practise with a different file</button>
      <input ref={ref} type="file" className="sr-only" aria-label="Choose a different file to practise with" onChange={(e) => { const f = e.target.files?.[0]; if (f) onFile(f); e.target.value = ""; }} />
    </>
  );
}
