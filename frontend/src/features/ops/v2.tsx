/* Operations screens for the payables hub: outbound files, message monitor, transport monitor, wire end-of-day board,
   unmatched acknowledgements. Every action asks for a reason and is audit-logged on the server. */
import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, PlugZap, RefreshCw, Send, Sparkles } from "lucide-react";
import { ApiError, download, get, post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { date, dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, Kpi, PageHeader, Skeleton } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Money } from "@/components/ui/Money";
import { Confirm, Drawer, useToast } from "@/components/ui/Overlay";
import { statusColor } from "@/components/flow/Flow";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : "Something went wrong. Try again.");
const PROCESSORS = ["ACH", "CHECKS", "WIRES", "VISA", "BORA", "PDH"];

/* ================================================================== Outbound files */
export function OutboundPage() {
  const { has } = useAuth();
  const [f, setF] = useState({ q: "", status: "", processor: "" });
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <PageHeader title="Outbound files" subtitle="Files TreasuryHub built for the processors, how they were sent, and what came back." />
      <DataTable id="ops-outbound" caption="Outbound files" endpoint="/ops/outbound" initialSort="-created_at"
        query={{ "filter[q]": f.q, "filter[status]": f.status, "filter[processor]": f.processor }}
        toolbar={<>
          <input aria-label="Search file name" className="input !w-56" placeholder="Search file name" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
          <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
            <option value="">All statuses</option>{["built", "sending", "sent", "acknowledged", "failed", "rejected"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</select>
          <select aria-label="Processor" className="input !w-auto" value={f.processor} onChange={(e) => setF({ ...f, processor: e.target.value })}>
            <option value="">All processors</option>{PROCESSORS.map((p) => <option key={p} value={p}>{p}</option>)}</select>
        </>}
        onRowClick={(r) => setOpen(r.id)}
        columns={[
          { key: "created_at", header: "Built", sortKey: "created_at", cell: (o) => dateTime(o.created_at) },
          { key: "filename", header: "File", sortKey: "filename", cell: (o) => <span className="font-medium">{o.filename}{o.is_null_file && <span className="ml-1 text-ink-muted">(empty file)</span>}</span> },
          { key: "company", header: "Company" },
          { key: "processor_code", header: "Processor", sortKey: "processor_code" },
          { key: "window_code", header: "Window", cell: (o) => o.window_code || "Real time" },
          { key: "item_count", header: "Items", align: "right" },
          { key: "total_amount_minor", header: "Total", align: "right", cell: (o) => <Money minor={o.total_amount_minor} debit={false} /> },
          { key: "status", header: "Status", sortKey: "status", cell: (o) => <span title={o.last_error || ""}><Badge status={o.status} /></span> },
          { key: "ack_status", header: "Acknowledgement", cell: (o) => o.ack_status ? <Badge status={o.ack_status} /> : <span className="text-ink-muted">Waiting</span> },
        ]} />
      <Drawer open={!!open} onClose={() => setOpen(null)} title="Outbound file" width="max-w-3xl">
        {open && <OutboundDetail id={open} canReprocess={has("ops.outbound.reprocess")} />}
      </Drawer>
    </>
  );
}

function OutboundDetail({ id, canReprocess }: { id: string; canReprocess: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [ask, setAsk] = useState(false);
  const q = useQuery({ queryKey: ["ops-outbound", id], queryFn: () => get<any>(`/ops/outbound/${id}`) });
  const re = useMutation({
    mutationFn: (reason: string) => post<any>(`/ops/outbound/${id}/reprocess`, { reason }),
    onSuccess: (r) => { toast(r.message, r.ok ? "ok" : "bad"); setAsk(false); qc.invalidateQueries({ queryKey: ["ops-outbound", id] }); qc.invalidateQueries({ queryKey: ["/ops/outbound"] }); },
    onError: (e) => toast(msg(e), "bad"),
  });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const o = q.data;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {o.stored_file_id && <button className="btn btn-sm" onClick={() => download(`/ops/outbound/${o.id}/download`, "GET", o.filename)}><Download size={14} aria-hidden /> Download (before encryption)</button>}
        {canReprocess && ["failed", "rejected"].includes(o.status) && <button className="btn btn-sm btn-primary" onClick={() => setAsk(true)}><RefreshCw size={14} aria-hidden /> Send again</button>}
      </div>
      {o.last_error && <Alert tone="bad" title="Last error">{o.last_error}</Alert>}
      <KV cols={3} items={[["File", o.filename], ["Company", o.company], ["Processor", o.processor_code], ["Format", o.format], ["Transport", o.transport_code],
        ["PGP encrypted", o.pgp_encrypted ? "Yes" : "No"], ["Window", o.window_code ? `${o.window_code} on ${date(o.window_date)}` : "Real time"],
        ["Sent", dateTime(o.sent_at)], ["Attempts", o.attempts], ["Status", <Badge key="s" status={o.status} />],
        ["Acknowledgement", o.ack_status ? <Badge key="a" status={o.ack_status} /> : "Waiting"], ["Next attempt", dateTime(o.next_attempt_at)]]} />
      {o.control && <Card title="Control totals"><KV cols={3} items={Object.entries(o.control).map(([k, v]) => [humanize(k), String(v)])} /></Card>}
      <Card title={`Items (${o.items.length})`} bodyClass="">
        <SimpleTable caption="Items in the file" rows={o.items} rowKey={(r: any, i) => r.item_ref + i} columns={[
          { key: "item_ref", header: "Item" }, { key: "reference", header: "Payment", cell: (r: any) => <Link to={`/payments/${r.payment_id}`}>{r.reference}</Link> },
          { key: "amount_minor", header: "Amount", align: "right", cell: (r: any) => <Money minor={r.amount_minor} debit={false} /> },
          { key: "status", header: "Status", cell: (r: any) => <Badge status={r.status} /> }]} />
      </Card>
      <Card title="Acknowledgements" bodyClass="">
        <SimpleTable caption="Acknowledgements for this file" rows={o.acknowledgements} empty="Nothing has come back yet." columns={[
          { key: "received_at", header: "Received", cell: (a: any) => dateTime(a.received_at) }, { key: "format", header: "Format" },
          { key: "summary", header: "Summary" }, { key: "match_status", header: "Matched", cell: (a: any) => <Badge status={a.match_status === "matched" ? "completed" : "pending"} label={humanize(a.match_status)} /> }]} />
      </Card>
      <Confirm open={ask} title={`Send ${o.filename} again`} confirmLabel="Send again" reason="required" busy={re.isPending}
        onCancel={() => setAsk(false)} onConfirm={(r) => re.mutate(r)}>
        The same file goes to {o.transport_code}. Check that the processor did not receive it, so nothing is paid twice.
      </Confirm>
    </div>
  );
}

/* ================================================================== Message monitor */
export function MessagesPage() {
  const { has } = useAuth();
  const [f, setF] = useState({ q: "", queue: "", status: "" });
  const [open, setOpen] = useState<string | null>(null);
  const stats = useQuery({ queryKey: ["mq-stats"], queryFn: () => get<any>("/ops/messages", { page_size: 10 }), refetchInterval: 10_000 });
  const triage = useQuery({ queryKey: ["mq-triage"], queryFn: () => get<any>("/ops/messages/triage"), refetchInterval: 30_000 });
  return (
    <>
      <PageHeader title="Message monitor" subtitle="Messages on the wire host queues. Failed messages go to backout after three tries and can be replayed." />
      {stats.data?.queues && (
        <div className="mb-4 grid grid-cols-2 gap-4 md:grid-cols-4">
          {(stats.data.queues as any[]).slice(0, 4).map((s) => (
            <Kpi key={s.queue} label={s.queue} value={s.depth} sub={`${s.in_flight} in flight, ${s.backout} in backout, ${s.done} done`} toneName={s.backout ? "bad" : undefined} />
          ))}
        </div>
      )}
      {triage.data && triage.data.groups.length > 0 && (
        <div className="mb-4"><Alert tone="warn" title={<span className="inline-flex items-center gap-1">{triage.data.source === "ai" && <Sparkles size={14} aria-label="Written by AI" />}{triage.data.summary}</span>}>
          <ul className="ml-4 list-disc">{triage.data.suggestions.map((s: string, i: number) => <li key={i}>{s}</li>)}</ul>
          {triage.data.source === "ai" && <p className="mt-1 text-[12px]">AI suggestion. Check before you act.</p>}
        </Alert></div>
      )}
      <DataTable id="ops-messages" caption="Messages" endpoint="/ops/messages" initialSort="-put_at"
        query={{ "filter[q]": f.q, "filter[queue]": f.queue, "filter[status]": f.status }}
        toolbar={<>
          <input aria-label="Correlation ID or text" className="input !w-56" placeholder="Correlation ID or text" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
          <select aria-label="Queue" className="input !w-auto" value={f.queue} onChange={(e) => setF({ ...f, queue: e.target.value })}>
            <option value="">All queues</option>{(stats.data?.queues || []).map((q: any) => <option key={q.queue} value={q.queue}>{q.queue}</option>)}</select>
          <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
            <option value="">All statuses</option>{["ready", "taken", "done", "backout"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}</select>
        </>}
        onRowClick={(r) => setOpen(r.id)}
        columns={[
          { key: "put_at", header: "Put", sortKey: "put_at", cell: (m) => dateTime(m.put_at) },
          { key: "queue", header: "Queue", sortKey: "queue", cell: (m) => <code className="text-[12px]">{m.queue}</code> },
          { key: "type", header: "Type" },
          { key: "correlation_id", header: "Correlation", cell: (m) => <code className="text-[12px]">{m.correlation_id}</code> },
          { key: "backout_count", header: "Tries", align: "right" },
          { key: "status", header: "Status", sortKey: "status", cell: (m) => <Badge status={m.status === "backout" ? "failed" : m.status === "done" ? "completed" : "pending"} label={humanize(m.status)} /> },
          { key: "last_error", header: "Last error", cell: (m) => <span className="text-bad">{m.last_error}</span> },
        ]} />
      <Drawer open={!!open} onClose={() => setOpen(null)} title="Message" width="max-w-2xl">
        {open && <MessageDetail id={open} canReplay={has("ops.message.replay")} />}
      </Drawer>
    </>
  );
}

function MessageDetail({ id, canReplay }: { id: string; canReplay: boolean }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [ask, setAsk] = useState(false);
  const q = useQuery({ queryKey: ["mq", id], queryFn: () => get<any>(`/ops/messages/${id}`) });
  const replay = useMutation({
    mutationFn: (reason: string) => post<any>(`/ops/messages/${id}/replay`, { reason }),
    onSuccess: (r) => { toast(r.message, "ok"); setAsk(false); qc.invalidateQueries(); },
    onError: (e) => toast(msg(e), "bad"),
  });
  if (q.isLoading) return <Skeleton rows={5} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const m = q.data;
  return (
    <div className="space-y-4">
      {canReplay && m.status === "backout" && <button className="btn btn-primary btn-sm" onClick={() => setAsk(true)}><RefreshCw size={14} aria-hidden /> Replay</button>}
      <KV cols={3} items={[["Queue", m.queue], ["Type", m.type], ["Status", humanize(m.status)], ["Correlation", m.correlation_id], ["Reply to", m.reply_to],
        ["Origin queue", m.origin_queue], ["Put", dateTime(m.put_at)], ["Taken", dateTime(m.taken_at)], ["Done", dateTime(m.done_at)], ["Tries", m.backout_count],
        ["Trace", m.trace_id], ["Last error", m.last_error]]} />
      <div><div className="label">Payload</div><pre className="max-h-72 overflow-auto rounded bg-surface-sunken p-2 text-[12px]">{m.payload}</pre></div>
      {m.related?.length > 0 && <Card title="Same correlation ID" bodyClass="">
        <SimpleTable caption="Related messages" rows={m.related} columns={[{ key: "put_at", header: "Put", cell: (r: any) => dateTime(r.put_at) },
          { key: "queue", header: "Queue" }, { key: "type", header: "Type" }, { key: "status", header: "Status", cell: (r: any) => humanize(r.status) }]} />
      </Card>}
      <Confirm open={ask} title="Replay this message" confirmLabel="Replay" reason="required" busy={replay.isPending} onCancel={() => setAsk(false)} onConfirm={(r) => replay.mutate(r)}>
        The message goes back on {m.origin_queue || m.queue} and is processed again.
      </Confirm>
    </div>
  );
}

/* ================================================================== Transport monitor */
export function TransportsPage() {
  const { has } = useAuth();
  const toast = useToast();
  const q = useQuery({ queryKey: ["ops-transports"], queryFn: () => get<any>("/ops/transports"), refetchInterval: 15_000 });
  const [results, setResults] = useState<Record<string, any>>({});
  const test = useMutation({
    mutationFn: (code: string) => post<any>(`/ops/transports/${code}/test`).then((r) => ({ code, ...r })),
    onSuccess: (r) => { setResults((x) => ({ ...x, [r.code]: r })); toast(r.detail, r.ok ? "ok" : "bad"); },
    onError: (e) => toast(msg(e), "bad"),
  });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  return (
    <>
      <PageHeader title="Transport monitor" subtitle="Connect:Direct, MQ, SFTP and folder transports to the processors. A test sends a small file and waits for the answer." />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        {q.data.items.map((t: any) => (
          <Card key={t.code} title={<span className="inline-flex items-center gap-2"><span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: statusColor(t.health === "live" ? "done" : t.health === "failing" ? "failed" : "disabled") }} aria-hidden />{t.name}</span>}
            actions={has("ops.transport.test") && t.enabled && <button className="btn btn-sm" disabled={test.isPending && test.variables === t.code} onClick={() => test.mutate(t.code)}><PlugZap size={14} aria-hidden /> Test</button>}>
            <KV cols={3} items={[["Code", t.code], ["Kind", humanize(t.kind)], ["Health", humanize(t.health)], ["PGP key", t.pgp_key_code || "None"], ["Signed", t.sign ? "Yes" : "No"],
              ["Last file", t.last_file ? `${t.last_file} (${dateTime(t.last_at)})` : "None yet"]]} />
            <div className="mt-2 flex flex-wrap gap-2 text-[12px]">{Object.entries(t.counts || {}).map(([s, n]) => <span key={s} className="chip tone-neutral">{humanize(s)}: {String(n)}</span>)}</div>
            {results[t.code] && <div className="mt-2"><Alert tone={results[t.code].ok ? "ok" : "bad"}>{results[t.code].detail} ({results[t.code].ms} ms)</Alert></div>}
          </Card>
        ))}
      </div>
    </>
  );
}

