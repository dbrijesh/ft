import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Bell, Building2, ChevronDown, ChevronRight, LogOut, Menu, Search, Sparkles, User, X } from "lucide-react";
import { get, post } from "@/lib/api/client";
import { useAuth, useActivityPing } from "@/lib/auth/AuthContext";
import { relative } from "@/lib/format";
import { useNewVersion } from "@/lib/version";
import { NAV_ICONS } from "./nav";
import { IdleDialog } from "./IdleDialog";

export function Logo({ name, dark }: { name: string; dark?: boolean }) {
  return (
    <span className="flex items-center gap-2">
      <span className="flex h-7 w-7 items-center justify-center rounded-md bg-brand-500 text-[15px] font-bold text-white" aria-hidden>e</span>
      <span className={`truncate font-semibold ${dark ? "text-white" : "text-ink"}`}>{name}</span>
    </span>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { me } = useAuth();
  const loc = useLocation();
  const groups = me?.nav || [];
  const activeGroup = groups.find((g) => g.items.some((i) => loc.pathname === i.path || loc.pathname.startsWith(i.path + "/")))?.group;
  const [open, setOpen] = useState<Record<string, boolean>>({});
  useEffect(() => {
    if (activeGroup) setOpen((o) => ({ ...o, [activeGroup]: true }));
  }, [activeGroup]);
  return (
    <nav aria-label="Main" className="space-y-1 p-3">
      {groups.map((g) => {
        const Icon = NAV_ICONS[g.icon] || ChevronRight;
        if (g.items.length === 1) {
          const it = g.items[0];
          return (
            <NavLink key={g.group} to={it.path} onClick={onNavigate}
              className={({ isActive }) => `flex items-center gap-2 rounded-lg px-3 py-2 no-underline ${isActive ? "bg-brand-50 font-medium text-brand-800" : "text-ink-soft hover:bg-surface-alt"}`}>
              <Icon size={18} aria-hidden /> {it.label}
            </NavLink>
          );
        }
        const isOpen = !!open[g.group];
        return (
          <div key={g.group}>
            <button type="button" aria-expanded={isOpen} onClick={() => setOpen({ ...open, [g.group]: !isOpen })}
              className="flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-ink-soft hover:bg-surface-alt">
              <Icon size={18} aria-hidden />
              <span className="flex-1 font-medium">{g.group}</span>
              {isOpen ? <ChevronDown size={16} aria-hidden /> : <ChevronRight size={16} aria-hidden />}
            </button>
            {isOpen && (
              <ul className="ml-5 mt-1 space-y-0.5 border-l border-line pl-2">
                {g.items.map((it) => (
                  <li key={it.key}>
                    <NavLink to={it.path} end={it.path === "/payments"} onClick={onNavigate}
                      className={({ isActive }) => `block rounded-md px-3 py-1.5 no-underline ${isActive ? "bg-brand-50 font-medium text-brand-800" : "text-ink-soft hover:bg-surface-alt"}`}>
                      {it.label}
                    </NavLink>
                  </li>
                ))}
              </ul>
            )}
          </div>
        );
      })}
    </nav>
  );
}

function useClickAway(open: boolean, close: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => !ref.current?.contains(e.target as Node) && close();
    const k = (e: KeyboardEvent) => e.key === "Escape" && close();
    document.addEventListener("mousedown", h);
    document.addEventListener("keydown", k);
    return () => {
      document.removeEventListener("mousedown", h);
      document.removeEventListener("keydown", k);
    };
  }, [open, close]);
  return ref;
}

type Notif = { id: string; kind: string; title: string; body: string; link?: string; read_at?: string; created_at: string };

