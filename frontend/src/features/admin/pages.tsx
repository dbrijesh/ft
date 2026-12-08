import { useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { get, patch, post, put } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize, money } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, KV, PageHeader, Skeleton } from "@/components/ui/Layout";
import { DataTable, SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, FormFooter } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { ApprovalDrawer } from "@/features/home/pages";

const useRoles = () => useQuery({ queryKey: ["admin-roles"], queryFn: () => get<any>("/admin/roles"), staleTime: 60_000 });

/* ================================================================== Users */
export function UsersPage() {
  const nav = useNavigate();
  const { has } = useAuth();
  const [f, setF] = useState({ q: "", status: "" });
  return (
    <>
      <PageHeader title="Users" subtitle="People who can sign in for your company. New users and changes need a second administrator."
        actions={has("admin.user.create") && <Link to="/admin/users/new" className="btn btn-primary no-underline"><Plus size={14} aria-hidden /> Add user</Link>} />
      <DataTable id="admin-users" caption="Users" endpoint="/admin/users" exportable query={f} initialSort="login_id"
        toolbar={
          <>
            <input aria-label="Search" className="input !w-48" placeholder="Name, login or email" value={f.q} onChange={(e) => setF({ ...f, q: e.target.value })} />
            <select aria-label="Status" className="input !w-auto" value={f.status} onChange={(e) => setF({ ...f, status: e.target.value })}>
              <option value="">All statuses</option>{["active", "invited", "pending_approval", "disabled"].map((s) => <option key={s} value={s}>{humanize(s)}</option>)}
            </select>
          </>
        }
        onRowClick={(r) => nav(`/admin/users/${r.id}`)}
        columns={[
          { key: "login_id", header: "Login", sortKey: "login_id", cell: (u) => <span className="font-mono">{u.login_id}</span> },
          { key: "name", header: "Name", sortKey: "last_name", cell: (u) => `${u.first_name} ${u.last_name}` },
          { key: "email", header: "Email" },
          { key: "roles", header: "Roles", cell: (u) => (u.roles || []).map((r: any) => r.name).join(", ") },
          { key: "last_login_at", header: "Last sign-in", sortKey: "last_login_at", cell: (u) => dateTime(u.last_login_at) },
          { key: "status", header: "Status", sortKey: "status", cell: (u) => <span><Badge status={u.status} />{u.locked && <span className="ml-1 chip tone-bad">Locked</span>}</span> },
        ]} />
    </>
  );
}

type LimitRow = { service: string; per_txn: number | null; per_day: number | null; per_batch: number | null };