/* ================================================================== Wire end-of-day board */
export function WireEodPage() {
  const qc = useQueryClient();
  const toast = useToast();
  const [day, setDay] = useState("");
  const [open, setOpen] = useState<any>(null);
  const [act, setAct] = useState<{ kind: "unsuccessful" | "close"; row?: any } | null>(null);
  const q = useQuery({ queryKey: ["wire-eod", day], queryFn: () => get<any>("/ops/wire-eod", day ? { day } : undefined), refetchInterval: 20_000 });
  const done = (r: any) => { toast(r.message, "ok"); setAct(null); qc.invalidateQueries({ queryKey: ["wire-eod"] }); };
  const query = useMutation({ mutationFn: (id: string) => post<any>(`/ops/wire-eod/${id}/query`), onSuccess: (r) => toast(r.message, "ok"), onError: (e) => toast(msg(e), "bad") });
  const unsuccessful = useMutation({ mutationFn: ({ id, reason }: any) => post<any>(`/ops/wire-eod/${id}/unsuccessful`, { reason }), onSuccess: done, onError: (e) => toast(msg(e), "bad") });
  const close = useMutation({ mutationFn: (reason: string) => post<any>("/ops/wire-eod/close", { day: q.data.day, reason }), onSuccess: done, onError: (e) => toast(msg(e), "bad") });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const d = q.data;
  return (
    <>
      <PageHeader title="Wire end of day" subtitle={`Wires sent on ${date(d.day)} that the wire host has not finished. Wire hours ${d.hours.open} to ${d.hours.close}.`}
        actions={<>
          <input type="date" aria-label="Business day" className="input !w-auto" value={day} onChange={(e) => setDay(e.target.value)} />
          {!d.closed && <button className="btn btn-primary" disabled={d.items.length > 0} title={d.items.length ? "Resolve every open wire first" : undefined}
            onClick={() => setAct({ kind: "close" })}>Close the day</button>}
        </>} />
      {d.closed && <div className="mb-4"><Alert tone="ok" title="Day closed">Closed {dateTime(d.closed_at)}.</Alert></div>}
      <Card bodyClass="">
        <SimpleTable caption="Open wires" rows={d.items} empty="Every wire sent today is final." onRowClick={setOpen} columns={[
          { key: "reference", header: "Reference" }, { key: "company", header: "Company" }, { key: "beneficiary", header: "Beneficiary" },
          { key: "amount_minor", header: "Amount", align: "right", cell: (w: any) => <Money minor={w.amount_minor} currency={w.currency} debit={false} /> },
          { key: "status", header: "Status", cell: (w: any) => <span title={w.status_detail || ""}><Badge status={w.status} /></span> },
          { key: "updated_at", header: "Last change", cell: (w: any) => dateTime(w.updated_at) },
          { key: "act", header: "", cell: (w: any) => <div className="flex gap-1" onClick={(e) => e.stopPropagation()}>
            <button className="btn btn-sm" disabled={query.isPending} onClick={() => query.mutate(w.id)}><Send size={14} aria-hidden /> Ask the wire host</button>
            <button className="btn btn-sm btn-danger" onClick={() => setAct({ kind: "unsuccessful", row: w })}>Mark unsuccessful</button></div> },
        ]} />
      </Card>
      <Drawer open={!!open} onClose={() => setOpen(null)} title={open ? `Wire ${open.reference}` : ""}>{open && <WireMessages id={open.id} />}</Drawer>
      <Confirm open={act?.kind === "unsuccessful"} title={`Mark ${act?.row?.reference ?? ""} unsuccessful`} confirmLabel="Mark unsuccessful" danger reason="required"
        busy={unsuccessful.isPending} onCancel={() => setAct(null)} onConfirm={(reason) => unsuccessful.mutate({ id: act!.row.id, reason })}>
        Only do this once the wire host confirms it will not pay the wire. The approvers are told.
      </Confirm>
      <Confirm open={act?.kind === "close"} title="Close the wire business day" confirmLabel="Close the day" reason="required" busy={close.isPending}
        onCancel={() => setAct(null)} onConfirm={(reason) => close.mutate(reason)}>Wires received after this go to the next business day.</Confirm>
    </>
  );
}