function Notifications({ dark }: { dark: boolean }) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"message" | "action" | "alert">("message");
  const qc = useQueryClient();
  const nav = useNavigate();
  const q = useQuery({ queryKey: ["notifications", tab], queryFn: () => get<{ items: Notif[]; unread: Record<string, number> }>("/notifications", { kind: tab }), refetchInterval: 60_000 });
  const unread = q.data?.unread || { message: 0, action: 0, alert: 0 };
  const total = unread.message + unread.action + unread.alert;
  const ref = useClickAway(open, () => setOpen(false));
  return (
    <div className="relative" ref={ref}>
      <button className={`btn btn-ghost relative ${dark ? "text-white hover:bg-white/10" : ""}`} aria-label={`Notifications, ${total} unread`} aria-expanded={open} onClick={() => setOpen(!open)}>
        <Bell size={18} aria-hidden />
        {total > 0 && <span className="absolute right-1 top-1 min-w-[18px] rounded-full bg-bad px-1 text-center text-[11px] font-semibold leading-[18px] text-white">{total > 99 ? "99+" : total}</span>}
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-1 w-[min(24rem,calc(100vw-1rem))] rounded-xl border border-line bg-white text-ink shadow-pop">
          <div role="tablist" className="flex border-b border-line px-2">
            {(["message", "action", "alert"] as const).map((k) => (
              <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
                className={`-mb-px flex items-center gap-1 border-b-2 px-3 py-2 font-medium ${tab === k ? "border-brand-600 text-brand-700" : "border-transparent text-ink-muted"}`}>
                {{ message: "Messages", action: "Actions", alert: "Alerts" }[k]}
                {unread[k] > 0 && <span className="rounded-full bg-surface-sunken px-1.5 text-[11px]">{unread[k]}</span>}
              </button>
            ))}
            <button className="ml-auto text-[12px] text-brand-600" onClick={async () => { await post("/notifications/read-all", undefined); qc.invalidateQueries({ queryKey: ["notifications"] }); }}>
              Mark all read
            </button>
          </div>
          <ul className="max-h-[60vh] overflow-y-auto">
            {(q.data?.items || []).length === 0 && <li className="p-4 text-center text-ink-muted">Nothing here.</li>}
            {(q.data?.items || []).map((n) => (
              <li key={n.id}>
                <button className={`block w-full border-b border-line px-4 py-3 text-left hover:bg-surface-alt ${n.read_at ? "" : "bg-brand-50/40"}`}
                  onClick={async () => {
                    await post(`/notifications/${n.id}/read`).catch(() => undefined);
                    qc.invalidateQueries({ queryKey: ["notifications"] });
                    setOpen(false);
                    if (n.link) nav(n.link);
                  }}>
                  <div className="flex justify-between gap-2">
                    <span className={n.read_at ? "" : "font-semibold"}>{n.title}</span>
                    <span className="shrink-0 text-[12px] text-ink-muted">{relative(n.created_at)}</span>
                  </div>
                  <div className="line-clamp-2 text-[13px] text-ink-soft">{n.body}</div>
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function GlobalSearch({ dark }: { dark: boolean }) {
  const { me } = useAuth();
  const nav = useNavigate();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [idx, setIdx] = useState(0);
  useEffect(() => {
    const k = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen(true);
      }
    };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  const items = useMemo(() => {
    const all = (me?.nav || []).flatMap((g) => g.items.map((i) => ({ ...i, group: g.group })));
    const t = q.trim().toLowerCase();
    const hits = t ? all.filter((i) => `${i.label} ${i.group}`.toLowerCase().includes(t)) : all.slice(0, 8);
    const extra = /^[A-Z0-9]{6,}$/i.test(q.trim()) && me?.realm === "client" ? [{ key: "ref", label: `Find payment ${q.trim().toUpperCase()}`, path: `/payments?q=${encodeURIComponent(q.trim())}`, group: "Payments" }] : [];
    return [...extra, ...hits].slice(0, 10);
  }, [q, me]);
  const go = (p: string) => {
    setOpen(false);
    setQ("");
    nav(p);
  };
  return (
    <>
      <button className={`hidden items-center gap-2 rounded-lg border px-3 py-1.5 text-[13px] md:flex ${dark ? "border-white/20 text-white/80 hover:bg-white/10" : "border-line-strong text-ink-muted hover:bg-surface-alt"}`}
        onClick={() => setOpen(true)}>
        <Search size={14} aria-hidden /> Search <kbd className="ml-6 rounded border border-current px-1 text-[11px] opacity-70">Ctrl K</kbd>
      </button>
      {open && (
        <div className="fixed inset-0 z-50 flex items-start justify-center bg-black/35 p-4 pt-[12vh]" onMouseDown={(e) => e.target === e.currentTarget && setOpen(false)}>
          <div role="dialog" aria-modal="true" aria-label="Search" className="w-full max-w-lg rounded-2xl bg-white shadow-pop">
            <div className="flex items-center gap-2 border-b border-line px-4 py-3">
              <Search size={16} aria-hidden className="text-ink-muted" />
              <input autoFocus className="flex-1 outline-none" placeholder="Go to a page or find a payment reference" value={q}
                onChange={(e) => { setQ(e.target.value); setIdx(0); }}
                onKeyDown={(e) => {
                  if (e.key === "Escape") setOpen(false);
                  if (e.key === "ArrowDown") setIdx(Math.min(idx + 1, items.length - 1));
                  if (e.key === "ArrowUp") setIdx(Math.max(idx - 1, 0));
                  if (e.key === "Enter" && items[idx]) go(items[idx].path);
                }} aria-label="Search" />
              <button className="btn btn-ghost btn-sm" onClick={() => setOpen(false)} aria-label="Close search"><X size={14} aria-hidden /></button>
            </div>
            <ul className="max-h-[50vh] overflow-y-auto p-2" role="listbox">
              {items.length === 0 && <li className="p-3 text-ink-muted">No pages match.</li>}
              {items.map((i, n) => (
                <li key={i.key + i.path} role="option" aria-selected={n === idx}>
                  <button className={`flex w-full justify-between rounded-lg px-3 py-2 text-left ${n === idx ? "bg-brand-50" : "hover:bg-surface-alt"}`} onClick={() => go(i.path)}>
                    <span>{i.label}</span><span className="text-[12px] text-ink-muted">{i.group}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        </div>
      )}
    </>
  );
}

function UserMenu({ dark }: { dark: boolean }) {
  const { me, signOut } = useAuth();
  const [open, setOpen] = useState(false);
  const ref = useClickAway(open, () => setOpen(false));
  if (!me) return null;
  return (
    <div className="relative" ref={ref}>
      <button className={`btn btn-ghost ${dark ? "text-white hover:bg-white/10" : ""}`} aria-expanded={open} onClick={() => setOpen(!open)}>
        <User size={18} aria-hidden /><span className="hidden lg:inline">{me.user.first_name} {me.user.last_name}</span><ChevronDown size={14} aria-hidden />
      </button>
      {open && (
        <div className="absolute right-0 z-30 mt-1 w-60 rounded-xl border border-line bg-white p-1 text-ink shadow-pop">
          <div className="border-b border-line px-3 py-2 text-[12px] text-ink-muted">Signed in as <span className="font-mono">{me.user.login_id}</span></div>
          {[["/settings/profile", "My profile"], ["/settings/subscriptions", "Alerts and subscriptions"], ["/settings/devices", "Devices and sessions"]].map(([p, l]) => (
            <Link key={p} to={p} onClick={() => setOpen(false)} className="block rounded-md px-3 py-2 text-ink no-underline hover:bg-surface-alt">{l}</Link>
          ))}
          <button className="flex w-full items-center gap-2 rounded-md px-3 py-2 text-left hover:bg-surface-alt" onClick={() => signOut("You are signed out.")}>
            <LogOut size={14} aria-hidden /> Sign out
          </button>
        </div>
      )}
    </div>
  );
}

function CompanySwitcher() {
  const { me, reload } = useAuth();
  const qc = useQueryClient();
  if (!me || me.companies.length < 2) return me?.company ? <span className="hidden items-center gap-1 text-[13px] text-ink-soft md:flex"><Building2 size={14} aria-hidden />{me.company.name}</span> : null;
  return (
    <label className="hidden items-center gap-1 md:flex">
      <span className="sr-only">Company</span>
      <Building2 size={14} aria-hidden className="text-ink-muted" />
      <select className="input !min-h-0 !w-auto !py-1 text-[13px]" value={me.company?.id}
        onChange={async (e) => { await post("/me/company", { company_id: e.target.value }); qc.clear(); await reload(); }}>
        {me.companies.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
    </label>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  const { me, reload } = useAuth();
  const nav = useNavigate();
  const [drawer, setDrawer] = useState(false);
  const loc = useLocation();
  useEffect(() => setDrawer(false), [loc.pathname]);
  useActivityPing(!!me);
  const outdated = useNewVersion();
  if (!me) return null;
  const bank = me.realm === "bank" && !me.view_as;
  const name = bank ? `${me.bank.short_name} Back Office` : me.bank.name;
  return (
    <div className="min-h-screen bg-surface">
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:left-2 focus:top-2 focus:z-[70] focus:rounded focus:bg-white focus:p-2">Skip to main content</a>
      <header className={`sticky top-0 z-30 flex h-14 items-center gap-3 px-3 sm:px-4 ${bank ? "bg-slate-header text-white" : "border-b border-line bg-white"}`}>
        <button className={`btn btn-ghost lg:hidden ${bank ? "text-white hover:bg-white/10" : ""}`} aria-label="Open menu" onClick={() => setDrawer(true)}><Menu size={18} aria-hidden /></button>
        <Link to={bank ? "/history" : "/history"} className="min-w-0 no-underline"><Logo name={name} dark={bank} /></Link>
        <div className="flex-1" />
        <GlobalSearch dark={bank} />
        {!bank && <CompanySwitcher />}
        <Notifications dark={bank} />
        {me.nav.some((g: any) => g.items.some((i: any) => i.path === "/assistant")) && (
          <button className={`btn btn-ghost hidden sm:inline-flex ${bank ? "text-white hover:bg-white/10" : ""}`} onClick={() => nav("/assistant")}><Sparkles size={16} aria-hidden /> Assistant</button>
        )}
        <UserMenu dark={bank} />
      </header>
      {outdated && (
        <div role="status" className="flex flex-wrap items-center justify-center gap-3 border-b border-line bg-brand-50 px-4 py-2 text-[13px]">
          A new version of TreasuryHub is ready.
          <button className="btn btn-sm btn-primary" onClick={() => window.location.reload()}>Reload now</button>
        </div>
      )}
      {me.view_as && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#e9c46a] bg-warn-bg px-4 py-2 text-warn">
          <span>You are viewing {me.company?.name} as the customer sees it. This view is read-only. Reason: {me.view_as.reason}</span>
          <button className="btn btn-sm" onClick={async () => { await post("/bank/view-as/end"); await reload(); nav("/companies"); }}>End view</button>
        </div>
      )}
      {me.env !== "prod" && me.env !== "production" && (
        <div className="border-b border-[#a9c7ec] bg-info-bg px-4 py-1 text-[12px] text-info">Test environment. All data is synthetic.</div>
      )}
      {me.banners.map((b, i) => (
        <div key={b.id || i} className="border-b border-[#e9c46a] bg-warn-bg px-4 py-2 text-warn" role="status">{b.message}</div>
      ))}
      <div className="flex">
        <aside className="sticky top-14 hidden h-[calc(100vh-3.5rem)] w-sidebar shrink-0 overflow-y-auto border-r border-line bg-white lg:block"><Sidebar /></aside>
        {drawer && (
          <div className="fixed inset-0 z-40 bg-black/35 lg:hidden" onMouseDown={(e) => e.target === e.currentTarget && setDrawer(false)}>
            <aside className="h-full w-72 overflow-y-auto bg-white shadow-pop" role="dialog" aria-label="Menu">
              <div className="flex items-center justify-between border-b border-line p-3">
                <Logo name={name} />
                <button className="btn btn-ghost btn-sm" aria-label="Close menu" onClick={() => setDrawer(false)}><X size={16} aria-hidden /></button>
              </div>
              <Sidebar onNavigate={() => setDrawer(false)} />
            </aside>
          </div>
        )}
        <main id="main" tabIndex={-1} className="fade-in min-w-0 flex-1 p-4 sm:p-6">{children}</main>
      </div>
      <IdleDialog />
    </div>
  );
}
