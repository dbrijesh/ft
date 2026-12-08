import { useEffect, useState } from "react";
import { useNavigate } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Copy, Trash2, Upload } from "lucide-react";
import { del, download, get, post, put, upload } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { bytes, dateTime, humanize, money } from "@/lib/format";
import { Alert, Badge, Card, ErrorBox, PageHeader, Skeleton } from "@/components/ui/Layout";
import { SimpleTable } from "@/components/ui/DataTable";
import { Checkbox, Field, fieldErrors, FormFooter, MoneyInput, Select } from "@/components/ui/Form";
import { Confirm, Modal, useToast } from "@/components/ui/Overlay";
import { IntegrationCards } from "./Integration";

/** Warn before leaving with unsaved changes: browser close/reload and in-app links. */
function useUnsavedPrompt(dirty: boolean) {
  const nav = useNavigate();
  const [pending, setPending] = useState<string | null>(null);
  useEffect(() => {
    if (!dirty) return;
    const onUnload = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = ""; };
    const onClick = (e: MouseEvent) => {
      const a = (e.target as HTMLElement).closest("a[href]") as HTMLAnchorElement | null;
      if (!a || a.target === "_blank" || e.metaKey || e.ctrlKey) return;
      const url = new URL(a.href, window.location.href);
      if (url.origin !== window.location.origin || url.pathname === window.location.pathname) return;
      e.preventDefault();
      e.stopPropagation();
      setPending(url.pathname + url.search);
    };
    window.addEventListener("beforeunload", onUnload);
    document.addEventListener("click", onClick, true);
    return () => { window.removeEventListener("beforeunload", onUnload); document.removeEventListener("click", onClick, true); };
  }, [dirty]);
  const dialog = (
    <Confirm open={!!pending} title="Leave without saving?" confirmLabel="Leave page" danger onCancel={() => setPending(null)}
      onConfirm={() => { const to = pending!; setPending(null); setTimeout(() => nav(to), 0); }}>
      Your changes on this page will be lost.
    </Confirm>
  );
  return dialog;
}

/* ================================================================== Profile */
const LANDINGS = [
  { value: "/history", label: "My history" }, { value: "/dashboard", label: "Dashboard" }, { value: "/approvals", label: "Approvals" },
  { value: "/reporting/balances", label: "Balances" }, { value: "/payments", label: "Payment activity" },
];

