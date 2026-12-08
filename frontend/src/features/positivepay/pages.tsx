import { useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Upload } from "lucide-react";
import { get, post, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { date as fmtDate, dateTime, humanize } from "@/lib/format";
import { Alert, Badge, PageHeader, Tabs } from "@/components/ui/Layout";
import { DataTable } from "@/components/ui/DataTable";
import { Field, fieldErrors, MoneyInput, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { Money } from "@/components/ui/Money";

const useAccts = () => useQuery({ queryKey: ["rep-accounts"], queryFn: () => get<any>("/reporting/accounts"), staleTime: 60_000 });

/* ================================================================== Issued checks */
export function IssuesPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const accts = useAccts();
  const [f, setF] = useState({ status: "", q: "" });
  const [form, setForm] = useState<any>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [voidId, setVoidId] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const can = has("positivepay.issue.manage");
  const save = useMutation({
    mutationFn: () => post<any>("/positive-pay/issues", form),
    onSuccess: (r) => { toast(r.message || "Check added."); setForm(null); qc.invalidateQueries({ queryKey: ["/positive-pay/issues"] }); },
    onError: (e: Error) => setErrs(fieldErrors(e)),
  });
  const up = useMutation({
    mutationFn: () => { const fd = new FormData(); fd.append("file", fileRef.current!.files![0]); return upload<any>("/positive-pay/issues/upload", fd); },
    onSuccess: (r) => { if (r.run_id) { toast(r.message); nav(`/mapping/runs/${r.run_id}`); } else toast(r.message, "bad"); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <>
      <PageHeader title="Issued checks" subtitle="Checks you have written. Presented checks are matched against this list."
        actions={can && (
          <>
            <input ref={fileRef} type="file" accept=".csv,.txt,.xlsx" className="sr-only" id="pp-file" onChange={() => fileRef.current?.files?.length && up.mutate()} />
            <label htmlFor="pp-file" className="btn cursor-pointer"><Upload size={14} aria-hidden /> Upload issue file</label>
            <button className="btn btn-primary" onClick={() => setForm({ account_id: "", check_number: "", amount_minor: null, issue_date: new Date().toISOString().slice(0, 10), payee: "" })}><Plus size={14} aria-hidden /> Add check</button>
          </>
        )} />
      <DataTable id="pp-issues" caption="Issued checks" endpoint="/positive-pay/issues" exportable query={f} initialSort="-created_at"
        toolbar={
          <>
            <input aria-label="Search" className="input !w-48" placeholder="Check number or payee" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>{["issued", "paid", "void", "stale"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
          </>
        }
        empty={{ title: "No issued checks.", body: "Add checks one by one or upload an issue file." }}
        columns={[
          { key: "check_number", header: "Check", sortKey: "check_number", cell: (r) => <span className="num">{r.check_number}</span> },
          { key: "account", header: "Account" },
          { key: "payee", header: "Payee" },
          { key: "issue_date", header: "Issued", sortKey: "issue_date", cell: (r) => fmtDate(r.issue_date) },
          { key: "amount_minor", header: "Amount", align: "right", sortKey: "amount", cell: (r) => <Money minor={r.amount_minor} /> },
          { key: "source", header: "Source", hidden: true, cell: (r) => humanize(r.source) },
          { key: "status", header: "Status", sortKey: "status", cell: (r) => <Badge status={r.status} /> },
          { key: "act", header: "", cell: (r) => can && r.status === "issued" && <button className="btn btn-sm" onClick={() => setVoidId(r.id)}>Void</button> },
        ]} />
      <Modal open={!!form} onClose={() => setForm(null)} title="Add issued check"
        footer={<><button className="btn" onClick={() => setForm(null)}>Cancel</button><button className="btn btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>Add check</button></>}>
        {form && (
          <div className="grid grid-cols-2 gap-3">
            <Field label="Account" required error={errs.account_id} className="col-span-2"><Select value={form.account_id} onChange={(e) => setForm({ ...form, account_id: e.target.value })} placeholder="Choose" options={(accts.data?.accounts || []).map((a: any) => ({ value: a.id, label: a.label }))} /></Field>
            <Field label="Check number" required error={errs.check_number}><input className="input num" value={form.check_number} onChange={(e) => setForm({ ...form, check_number: e.target.value.replace(/\D/g, "") })} /></Field>
            <Field label="Amount" required error={errs.amount_minor}><MoneyInput value={form.amount_minor} onChange={(v) => setForm({ ...form, amount_minor: v })} /></Field>
            <Field label="Issue date" required error={errs.issue_date}><input type="date" className="input" value={form.issue_date} onChange={(e) => setForm({ ...form, issue_date: e.target.value })} /></Field>
            <Field label="Payee"><input className="input" value={form.payee} onChange={(e) => setForm({ ...form, payee: e.target.value })} /></Field>
          </div>
        )}
      </Modal>
      <Confirm open={!!voidId} title="Void this check?" confirmLabel="Void check" danger reason="required" onCancel={() => setVoidId(null)}
        onConfirm={async (reason) => { try { const r = await post<any>(`/positive-pay/issues/${voidId}/void`, { reason }); toast(r.message || "Check voided."); qc.invalidateQueries({ queryKey: ["/positive-pay/issues"] }); } catch (e: any) { toast(e.message, "bad"); } setVoidId(null); }}>
        If it is presented later it will come back as an exception.
      </Confirm>
    </>
  );
}

/* ================================================================== Exceptions */
export function ExceptionsPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [tab, setTab] = useState("pending");
  const [sel, setSel] = useState<any[]>([]);
  const [decide, setDecide] = useState<{ ids: string[]; decision: "pay" | "return" } | null>(null);
  const can = has("positivepay.exception.decide");
  const go = useMutation({
    mutationFn: ({ ids, decision, reason }: { ids: string[]; decision: string; reason: string }) =>
      ids.length === 1 ? post<any>(`/positive-pay/exceptions/${ids[0]}/decide`, { decision, reason }) : post<any>("/positive-pay/exceptions/bulk", { ids, decision, reason }),
    onSuccess: (r) => { toast(r.message || "Decision saved."); setDecide(null); setSel([]); qc.invalidateQueries({ queryKey: ["/positive-pay/exceptions"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  return (
    <>
      <PageHeader title="Positive pay exceptions" subtitle="Presented checks that do not match what you issued. Decide before the deadline or the default applies." />
      <Tabs tabs={[{ key: "pending", label: "To decide" }, { key: "all", label: "All" }]} active={tab} onChange={setTab} />
      <DataTable id={`pp-exc-${tab}`} caption="Exceptions" endpoint="/positive-pay/exceptions" exportable query={{ decision: tab }} initialSort="decision_deadline"
        selectable={can && tab === "pending"} onSelectionChange={setSel}
        toolbar={can && sel.length > 0 && (
          <>
            <span className="text-ink-muted">{sel.length} selected</span>
            <button className="btn btn-sm btn-primary" onClick={() => setDecide({ ids: sel.map((s) => s.id), decision: "pay" })}>Pay selected</button>
            <button className="btn btn-sm" onClick={() => setDecide({ ids: sel.map((s) => s.id), decision: "return" })}>Return selected</button>
          </>
        )}
        empty={{ title: "No exceptions.", body: tab === "pending" ? "Every presented check matches what you issued." : undefined }}
        columns={[
          { key: "check_number", header: "Check", sortKey: "check_number", cell: (r) => <span className="num">{r.check_number}</span> },
          { key: "account", header: "Account" },
          { key: "reason_label", header: "Why", cell: (r) => <Badge toneName="bad" label={r.reason_label} /> },
          { key: "presented_amount", header: "Presented", align: "right", sortKey: "presented_amount", cell: (r) => <Money minor={r.presented_amount} /> },
          { key: "issued_amount", header: "Issued", align: "right", cell: (r) => r.issued_amount ? <Money minor={r.issued_amount} /> : <span className="text-ink-muted">Not issued</span> },
          { key: "presented_payee", header: "Payee on check", cell: (r) => <span>{r.presented_payee}{r.payee_score !== null && r.payee_score !== undefined && <span className="ml-1 text-[12px] text-ink-muted">({r.payee_score}% match)</span>}</span> },
          { key: "decision_deadline", header: "Decide by", sortKey: "decision_deadline", cell: (r) => <span className={r.overdue ? "text-bad" : ""}>{dateTime(r.decision_deadline)}</span> },
          { key: "decision", header: "Decision", cell: (r) => r.decision === "pending" ? <Badge status="pending" label="To decide" /> : <span><Badge status={r.decision === "pay" ? "paid" : "returned"} label={humanize(r.decision)} />{r.defaulted && <span className="ml-1 text-[12px] text-ink-muted">(default)</span>}</span> },
          { key: "act", header: "", cell: (r) => can && r.decision === "pending" && (
            <div className="flex justify-end gap-1">
              <button className="btn btn-sm" onClick={() => setDecide({ ids: [r.id], decision: "pay" })}>Pay</button>
              <button className="btn btn-sm" onClick={() => setDecide({ ids: [r.id], decision: "return" })}>Return</button>
            </div>
          ) },
        ]} />
      <Confirm open={!!decide} title={decide?.decision === "pay" ? `Pay ${decide.ids.length} check(s)?` : `Return ${decide?.ids.length} check(s)?`}
        confirmLabel={decide?.decision === "pay" ? "Pay" : "Return"} danger={decide?.decision === "return"} reason={decide?.decision === "return" ? "required" : "optional"}
        busy={go.isPending} onCancel={() => setDecide(null)} onConfirm={(reason) => decide && go.mutate({ ...decide, reason })}>
        {decide?.decision === "pay" ? "The bank pays the check as presented." : "The check is returned unpaid to the presenting bank."}
      </Confirm>
      {!can && <div className="mt-3"><Alert tone="info">You can see exceptions but not decide them.</Alert></div>}
    </>
  );
}
