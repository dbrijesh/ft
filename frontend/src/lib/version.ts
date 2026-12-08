import { useEffect, useState } from "react";

/** The build this tab is running: the hashed name of its entry script (set by Vite in index.html). */
export function runningBuild(): string | null {
  const s = document.querySelector<HTMLScriptElement>('script[type="module"][src*="/assets/index-"]');
  return s ? s.src.split("/").pop() || null : null;
}

/** The build the server serves now, from /api/health. Null when unknown (dev server, network error). */
export async function servedBuild(): Promise<string | null> {
  try {
    const r = await fetch("/api/health", { cache: "no-store" });
    return r.ok ? ((await r.json()).build as string | null) ?? null : null;
  } catch {
    return null;
  }
}

export async function isOutdated(): Promise<boolean> {
  const mine = runningBuild();
  if (!mine) return false;
  const now = await servedBuild();
  return !!now && now !== mine;
}

const RELOAD_KEY = "th.reloaded-for";

/** Reload once for a given new build, so a stale tab picks up new pages; never loops. */
export async function reloadIfOutdated(): Promise<boolean> {
  const now = await servedBuild();
  const mine = runningBuild();
  if (!now || !mine || now === mine || sessionStorage.getItem(RELOAD_KEY) === now) return false;
  sessionStorage.setItem(RELOAD_KEY, now);
  window.location.reload();
  return true;
}

/** True once the server has a newer build than this tab. Checks on focus and every 2 minutes. */
export function useNewVersion(): boolean {
  const [outdated, setOutdated] = useState(false);
  useEffect(() => {
    let live = true;
    const check = () => { isOutdated().then((o) => live && o && setOutdated(true)); };
    check();
    const t = window.setInterval(check, 120_000);
    window.addEventListener("focus", check);
    return () => { live = false; window.clearInterval(t); window.removeEventListener("focus", check); };
  }, []);
  return outdated;
}
