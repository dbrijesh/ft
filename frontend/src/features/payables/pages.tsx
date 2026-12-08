import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, Upload } from "lucide-react";
import { download, get, put } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, Kpi, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Money } from "@/components/ui/Money";
import { Field, fieldErrors, Select } from "@/components/ui/Form";
import { Drawer, useToast } from "@/components/ui/Overlay";
import { FlowGraph, FlowTable, type FlowNodeIn } from "@/components/flow/Flow";
import { money } from "@/lib/format";

const FILE_STATUSES = ["mapping", "review", "submitted", "failed", "cancelled"];

/* ================================================================== Payment files */
export function FilesPage() {
  const nav = useNavigate();
  const { has } = useAuth();
  const [f, setF] = useState({ q: "", status: "" });
  return (
    <>
      <PageHeader title="Payment files" subtitle="Every file you sent, by web, API, agent, SFTP or Connect:Direct, and where its payments are now."
        actions={has("ip.file.upload") && <Link to="/payments/imports" className="btn btn-primary no-underline"><Upload size={14} aria-hidden /> Upload a file</Link>} />
      <DataTable id="payables-files" caption="Payment files" endpoint="/payables/files" initialSort="-created_at"
        query={{ "filter[q]": f.q, "filter[status]": f.status }}
        toolbar={<>
          <input aria-label="Search file name" className="input !w-56" placeholder="Search file name" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
          <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
            <option value="">All statuses</option>{FILE_STATUSES.map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
          </select>
        </>}
        onRowClick={(r) => nav(`/payables/files/${r.id}`)}
        empty={{ title: "No payment files yet", body: "Files you upload or send through a channel appear here." }}
        columns={[
          { key: "file_name", header: "File", sortKey: "file_name", cell: (r) => <span className="font-medium">{r.file_name}</span> },
          { key: "received_at", header: "Received", sortKey: "created_at", cell: (r) => dateTime(r.received_at || r.created_at) },
          { key: "channel", header: "Source", cell: (r) => humanize(r.channel) },
          { key: "by_type", header: "Types", cell: (r) => Object.keys(r.by_type || {}).map(humanize).join(", ") || "-" },
          { key: "total_count", header: "Payments", align: "right", cell: (r) => <span className="num">{r.total_count}</span> },
          { key: "rejected_count", header: "Rejected", align: "right", cell: (r) => <span className={`num ${r.rejected_count ? "text-bad" : ""}`}>{r.rejected_count}</span> },
          { key: "total_amount_minor", header: "Total", align: "right", sortKey: "total_amount", cell: (r) => <Money minor={r.total_amount_minor} debit={false} /> },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <Badge status={r.status} /> },
        ]} />
    </>
  );
}

function journeyNodes(j: any): FlowNodeIn[] {
  return (j?.nodes || []).map((n: any) => {
    const d = n.data || {};
    let sub: string | undefined;
    if (n.type === "source") sub = `${d.items} payments, ${money(d.total)}`;
    else if (n.type === "lane") sub = `${d.count} payments, ${money(d.total)}`;
    else if (n.type === "outbound") sub = `${d.items ?? 0} items, ${humanize(d.status)}${d.ack_status ? `, ack ${humanize(d.ack_status)}` : ""}`;
    else if (n.type === "ack") sub = d.summary || humanize(d.match_status);
    else if (n.type === "customer") sub = d.delivery ? `By ${humanize(d.delivery)}` : undefined;
    return { id: n.id, type: n.type, label: n.label, sub, status: n.status, data: d };
  });
}