export function ProfilePage() {
  const toast = useToast();
  const qc = useQueryClient();
  const { reload, me } = useAuth();
  const q = useQuery({ queryKey: ["my-profile"], queryFn: () => get<any>("/settings/profile") });
  const [f, setF] = useState<any>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [verify, setVerify] = useState<string[]>([]);
  const [code, setCode] = useState("");
  const [prefs, setPrefs] = useState<Record<string, any>>({});
  useEffect(() => { if (q.data && !f) setF({ ...q.data, report_password: "" }); }, [q.data, f]);
  useEffect(() => { setPrefs({ landing_page: me?.user.preferences?.landing_page || "/history", debits_red: !!me?.user.preferences?.debits_red, density: me?.user.preferences?.density || "comfortable" }); }, [me]);
  const dirty = !!f && !!q.data && ["first_name", "last_name", "email", "phone", "phone_ext", "sms_opt_in"].some((k) => f[k] !== q.data[k]) || !!f?.report_password;
  const prompt = useUnsavedPrompt(dirty);
  const save = useMutation({
    mutationFn: () => put<any>("/settings/profile", { ...f, report_password: f.report_password || null }),
    onSuccess: (r) => { toast(r.message); setErrs({}); setVerify(r.needs_verification || []); setF({ ...r, report_password: "" }); qc.setQueryData(["my-profile"], r); reload(); },
    onError: (e: Error) => { setErrs(fieldErrors(e)); toast(e.message, "bad"); },
  });
  const confirmCode = useMutation({
    mutationFn: () => post<any>("/settings/profile/verify", { field: verify[0], code }),
    onSuccess: (r) => { toast(r.message); setVerify(verify.slice(1)); setCode(""); qc.setQueryData(["my-profile"], r); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const savePrefs = useMutation({
    mutationFn: (p: Record<string, any>) => put<any>("/settings/preferences", { preferences: p }),
    onSuccess: () => { toast("Preferences saved."); reload(); },
  });
  if (q.isLoading || !f) return <Skeleton rows={8} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const lm = (k: string) => q.data.last_modified?.[k] && <span className="text-ink-muted">Last changed {dateTime(q.data.last_modified[k])}</span>;
  return (
    <>
      <PageHeader title="My profile" subtitle={<span>Signed in as <span className="font-mono">{q.data.login_id}</span></span>} />
      {verify.length > 0 && (
        <div className="mb-4">
          <Alert tone="info" title={`Enter the code we sent to confirm your new ${verify[0]}.`}>
            <div className="mt-2 flex items-end gap-2">
              <Field label="Code"><input className="input num !w-32" inputMode="numeric" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} /></Field>
              <button className="btn btn-primary" disabled={code.length < 6 || confirmCode.isPending} onClick={() => confirmCode.mutate()}>Confirm</button>
            </div>
          </Alert>
        </div>
      )}
      {Object.keys(q.data.pending || {}).length > 0 && verify.length === 0 && <div className="mb-4"><Alert tone="info">A change to your {Object.keys(q.data.pending).join(" and ")} is waiting for its confirmation code.</Alert></div>}
      <Card title="Contact details" className="mb-4" actions={dirty && <span className="chip tone-warn">Unsaved changes</span>}>
        <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="First name" required error={errs.first_name} help={lm("first_name")}><input className="input" value={f.first_name} onChange={(e) => setF({ ...f, first_name: e.target.value })} /></Field>
          <Field label="Last name" required error={errs.last_name} help={lm("last_name")}><input className="input" value={f.last_name} onChange={(e) => setF({ ...f, last_name: e.target.value })} /></Field>
          <Field label="Email" required error={errs.email} help={lm("email") || "Changing it sends a code to the new address."}><input type="email" className="input" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} /></Field>
          <div className="grid grid-cols-3 gap-2">
            <Field label="Phone" error={errs.phone} className="col-span-2" help={lm("phone")}><input className="input" value={f.phone} onChange={(e) => setF({ ...f, phone: e.target.value })} /></Field>
            <Field label="Extension" error={errs.phone_ext}><input className="input" value={f.phone_ext} onChange={(e) => setF({ ...f, phone_ext: e.target.value })} /></Field>
          </div>
          <Checkbox label="Send me text messages for alerts I subscribe to" checked={f.sms_opt_in} onChange={(v) => setF({ ...f, sms_opt_in: v })} />
          <Field label={q.data.has_report_password ? "Change report password" : "Report password"} error={errs.report_password} help="Protects reports emailed to you. At least 8 characters." className="sm:col-span-2">
            <input type="password" autoComplete="new-password" className="input max-w-sm" value={f.report_password} onChange={(e) => setF({ ...f, report_password: e.target.value })} />
          </Field>
        </div>
        <FormFooter>
          <button className="btn" disabled={!dirty} onClick={() => setF({ ...q.data, report_password: "" })}>Discard changes</button>
          <button className="btn btn-primary" disabled={!dirty || save.isPending} onClick={() => save.mutate()}>Save profile</button>
        </FormFooter>
      </Card>
      <Card title="Preferences">
        <div className="grid max-w-3xl grid-cols-1 gap-3 sm:grid-cols-2">
          <Field label="Page after sign-in"><Select value={prefs.landing_page || "/history"} onChange={(e) => { const p = { ...prefs, landing_page: e.target.value }; setPrefs(p); savePrefs.mutate({ landing_page: e.target.value }); }} options={LANDINGS} /></Field>
          <Field label="Table spacing"><Select value={prefs.density || "comfortable"} onChange={(e) => { setPrefs({ ...prefs, density: e.target.value }); savePrefs.mutate({ density: e.target.value }); }} options={[{ value: "comfortable", label: "Comfortable" }, { value: "compact", label: "Compact" }]} /></Field>
          <Checkbox label="Show debits in red" checked={!!prefs.debits_red} onChange={(v) => { setPrefs({ ...prefs, debits_red: v }); savePrefs.mutate({ debits_red: v }); }} />
        </div>
      </Card>
      {prompt}
    </>
  );
}

/* ================================================================== Alert subscriptions */
export function SubscriptionsPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["subs"], queryFn: () => get<any>("/settings/subscriptions") });
  const [add, setAdd] = useState<any>(null);
  const [errs, setErrs] = useState<Record<string, string>>({});
  const save = useMutation({
    mutationFn: () => post<any>("/settings/subscriptions", add),
    onSuccess: (r) => { toast(r.message); setAdd(null); qc.invalidateQueries({ queryKey: ["subs"] }); },
    onError: (e: Error) => setErrs(fieldErrors(e)),
  });
  const remove = useMutation({ mutationFn: (id: string) => del(`/settings/subscriptions/${id}`), onSuccess: () => { toast("Alert removed."); qc.invalidateQueries({ queryKey: ["subs"] }); } });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const d = q.data;
  const defs: Record<string, any> = Object.fromEntries(d.definitions.map((x: any) => [x.code, x]));
  const def = add && defs[add.alert_code];
  return (
    <>
      <PageHeader title="Alerts" subtitle="Choose what we tell you about and how." actions={<button className="btn btn-primary" onClick={() => { setErrs({}); setAdd({ alert_code: d.definitions[0]?.code, channels: ["in_app"], account_id: null, threshold_minor: null }); }}>Add alert</button>} />
      {!d.sms_ready && <div className="mb-4"><Alert tone="info">To get text messages, add a phone number and turn on text messages in your profile.</Alert></div>}
      <Card bodyClass="">
        <SimpleTable caption="My alerts" rows={d.subscriptions} empty="You have no alerts. Approvals and security alerts are always shown in the app."
          columns={[
            { key: "alert_code", header: "Alert", cell: (s) => defs[s.alert_code]?.name || humanize(s.alert_code) },
            { key: "channels", header: "How", cell: (s) => s.channels.map((c: string) => (c === "in_app" ? "In the app" : humanize(c))).join(", ") },
            { key: "account_id", header: "Account", cell: (s) => d.accounts.find((a: any) => a.id === s.account_id)?.label || (s.account_id ? "" : "All") },
            { key: "threshold_minor", header: "Threshold", align: "right", cell: (s) => (s.threshold_minor ? money(s.threshold_minor) : "") },
            { key: "act", header: "", cell: (s) => <button className="btn btn-ghost btn-sm" aria-label="Remove alert" onClick={() => remove.mutate(s.id)}><Trash2 size={14} aria-hidden /></button> },
          ]} />
      </Card>
      <Modal open={!!add} onClose={() => setAdd(null)} title="Add an alert"
        footer={<><button className="btn" onClick={() => setAdd(null)}>Cancel</button><button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>Save alert</button></>}>
        {add && (
          <div className="space-y-3">
            <Field label="Alert" error={errs.alert_code}><Select value={add.alert_code} onChange={(e) => setAdd({ ...add, alert_code: e.target.value, channels: ["in_app"] })} options={d.definitions.map((x: any) => ({ value: x.code, label: x.name }))} /></Field>
            {def?.account_scoped && <Field label="Account" error={errs.account_id}><Select value={add.account_id || ""} onChange={(e) => setAdd({ ...add, account_id: e.target.value || null })} placeholder="All accounts" options={d.accounts.map((a: any) => ({ value: a.id, label: a.label }))} /></Field>}
            {def?.supports_threshold && <Field label="Threshold" error={errs.threshold_minor}><MoneyInput value={add.threshold_minor} onChange={(v) => setAdd({ ...add, threshold_minor: v })} /></Field>}
            <fieldset>
              <legend className="label">Tell me by</legend>
              {errs.channels && <div className="error-text">{errs.channels}</div>}
              {(def?.channels || ["in_app"]).map((c: string) => (
                <Checkbox key={c} label={c === "in_app" ? "In the app" : c === "sms" ? `Text message${d.sms_ready ? "" : " (set up your phone first)"}` : humanize(c)} disabled={c === "sms" && !d.sms_ready}
                  checked={add.channels.includes(c)} onChange={(v) => setAdd({ ...add, channels: v ? [...add.channels, c] : add.channels.filter((x: string) => x !== c) })} />
              ))}
            </fieldset>
          </div>
        )}
      </Modal>
    </>
  );
}

