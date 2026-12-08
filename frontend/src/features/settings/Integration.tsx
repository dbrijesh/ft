/* My Settings additions (spec 15, 10.1): agent and SDK installations with version and mode; file channels with the customer's own
   SSH and PGP public keys and IP allow-list. */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { get, put } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { dateTime, humanize } from "@/lib/format";
import { Badge, Card, ErrorBox, KV } from "@/components/ui/Layout";
import { SimpleTable } from "@/components/ui/DataTable";
import { Field, fieldErrors } from "@/components/ui/Form";
import { Drawer, useToast } from "@/components/ui/Overlay";

export function IntegrationCards() {
  const { has } = useAuth();
  const sdkOk = has("settings.sdk.manage") || has("settings.api.manage");
  const inst = useQuery({ queryKey: ["sdk-installations"], queryFn: () => get<any>("/sdk/installations"), enabled: sdkOk });
  const ch = useQuery({ queryKey: ["my-channels"], queryFn: () => get<any>("/channels"), enabled: sdkOk });
  const [edit, setEdit] = useState<any>(null);
  if (!sdkOk) return null;
  return (
    <>
      <Card title="Agent and SDK installations" bodyClass="">
        {inst.isError ? <ErrorBox error={inst.error} /> : (
          <SimpleTable caption="Agent and SDK installations" rows={inst.data?.items || []} empty="Nothing has connected yet. Installations report in when they first run."
            columns={[
              { key: "sdk_kind", header: "Kind", cell: (i: any) => humanize(i.sdk_kind) }, { key: "host_label", header: "Computer" },
              { key: "version", header: "Version", cell: (i: any) => <span className="font-mono text-[13px]">{i.version}</span> },
              { key: "mode", header: "Mode", cell: (i: any) => <>{humanize(i.mode)}{i.desired_mode && <span className="text-ink-muted"> (changing to {humanize(i.desired_mode)})</span>}</> },
              { key: "remote", header: "Bank may change mode", cell: (i: any) => (i.remote_config_allowed ? "Yes" : "No") },
              { key: "files_sent", header: "Files sent", align: "right" },
              { key: "last_seen_at", header: "Last seen", cell: (i: any) => <span className="inline-flex items-center gap-2">{dateTime(i.last_seen_at)}
                <Badge status={i.connected ? "completed" : "failed"} label={i.connected ? "Connected" : "Not seen for 15 minutes"} /></span> },
            ]} />
        )}
      </Card>
      <Card title="File channels and keys" bodyClass="">
        {ch.isError ? <ErrorBox error={ch.error} /> : <>
          <SimpleTable caption="File channels" rows={ch.data?.items || []} empty="The bank has not enabled a file channel for your company." columns={[
            { key: "kind", header: "Channel", cell: (e: any) => <span>{e.name || humanize(e.kind)}</span> },
            { key: "connect", header: "Connect to", cell: (e: any) => e.connect ? <span className="font-mono text-[12px]">{Object.values(e.connect).join(" · ")}</span> : "-" },
            { key: "keys", header: "Your keys", cell: (e: any) => [e.has_ssh_key && "SSH", e.has_customer_pgp_key && "PGP"].filter(Boolean).join(", ") || "None" },
            { key: "ip_allowlist", header: "Allowed addresses", cell: (e: any) => (e.ip_allowlist || []).join(", ") || "Any" },
            { key: "status", header: "Status", cell: (e: any) => <Badge status={e.status} /> },
            { key: "act", header: "", cell: (e: any) => <button className="btn btn-sm" onClick={() => setEdit(e)}>Keys and addresses</button> },
          ]} />
          {ch.data?.bank_pgp_key?.fingerprint && <div className="border-t border-line px-4 py-3">
            <KV cols={2} items={[["Bank PGP key fingerprint", <span key="f" className="font-mono text-[12px]">{ch.data.bank_pgp_key.fingerprint}</span>],
              ["Expires", dateTime(ch.data.bank_pgp_key.expires_at)]]} />
            <details className="mt-2"><summary className="cursor-pointer text-[13px]">Show the bank's public key</summary>
              <pre className="mt-1 max-h-48 overflow-auto rounded bg-surface-sunken p-2 text-[11px]">{ch.data.bank_pgp_key.public_key}</pre></details>
          </div>}
          {ch.data?.plain_ftp && <p className="px-4 pb-3 text-[12px] text-ink-muted">{ch.data.plain_ftp}</p>}
        </>}
      </Card>
      <KeysDrawer ep={edit} onClose={() => setEdit(null)} />
    </>
  );
}

function KeysDrawer({ ep, onClose }: { ep: any; onClose: () => void }) {
  const qc = useQueryClient();
  const toast = useToast();
  const [v, setV] = useState({ ssh: "", pgp: "", ips: "" });
  useEffect(() => { if (ep) setV({ ssh: "", pgp: "", ips: (ep.ip_allowlist || []).join(", ") }); }, [ep]);
  const save = useMutation({
    mutationFn: () => put<any>(`/channels/${ep.id}/keys`, {
      ssh_public_key: v.ssh.trim() ? v.ssh : null, customer_pgp_key: v.pgp.trim() ? v.pgp : null,
      ip_allowlist: v.ips.split(/[\s,]+/).filter(Boolean),
    }),
    onSuccess: () => { toast("Saved.", "ok"); qc.invalidateQueries({ queryKey: ["my-channels"] }); onClose(); },
  });
  const errs = fieldErrors(save.error);
  return (
    <Drawer open={!!ep} onClose={onClose} title={ep ? `Keys for ${ep.name || humanize(ep.kind)}` : ""}
      footer={<><button className="btn" onClick={onClose}>Cancel</button><button className="btn btn-primary" disabled={save.isPending} onClick={() => save.mutate()}>Save</button></>}>
      {ep && (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          {save.isError && !Object.keys(errs).length && <ErrorBox error={save.error} />}
          <Field label="SSH public key" error={errs.ssh_public_key} help={ep.has_ssh_key ? "A key is set. Paste a new one to replace it, or leave this empty to keep it." : "One line starting with ssh-ed25519 or ssh-rsa."}>
            <textarea className="input min-h-[70px] font-mono text-[12px]" value={v.ssh} onChange={(e) => setV({ ...v, ssh: e.target.value })} />
          </Field>
          <Field label="Your PGP public key" error={errs.customer_pgp_key} help={ep.has_customer_pgp_key ? "A key is set. Paste a new one to replace it." : "Used to sign files you send, and to encrypt files we send you. Public key only."}>
            <textarea className="input min-h-[110px] font-mono text-[12px]" value={v.pgp} onChange={(e) => setV({ ...v, pgp: e.target.value })} />
          </Field>
          <Field label="Allowed addresses" error={errs.ip_allowlist} help="IP addresses or ranges, separated by commas. Empty allows any address.">
            <input className="input font-mono text-[12px]" value={v.ips} onChange={(e) => setV({ ...v, ips: e.target.value })} />
          </Field>
        </form>
      )}
    </Drawer>
  );
}