/* ================================================================== File detail with journey */
export function FileDetailPage() {
  const { id } = useParams();
  const [sel, setSel] = useState<FlowNodeIn | null>(null);
  const [tab, setTab] = useState("journey");
  const q = useQuery({ queryKey: ["payables-file", id], queryFn: () => get<any>(`/payables/files/${id}`), refetchInterval: 10_000 });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const f = q.data;
  const nodes = journeyNodes(f.journey);
  return (
    <>
      <PageHeader title={f.file_name} back={{ to: "/payables/files", label: "Payment files" }}
        subtitle={<>Received {dateTime(f.received_at)} by {humanize(f.channel)} <Badge status={f.status} /></>}
        actions={<Link className="btn no-underline" to={`/payments?payment_file_id=${f.id}`}>Open in payment activity</Link>} />
      <div className="mb-4 grid grid-cols-2 gap-4 md:grid-cols-4">
        <Kpi label="Payments" value={f.total_count} />
        <Kpi label="Total" value={<Money minor={f.total_amount_minor} debit={false} />} />
        <Kpi label="Completed" value={f.by_status?.completed || 0} toneName="ok" />
        <Kpi label="Rejected or returned" value={(f.by_status?.rejected || 0) + (f.by_status?.returned || 0) + (f.by_status?.failed || 0)}
          toneName={(f.by_status?.rejected || f.by_status?.returned || f.by_status?.failed) ? "bad" : undefined} />
      </div>
      <Tabs active={tab} onChange={setTab} tabs={[{ key: "journey", label: "Journey" }, { key: "payments", label: "Payments", count: f.payments.length }]} />
      {tab === "journey" ? (
        <Card title="Where this file went" actions={<span className="text-[12px] text-ink-muted">Select a step for details. Updates every 10 seconds.</span>}>
          <FlowGraph caption={`Journey of ${f.file_name}`} nodes={nodes} edges={f.journey?.edges || []} height={460} onNodeClick={setSel} />
          <FlowTable nodes={nodes} />
        </Card>
      ) : (
        <Card bodyClass="">
          <SimpleTable caption="Payments in this file" rows={f.payments} columns={[
            { key: "reference", header: "Reference", cell: (p: any) => <Link to={`/payments/${p.id}`}>{p.reference}</Link> },
            { key: "type", header: "Type", cell: (p: any) => humanize(p.type) },
            { key: "beneficiary", header: "Payee" },
            { key: "processor_code", header: "Processor", cell: (p: any) => p.processor_code || "-" },
            { key: "amount_minor", header: "Amount", align: "right", cell: (p: any) => <Money minor={p.amount_minor} currency={p.currency} debit={false} /> },
            { key: "status", header: "Status", cell: (p: any) => <span title={p.status_detail || ""}><Badge status={p.status} /></span> },
          ]} />
        </Card>
      )}
      <Drawer open={!!sel} onClose={() => setSel(null)} title={sel?.label || ""}>
        {sel && <JourneyStep node={sel} />}
      </Drawer>
    </>
  );
}

function JourneyStep({ node }: { node: FlowNodeIn }) {
  const d = node.data || {};
  const rows: [string, any][] = Object.entries(d).filter(([k, v]) => !["id", "statuses"].includes(k) && v !== null && typeof v !== "object")
    .map(([k, v]) => [humanize(k), /total|amount/.test(k) ? money(v as number) : /_at$/.test(k) ? dateTime(v as string) : String(v)]);
  return (
    <div className="space-y-3">
      <Badge status={node.status === "done" ? "completed" : node.status === "failed" ? "failed" : node.status === "in_flight" ? "sent" : "pending"}
        label={humanize(node.status)} />
      <KV cols={2} items={rows} />
      {d.statuses && <KV cols={2} items={Object.entries(d.statuses).map(([k, v]) => [humanize(k), String(v)])} />}
      {node.type === "ack" && d.id && <button className="btn btn-sm" onClick={() => download(`/payables/acks/${d.delivery_id || d.id}/download`)}><Download size={14} aria-hidden /> Download</button>}
    </div>
  );
}