/* ================================================================== File vault */
export function VaultPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["vault"], queryFn: () => get<any>("/settings/vault") });
  const [rm, setRm] = useState<any>(null);
  const up = useMutation({
    mutationFn: (f: File) => { const d = new FormData(); d.append("file", f); return upload<any>("/settings/vault", d); },
    onSuccess: (r) => { toast(`${r.name} is in your vault.`); qc.invalidateQueries({ queryKey: ["vault"] }); },
    onError: (e: any) => toast(e.message || "The upload failed.", "bad") });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  const pct = q.data.quota ? Math.min(100, Math.round((q.data.used / q.data.quota) * 100)) : 0;
  return (
    <>
      <PageHeader title="File vault" subtitle="Reports and exports saved for you, and files you add yourself. Files are removed after their retention date."
        actions={<label className="btn btn-primary cursor-pointer"><Upload size={14} aria-hidden /> {up.isPending ? "Uploading..." : "Upload a file"}
          <input type="file" className="sr-only" aria-label="Upload a file to your vault" disabled={up.isPending}
            onChange={(e) => { const f = e.target.files?.[0]; if (f) up.mutate(f); e.target.value = ""; }} /></label>} />
      <Card className="mb-4">
        <div className="flex items-center justify-between text-[13px]"><span>{bytes(q.data.used)} of {bytes(q.data.quota)} used</span><span className="num">{pct}%</span></div>
        <div className="mt-2 h-2 rounded-full bg-surface-sunken" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Vault space used">
          <div className={`h-2 rounded-full ${pct > 90 ? "bg-bad" : "bg-brand-500"}`} style={{ width: `${pct}%` }} />
        </div>
      </Card>
      <Card bodyClass="">
        <SimpleTable caption="Files" rows={q.data.files} empty="No files yet. Upload one, or run or schedule a report."
          columns={[
            { key: "name", header: "File" }, { key: "kind", header: "Kind", cell: (f) => humanize(f.kind) },
            { key: "size", header: "Size", align: "right", cell: (f) => bytes(f.size) }, { key: "created_at", header: "Created", cell: (f) => dateTime(f.created_at) },
            { key: "retention_until", header: "Kept until", cell: (f) => dateTime(f.retention_until) },
            { key: "act", header: "", cell: (f) => (
              <div className="flex justify-end gap-1">
                <button className="btn btn-sm" onClick={() => download(`/settings/vault/${f.id}`, "GET", f.name).catch((e) => toast(e.message, "bad"))}>Download</button>
                <button className="btn btn-ghost btn-sm" aria-label={`Delete ${f.name}`} onClick={() => setRm(f)}><Trash2 size={14} aria-hidden /></button>
              </div>
            ) },
          ]} />
      </Card>
      <Confirm open={!!rm} title={`Delete ${rm?.name}?`} confirmLabel="Delete file" danger onCancel={() => setRm(null)}
        onConfirm={async () => { try { await del(`/settings/vault/${rm.id}`); toast("File deleted."); qc.invalidateQueries({ queryKey: ["vault"] }); } catch (e: any) { toast(e.message, "bad"); } setRm(null); }}>
        It cannot be recovered.
      </Confirm>
    </>
  );
}

