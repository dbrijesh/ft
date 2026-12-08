import { useRef, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Circle, FileUp, XCircle } from "lucide-react";
import { api, download, get, post, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { bytes, dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable } from "@/components/ui/DataTable";
import { Checkbox, Field, Select } from "@/components/ui/Form";
import { Confirm, useToast } from "@/components/ui/Overlay";
import { RunIssues, RunRecords, RunSummary, TriagePanel, useRun } from "@/features/mapping/RunParts";

const CHUNK = 8 * 1024 * 1024;
const useMailboxes = () => useQuery({ queryKey: ["sft-mailboxes"], queryFn: () => get<any>("/sft/mailboxes"), staleTime: 60_000 });

type Result = { file_name: string; outcome: string; message?: string; checks?: any[]; transfer_id?: string; duplicate_of?: any; progress?: number };

/* ================================================================== Send */
export function SendPage() {
  const mbs = useMailboxes();
  const nav = useNavigate();
  const [mailbox, setMailbox] = useState("");
  const [profile, setProfile] = useState("");
  const [files, setFiles] = useState<File[]>([]);
  const [results, setResults] = useState<Result[]>([]);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const inbound = (mbs.data?.mailboxes || []).filter((m: any) => m.direction === "inbound");
  const mb = inbound.find((m: any) => m.id === mailbox);
  const threshold = mbs.data?.chunk_threshold || 20 * 1024 * 1024;

  const sendOne = async (f: File, confirmDup: boolean): Promise<Result> => {
    if (f.size > threshold) {
      // resumable chunked upload for large files
      const s = await post<any>("/sft/uploads", { mailbox_id: mailbox, filename: f.name, total_size: f.size });
      let off = s.received;
      while (off < f.size) {
        const r = await api<any>(`/sft/uploads/${s.upload_id}`, { method: "PUT", blob: f.slice(off, off + CHUNK), query: { offset: off } });
        off = r.received;
        setResults((x) => x.map((y) => (y.file_name === f.name ? { ...y, progress: Math.round((off / f.size) * 100) } : y)));
      }
      return post<Result>(`/sft/uploads/${s.upload_id}/complete`, { mailbox_id: mailbox, profile_id: profile || undefined, confirm_duplicate: confirmDup });
    }
    const fd = new FormData();
    fd.append("mailbox_id", mailbox);
    if (profile) fd.append("profile_id", profile);
    if (confirmDup) fd.append("confirm_duplicate", "true");
    fd.append("files", f);
    return (await upload<{ results: Result[] }>("/sft/send", fd)).results[0];
  };

  const sendAll = async () => {
    setBusy(true);
    setResults(files.map((f) => ({ file_name: f.name, outcome: "sending", progress: 0 })));
    for (const f of files) {
      try {
        const r = await sendOne(f, false);
        setResults((x) => x.map((y) => (y.file_name === f.name ? r : y)));
      } catch (e: any) {
        setResults((x) => x.map((y) => (y.file_name === f.name ? { file_name: f.name, outcome: "blocked", message: e.message } : y)));
      }
    }
    setBusy(false);
    setFiles([]);
  };

  const retryDup = async (name: string) => {
    const f = (inputRef.current?.files && Array.from(inputRef.current.files).find((x) => x.name === name)) || null;
    if (!f) return;
    const r = await sendOne(f, true);
    setResults((x) => x.map((y) => (y.file_name === name ? r : y)));
  };

  return (
    <>
      <PageHeader title="Send files" subtitle="Files are checked for viruses and duplicates, then mapped. You confirm before anything goes to the bank." />
      <Card className="mb-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <Field label="Mailbox" required help={mb ? `Allowed: ${(mb.allowed_file_types || []).join(", ") || "any type"}. Up to ${mb.max_size_mb} MB.` : undefined}>
            <Select value={mailbox} onChange={(e) => setMailbox(e.target.value)} placeholder="Choose a mailbox" options={inbound.map((m: any) => ({ value: m.id, label: m.name }))} />
          </Field>
          <Field label="Mapping profile" help="Leave blank to use the mailbox default or detect it.">
            <Select value={profile} onChange={(e) => setProfile(e.target.value)} placeholder="Detect automatically" options={(mbs.data?.profiles || []).map((p: any) => ({ value: p.id, label: p.name }))} />
          </Field>
        </div>
        <div
          className={`mt-4 flex flex-col items-center justify-center rounded-xl border-2 border-dashed p-8 text-center ${drag ? "border-brand-500 bg-brand-50" : "border-line-strong"}`}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); setFiles([...files, ...Array.from(e.dataTransfer.files)].slice(0, 20)); }}>
          <FileUp size={28} className="text-ink-muted" aria-hidden />
          <p className="mt-2">Drop up to 20 files here, or</p>
          <input ref={inputRef} id="sft-files" type="file" multiple className="sr-only" onChange={(e) => setFiles(Array.from(e.target.files || []).slice(0, 20))} />
          <label htmlFor="sft-files" className="btn btn-sm mt-2 cursor-pointer">Choose files</label>
          {files.length > 0 && <ul className="mt-3 text-[13px]">{files.map((f) => <li key={f.name}>{f.name} <span className="text-ink-muted">({bytes(f.size)})</span></li>)}</ul>}
        </div>
        <div className="mt-4 flex justify-end">
          <button className="btn btn-primary" disabled={!mailbox || !files.length || busy} onClick={sendAll}>Check and upload</button>
        </div>
      </Card>
      {results.length > 0 && (
        <Card title="Results">
          <ul className="space-y-3">
            {results.map((r) => (
              <li key={r.file_name} className="rounded-lg border border-line p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">{r.file_name}</span>
                  <Badge status={r.outcome === "sending" ? "running" : r.transfer_id ? "accepted" : r.duplicate_of ? "duplicate" : "blocked"}
                    label={r.outcome === "sending" ? `Uploading${r.progress ? ` ${r.progress}%` : ""}` : r.transfer_id ? "Received" : r.duplicate_of ? "Possible duplicate" : "Blocked"} />
                </div>
                {r.checks && (
                  <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[13px]">
                    {r.checks.filter((c) => c.check !== "sha512").map((c) => (
                      <li key={c.check} className="flex items-center gap-1">{c.ok ? <CheckCircle2 size={14} className="text-ok" aria-hidden /> : <XCircle size={14} className="text-bad" aria-hidden />}{c.message}</li>
                    ))}
                  </ul>
                )}
                {r.message && !r.transfer_id && <p className="mt-1 text-[13px] text-ink-soft">{r.message}</p>}
                <div className="mt-2 flex gap-2">
                  {r.transfer_id && <button className="btn btn-sm btn-primary" onClick={() => nav(`/sft/transfers/${r.transfer_id}`)}>Review and confirm</button>}
                  {r.duplicate_of && !r.transfer_id && <button className="btn btn-sm" onClick={() => retryDup(r.file_name)}>Upload anyway</button>}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </>
  );
}

/* ================================================================== Transfers (sent) */
export function TransfersPage() {
  const nav = useNavigate();
  const [f, setF] = useState({ q: "", status: "" });
  return (
    <>
      <PageHeader title="Sent files" subtitle="Files you sent to the bank and where each one is." />
      <DataTable id="sft-transfers" caption="Sent files" endpoint="/sft/transfers" query={{ direction: "inbound", ...f }} initialSort="-created_at"
        toolbar={
          <>
            <input aria-label="Search" className="input !w-48" placeholder="File or reference" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>{["scanned", "mapped", "validated", "delivered", "acknowledged", "failed", "cancelled"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
          </>
        }
        onRowClick={(r) => nav(`/sft/transfers/${r.id}`)}
        empty={{ title: "No files sent yet.", body: "Use Send files to upload one." }}
        columns={[
          { key: "created_at", header: "Sent", sortKey: "created_at", cell: (r) => dateTime(r.created_at) },
          { key: "reference", header: "Reference", sortKey: "reference", cell: (r) => <span className="font-mono">{r.reference}</span> },
          { key: "file_name", header: "File", sortKey: "file_name" },
          { key: "mailbox", header: "Mailbox" },
          { key: "channel", header: "Channel", hidden: true },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <span><Badge status={r.status} />{r.status_reason && <span className="ml-1 text-[12px] text-ink-muted">{r.status_reason}</span>}</span> },
        ]} />
    </>
  );
}

function Flow({ t }: { t: any }) {
  const idx = t.flow.indexOf(t.status);
  const failed = ["failed", "cancelled", "blocked"].includes(t.status);
  return (
    <ol className="flex flex-wrap items-center gap-2" aria-label="Progress">
      {t.flow.map((s: string, i: number) => {
        const done = !failed && idx >= i;
        return (
          <li key={s} className="flex items-center gap-1 text-[13px]">
            {done ? <CheckCircle2 size={16} className="text-ok" aria-hidden /> : <Circle size={16} className="text-ink-muted" aria-hidden />}
            <span className={done ? "" : "text-ink-muted"}>{humanize(s)}</span>
            {i < t.flow.length - 1 && <span className="mx-1 h-px w-6 bg-line-strong" aria-hidden />}
          </li>
        );
      })}
      {failed && <li><Badge status={t.status} /></li>}
    </ol>
  );
}

export function TransferDetailPage() {
  const { id } = useParams();
  const qc = useQueryClient();
  const toast = useToast();
  const { has } = useAuth();
  const mbs = useMailboxes();
  const q = useQuery({ queryKey: ["transfer", id], queryFn: () => get<any>(`/sft/transfers/${id}`), refetchInterval: (x) => (x.state.data && ["scanned", "mapped"].includes(x.state.data.status) && x.state.data.run_status !== "review" ? 2000 : false) });
  const run = useRun(q.data?.mapping_run_id);
  const [tab, setTab] = useState("records");
  const [cancel, setCancel] = useState(false);
  const [pick, setPick] = useState("");
  const refresh = () => { qc.invalidateQueries({ queryKey: ["transfer", id] }); qc.invalidateQueries({ queryKey: ["run"] }); };
  const confirm = useMutation({ mutationFn: () => post<any>(`/sft/transfers/${id}/confirm`), onSuccess: (r) => { toast(r.message); refresh(); }, onError: (e: Error) => toast(e.message, "bad") });
  const choose = useMutation({ mutationFn: () => post<any>(`/sft/transfers/${id}/profile`, { profile_id: pick }), onSuccess: () => { toast("Mapping started with the chosen profile."); refresh(); } });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const t = q.data;
  const r = run.data;
  const canConfirm = t.direction === "inbound" && has("sft.file.send") && !["delivered", "acknowledged", "cancelled", "failed"].includes(t.status) && (!r || r.status === "review" || !t.mapping_run_id);
  return (
    <>
      <PageHeader title={t.file_name} back={{ to: t.direction === "inbound" ? "/sft/transfers" : "/sft/received", label: t.direction === "inbound" ? "Sent files" : "Received files" }}
        subtitle={<span>Reference <span className="font-mono">{t.reference}</span>, {t.mailbox}</span>}
        actions={
          <>
            {t.receipt && <button className="btn" onClick={() => download(`/sft/transfers/${id}/receipt`)}>Download receipt</button>}
            {t.cancellable && has("sft.file.send") && <button className="btn" onClick={() => setCancel(true)}>Cancel</button>}
            {canConfirm && <button className="btn btn-primary" disabled={confirm.isPending} onClick={() => confirm.mutate()}>Confirm and send to the bank</button>}
          </>
        } />
      <Card className="mb-4">
        <div className="space-y-4">
          <Flow t={t} />
          {t.status_reason && <Alert tone={t.status === "failed" ? "bad" : "info"}>{t.status_reason}</Alert>}
          <KV cols={4} items={[
            ["Received", dateTime(t.receipt?.received_at || t.created_at)], ["Size", bytes(t.receipt?.size)], ["SHA-512", <span className="break-all font-mono text-[12px]">{t.receipt?.sha512}</span>],
            ["Channel", humanize(t.channel)], ["Delivered", dateTime(t.delivered_at)], ["Acknowledged", dateTime(t.acknowledged_at)],
          ]} />
        </div>
      </Card>
      {r && r.status === "needs_profile" || r?.status === "ambiguous" ? (
        <Card title="Choose a profile" className="mb-4">
          <div className="flex flex-wrap items-end gap-2">
            <Field label="Profile"><Select value={pick} onChange={(e) => setPick(e.target.value)} placeholder="Choose" options={((r.candidates?.length ? r.candidates : mbs.data?.profiles) || []).map((p: any) => ({ value: p.id || p.profile_id, label: p.name }))} /></Field>
            <button className="btn btn-primary" disabled={!pick} onClick={() => choose.mutate()}>Map with this profile</button>
          </div>
        </Card>
      ) : null}
      {r && (
        <>
          <Card className="mb-4"><RunSummary run={r} /></Card>
          {r.status === "failed" && <div className="mb-4"><TriagePanel runId={r.id} /></div>}
          <Tabs tabs={[{ key: "records", label: "Records" }, { key: "issues", label: "Issues", count: r.stats?.issues }]} active={tab} onChange={setTab} />
          {tab === "records" ? <RunRecords run={r} canFix={r.status === "review" && has("sft.file.send")} /> : <RunIssues runId={r.id} />}
        </>
      )}
      <Confirm open={cancel} title="Cancel this transfer?" confirmLabel="Cancel transfer" danger onCancel={() => setCancel(false)}
        onConfirm={async () => { const x = await post<any>(`/sft/transfers/${id}/cancel`); toast(x.message); setCancel(false); refresh(); }}>
        The file will not be sent to the bank.
      </Confirm>
    </>
  );
}

/* ================================================================== Received (bank to client) */
export function ReceivedPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const [onlyNew, setOnlyNew] = useState(false);
  return (
    <>
      <PageHeader title="Received files" subtitle="Statements, reports and return files the bank sent you. Files expire after their retention period." />
      <DataTable id="sft-received" caption="Received files" endpoint="/sft/transfers" query={{ direction: "outbound", status: onlyNew ? "new" : undefined }} initialSort="-created_at"
        toolbar={<Checkbox label="Only files I have not downloaded" checked={onlyNew} onChange={setOnlyNew} />}
        empty={{ title: "No files from the bank.", body: "When the bank sends you a file it appears here and you get an alert." }}
        columns={[
          { key: "created_at", header: "Received", sortKey: "created_at", cell: (r) => dateTime(r.created_at) },
          { key: "file_name", header: "File", sortKey: "file_name" },
          { key: "mailbox", header: "Mailbox" },
          { key: "expires_at", header: "Available until", cell: (r) => dateTime(r.expires_at) },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <Badge status={r.status} /> },
          { key: "act", header: "", cell: (r) => (
            <div className="flex justify-end gap-1">
              <button className="btn btn-sm" onClick={async () => { try { await download(`/sft/transfers/${r.id}/download`, "POST", r.file_name); qc.invalidateQueries({ queryKey: ["/sft/transfers"] }); } catch (e: any) { toast(e.message, "bad"); } }}>Download</button>
              {r.status !== "acknowledged" && <button className="btn btn-sm" onClick={async () => { await post(`/sft/transfers/${r.id}/acknowledge`); toast("Marked as received."); qc.invalidateQueries({ queryKey: ["/sft/transfers"] }); }}>Acknowledge</button>}
            </div>
          ) },
        ]} />
    </>
  );
}