/* ================================================================== Acknowledgements and preferences */
export function AcksPage() {
  const { has } = useAuth();
  const [tab, setTab] = useState("received");
  const [proc, setProc] = useState("");
  return (
    <>
      <PageHeader title="Acknowledgements" subtitle="Results from the processors for your files, delivered the way you choose." />
      <Tabs active={tab} onChange={setTab} tabs={[{ key: "received", label: "Received" }, ...(has("ip.ack.manage") ? [{ key: "prefs", label: "Delivery preferences" }] : [])]} />
      {tab === "received" ? (
        <DataTable id="payables-acks" caption="Acknowledgements" endpoint="/payables/acks" initialSort="-created_at" query={{ "filter[processor]": proc }}
          toolbar={<select aria-label="Processor" className="input !w-auto" value={proc} onChange={(e) => setProc(e.target.value)}>
            <option value="">All processors</option>{["ACH", "CHECKS", "WIRES", "VISA", "BORA", "PDH"].map((p) => <option key={p} value={p}>{p}</option>)}</select>}
          empty={{ title: "No acknowledgements yet", body: "They arrive here once a processor answers for one of your files." }}
          columns={[
            { key: "created_at", header: "Received", sortKey: "created_at", cell: (a) => dateTime(a.created_at) },
            { key: "filename", header: "File", sortKey: "filename", cell: (a) => <span className="font-medium">{a.filename}</span> },
            { key: "processor_code", header: "Processor", sortKey: "processor_code" },
            { key: "summary", header: "Summary" },
            { key: "channel", header: "Delivered by", cell: (a) => humanize(a.channel) },
            { key: "status", header: "Status", sortKey: "status", cell: (a) => <Badge status={a.status === "delivered" ? "completed" : a.status} label={humanize(a.status)} /> },
            { key: "dl", header: "", cell: (a) => a.stored_file_id ? <button className="btn btn-ghost btn-sm" aria-label={`Download ${a.filename}`}
              onClick={(e) => { e.stopPropagation(); download(`/payables/acks/${a.id}/download`, "GET", a.filename); }}><Download size={14} aria-hidden /></button> : null },
          ]} />
      ) : <AckPreferences />}
    </>
  );
}

