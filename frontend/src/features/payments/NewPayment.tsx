import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { ApiError, get, newIdempotencyKey, post } from "@/lib/api/client";
import { date as fmtDate, money } from "@/lib/format";
import { Alert, Card, ErrorBox, KV, PageHeader, Skeleton } from "@/components/ui/Layout";
import { Checkbox, Field, FormFooter, MoneyInput, Select } from "@/components/ui/Form";
import { useToast } from "@/components/ui/Overlay";

type Meta = {
  types: { type: string; label: string; can_create: boolean; after_cutoff: boolean; earliest_date: string }[];
  accounts: { id: string; label: string; currency: string; available: number | null }[];
  holidays: string[]; today: string; card_programs: string[];
};
type Warning = { code: string; message: string; duplicate_reference?: string };
type Entry = { name: string; account: string; routing: string; amount_minor: number | null; key: number };

const STEPS = ["Payment type", "Details", "Review"];

export function NewPaymentPage() {
  const nav = useNavigate();
  const toast = useToast();
  const [params] = useSearchParams();
  const meta = useQuery({ queryKey: ["pay-meta"], queryFn: () => get<Meta>("/payments/meta") });
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => get<any[]>("/payments/templates/list") });
  const bens = useQuery({ queryKey: ["beneficiaries"], queryFn: () => get<any[]>("/payments/beneficiaries/list") });
  const [step, setStep] = useState(0);
  const [f, setF] = useState<Record<string, any>>({ type: "", beneficiary: {}, charges: "SHA", sec_code: "CCD", ach_direction: "credit" });
  const [entries, setEntries] = useState<Entry[]>([]);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [warnings, setWarnings] = useState<Warning[]>([]);
  const [ackDup, setAckDup] = useState(false);
  const [suggested, setSuggested] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [validated, setValidated] = useState<any>(null);
  const idem = useRef(newIdempotencyKey());
  const set = (k: string, v: unknown) => { setF((x) => ({ ...x, [k]: v })); setValidated(null); };
  const setBen = (k: string, v: unknown) => { setF((x) => ({ ...x, beneficiary: { ...x.beneficiary, [k]: v }, beneficiary_id: undefined })); setValidated(null); };
  const tpl = templates.data?.find((t) => t.id === f.template_id);
  const locked = new Set<string>(tpl?.locked_fields || []);
  const isLocked = (k: string) => locked.has(k) || (k.startsWith("beneficiary") && locked.has("beneficiary"));

  // start from a template via ?template=
  useEffect(() => {
    const id = params.get("template");
    const t = templates.data?.find((x) => x.id === id);
    if (t) {
      setF((x) => ({ ...x, ...t.fields, type: t.type, template_id: t.id, beneficiary: t.fields.beneficiary || {} }));
      setStep(1);
    }
  }, [params, templates.data]);

  const typeInfo = meta.data?.types.find((t) => t.type === f.type);
  useEffect(() => {
    if (typeInfo && !f.value_date) set("value_date", typeInfo.earliest_date);
  }, [typeInfo]); // eslint-disable-line react-hooks/exhaustive-deps

  const body = useMemo(() => {
    const b: Record<string, any> = { ...f };
    if (f.type === "ach" && entries.length) b.entries = entries.map(({ key: _k, ...e }) => e);
    return b;
  }, [f, entries]);

  const validate = async () => {
    setFormError(null);
    try {
      const r = await post<any>("/payments/validate", body);
      if (!r.ok) {
        const m: Record<string, string> = {};
        r.field_errors.forEach((e: any) => (m[e.field] = m[e.field] || e.message));
        setErrors(m);
        setSuggested(r.suggested_value_date || null);
        setFormError(r.message);
        return null;
      }
      setErrors({});
      setSuggested(null);
      setWarnings(r.warnings);
      setValidated(r);
      return r;
    } catch (e) {
      setFormError((e as ApiError).message);
      return null;
    }
  };

  const submit = useMutation({
    mutationFn: (sendForApproval: boolean) =>
      post<any>("/payments", { ...body, submit: sendForApproval, acknowledge_duplicate: ackDup }, { "Idempotency-Key": idem.current }),
    onSuccess: (r) => { toast(r.message); nav(`/payments/${r.id}`); },
    onError: (e: ApiError) => {
      if (e.code === "possible_duplicate") {
        setWarnings((e.extra.warnings as Warning[]) || []);
        setFormError(e.message);
      } else setFormError(e.message);
      idem.current = newIdempotencyKey();
    },
  });

  if (meta.isLoading) return <Skeleton rows={8} />;
  if (meta.isError) return <ErrorBox error={meta.error} />;
  const m = meta.data!;
  const acct = m.accounts.find((a) => a.id === f.from_account_id);
  const ccy = acct?.currency || "USD";
  const hasDup = warnings.some((w) => w.code === "duplicate");
  const amount = validated?.amount_minor ?? (f.type === "ach" && entries.length ? entries.reduce((s, e) => s + (e.amount_minor || 0), 0) : f.amount_minor);

  return (
    <>
      <PageHeader title="New payment" back={{ to: "/payments", label: "Payment activity" }} subtitle="Nothing moves until it is approved and released." />
      <ol className="mb-4 flex flex-wrap gap-2" aria-label="Steps">
        {STEPS.map((s, i) => (
          <li key={s} aria-current={i === step ? "step" : undefined}
            className={`chip ${i === step ? "tone-ok" : i < step ? "tone-neutral" : "bg-white text-ink-muted ring-1 ring-line"}`}>{i + 1}. {s}</li>
        ))}
      </ol>
      {formError && <div className="mb-4"><Alert tone="bad" title={formError} /></div>}

      {step === 0 && (
        <Card title="What kind of payment?">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {m.types.filter((t) => t.can_create).map((t) => (
              <button key={t.type} className={`rounded-xl border p-4 text-left hover:bg-surface-alt ${f.type === t.type ? "border-brand-600 bg-brand-50" : "border-line"}`}
                onClick={() => { setF({ type: t.type, beneficiary: {}, charges: "SHA", sec_code: "CCD", ach_direction: "credit", value_date: t.earliest_date }); setEntries([]); setStep(1); }}>
                <div className="font-semibold">{t.label}</div>
                <div className="text-[13px] text-ink-muted">Earliest date {fmtDate(t.earliest_date)}{t.after_cutoff && ". Today's cut-off has passed"}</div>
              </button>
            ))}
          </div>
          {(templates.data || []).filter((t) => t.status === "active").length > 0 && (
            <div className="mt-5">
              <h3 className="mb-2 text-[14px]">Or start from a template</h3>
              <div className="flex flex-wrap gap-2">
                {templates.data!.filter((t) => t.status === "active").map((t) => (
                  <button key={t.id} className="btn btn-sm" onClick={() => { setF({ ...t.fields, type: t.type, template_id: t.id, beneficiary: t.fields.beneficiary || {}, value_date: m.types.find((x) => x.type === t.type)?.earliest_date }); setStep(1); }}>
                    {t.name}
                  </button>
                ))}
              </div>
            </div>
          )}
        </Card>
      )}

      {step === 1 && (
        <Card title={`${typeInfo?.label || ""} details`} actions={tpl && <span className="chip tone-info">From template {tpl.name}</span>}>
          <div className="grid max-w-3xl grid-cols-1 gap-4 sm:grid-cols-2">
            <Field label="Pay from" required error={errors.from_account_id} className="sm:col-span-2">
              <Select value={f.from_account_id || ""} disabled={isLocked("from_account_id")} onChange={(e) => set("from_account_id", e.target.value)} placeholder="Choose an account"
                options={m.accounts.map((a) => ({ value: a.id, label: `${a.label}${a.available !== null ? `, available ${money(a.available, a.currency)}` : ""}` }))} />
            </Field>
            {f.type === "book" && (
              <Field label="Transfer to" required error={errors.to_account_id} className="sm:col-span-2">
                <Select value={f.to_account_id || ""} onChange={(e) => set("to_account_id", e.target.value)} placeholder="Choose an account"
                  options={m.accounts.filter((a) => a.id !== f.from_account_id).map((a) => ({ value: a.id, label: a.label }))} />
              </Field>
            )}
            {f.type !== "book" && !(f.type === "ach" && entries.length) && (
              <>
                {f.type !== "card" && (bens.data || []).length > 0 && !isLocked("beneficiary") && (
                  <Field label="Saved beneficiary" className="sm:col-span-2" help="Or type the payee details below.">
                    <Select value={f.beneficiary_id || ""} onChange={(e) => { set("beneficiary_id", e.target.value || undefined); }} placeholder="Enter new payee details"
                      options={bens.data!.map((b) => ({ value: b.id, label: `${b.name} ${b.account_mask} (${b.routing_or_bic})` }))} />
                  </Field>
                )}
                {!f.beneficiary_id && (
                  <>
                    <Field label={f.type === "card" ? "Recipient" : "Payee name"} required error={errors["beneficiary.name"]} className="sm:col-span-2">
                      <input className="input" disabled={isLocked("beneficiary")} value={f.beneficiary.name || ""} onChange={(e) => setBen("name", e.target.value)} />
                    </Field>
                    {["ach", "wire_domestic", "instant"].includes(f.type) && (
                      <>
                        <Field label="Routing number" required error={errors["beneficiary.routing"]}><input className="input font-mono" inputMode="numeric" maxLength={9} disabled={isLocked("beneficiary")} value={f.beneficiary.routing || ""} onChange={(e) => setBen("routing", e.target.value.replace(/\D/g, ""))} /></Field>
                        <Field label="Account number" required error={errors["beneficiary.account"]}><input className="input font-mono" disabled={isLocked("beneficiary")} value={f.beneficiary.account || ""} onChange={(e) => setBen("account", e.target.value)} /></Field>
                      </>
                    )}
                    {f.type === "wire_intl" && (
                      <>
                        <Field label="IBAN" required error={errors["beneficiary.iban"]}><input className="input font-mono" value={f.beneficiary.iban || ""} onChange={(e) => setBen("iban", e.target.value.toUpperCase())} /></Field>
                        <Field label="BIC" required error={errors["beneficiary.bic"]}><input className="input font-mono" maxLength={11} value={f.beneficiary.bic || ""} onChange={(e) => setBen("bic", e.target.value.toUpperCase())} /></Field>
                        <Field label="Intermediary BIC" error={errors["beneficiary.intermediary_bic"]}><input className="input font-mono" maxLength={11} value={f.beneficiary.intermediary_bic || ""} onChange={(e) => setBen("intermediary_bic", e.target.value.toUpperCase())} /></Field>
                        <Field label="Country" ><input className="input" maxLength={2} value={f.beneficiary.country || ""} onChange={(e) => setBen("country", e.target.value.toUpperCase())} /></Field>
                      </>
                    )}
                    {(f.type === "check" || f.type === "wire_intl") && (
                      <>
                        <Field label="Address" required={f.type === "check"} error={errors["beneficiary.address"]} className="sm:col-span-2"><input className="input" value={f.beneficiary.address?.line1 || ""} onChange={(e) => setBen("address", { ...(f.beneficiary.address || {}), line1: e.target.value })} /></Field>
                        <Field label="City" required={f.type === "check"}><input className="input" value={f.beneficiary.address?.city || ""} onChange={(e) => setBen("address", { ...(f.beneficiary.address || {}), city: e.target.value })} /></Field>
                        <Field label="State or region"><input className="input" value={f.beneficiary.address?.state || ""} onChange={(e) => setBen("address", { ...(f.beneficiary.address || {}), state: e.target.value })} /></Field>
                        <Field label="Postal code"><input className="input" value={f.beneficiary.address?.postal || ""} onChange={(e) => setBen("address", { ...(f.beneficiary.address || {}), postal: e.target.value })} /></Field>
                      </>
                    )}
                  </>
                )}
              </>
            )}
            {f.type === "ach" && (
              <div className="sm:col-span-2">
                {entries.length > 0 ? (
                  <fieldset className="space-y-2">
                    <legend className="label">Receivers</legend>
                    {entries.map((e, i) => (
                      <div key={e.key} className="grid grid-cols-12 gap-2">
                        <input aria-label={`Receiver ${i + 1} name`} className="input col-span-4" placeholder="Name" value={e.name} aria-invalid={!!errors[`entries.${i}.name`]} onChange={(x) => setEntries(entries.map((y) => y.key === e.key ? { ...y, name: x.target.value } : y))} />
                        <input aria-label={`Receiver ${i + 1} routing`} className="input col-span-2 font-mono" placeholder="Routing" value={e.routing} aria-invalid={!!errors[`entries.${i}.routing`]} onChange={(x) => setEntries(entries.map((y) => y.key === e.key ? { ...y, routing: x.target.value.replace(/\D/g, "") } : y))} />
                        <input aria-label={`Receiver ${i + 1} account`} className="input col-span-3 font-mono" placeholder="Account" value={e.account} aria-invalid={!!errors[`entries.${i}.account`]} onChange={(x) => setEntries(entries.map((y) => y.key === e.key ? { ...y, account: x.target.value } : y))} />
                        <div className="col-span-2"><MoneyInput aria-label={`Receiver ${i + 1} amount`} value={e.amount_minor} onChange={(v) => setEntries(entries.map((y) => y.key === e.key ? { ...y, amount_minor: v } : y))} /></div>
                        <button className="btn btn-ghost col-span-1" aria-label={`Remove receiver ${i + 1}`} onClick={() => setEntries(entries.filter((y) => y.key !== e.key))}><Trash2 size={14} aria-hidden /></button>
                        {Object.entries(errors).filter(([k]) => k.startsWith(`entries.${i}.`)).map(([k, v]) => <div key={k} className="error-text col-span-12">Receiver {i + 1}: {v}</div>)}
                      </div>
                    ))}
                    <button className="btn btn-sm" onClick={() => setEntries([...entries, { name: "", account: "", routing: "", amount_minor: null, key: Date.now() }])}><Plus size={14} aria-hidden /> Add receiver</button>
                  </fieldset>
                ) : (
                  <button className="btn btn-sm" onClick={() => setEntries([{ name: f.beneficiary.name || "", account: f.beneficiary.account || "", routing: f.beneficiary.routing || "", amount_minor: f.amount_minor ?? null, key: 1 }, { name: "", account: "", routing: "", amount_minor: null, key: 2 }])}>
                    <Plus size={14} aria-hidden /> Pay several receivers in one batch
                  </button>
                )}
              </div>
            )}
            {!(f.type === "ach" && entries.length) && (
              <Field label="Amount" required error={errors.amount_minor}>
                <MoneyInput key={f.template_id || "free"} value={f.amount_minor ?? null} currency={ccy} disabled={isLocked("amount_minor")} onChange={(v) => set("amount_minor", v)} />
              </Field>
            )}
            <Field label="Payment date" required error={errors.value_date} help={typeInfo?.after_cutoff ? "Today's cut-off has passed, so the earliest date is the next business day." : undefined}>
              <input type="date" className="input" min={m.today} value={f.value_date || ""} onChange={(e) => set("value_date", e.target.value)} />
            </Field>
            {suggested && (
              <div className="sm:col-span-2"><Alert tone="info" action={<button className="btn btn-sm" onClick={() => { set("value_date", suggested); setSuggested(null); }}>Use {fmtDate(suggested)}</button>}>The next date we can use is {fmtDate(suggested)}.</Alert></div>
            )}
            {f.type === "ach" && (
              <>
                <Field label="SEC code" error={errors.sec_code}><Select value={f.sec_code} disabled={isLocked("sec_code")} onChange={(e) => set("sec_code", e.target.value)} options={[{ value: "CCD", label: "CCD (company)" }, { value: "PPD", label: "PPD (person)" }, { value: "CTX", label: "CTX (with remittance)" }]} /></Field>
                <Field label="Direction" error={errors.ach_direction}><Select value={f.ach_direction} onChange={(e) => set("ach_direction", e.target.value)} options={[{ value: "credit", label: "Send money (credit)" }, { value: "debit", label: "Collect money (debit)" }]} /></Field>
                <Field label="Entry description" help="Up to 10 characters; shows on the receiver's statement."><input className="input" maxLength={10} value={f.company_entry_description || ""} onChange={(e) => set("company_entry_description", e.target.value.toUpperCase())} /></Field>
                <Field label="Addenda"><input className="input" maxLength={80} value={f.addenda || ""} onChange={(e) => set("addenda", e.target.value)} /></Field>
              </>
            )}
            {(f.type === "wire_domestic" || f.type === "wire_intl") && (
              <>
                <Field label="Purpose"><input className="input" value={f.purpose || ""} onChange={(e) => set("purpose", e.target.value)} /></Field>
                <Field label="Charges" error={errors.charges}><Select value={f.charges} onChange={(e) => set("charges", e.target.value)} options={[{ value: "SHA", label: "Shared (SHA)" }, { value: "OUR", label: "We pay all (OUR)" }, { value: "BEN", label: "Payee pays (BEN)" }]} /></Field>
                <Field label="Message to payee" className="sm:col-span-2"><input className="input" maxLength={140} value={f.obi || ""} onChange={(e) => set("obi", e.target.value)} /></Field>
              </>
            )}
            {f.type === "instant" && <Field label="Purpose"><input className="input" value={f.purpose || ""} onChange={(e) => set("purpose", e.target.value)} /></Field>}
            {f.type === "check" && (
              <>
                <Field label="Check number" required error={errors.check_number}><input className="input num" inputMode="numeric" value={f.check_number || ""} onChange={(e) => set("check_number", e.target.value.replace(/\D/g, ""))} /></Field>
                <Field label="Memo"><input className="input" value={f.memo || ""} onChange={(e) => set("memo", e.target.value)} /></Field>
              </>
            )}
            {f.type === "card" && <Field label="Card program" required error={errors.card_program}><Select value={f.card_program || ""} onChange={(e) => set("card_program", e.target.value)} placeholder="Choose" options={m.card_programs.map((p) => ({ value: p, label: p.charAt(0).toUpperCase() + p.slice(1) }))} /></Field>}
            <Field label="Repeat" help="Recurring payments each go through approval.">
              <Select value={f.recurrence?.frequency || ""} onChange={(e) => set("recurrence", e.target.value ? { frequency: e.target.value } : undefined)} placeholder="Do not repeat"
                options={[{ value: "weekly", label: "Weekly" }, { value: "monthly", label: "Monthly" }, { value: "end_of_month", label: "Last business day of each month" }]} />
            </Field>
          </div>
          <FormFooter>
            <button className="btn" onClick={() => setStep(0)}>Back</button>
            <button className="btn btn-primary" onClick={async () => (await validate()) && setStep(2)}>Review</button>
          </FormFooter>
        </Card>
      )}

      {step === 2 && validated && (
        <Card title="Check and send">
          <div className="space-y-4">
            {warnings.map((w) => (
              <Alert key={w.code} tone="warn" title={w.message}>
                {w.code === "duplicate" && <div className="mt-2"><Checkbox label="I checked it and want to send this payment anyway" checked={ackDup} onChange={setAckDup} /></div>}
              </Alert>
            ))}
            <KV cols={2} items={[
              ["Type", typeInfo?.label], ["From", acct?.label],
              ["To", validated.beneficiary?.name], ["Account", validated.beneficiary?.account_mask || validated.beneficiary?.routing],
              ["Amount", <span className="num text-[18px] font-semibold">{money(amount, ccy)}</span>], ["Payment date", fmtDate(f.value_date)],
              ["Limit left after this payment", validated.limit_remaining !== null && validated.limit_remaining !== undefined ? money(validated.limit_remaining, ccy) : "No limit applies"],
              ["Repeats", f.recurrence?.frequency ? f.recurrence.frequency : "No"],
            ]} />
          </div>
          <FormFooter>
            <button className="btn" onClick={() => setStep(1)}>Change details</button>
            <button className="btn" disabled={submit.isPending || (hasDup && !ackDup)} onClick={() => submit.mutate(false)}>Save as draft</button>
            <button className="btn btn-primary" disabled={submit.isPending || (hasDup && !ackDup)} onClick={() => submit.mutate(true)}>Send for approval</button>
          </FormFooter>
        </Card>
      )}
    </>
  );
}