function WireMessages({ id }: { id: string }) {
  const q = useQuery({ queryKey: ["wire-msgs", id], queryFn: () => get<any>(`/ops/wire-eod/${id}/messages`) });
  if (q.isLoading) return <Skeleton rows={4} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  return (
    <ol className="space-y-3">
      {q.data.items.map((m: any, i: number) => (
        <li key={i} className="rounded border border-line p-2">
          <div className="flex justify-between text-[12px] text-ink-muted"><span>{m.direction === "out" ? "Sent" : "Received"} {m.type} on {m.queue}</span><span>{dateTime(m.at)}</span></div>
          <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap text-[12px]">{m.payload}</pre>
        </li>
      ))}
      {!q.data.items.length && <li className="text-ink-muted">No messages yet.</li>}
    </ol>
  );
}

/* ================================================================== Unmatched acknowledgements */
export function UnmatchedAcksPage() {
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <PageHeader title="Unmatched acknowledgements" subtitle="Replies from processors that matched no file, or more than one customer. Link each to its file, or dismiss it with a reason." />
      <DataTable id="ops-unmatched" caption="Unmatched acknowledgements" endpoint="/ops/unmatched-acks" initialSort="-received_at" onRowClick={(r) => setOpen(r.id)}
        empty={{ title: "Nothing waiting", body: "Every acknowledgement matched its file." }}
        columns={[
          { key: "received_at", header: "Received", sortKey: "received_at", cell: (a) => dateTime(a.received_at) },
          { key: "filename", header: "File", cell: (a) => <span className="font-medium">{a.filename}</span> },
          { key: "processor_code", header: "Processor" }, { key: "format", header: "Format" },
          { key: "match_note", header: "Why it did not match" }, { key: "summary", header: "Summary" },
        ]} />
      <Drawer open={!!open} onClose={() => setOpen(null)} title="Unmatched acknowledgement" width="max-w-3xl">
        {open && <UnmatchedDetail id={open} onDone={() => setOpen(null)} />}
      </Drawer>
    </>
  );
}

