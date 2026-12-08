import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Eye, Plus, Trash2 } from "lucide-react";
import { get, post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize, money } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, PageHeader, Skeleton, Tabs } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, FormFooter, MoneyInput, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { formatContact } from "@/features/admin/pages";

const SERVICES: Record<string, string> = {
  reporting: "Account information and reporting", ach: "ACH origination", wire: "Wire transfer", instant: "Instant payments", book: "Book transfer",
  check: "Check print", card: "Card payments", sft: "Secure file transfer", mapping: "File mapping", positivepay: "Positive pay",
};
const useConfig = (table: string) => useQuery({ queryKey: ["config", table], queryFn: () => get<any>(`/config/${table}`), staleTime: 300_000 });

/* ================================================================== Companies */
export function CompaniesPage() {
  const nav = useNavigate();
  const { has } = useAuth();
  const segs = useConfig("segments");
  const [f, setF] = useState({ q: "", status: "", segment: "" });
  return (
    <>
      <PageHeader title="Companies" subtitle="Client companies, their services and users."
        actions={has("bank.company.onboard") && <Link to="/companies/onboard" className="btn btn-primary no-underline"><Plus size={14} aria-hidden /> Onboard company</Link>} />
      <DataTable id="bank-companies" caption="Companies" endpoint="/bank/companies" exportable query={f} initialSort="display_name"
        toolbar={
          <>
            <input aria-label="Search" className="input !w-56" placeholder="Name or company code" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>{["active", "pending_approval", "draft", "suspended", "closed"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
            <select aria-label="Segment" className="input !w-auto" value={f.segment} onChange={(e) => setF({ ...f, segment: e.target.value })}>
              <option value="">All segments</option>{(segs.data?.rows || []).map((r: any) => <option key={r.config_key} value={r.config_key}>{r.values.name}</option>)}
            </select>
          </>
        }
        onRowClick={(r) => nav(`/companies/${r.id}`)}
        columns={[
          { key: "company_code", header: "Code", sortKey: "company_code", cell: (c) => <span className="font-mono">{c.company_code}</span> },
          { key: "display_name", header: "Name", sortKey: "display_name" },
          { key: "legal_name", header: "Legal name", hidden: true },
          { key: "market_segment_id", header: "Segment", cell: (c) => segs.data?.rows.find((r: any) => r.config_key === c.market_segment_id)?.values.name || c.market_segment_id },
          { key: "onboarding_date", header: "Since", sortKey: "onboarding_date" },
          { key: "status", header: "Status", sortKey: "status", cell: (c) => <Badge status={c.status} /> },
        ]} />
    </>
  );
}

export function CompanyDetailPage() {
  const { id } = useParams();
  const { has, reload } = useAuth();
  const nav = useNavigate();
  const toast = useToast();
  const q = useQuery({ queryKey: ["bank-company", id], queryFn: () => get<any>(`/bank/companies/${id}`) });
  const reasons = useQuery({ queryKey: ["viewas-reasons"], queryFn: () => get<any[]>("/bank/view-as/reasons"), enabled: has("bank.viewas") });
  const [tab, setTab] = useState("overview");
  const [view, setView] = useState(false);
  const [reason, setReason] = useState("");
  const [note, setNote] = useState("");
  const start = useMutation({
    mutationFn: () => post<any>("/bank/view-as", { company_id: id, reason_code: reason, note }),
    onSuccess: async () => { await reload(); nav("/history"); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const c = q.data;
  return (
    <>
      <PageHeader title={c.display_name} back={{ to: "/companies", label: "Companies" }}
        subtitle={<span className="inline-flex items-center gap-2"><Badge status={c.status} /><span className="font-mono">{c.company_code}</span></span>}
        actions={has("bank.viewas") && c.status === "active" && <button className="btn" onClick={() => setView(true)}><Eye size={14} aria-hidden /> View as this company</button>} />
      <Tabs active={tab} onChange={setTab} tabs={[{ key: "overview", label: "Overview" }, { key: "users", label: "Users", count: c.users.length },
        { key: "accounts", label: "Accounts", count: c.accounts.length }, { key: "controls", label: "Limits and approvals" }, { key: "activity", label: "Activity" }]} />
      {tab === "overview" && (
        <div className="space-y-4">
          <Card><KV items={[["Legal name", c.legal_name], ["Company code", c.company_code], ["ACH company ID", c.ach_company_id], ["Tax ID", c.tax_id_mask],
            ["Relationship manager", c.rm_name], ["Customer since", c.onboarding_date], ["Same-day ACH", c.settings?.same_day_ach ? "Yes" : "No"],
            ["Unmatched check default", humanize(c.settings?.pp_default_decision)]]} /></Card>
          <Card title="Services"><ul className="flex flex-wrap gap-2">{c.services.map((s: any) => <li key={s.code} className={`chip ${s.enabled ? "tone-ok" : "tone-neutral"}`}>{s.name}</li>)}</ul></Card>
          <Card title="Contacts"><KV items={Object.entries(c.contacts || {}).map(([k, v]) => [`${humanize(k)} contact`, formatContact(v)] as [string, string])} /></Card>
        </div>
      )}
      {tab === "users" && <Card bodyClass=""><SimpleTable caption="Users" rows={c.users} columns={[
        { key: "login_id", header: "Login", cell: (u) => <span className="font-mono">{u.login_id}</span> }, { key: "name", header: "Name", cell: (u) => `${u.first_name} ${u.last_name}` },
        { key: "roles", header: "Roles", cell: (u) => (u.roles || []).map((r: any) => r.name).join(", ") }, { key: "last_login_at", header: "Last sign-in", cell: (u) => dateTime(u.last_login_at) },
        { key: "status", header: "Status", cell: (u) => <Badge status={u.status} /> }]} /></Card>}
      {tab === "accounts" && <Card bodyClass=""><SimpleTable caption="Accounts" rows={c.accounts} columns={[
        { key: "nickname", header: "Name" }, { key: "mask", header: "Account", cell: (a) => <span className="font-mono">{a.mask}</span> },
        { key: "routing_number", header: "Routing", cell: (a) => <span className="font-mono">{a.routing_number}</span> }, { key: "type", header: "Type" },
        { key: "currency", header: "Currency" }, { key: "status", header: "Status", cell: (a) => <Badge status={a.status} /> }]} /></Card>}
      {tab === "controls" && (
        <div className="space-y-4">
          <Card title="Company limits" bodyClass=""><SimpleTable caption="Company limits" rows={c.limits} empty="No limits." columns={[
            { key: "service", header: "Service", cell: (l) => SERVICES[l.service] || l.service },
            { key: "per_txn", header: "Per payment", align: "right", cell: (l) => (l.per_txn ? money(l.per_txn) : "No limit") },
            { key: "per_day", header: "Per day", align: "right", cell: (l) => (l.per_day ? money(l.per_day) : "No limit") }]} /></Card>
          <Card title="Approval rules" bodyClass=""><SimpleTable caption="Approval rules" rows={c.policies} empty="No rules: single approval." columns={[
            { key: "label", header: "Action" }, { key: "condition", header: "When", cell: (p) => (Object.keys(p.condition || {}).length ? JSON.stringify(p.condition) : "Always") },
            { key: "approvals_required", header: "Approvals", align: "right" }]} /></Card>
        </div>
      )}
      {tab === "activity" && <Card bodyClass=""><SimpleTable caption="Recent activity" rows={c.activity} rowKey={(e) => String(e.seq)} columns={[
        { key: "at", header: "When", cell: (e) => dateTime(e.at) }, { key: "action", header: "Action", cell: (e) => <code className="text-[12px]">{e.action}</code> }, { key: "summary", header: "Summary" }]} /></Card>}
      <Modal open={view} onClose={() => setView(false)} title={`View ${c.display_name}`}
        footer={<><button className="btn" onClick={() => setView(false)}>Cancel</button><button className="btn btn-primary" disabled={!reason || start.isPending} onClick={() => start.mutate()}>Start read-only view</button></>}>
        <div className="space-y-3">
          <p>You see what the company sees, read-only. Every page you open is recorded.</p>
          <Field label="Reason" required><Select value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Choose" options={(reasons.data || []).map((r) => ({ value: r.code, label: r.label }))} /></Field>
          <Field label="Note"><input className="input" value={note} onChange={(e) => setNote(e.target.value)} placeholder="Case or call reference" /></Field>
        </div>
      </Modal>
    </>
  );
}

/* ================================================================== Onboarding wizard */
type Acct = { account_number: string; routing_number: string; type: string; currency: string; nickname: string };
const STEPS = ["Company", "Accounts", "Services", "Limits and approvals", "Administrator", "Integrated payables", "Review"];
const IP_CHANNELS: [string, string][] = [["web", "Web upload"], ["api", "REST API and SDK"], ["desktop_agent", "Desktop agent"], ["sftp", "Compatible SFTP"], ["ftp_pgp", "FTP with PGP"], ["connect_direct", "Connect:Direct"]];
const ACK_DELIVERY: [string, string][] = [["in_app", "In TreasuryHub"], ["mailbox", "SFTP mailbox"], ["webhook", "Webhook"], ["email", "Email (encrypted PDF)"]];

export function OnboardPage() {
  const nav = useNavigate();
  const toast = useToast();
  const segs = useConfig("segments");
  const pkgs = useConfig("packages");
  const types = useConfig("account_types");
  const rms = useQuery({ queryKey: ["bank-rms"], queryFn: () => get<any[]>("/bank/rms") });
  const [step, setStep] = useState(0);
  const [profile, setProfile] = useState({ legal_name: "", display_name: "", company_code: "", market_segment_id: "", relationship_manager_id: "", ach_company_id: "", contacts: { primary: { name: "", email: "", phone: "" } } });
  const [accounts, setAccounts] = useState<Acct[]>([{ account_number: "", routing_number: "", type: "DDA", currency: "USD", nickname: "Operating" }]);
  const [pkg, setPkg] = useState("");
  const [extra, setExtra] = useState<string[]>([]);
  const [sameDay, setSameDay] = useState(false);
  const [limits, setLimits] = useState<Record<string, { per_txn: number | null; per_day: number | null }>>({});
  const [dual, setDual] = useState<Record<string, { above: number | null; approvals: number }>>({});
  const [admin, setAdmin] = useState({ login_id: "", first_name: "", last_name: "", email: "", phone: "" });
  const [ip, setIp] = useState({ ack_delivery: "in_app", channels: ["web", "api"], card_templates: [] as string[], check_stock: true });
  const cardTemplates = useQuery({ queryKey: ["config", "card_programs"], queryFn: () => get<any>("/config/card_programs") });
  const [errs, setErrs] = useState<Record<string, string>>({});
  const pkgServices: string[] = pkgs.data?.rows.find((r: any) => r.config_key === pkg)?.values.service_codes || [];
  const services = Array.from(new Set([...pkgServices, ...extra]));
  const payServices = services.filter((s) => ["ach", "wire", "instant", "book", "check", "card"].includes(s));

  const submit = useMutation({
    mutationFn: () => post<any>("/bank/companies/onboard", {
      profile: { ...profile, display_name: profile.display_name || null, market_segment_id: profile.market_segment_id || null, relationship_manager_id: profile.relationship_manager_id || null, ach_company_id: profile.ach_company_id || null },
      accounts, service_package: pkg || null, services: Object.fromEntries(extra.map((s) => [s, { enabled: true }])), same_day_ach: sameDay,
      limits: Object.entries(limits).filter(([, l]) => l.per_txn || l.per_day).map(([service, l]) => ({ service, ...l })),
      approval_policies: Object.entries(dual).flatMap(([svc, d]) => (svc === "wire" ? ["wire_domestic", "wire_intl"] : [svc]).map((t) => ({ action_type: `payment.${t}`, condition: d.above ? { min_amount: d.above } : {}, approvals_required: d.approvals }))),
      admin: { ...admin, phone: admin.phone || null },
      payables: ip,
    }),
    onSuccess: (r) => { toast(r.message); nav(`/companies/${r.id}`); },
    onError: (e: Error) => {
      const fe = fieldErrors(e);
      setErrs(fe);
      toast(e.message, "bad");
      const first = Object.keys(fe)[0] || "";
      setStep(first.startsWith("profile") ? 0 : first.startsWith("accounts") ? 1 : first.startsWith("admin") ? 4 : first.startsWith("payables") ? 5 : step);
    },
  });
  const next = () => {
    const e: Record<string, string> = {};
    if (step === 0) {
      if (profile.legal_name.trim().length < 2) e["profile.legal_name"] = "Enter the legal name.";
      if (!/^[A-Za-z0-9]{3,20}$/.test(profile.company_code)) e["profile.company_code"] = "3 to 20 letters or numbers.";
    }
    if (step === 1) accounts.forEach((a, i) => { if (!/^\d{4,17}$/.test(a.account_number)) e[`accounts.${i}.account_number`] = "4 to 17 digits."; });
    if (step === 2 && !services.length) e.services = "Choose a package or at least one service.";
    if (step === 4) {
      if (!/^[A-Za-z0-9._-]{3,80}$/.test(admin.login_id)) e["admin.login_id"] = "At least 3 letters, numbers, dots, dashes or underscores.";
      if (!admin.first_name) e["admin.first_name"] = "Required.";
      if (!admin.last_name) e["admin.last_name"] = "Required.";
      if (!/^\S+@\S+\.\S+$/.test(admin.email)) e["admin.email"] = "Enter a valid email.";
    }
    setErrs(e);
    if (!Object.keys(e).length) setStep(step + 1);
  };
  const setP = (k: string, v: string) => setProfile({ ...profile, [k]: v });
  return (
    <>
      <PageHeader title="Onboard a company" back={{ to: "/companies", label: "Companies" }} subtitle="A second bank user approves the onboarding. Then the administrator is invited." />
      <ol className="mb-4 flex flex-wrap gap-2" aria-label="Steps">
        {STEPS.map((s, i) => <li key={s} aria-current={i === step ? "step" : undefined} className={`chip ${i === step ? "tone-ok" : i < step ? "tone-neutral" : "bg-white text-ink-muted ring-1 ring-line"}`}>{i + 1}. {s}</li>)}
      </ol>
      <Card>
        {step === 0 && (
          <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Legal name" required error={errs["profile.legal_name"]}><input className="input" value={profile.legal_name} onChange={(e) => setP("legal_name", e.target.value)} data-autofocus /></Field>
            <Field label="Display name" help="Defaults to the legal name."><input className="input" value={profile.display_name} onChange={(e) => setP("display_name", e.target.value)} /></Field>
            <Field label="Company code" required error={errs["profile.company_code"]}><input className="input font-mono" value={profile.company_code} onChange={(e) => setP("company_code", e.target.value.toUpperCase())} /></Field>
            <Field label="ACH company ID" error={errs["profile.ach_company_id"]}><input className="input font-mono" maxLength={10} value={profile.ach_company_id} onChange={(e) => setP("ach_company_id", e.target.value)} /></Field>
            <Field label="Market segment"><Select value={profile.market_segment_id} onChange={(e) => setP("market_segment_id", e.target.value)} placeholder="Choose" options={(segs.data?.rows || []).map((r: any) => ({ value: r.config_key, label: r.values.name }))} /></Field>
            <Field label="Relationship manager"><Select value={profile.relationship_manager_id} onChange={(e) => setP("relationship_manager_id", e.target.value)} placeholder="Choose" options={(rms.data || []).map((r) => ({ value: r.id, label: r.name }))} /></Field>
            <Field label="Contact name"><input className="input" value={profile.contacts.primary.name} onChange={(e) => setProfile({ ...profile, contacts: { primary: { ...profile.contacts.primary, name: e.target.value } } })} /></Field>
            <Field label="Contact email"><input type="email" className="input" value={profile.contacts.primary.email} onChange={(e) => setProfile({ ...profile, contacts: { primary: { ...profile.contacts.primary, email: e.target.value } } })} /></Field>
            <Field label="Contact phone"><input className="input" value={profile.contacts.primary.phone} onChange={(e) => setProfile({ ...profile, contacts: { primary: { ...profile.contacts.primary, phone: e.target.value } } })} /></Field>
          </div>
        )}
        {step === 1 && (
          <div className="space-y-3">
            {accounts.map((a, i) => {
              const set = (k: keyof Acct, v: string) => setAccounts(accounts.map((x, j) => (j === i ? { ...x, [k]: v } : x)));
              return (
                <div key={i} className="grid grid-cols-2 gap-2 rounded-lg border border-line p-3 md:grid-cols-6">
                  <Field label="Account number" required error={errs[`accounts.${i}.account_number`]} className="md:col-span-2"><input className="input font-mono" value={a.account_number} onChange={(e) => set("account_number", e.target.value.replace(/\D/g, ""))} /></Field>
                  <Field label="Routing number"><input className="input font-mono" maxLength={9} value={a.routing_number} onChange={(e) => set("routing_number", e.target.value.replace(/\D/g, ""))} /></Field>
                  <Field label="Type"><Select value={a.type} onChange={(e) => set("type", e.target.value)} options={(types.data?.rows || [{ config_key: "DDA", values: { name: "Checking" } }]).map((r: any) => ({ value: r.config_key, label: r.values.name }))} /></Field>
                  <Field label="Name"><input className="input" value={a.nickname} onChange={(e) => set("nickname", e.target.value)} /></Field>
                  <div className="flex items-end">{accounts.length > 1 && <button className="btn btn-ghost" aria-label={`Remove account ${i + 1}`} onClick={() => setAccounts(accounts.filter((_, j) => j !== i))}><Trash2 size={14} aria-hidden /></button>}</div>
                </div>
              );
            })}
            <button className="btn btn-sm" onClick={() => setAccounts([...accounts, { account_number: "", routing_number: "", type: "DDA", currency: "USD", nickname: "" }])}><Plus size={14} aria-hidden /> Add account</button>
          </div>
        )}
        {step === 2 && (
          <div className="space-y-4">
            <Field label="Service package" className="max-w-md"><Select value={pkg} onChange={(e) => setPkg(e.target.value)} placeholder="No package" options={(pkgs.data?.rows || []).map((r: any) => ({ value: r.config_key, label: r.values.name }))} /></Field>
            <fieldset>
              <legend className="label">Services</legend>
              {errs.services && <div className="error-text mb-2">{errs.services}</div>}
              <div className="grid grid-cols-1 gap-1 sm:grid-cols-2">
                {Object.entries(SERVICES).map(([k, label]) => (
                  <Checkbox key={k} label={`${label}${pkgServices.includes(k) ? " (in package)" : ""}`} checked={services.includes(k)} disabled={pkgServices.includes(k)}
                    onChange={(v) => setExtra(v ? [...extra, k] : extra.filter((x) => x !== k))} />
                ))}
              </div>
            </fieldset>
            {services.includes("ach") && <Checkbox label="Allow same-day ACH" checked={sameDay} onChange={setSameDay} />}
          </div>
        )}
        {step === 3 && (
          payServices.length === 0 ? <p className="text-ink-muted">No payment services were chosen, so no limits or approval rules are needed.</p> : (
            <table className="w-full">
              <thead><tr><th className="th">Service</th><th className="th">Per payment limit</th><th className="th">Daily limit</th><th className="th">Second approval above</th><th className="th">Approvals</th></tr></thead>
              <tbody>{payServices.map((s) => (
                <tr key={s}>
                  <td className="td">{SERVICES[s]}</td>
                  <td className="td"><MoneyInput aria-label={`${SERVICES[s]} per payment`} value={limits[s]?.per_txn ?? null} onChange={(v) => setLimits({ ...limits, [s]: { per_day: limits[s]?.per_day ?? null, per_txn: v } })} /></td>
                  <td className="td"><MoneyInput aria-label={`${SERVICES[s]} per day`} value={limits[s]?.per_day ?? null} onChange={(v) => setLimits({ ...limits, [s]: { per_txn: limits[s]?.per_txn ?? null, per_day: v } })} /></td>
                  <td className="td"><MoneyInput aria-label={`${SERVICES[s]} dual control above`} value={dual[s]?.above ?? null} onChange={(v) => setDual({ ...dual, [s]: { approvals: dual[s]?.approvals ?? 2, above: v } })} /></td>
                  <td className="td"><select aria-label={`${SERVICES[s]} approvals`} className="input" value={dual[s]?.approvals ?? 1} onChange={(e) => setDual({ ...dual, [s]: { above: dual[s]?.above ?? null, approvals: Number(e.target.value) } })}>{[1, 2, 3].map((n) => <option key={n} value={n}>{n}</option>)}</select></td>
                </tr>
              ))}</tbody>
            </table>
          )
        )}
        {step === 4 && (
          <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label="Login ID" required error={errs["admin.login_id"]}><input className="input font-mono" value={admin.login_id} onChange={(e) => setAdmin({ ...admin, login_id: e.target.value })} /></Field>
            <Field label="Email" required error={errs["admin.email"]}><input type="email" className="input" value={admin.email} onChange={(e) => setAdmin({ ...admin, email: e.target.value })} /></Field>
            <Field label="First name" required error={errs["admin.first_name"]}><input className="input" value={admin.first_name} onChange={(e) => setAdmin({ ...admin, first_name: e.target.value })} /></Field>
            <Field label="Last name" required error={errs["admin.last_name"]}><input className="input" value={admin.last_name} onChange={(e) => setAdmin({ ...admin, last_name: e.target.value })} /></Field>
            <Field label="Phone"><input className="input" value={admin.phone} onChange={(e) => setAdmin({ ...admin, phone: e.target.value })} /></Field>
          </div>
        )}
        {step === 5 && (
          <div className="max-w-3xl space-y-4">
            <p className="text-ink-muted">How the company's payment files arrive and how processor acknowledgements reach them. Lodged card accounts and the customer's own SSH and PGP keys are added after approval.</p>
            <Field label="Acknowledgements delivered by" error={errs["payables.ack_delivery"]}>
              <Select value={ip.ack_delivery} onChange={(e) => setIp({ ...ip, ack_delivery: e.target.value })} options={ACK_DELIVERY.map(([value, label]) => ({ value, label }))} />
            </Field>
            <fieldset><legend className="label">File channels</legend>
              <div className="grid grid-cols-1 gap-1 sm:grid-cols-2">{IP_CHANNELS.map(([k, label]) => (
                <Checkbox key={k} label={label} checked={ip.channels.includes(k)} onChange={(v) => setIp({ ...ip, channels: v ? [...ip.channels, k] : ip.channels.filter((x) => x !== k) })} />))}</div>
              {errs["payables.channels"] && <div className="error-text">{errs["payables.channels"]}</div>}
            </fieldset>
            <fieldset><legend className="label">Card programs</legend>
              {(cardTemplates.data?.rows || []).length === 0 ? <p className="help">No card program templates are configured.</p> : (
                <div className="space-y-1">{cardTemplates.data.rows.map((r: any) => (
                  <Checkbox key={r.config_key} label={`${r.values.name} (${String(r.values.network).toUpperCase()})`} checked={ip.card_templates.includes(r.config_key)}
                    onChange={(v) => setIp({ ...ip, card_templates: v ? [...ip.card_templates, r.config_key] : ip.card_templates.filter((x) => x !== r.config_key) })} />))}</div>)}
              {errs["payables.card_templates"] && <div className="error-text">{errs["payables.card_templates"]}</div>}
            </fieldset>
            <Checkbox label="Print checks for this company (check stock with logo and signature)" checked={ip.check_stock} onChange={(v) => setIp({ ...ip, check_stock: v })} />
          </div>
        )}
        {step === 6 && (
          <div className="space-y-4">
            {Object.keys(errs).length > 0 && <Alert tone="bad" title="Some details need fixing.">{Object.values(errs).join(" ")}</Alert>}
            <KV items={[["Company", `${profile.display_name || profile.legal_name} (${profile.company_code})`], ["Accounts", accounts.map((a) => `${a.nickname} ending ${a.account_number.slice(-4)}`).join(", ")],
              ["Services", services.map((s) => SERVICES[s]).join(", ")], ["Same-day ACH", sameDay ? "Yes" : "No"],
              ["Limits", Object.entries(limits).filter(([, l]) => l.per_txn || l.per_day).map(([s, l]) => `${SERVICES[s]}: ${l.per_txn ? money(l.per_txn) : "-"} each, ${l.per_day ? money(l.per_day) : "-"} a day`).join("; ") || "None"],
              ["Administrator", `${admin.first_name} ${admin.last_name} (${admin.login_id}), ${admin.email}`],
              ["Acknowledgements", ACK_DELIVERY.find(([k]) => k === ip.ack_delivery)?.[1] || ip.ack_delivery],
              ["File channels", ip.channels.map((c) => IP_CHANNELS.find(([k]) => k === c)?.[1] || c).join(", ") || "None"],
              ["Card programs", ip.card_templates.join(", ") || "None"], ["Check printing", ip.check_stock ? "Yes" : "No"]]} />
          </div>
        )}
        <FormFooter>
          {step > 0 && <button className="btn" onClick={() => setStep(step - 1)}>Back</button>}
          {step < STEPS.length - 1 ? <button className="btn btn-primary" onClick={next}>Continue</button>
            : <button className="btn btn-primary" disabled={submit.isPending} onClick={() => submit.mutate()}>Send for approval</button>}
        </FormFooter>
      </Card>
    </>
  );
}

/* ================================================================== Bank user lookup */
export function BankUsersPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [qs, setQs] = useState("");
  const [act, setAct] = useState<{ u: any; action: string } | null>(null);
  const go = useMutation({
    mutationFn: (reason: string) => post<any>(`/bank/users/${act!.u.id}/${act!.action}`, { reason }),
    onSuccess: (r) => { toast(r.message); setAct(null); qc.invalidateQueries({ queryKey: ["/bank/users"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const can = has("bank.user.manage");
  return (
    <>
      <PageHeader title="User lookup" subtitle="Find any user to help with sign-in problems. Every action needs a reason and is recorded." />
      <DataTable id="bank-users" caption="Users" endpoint="/bank/users" query={{ q: qs }} initialSort="login_id"
        toolbar={<input aria-label="Search" className="input !w-64" placeholder="Name, login or email" value={qs} onChange={(e) => setQs(e.target.value)} />}
        columns={[
          { key: "login_id", header: "Login", sortKey: "login_id", cell: (u) => <span className="font-mono">{u.login_id}</span> },
          { key: "name", header: "Name", sortKey: "last_name", cell: (u) => `${u.first_name} ${u.last_name}` },
          { key: "company", header: "Company" }, { key: "email", header: "Email" },
          { key: "last_login_at", header: "Last sign-in", sortKey: "last_login_at", cell: (u) => dateTime(u.last_login_at) },
          { key: "status", header: "Status", sortKey: "status", cell: (u) => <span><Badge status={u.status} />{u.locked && <span className="ml-1 chip tone-bad">Locked</span>}</span> },
          { key: "act", header: "", cell: (u) => can && (
            <div className="flex justify-end gap-1">
              {u.locked && <button className="btn btn-sm" onClick={() => setAct({ u, action: "unlock" })}>Unlock</button>}
              <button className="btn btn-sm" onClick={() => setAct({ u, action: "reset_mfa" })}>Reset authenticator</button>
              {u.status === "disabled" ? <button className="btn btn-sm" onClick={() => setAct({ u, action: "enable" })}>Enable</button> : <button className="btn btn-sm" onClick={() => setAct({ u, action: "disable" })}>Disable</button>}
            </div>
          ) },
        ]} />
      <Confirm open={!!act} title={`${humanize(act?.action || "")} ${act?.u.login_id}?`} confirmLabel={humanize(act?.action || "")} danger={act?.action === "disable"} reason="required" busy={go.isPending}
        onCancel={() => setAct(null)} onConfirm={(r) => go.mutate(r)}>
        The user is told by email. The action and your reason are recorded in the audit log.
      </Confirm>
    </>
  );
}

/* ================================================================== Announcements */
export function AnnouncementsPage() {
  const toast = useToast();
  const comps = useQuery({ queryKey: ["bank-companies-all"], queryFn: () => get<any>("/bank/companies", { page_size: 50, status: "active" }) });
  const [f, setF] = useState({ title: "", body: "", company_ids: [] as string[] });
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [confirm, setConfirm] = useState(false);
  const send = useMutation({
    mutationFn: () => post<any>("/bank/announcements", f),
    onSuccess: (r) => { toast(r.message); setF({ title: "", body: "", company_ids: [] }); setConfirm(false); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); setConfirm(false); },
  });
  return (
    <>
      <PageHeader title="Announcements" subtitle="Send a message to client users. It appears in their messages and, if they subscribed, by email." />
      <Card>
        <div className="max-w-2xl space-y-3">
          <Field label="Title" required error={errs.title}><input className="input" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} /></Field>
          <Field label="Message" required error={errs.body}><textarea className="input" rows={5} value={f.body} onChange={(e) => setF({ ...f, body: e.target.value })} /></Field>
          <fieldset>
            <legend className="label">Send to</legend>
            <Checkbox label="Every company" checked={f.company_ids.length === 0} onChange={(v) => v && setF({ ...f, company_ids: [] })} />
            <div className="mt-2 grid max-h-56 grid-cols-1 gap-1 overflow-auto sm:grid-cols-2">
              {(comps.data?.items || []).map((c: any) => <Checkbox key={c.id} label={c.display_name} checked={f.company_ids.includes(c.id)}
                onChange={(v) => setF({ ...f, company_ids: v ? [...f.company_ids, c.id] : f.company_ids.filter((x) => x !== c.id) })} />)}
            </div>
          </fieldset>
        </div>
        <FormFooter><button className="btn btn-primary" disabled={!f.title.trim() || !f.body.trim()} onClick={() => setConfirm(true)}>Send announcement</button></FormFooter>
      </Card>
      <Confirm open={confirm} title="Send this announcement?" confirmLabel="Send" busy={send.isPending} onCancel={() => setConfirm(false)} onConfirm={() => send.mutate()}>
        {f.company_ids.length ? `Users at ${f.company_ids.length} compan${f.company_ids.length === 1 ? "y" : "ies"} get it.` : "Every active client user gets it."} It cannot be recalled.
      </Confirm>
    </>
  );
}