/* ================================================================== Devices, sessions and API clients */
export function DevicesPage() {
  const toast = useToast();
  const qc = useQueryClient();
  const { has } = useAuth();
  const q = useQuery({ queryKey: ["devices"], queryFn: () => get<any>("/settings/devices") });
  const apiQ = useQuery({ queryKey: ["api-clients"], queryFn: () => get<any>("/settings/api-clients"), enabled: has("settings.api.manage") });
  const [newClient, setNewClient] = useState<{ name: string; scopes: string[] } | null>(null);
  const [secret, setSecret] = useState<any>(null);
  const [revoke, setRevoke] = useState<any>(null);
  const create = useMutation({
    mutationFn: () => post<any>("/settings/api-clients", newClient),
    onSuccess: (r) => { setNewClient(null); setSecret(r); qc.invalidateQueries({ queryKey: ["api-clients"] }); },
    onError: (e: Error) => toast(e.message, "bad"),
  });
  const rotate = useMutation({ mutationFn: (id: string) => post<any>(`/settings/api-clients/${id}/rotate`), onSuccess: (r) => { setSecret(r); qc.invalidateQueries({ queryKey: ["api-clients"] }); } });
  const signOut = useMutation({ mutationFn: (id: string) => post<any>(`/settings/devices/${id}/sign-out`), onSuccess: () => { toast("Signed out."); qc.invalidateQueries({ queryKey: ["devices"] }); } });
  if (q.isLoading) return <Skeleton rows={6} />;
  if (q.isError) return <ErrorBox error={q.error} />;
  return (
    <>
      <PageHeader title="Devices and access" subtitle="Where you are signed in, your authenticators and your API clients." />
      <div className="space-y-4">
        <Card title="Signed-in sessions" bodyClass="">
          <SimpleTable caption="Sessions" rows={q.data.sessions} columns={[
            { key: "device", header: "Device", cell: (s) => <span>{s.device || "Unknown browser"}{s.current && <span className="ml-1 chip tone-ok">This session</span>}</span> },
            { key: "ip", header: "Address", cell: (s) => <span className="font-mono text-[13px]">{s.ip}</span> },
            { key: "created_at", header: "Signed in", cell: (s) => dateTime(s.created_at) }, { key: "last_seen_at", header: "Last active", cell: (s) => dateTime(s.last_seen_at) },
            { key: "act", header: "", cell: (s) => !s.current && <button className="btn btn-sm" onClick={() => signOut.mutate(s.id)}>Sign out</button> },
          ]} />
        </Card>
        <Card title="Authenticators" bodyClass="">
          <SimpleTable caption="Authenticators" rows={q.data.mfa_devices} empty="No authenticator set up." columns={[
            { key: "type", header: "Type", cell: (d) => (d.type === "totp" ? "Authenticator app" : humanize(d.type)) }, { key: "serial", header: "Serial" },
            { key: "last_used_at", header: "Last used", cell: (d) => dateTime(d.last_used_at) }, { key: "status", header: "Status", cell: (d) => <Badge status={d.status} /> },
          ]} />
          <p className="px-4 py-3 text-[13px] text-ink-muted">To replace an authenticator, ask your administrator to reset it.</p>
        </Card>
        {has("settings.api.manage") && apiQ.data && (
          <Card title="API clients" bodyClass="" actions={<button className="btn btn-sm btn-primary" onClick={() => setNewClient({ name: "", scopes: [] })}>New API client</button>}>
            <SimpleTable caption="API clients" rows={apiQ.data.clients} empty="No API clients." columns={[
              { key: "name", header: "Name" }, { key: "client_id", header: "Client ID", cell: (c) => <span className="font-mono text-[13px]">{c.client_id}</span> },
              { key: "scopes", header: "Scopes", cell: (c) => c.scopes.join(", ") }, { key: "last_used_at", header: "Last used", cell: (c) => dateTime(c.last_used_at) },
              { key: "status", header: "Status", cell: (c) => <Badge status={c.status} /> },
              { key: "act", header: "", cell: (c) => c.status === "active" && (
                <div className="flex justify-end gap-1"><button className="btn btn-sm" onClick={() => rotate.mutate(c.id)}>New secret</button><button className="btn btn-sm" onClick={() => setRevoke(c)}>Revoke</button></div>
              ) },
            ]} />
          </Card>
        )}
        <IntegrationCards />
      </div>
      <Modal open={!!newClient} onClose={() => setNewClient(null)} title="New API client"
        footer={<><button className="btn" onClick={() => setNewClient(null)}>Cancel</button><button className="btn btn-primary" disabled={!newClient?.name || !newClient?.scopes.length || create.isPending} onClick={() => create.mutate()}>Create</button></>}>
        {newClient && (
          <div className="space-y-3">
            <Field label="Name" required><input className="input" value={newClient.name} onChange={(e) => setNewClient({ ...newClient, name: e.target.value })} data-autofocus /></Field>
            <fieldset><legend className="label">What it can do</legend>
              {(apiQ.data?.scopes || []).map((s: any) => <Checkbox key={s.code} label={s.label} checked={newClient.scopes.includes(s.code)} onChange={(v) => setNewClient({ ...newClient, scopes: v ? [...newClient.scopes, s.code] : newClient.scopes.filter((x) => x !== s.code) })} />)}
            </fieldset>
          </div>
        )}
      </Modal>
      <Modal open={!!secret} onClose={() => setSecret(null)} title="Copy the secret now" footer={<button className="btn btn-primary" onClick={() => setSecret(null)}>I have copied it</button>}>
        {secret && (
          <div className="space-y-3">
            <Alert tone="warn">{secret.message}</Alert>
            <Field label="Client ID"><input readOnly className="input font-mono" value={secret.client_id} /></Field>
            <Field label="Client secret">
              <div className="flex gap-2"><input readOnly className="input font-mono" value={secret.client_secret} /><button className="btn" aria-label="Copy secret" onClick={() => navigator.clipboard?.writeText(secret.client_secret).then(() => toast("Copied."))}><Copy size={14} aria-hidden /></button></div>
            </Field>
          </div>
        )}
      </Modal>
      <Confirm open={!!revoke} title={`Revoke ${revoke?.name}?`} confirmLabel="Revoke" danger onCancel={() => setRevoke(null)}
        onConfirm={async () => { await post(`/settings/api-clients/${revoke.id}/revoke`); toast("API client revoked."); setRevoke(null); qc.invalidateQueries({ queryKey: ["api-clients"] }); }}>
        Anything using it stops working now.
      </Confirm>
    </>
  );
}