function AckPreferences() {
  const qc = useQueryClient();
  const toast = useToast();
  const q = useQuery({ queryKey: ["ack-prefs"], queryFn: () => get<any>("/payables/ack-preferences") });
  const profiles = useQuery({ queryKey: ["profiles-mini"], queryFn: () => get<any>("/mapping/profiles", { page_size: 50 }) });
  const [edit, setEdit] = useState<any>(null);
  const save = useMutation({
    mutationFn: (p: any) => put(`/payables/ack-preferences/${p.processor_code}`, p),
    onSuccess: () => { toast("Delivery preference saved.", "ok"); setEdit(null); qc.invalidateQueries({ queryKey: ["ack-prefs"] }); },
  });
  if (q.isLoading) return <Skeleton rows={4} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const errs = fieldErrors(save.error);
  return (
    <Card bodyClass="">
      <SimpleTable caption="Delivery preferences per processor" rows={q.data.items} columns={[
        { key: "processor", header: "Processor" },
        { key: "delivery", header: "Delivered by", cell: (p: any) => humanize(p.delivery) },
        { key: "format", header: "Format", cell: (p: any) => ({ csv: "CSV", x12_passthrough: "X12 passed through", custom: "Custom layout" } as any)[p.format] || p.format },
        { key: "to", header: "Destination", cell: (p: any) => p.delivery === "webhook" ? p.webhook_url : p.delivery === "email" ? p.email : p.delivery === "mailbox" ? "Your SFTP outbound folder" : "This page" },
        { key: "edit", header: "", cell: (p: any) => <button className="btn btn-sm" onClick={() => setEdit({ ...p })}>Change</button> },
      ]} />
      <Drawer open={!!edit} onClose={() => setEdit(null)} title={edit ? `Acknowledgements from ${edit.processor}` : ""}>
        {edit && (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(edit); }}>
            {save.isError && !Object.keys(errs).length && <ErrorBox error={save.error} />}
            <Field label="Deliver by" error={errs.delivery}>
              <Select value={edit.delivery} onChange={(e) => setEdit({ ...edit, delivery: e.target.value })}
                options={q.data.delivery_options.map((d: string) => ({ value: d, label: ({ in_app: "In TreasuryHub", mailbox: "SFTP mailbox", webhook: "Webhook", email: "Email (encrypted PDF)" } as any)[d] || humanize(d) }))} />
            </Field>
            <Field label="Format" error={errs.format}>
              <Select value={edit.format} onChange={(e) => setEdit({ ...edit, format: e.target.value })}
                options={q.data.format_options.filter((o: string) => o !== "x12_passthrough" || edit.x12_available)
                  .map((o: string) => ({ value: o, label: ({ csv: "CSV", x12_passthrough: "X12 passed through", custom: "Custom layout from a mapping profile" } as any)[o] }))} />
            </Field>
            {edit.delivery === "webhook" && <Field label="Webhook address" error={errs.webhook_url}><input className="input" value={edit.webhook_url} onChange={(e) => setEdit({ ...edit, webhook_url: e.target.value })} placeholder="https://" /></Field>}
            {edit.delivery === "email" && <Field label="Email address" error={errs.email} help="The PDF is protected with your report password."><input className="input" type="email" value={edit.email} onChange={(e) => setEdit({ ...edit, email: e.target.value })} /></Field>}
            {edit.format === "custom" && <Field label="Layout profile" error={errs.mapping_profile_id}>
              <Select value={edit.mapping_profile_id || ""} onChange={(e) => setEdit({ ...edit, mapping_profile_id: e.target.value || null })}
                options={[{ value: "", label: "Choose a profile" }, ...(profiles.data?.items || []).map((p: any) => ({ value: p.id, label: p.name }))]} />
            </Field>}
            <div className="flex justify-end gap-2"><button type="button" className="btn" onClick={() => setEdit(null)}>Cancel</button>
              <button className="btn btn-primary" disabled={save.isPending}>Save</button></div>
          </form>
        )}
      </Drawer>
    </Card>
  );
}

/* ================================================================== Routing diagram (bank configuration) */
export function RoutingPage() {
  const q = useQuery({ queryKey: ["routing"], queryFn: () => get<any>("/payables/routing") });
  const [sel, setSel] = useState<FlowNodeIn | null>(null);
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const nodes: FlowNodeIn[] = q.data.nodes.map((n: any) => ({ id: n.id, type: n.type, label: n.label, status: n.status === "disabled" ? "disabled" : "done",
    sub: n.type === "processor" ? `${humanize(n.data?.mode || "")}${n.data?.inbound_format ? `, ${n.data.inbound_format}` : ""}` :
      n.type === "transport" ? humanize(n.data?.kind || "") : undefined, data: n.data }));
  return (
    <>
      <PageHeader title="Payment routing" subtitle="Which processor receives each payment type, and over which transport. Change routes under Processors and Transports."
        back={{ to: "/config", label: "Bank configuration" }}
        actions={<><Link className="btn no-underline" to="/config/processors">Processors</Link><Link className="btn no-underline" to="/config/transports">Transports</Link></>} />
      <Card><FlowGraph caption="Routing from payment types to processors and transports" nodes={nodes} edges={q.data.edges} height={520} onNodeClick={setSel} />
        <FlowTable nodes={nodes} /></Card>
      <Drawer open={!!sel} onClose={() => setSel(null)} title={sel?.label || ""}>
        {sel && <KV cols={2} items={Object.entries(sel.data || {}).filter(([, v]) => typeof v !== "object").map(([k, v]) => [humanize(k), String(v)])} />}
        {sel?.status === "disabled" && <div className="mt-3"><Alert tone="warn">This step is turned off.</Alert></div>}
      </Drawer>
    </>
  );
}