function UnmatchedDetail({ id, onDone }: { id: string; onDone: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [linkTo, setLinkTo] = useState<any>(null);
  const [dismiss, setDismiss] = useState(false);
  const q = useQuery({ queryKey: ["unmatched", id], queryFn: () => get<any>(`/ops/unmatched-acks/${id}`) });
  const ok = (r: any) => { toast(r.message, "ok"); qc.invalidateQueries(); onDone(); };
  const link = useMutation({ mutationFn: (reason: string) => post<any>(`/ops/unmatched-acks/${id}/link`, { outbound_file_id: linkTo.id, reason }), onSuccess: ok, onError: (e) => toast(msg(e), "bad") });
  const dis = useMutation({ mutationFn: (reason: string) => post<any>(`/ops/unmatched-acks/${id}/dismiss`, { reason }), onSuccess: ok, onError: (e) => toast(msg(e), "bad") });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const a = q.data;
  return (
    <div className="space-y-4">
      <KV cols={3} items={[["File", a.filename], ["Processor", a.processor_code], ["Format", a.format], ["Received", dateTime(a.received_at)], ["Why", a.match_note],
        ["Summary", a.summary]]} />
      {Object.keys(a.hints || {}).length > 0 && <Card title="What the file says"><KV cols={3} items={Object.entries(a.hints).map(([k, v]) => [humanize(k), Array.isArray(v) ? v.join(", ") : String(v)])} /></Card>}
      <Card title="Items" bodyClass=""><SimpleTable caption="Acknowledgement items" rows={a.items} rowKey={(_r, i) => String(i)} columns={[
        { key: "ref", header: "Reference" }, { key: "result", header: "Result" }, { key: "message", header: "Message" }]} /></Card>
      <Card title="Recent files to the same processor" bodyClass="">
        <SimpleTable caption="Candidate files" rows={a.candidates} empty="No recent files to this processor." columns={[
          { key: "filename", header: "File" }, { key: "company", header: "Company" }, { key: "sent_at", header: "Sent", cell: (o: any) => dateTime(o.sent_at) },
          { key: "item_count", header: "Items", align: "right" },
          { key: "go", header: "", cell: (o: any) => <button className="btn btn-sm" onClick={() => setLinkTo(o)}>Link to this file</button> }]} />
      </Card>
      {a.content && <div><div className="label">Content (first 4,000 characters)</div><pre className="max-h-60 overflow-auto rounded bg-surface-sunken p-2 text-[12px]">{a.content}</pre></div>}
      <button className="btn btn-danger btn-sm" onClick={() => setDismiss(true)}>Dismiss</button>
      <Confirm open={!!linkTo} title={`Link to ${linkTo?.filename ?? ""}`} confirmLabel="Link" reason="required" busy={link.isPending}
        onCancel={() => setLinkTo(null)} onConfirm={(r) => link.mutate(r)}>
        The acknowledgement is applied to {linkTo?.company}'s payments and delivered to them.
      </Confirm>
      <Confirm open={dismiss} title="Dismiss this acknowledgement" confirmLabel="Dismiss" danger reason="required" busy={dis.isPending}
        onCancel={() => setDismiss(false)} onConfirm={(r) => dis.mutate(r)}>Nobody is told and no payment changes.</Confirm>
    </div>
  );
}