export function UserEditPage() {
  const { id } = useParams();
  const isNew = !id;
  const nav = useNavigate();
  const toast = useToast();
  const qc = useQueryClient();
  const { has, me } = useAuth();
  const roles = useRoles();
  const lims = useQuery({ queryKey: ["admin-limits"], queryFn: () => get<any>("/admin/limits"), enabled: has("admin.limit.manage") });
  const user = useQuery({ queryKey: ["admin-user", id], queryFn: () => get<any>(`/admin/users/${id}`), enabled: !isNew });
  const [f, setF] = useState<any>({ login_id: "", first_name: "", last_name: "", email: "", phone: "", role_codes: [], overrides: [], limits: [] as LimitRow[], note: "" });
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [action, setAction] = useState<string | null>(null);

  useEffect(() => {
    const u = user.data;
    if (!u) return;
    setF({ login_id: u.login_id, first_name: u.first_name, last_name: u.last_name, email: u.email, phone: u.phone || "", role_codes: u.roles.map((r: any) => r.code),
      overrides: u.overrides, limits: (u.limits || []).map((l: any) => ({ service: l.service, per_txn: l.per_txn, per_day: l.per_day, per_batch: l.per_batch })), note: "" });
  }, [user.data]);

  const save = useMutation({
    mutationFn: () => {
      const limits = f.limits.filter((l: LimitRow) => l.per_txn || l.per_day || l.per_batch);
      if (isNew) return post<any>("/admin/users", { ...f, phone: f.phone || null, limits });
      const u = user.data;
      const body: any = { note: f.note, role_codes: f.role_codes, overrides: f.overrides, limits };
      for (const k of ["first_name", "last_name", "email", "phone"]) if ((f[k] || "") !== (u[k] || "")) body[k] = f[k] || null;
      return patch<any>(`/admin/users/${id}`, body);
    },
    onSuccess: (r) => { toast(r.message); qc.invalidateQueries({ queryKey: ["/admin/users"] }); qc.invalidateQueries({ queryKey: ["admin-user", id] }); if (isNew) nav("/admin/users"); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); },
  });
  const act = useMutation({
    mutationFn: (a: string) => post<any>(`/admin/users/${id}/${a}`),
    onSuccess: (r) => { toast(r.message); setAction(null); qc.invalidateQueries({ queryKey: ["admin-user", id] }); },
    onError: (e: Error) => { toast(e.message, "bad"); setAction(null); },
  });
  if (!isNew && user.isLoading) return <Skeleton rows={8} />;
  if (user.isError) return <ErrorBox error={user.error} />;
  const u = user.data;
  const services: Record<string, string> = lims.data?.services || {};
  const companyLimit = (svc: string) => (lims.data?.company || []).find((l: any) => l.service === svc);
  const setLimit = (svc: string, k: keyof LimitRow, v: number | null) => {
    const ex = f.limits.find((l: LimitRow) => l.service === svc) || { service: svc, per_txn: null, per_day: null, per_batch: null };
    setF({ ...f, limits: [...f.limits.filter((l: LimitRow) => l.service !== svc), { ...ex, [k]: v }] });
  };
  const self = u && u.id === me?.user.id;
  const canEdit = isNew ? has("admin.user.create") : has("admin.user.edit") && !u?.pending_change && !self;

  return (
    <>
      <PageHeader title={isNew ? "Add user" : `${u.first_name} ${u.last_name}`} back={{ to: "/admin/users", label: "Users" }}
        subtitle={u && <span className="inline-flex items-center gap-2"><Badge status={u.status} /><span className="font-mono">{u.login_id}</span>{u.locked && <span className="chip tone-bad">Locked</span>}</span>}
        actions={!isNew && has("admin.user.edit") && !self && (
          <>
            {u.locked && <button className="btn" onClick={() => setAction("unlock")}>Unlock</button>}
            <button className="btn" onClick={() => setAction("reset_mfa")}>Reset authenticator</button>
            {u.status === "disabled" ? <button className="btn" onClick={() => setAction("enable")}>Enable</button> : <button className="btn btn-danger" onClick={() => setAction("disable")}>Disable</button>}
          </>
        )} />
      {u?.pending_change && <div className="mb-4"><Alert tone="info" title="A change to this user is waiting for approval.">You can edit again after it is approved or rejected.</Alert></div>}
      {self && <div className="mb-4"><Alert tone="info">You cannot change your own access. Ask another administrator.</Alert></div>}
      <Card title="Details" className="mb-4">
        <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Login ID" required error={errs.login_id} help={isNew ? "Letters, numbers, dots, dashes and underscores." : undefined}>
            <input className="input font-mono" disabled={!isNew} value={f.login_id} onChange={(e) => setF({ ...f, login_id: e.target.value })} />
          </Field>
          <Field label="Email" required error={errs.email}><input type="email" className="input" disabled={!canEdit} value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
          <Field label="First name" required error={errs.first_name}><input className="input" disabled={!canEdit} value={f.first_name} onChange={(e) => setF({ ...f, first_name: e.target.value })} /></Field>
          <Field label="Last name" required error={errs.last_name}><input className="input" disabled={!canEdit} value={f.last_name} onChange={(e) => setF({ ...f, last_name: e.target.value })} /></Field>
          <Field label="Phone" error={errs.phone}><input className="input" disabled={!canEdit} value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} /></Field>
        </div>
      </Card>
      <Card title="Roles" className="mb-4">
        {errs.role_codes && <div className="error-text mb-2">{errs.role_codes}</div>}
        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
          {(roles.data?.roles || []).map((r: any) => (
            <label key={r.id} className="flex items-start gap-2 rounded-lg border border-line p-3">
              <input type="checkbox" className="mt-1 h-4 w-4 accent-brand-600" disabled={!canEdit} checked={f.role_codes.includes(r.code)}
                onChange={(e) => setF({ ...f, role_codes: e.target.checked ? [...f.role_codes, r.code] : f.role_codes.filter((c: string) => c !== r.code) })} />
              <span><span className="font-medium">{r.name}</span>{!r.bank_supplied && <span className="ml-1 chip tone-info">Your company</span>}<span className="block text-[13px] text-ink-muted">{r.description}</span></span>
            </label>
          ))}
        </div>
      </Card>
      {Object.keys(services).length > 0 && (
        <Card title="Limits" className="mb-4" bodyClass="">
          <p className="px-4 pt-3 text-ink-muted">Leave blank to use the company limit. A user limit cannot be above the company limit.</p>
          <table className="w-full">
            <thead><tr><th className="th">Service</th><th className="th text-right">Per payment</th><th className="th text-right">Per day</th><th className="th text-right">Per batch</th></tr></thead>
            <tbody>
              {Object.entries(services).map(([svc, label]) => {
                const l = f.limits.find((x: LimitRow) => x.service === svc) || {};
                const c = companyLimit(svc);
                return (
                  <tr key={svc}>
                    <td className="td">{label}</td>
                    {(["per_txn", "per_day", "per_batch"] as const).map((k) => (
                      <td key={k} className="td text-right">
                        <input aria-label={`${label} ${k.replace("_", " ")}`} className={`input num max-w-[150px] text-right ${errs[`limits.${svc}.${k}`] ? "!border-bad" : ""}`} disabled={!canEdit} inputMode="decimal"
                          placeholder={c?.[k] ? money(c[k]) : "No limit"} defaultValue={l[k] ? (l[k] / 100).toFixed(2) : ""}
                          onBlur={(e) => setLimit(svc, k, e.target.value ? Math.round(parseFloat(e.target.value.replace(/,/g, "")) * 100) : null)} />
                        {errs[`limits.${svc}.${k}`] && <div className="error-text">{errs[`limits.${svc}.${k}`]}</div>}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </Card>
      )}
      {canEdit && (
        <Card>
          {!isNew && <Field label="Note for the approver"><input className="input" value={f.note} onChange={(e) => setF({ ...f, note: e.target.value })} /></Field>}
          <FormFooter>
            <button className="btn" onClick={() => nav("/admin/users")}>Cancel</button>
            <button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>{isNew ? "Create user" : "Save changes"}</button>
          </FormFooter>
        </Card>
      )}
      <Confirm open={!!action} title={`${humanize(action || "")} ${u?.login_id}?`} confirmLabel={humanize(action || "")} danger={action === "disable"} busy={act.isPending}
        onCancel={() => setAction(null)} onConfirm={() => action && act.mutate(action)}>
        {action === "disable" ? "They are signed out now and cannot sign in until enabled." : action === "reset_mfa" ? "They must set up their authenticator again before signing in." : "This takes effect now."}
      </Confirm>
    </>
  );
}

/* ================================================================== User approvals */
export function UserApprovalsPage() {
  const q = useQuery({ queryKey: ["user-approvals"], queryFn: () => get<any[]>("/admin/user-approvals") });
  const qc = useQueryClient();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <>
      <PageHeader title="User approvals" subtitle="New users and access changes made by another administrator." />
      <Card bodyClass="">
        {q.isLoading ? <Skeleton /> : q.isError ? <ErrorBox error={q.error} /> : (
          <SimpleTable caption="User approvals" rows={q.data || []} empty="Nothing to approve." onRowClick={(r) => setOpen(r.id)}
            columns={[
              { key: "action_label", header: "Request" }, { key: "summary", header: "Summary" },
              { key: "maker_name", header: "Requested by" }, { key: "created_at", header: "When", cell: (r) => dateTime(r.created_at) },
              { key: "can", header: "", cell: (r) => r.can_decide ? <button className="btn btn-sm">Review</button> : <span className="text-[13px] text-ink-muted">{r.cannot_decide_reason}</span> },
            ]} />
        )}
      </Card>
      {open && <ApprovalDrawer id={open} onClose={() => { setOpen(null); qc.invalidateQueries({ queryKey: ["user-approvals"] }); }} />}
    </>
  );
}

/* ================================================================== Roles */
export function RolesPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useRoles();
  const [sel, setSel] = useState<string | null>(null);
  const [edit, setEdit] = useState<{ id?: string; source_role_id?: string; name: string; permissions: string[] } | null>(null);
  const save = useMutation({
    mutationFn: () => (edit!.id ? put<any>(`/admin/roles/${edit!.id}`, { permissions: edit!.permissions }) : post<any>("/admin/roles", edit)),
    onSuccess: (r) => { toast(r.message); setEdit(null); qc.invalidateQueries({ queryKey: ["admin-roles"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const roles = q.data.roles;
  const cat: { permission: string; label: string }[] = q.data.catalog;
  const role = roles.find((r: any) => r.id === sel) || roles[0];
  const groups = cat.reduce<Record<string, typeof cat>>((m, p) => { const g = p.permission.split(".")[0]; (m[g] ||= []).push(p); return m; }, {});
  const canManage = has("admin.role.manage");
  return (
    <>
      <PageHeader title="Roles" subtitle="Bank roles cannot be changed. Clone one to make a role for your company." />
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-3">
        <Card bodyClass="">
          <ul>
            {roles.map((r: any) => (
              <li key={r.id}>
                <button className={`w-full border-b border-line px-4 py-3 text-left hover:bg-surface-alt ${r.id === role?.id ? "bg-brand-50" : ""}`} onClick={() => setSel(r.id)} aria-current={r.id === role?.id}>
                  <div className="font-medium">{r.name}</div>
                  <div className="text-[12px] text-ink-muted">{r.bank_supplied ? "Bank role" : "Your company"}, {r.permissions.length} permissions</div>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        {role && (
          <Card className="lg:col-span-2" title={role.name} actions={canManage && (
            <>
              <button className="btn btn-sm" onClick={() => setEdit({ source_role_id: role.id, name: `${role.name} copy`, permissions: role.permissions })}>Clone</button>
              {!role.bank_supplied && <button className="btn btn-sm btn-primary" onClick={() => setEdit({ id: role.id, name: role.name, permissions: role.permissions })}>Edit permissions</button>}
            </>
          )}>
            <p className="mb-3 text-ink-muted">{role.description}</p>
            {Object.entries(groups).map(([g, ps]) => {
              const on = ps.filter((p) => role.permissions.includes(p.permission));
              if (!on.length) return null;
              return <div key={g} className="mb-3"><div className="label">{humanize(g)}</div><ul className="flex flex-wrap gap-1">{on.map((p) => <li key={p.permission} className="chip tone-neutral">{p.label}</li>)}</ul></div>;
            })}
          </Card>
        )}
      </div>
      <Modal open={!!edit} onClose={() => setEdit(null)} title={edit?.id ? `Edit ${edit.name}` : "Clone role"} size="lg"
        footer={<><button className="btn" onClick={() => setEdit(null)}>Cancel</button><button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>Save role</button></>}>
        {edit && (
          <div className="space-y-4">
            {!edit.id && <Field label="Role name" required><input className="input" value={edit.name} onChange={(e) => setEdit({ ...edit, name: e.target.value })} data-autofocus /></Field>}
            {edit.id && <Alert tone="info">Users who lose a permission are signed out and must sign in again.</Alert>}
            {Object.entries(groups).map(([g, ps]) => (
              <fieldset key={g}>
                <legend className="label">{humanize(g)}</legend>
                <div className="grid grid-cols-1 gap-1 sm:grid-cols-2">
                  {ps.map((p) => <Checkbox key={p.permission} label={p.label} checked={edit.permissions.includes(p.permission)}
                    onChange={(v) => setEdit({ ...edit, permissions: v ? [...edit.permissions, p.permission] : edit.permissions.filter((x) => x !== p.permission) })} />)}
                </div>
              </fieldset>
            ))}
          </div>
        )}
      </Modal>
    </>
  );
}

/* ================================================================== Limits */
export function LimitsPage() {
  const q = useQuery({ queryKey: ["admin-limits"], queryFn: () => get<any>("/admin/limits") });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const s: Record<string, string> = q.data.services;
  const cols = (nameCol?: boolean) => [
    ...(nameCol ? [{ key: "name", header: "Applies to" }] : []),
    { key: "service", header: "Service", cell: (l: any) => s[l.service] || humanize(l.service) },
    { key: "per_txn", header: "Per payment", align: "right" as const, cell: (l: any) => (l.per_txn ? money(l.per_txn, l.currency) : "No limit") },
    { key: "per_day", header: "Per day", align: "right" as const, cell: (l: any) => (l.per_day ? money(l.per_day, l.currency) : "No limit") },
    { key: "per_batch", header: "Per batch", align: "right" as const, cell: (l: any) => (l.per_batch ? money(l.per_batch, l.currency) : "No limit") },
  ];
  return (
    <>
      <PageHeader title="Limits" subtitle="The bank sets company limits. You set user limits on each user, within the company limit." />
      <div className="space-y-4">
        <Card title="Company limits" bodyClass=""><SimpleTable caption="Company limits" rows={q.data.company} columns={cols()} empty="No company limits set." /></Card>
        <Card title="Account limits" bodyClass=""><SimpleTable caption="Account limits" rows={q.data.accounts} columns={cols(true)} empty="No account limits." /></Card>
        <Card title="User limits" bodyClass=""><SimpleTable caption="User limits" rows={q.data.users} columns={cols(true)} empty="No user limits. Users are held to the company limits." /></Card>
      </div>
    </>
  );
}

/* ================================================================== Company */
export function CompanyPage() {
  const { has } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["admin-company"], queryFn: () => get<any>("/admin/company") });
  const [contacts, setContacts] = useState<Record<string, any> | null>(null);
  const save = useMutation({
    mutationFn: () => patch<any>("/admin/company/contacts", { contacts, expected_version: q.data.version }),
    onSuccess: (r) => { toast(r.message); setContacts(null); qc.invalidateQueries({ queryKey: ["admin-company"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const c = q.data;
  const ct: Record<string, any> = contacts || c.contacts || {};
  const roles = Array.from(new Set(["primary", "billing", ...Object.keys(c.contacts || {})]));
  const setC = (role: string, k: string, v: string) => setContacts({ ...ct, [role]: { ...(ct[role] || {}), [k]: v } });
  return (
    <>
      <PageHeader title="Company profile" subtitle={c.legal_name} />
      <div className="space-y-4">
        <Card title="Company">
          <KV items={[["Name", c.display_name], ["Legal name", c.legal_name], ["Company code", <span className="font-mono">{c.company_code}</span>],
            ["Status", <Badge status={c.status} />], ["ACH company ID", c.ach_company_id], ["Tax ID", c.tax_id_mask],
            ["Relationship manager", c.rm ? `${c.rm.name}, ${c.rm.email}` : null], ["Customer since", c.onboarding_date]]} />
        </Card>
        <Card title="Contacts" actions={has("admin.company.edit") && !contacts && <button className="btn btn-sm" onClick={() => setContacts(JSON.parse(JSON.stringify(c.contacts || {})))}>Edit</button>}>
          {contacts ? (
            <>
              <div className="space-y-4">
                {roles.map((r) => (
                  <fieldset key={r}>
                    <legend className="label">{humanize(r)} contact</legend>
                    <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-3">
                      <Field label="Name"><input className="input" value={ct[r]?.name || ""} onChange={(e) => setC(r, "name", e.target.value)} /></Field>
                      <Field label="Email"><input type="email" className="input" value={ct[r]?.email || ""} onChange={(e) => setC(r, "email", e.target.value)} /></Field>
                      <Field label="Phone"><input className="input" value={ct[r]?.phone || ""} onChange={(e) => setC(r, "phone", e.target.value)} /></Field>
                    </div>
                  </fieldset>
                ))}
              </div>
              <FormFooter><button className="btn" onClick={() => setContacts(null)}>Cancel</button><button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>Save contacts</button></FormFooter>
            </>
          ) : <KV items={roles.map((r) => [`${humanize(r)} contact`, formatContact(ct[r])] as [string, string])} />}
        </Card>
        <Card title="Accounts" bodyClass="">
          <SimpleTable caption="Accounts" rows={c.accounts} columns={[
            { key: "nickname", header: "Name" }, { key: "mask", header: "Account", cell: (a) => <span className="font-mono">{a.mask}</span> },
            { key: "routing_number", header: "Routing", cell: (a) => <span className="font-mono">{a.routing_number}</span> },
            { key: "type", header: "Type" }, { key: "currency", header: "Currency" }, { key: "status", header: "Status", cell: (a) => <Badge status={a.status} /> },
          ]} />
        </Card>
        <Card title="Services"><ul className="flex flex-wrap gap-2">{c.services.map((s: any) => <li key={s.code} className="chip tone-ok">{s.name}</li>)}</ul></Card>
      </div>
    </>
  );
}

export function formatContact(v: unknown): string {
  if (!v) return "";
  if (typeof v !== "object") return String(v);
  const o = v as Record<string, string>;
  return [o.name, o.email, o.phone].filter(Boolean).join(", ");
}
