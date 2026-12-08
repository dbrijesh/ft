import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { zodResolver } from "@hookform/resolvers/zod";
import { ApiError, get, post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { Alert } from "@/components/ui/Layout";
import { Field } from "@/components/ui/Form";
import { Logo } from "@/app/AppShell";

export const NEXT_KEY = "th.next";

function AuthFrame({ title, children }: { title: string; children: ReactNode }) {
  const bank = useQuery({ queryKey: ["bank"], queryFn: () => get<{ name: string; env: string }>("/auth/bank"), staleTime: Infinity });
  return (
    <div className="flex min-h-screen flex-col bg-surface-alt">
      <header className="border-b border-line bg-white px-6 py-3"><Logo name={bank.data?.name || "TreasuryHub"} /></header>
      {bank.data && bank.data.env !== "prod" && <div className="border-b border-[#a9c7ec] bg-info-bg px-6 py-1 text-[12px] text-info">Test environment. All data is synthetic.</div>}
      <main id="main" className="flex flex-1 items-start justify-center p-4 pt-[8vh]">
        <div className="card w-full max-w-sm p-6">
          <h1 className="mb-4">{title}</h1>
          {children}
        </div>
      </main>
    </div>
  );
}

const loginSchema = z.object({
  login_id: z.string().trim().min(1, "Enter your user ID."),
  password: z.string().min(1, "Enter your password."),
});

export function LoginPage() {
  const { ended, clearEnded, completeSignIn } = useAuth();
  const nav = useNavigate();
  const [step, setStep] = useState<"password" | "mfa">("password");
  const [mfaToken, setMfaToken] = useState("");
  const [methods, setMethods] = useState<{ method: string; label: string }[]>([]);
  const [method, setMethod] = useState("totp");
  const [smsSent, setSmsSent] = useState(false);
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { register, handleSubmit, formState: { errors } } = useForm<z.infer<typeof loginSchema>>({ resolver: zodResolver(loginSchema) });

  const onPassword = handleSubmit(async (v) => {
    setErr(null);
    setBusy(true);
    try {
      const r = await post<{ mfa_token?: string; methods?: { method: string; label: string }[]; access_token?: string; landing?: string }>("/auth/login", v);
      if (r.access_token) {
        // this environment signs in with the password alone
        clearEnded();
        await completeSignIn(r.access_token);
        const next = sessionStorage.getItem(NEXT_KEY);
        sessionStorage.removeItem(NEXT_KEY);
        nav(next && next !== "/login" ? next : r.landing || "/history", { replace: true });
        return;
      }
      setMfaToken(r.mfa_token!);
      const ms = r.methods?.length ? r.methods : [{ method: "totp", label: "Authenticator app" }];
      setMethods(ms);
      setMethod(ms[0].method);
      setSmsSent(false);
      setStep("mfa");
      clearEnded();
    } catch (e) {
      setErr((e as ApiError).message);
    } finally {
      setBusy(false);
    }
  });

  const onMfa = async (e: FormEvent) => {
    e.preventDefault();
    if (!/^\d{6}$/.test(code.trim())) return setErr("Enter the 6-digit code.");
    setErr(null);
    setBusy(true);
    try {
      const r = await post<{ access_token: string; landing: string; previous_session_ended: boolean }>("/auth/mfa", { mfa_token: mfaToken, code: code.trim(), method });
      await completeSignIn(r.access_token);
      const next = sessionStorage.getItem(NEXT_KEY);
      sessionStorage.removeItem(NEXT_KEY);
      nav(next && next !== "/login" ? next : r.landing, { replace: true });
    } catch (e) {
      const ae = e as ApiError;
      if (ae.code === "mfa_expired") {
        setStep("password");
        setCode("");
      }
      setErr(ae.message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <AuthFrame title={step === "password" ? "Sign in" : "Enter your code"}>
      <div className="space-y-4">
        {ended && step === "password" && <Alert tone="info">{ended.message}</Alert>}
        {err && <Alert tone="bad">{err}</Alert>}
        {step === "password" ? (
          <form onSubmit={onPassword} className="space-y-4" noValidate>
            <Field label="User ID" error={errors.login_id?.message}><input className="input" autoComplete="username" autoFocus {...register("login_id")} /></Field>
            <Field label="Password" error={errors.password?.message}><input className="input" type="password" autoComplete="current-password" {...register("password")} /></Field>
            <button className="btn btn-primary w-full" disabled={busy}>Continue</button>
            <Link to="/forgot-password" className="block text-center text-[13px]">Forgot your password?</Link>
          </form>
        ) : (
          <form onSubmit={onMfa} className="space-y-4" noValidate>
            {methods.length > 1 && (
              <fieldset>
                <legend className="mb-1 text-[13px] font-medium">How do you want to confirm it is you?</legend>
                <div className="space-y-1">
                  {methods.map((m) => (
                    <label key={m.method} className="flex items-center gap-2 text-[13px]">
                      <input type="radio" name="mfa-method" checked={method === m.method} onChange={() => { setMethod(m.method); setCode(""); setErr(null); }} />
                      {m.label}
                    </label>
                  ))}
                </div>
              </fieldset>
            )}
            <p className="text-ink-soft">
              {method === "hardware" ? "Press the button on your hardware token and enter the 6-digit code it shows."
                : method === "sms" ? (smsSent ? "We sent a 6-digit code by text message. It expires in 5 minutes." : "We will send a 6-digit code to your phone.")
                : "Open your authenticator app and enter the 6-digit code for TreasuryHub."}
            </p>
            {method === "sms" && (
              <button type="button" className="btn w-full" disabled={busy} onClick={async () => {
                setErr(null);
                try { await post("/auth/mfa/sms", { mfa_token: mfaToken }); setSmsSent(true); } catch (e) { setErr((e as ApiError).message); }
              }}>{smsSent ? "Send another code" : "Send code"}</button>
            )}
            <Field label="Code"><input className="input num tracking-[.3em]" inputMode="numeric" autoComplete="one-time-code" maxLength={6} autoFocus value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} /></Field>
            <button className="btn btn-primary w-full" disabled={busy}>Sign in</button>
            <button type="button" className="btn btn-ghost w-full" onClick={() => { setStep("password"); setErr(null); }}>Start again</button>
          </form>
        )}
      </div>
    </AuthFrame>
  );
}

export function ForgotPage() {
  const [loginId, setLoginId] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <AuthFrame title="Reset your password">
      {msg ? (
        <div className="space-y-4"><Alert tone="ok">{msg}</Alert><Link to="/login" className="btn w-full no-underline">Back to sign in</Link></div>
      ) : (
        <form className="space-y-4" onSubmit={async (e) => { e.preventDefault(); const r = await post<{ message: string }>("/auth/forgot", { login_id: loginId }); setMsg(r.message); }}>
          <p className="text-ink-soft">Enter your user ID. We will email a link to set a new password. The link works for one hour.</p>
          <Field label="User ID" required><input className="input" value={loginId} onChange={(e) => setLoginId(e.target.value)} autoFocus /></Field>
          <button className="btn btn-primary w-full" disabled={!loginId.trim()}>Send reset link</button>
          <Link to="/login" className="block text-center text-[13px]">Back to sign in</Link>
        </form>
      )}
    </AuthFrame>
  );
}

function PasswordRules() {
  return <div className="help">At least 10 characters, with letters and at least one number.</div>;
}

export function ResetPage() {
  const [params] = useSearchParams();
  const [pw, setPw] = useState("");
  const [pw2, setPw2] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  return (
    <AuthFrame title="Choose a new password">
      {done ? (
        <div className="space-y-4"><Alert tone="ok">{done}</Alert><Link to="/login" className="btn btn-primary w-full no-underline">Sign in</Link></div>
      ) : (
        <form className="space-y-4" onSubmit={async (e) => {
          e.preventDefault();
          if (pw !== pw2) return setErr("The two passwords do not match.");
          try { setDone((await post<{ message: string }>("/auth/reset", { token: params.get("token"), password: pw })).message); } catch (x) { setErr((x as ApiError).fieldErrors[0]?.message || (x as ApiError).message); }
        }}>
          {err && <Alert tone="bad">{err}</Alert>}
          <Field label="New password" required><input className="input" type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
          <PasswordRules />
          <Field label="Repeat new password" required><input className="input" type="password" autoComplete="new-password" value={pw2} onChange={(e) => setPw2(e.target.value)} /></Field>
          <button className="btn btn-primary w-full">Save password</button>
        </form>
      )}
    </AuthFrame>
  );
}

export function EnrollPage() {
  const [params] = useSearchParams();
  const token = params.get("token") || "";
  const [info, setInfo] = useState<{ login_id: string; first_name: string; totp_secret: string; otpauth_uri: string } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [pw, setPw] = useState("");
  const [code, setCode] = useState("");
  const [done, setDone] = useState<string | null>(null);
  useEffect(() => {
    post("/auth/enroll/start", { token }).then(setInfo).catch((e) => setErr(e.message));
  }, [token]);
  return (
    <AuthFrame title="Set up your access">
      {done ? (
        <div className="space-y-4"><Alert tone="ok">{done}</Alert><Link to="/login" className="btn btn-primary w-full no-underline">Sign in</Link></div>
      ) : !info ? (
        err ? <Alert tone="bad">{err}</Alert> : <p className="text-ink-muted">Checking your link.</p>
      ) : (
        <form className="space-y-4" onSubmit={async (e) => {
          e.preventDefault();
          try { setDone((await post<{ message: string }>("/auth/enroll/complete", { token, password: pw, code })).message); } catch (x) { setErr((x as ApiError).fieldErrors[0]?.message || (x as ApiError).message); }
        }}>
          {err && <Alert tone="bad">{err}</Alert>}
          <p className="text-ink-soft">Hello {info.first_name}. Your user ID is <span className="font-mono">{info.login_id}</span>.</p>
          <Field label="Choose a password" required><input className="input" type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} /></Field>
          <PasswordRules />
          <div className="rounded-lg border border-line bg-surface-alt p-3">
            <div className="label">Add TreasuryHub to your authenticator app</div>
            <p className="text-[13px] text-ink-soft">Enter this key in the app (time-based):</p>
            <div className="mt-1 break-all font-mono text-[13px]">{info.totp_secret}</div>
          </div>
          <Field label="Code from the app" required><input className="input num" inputMode="numeric" maxLength={6} value={code} onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))} /></Field>
          <button className="btn btn-primary w-full">Finish set-up</button>
        </form>
      )}
    </AuthFrame>
  );
}
