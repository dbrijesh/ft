import { useEffect, useRef, useState } from "react";
import { post } from "@/lib/api/client";
import { useAuth } from "@/lib/auth/AuthContext";
import { Modal } from "@/components/ui/Overlay";

const WARN_SECONDS = 60;

/** Counts down before the idle sign-out (DESIGN.md section 9) with a "Stay signed in" button. */
export function IdleDialog() {
  const { me, signOut } = useAuth();
  const timeout = me?.idle_timeout_seconds || 900;
  const last = useRef(Date.now());
  const [left, setLeft] = useState<number | null>(null);
  useEffect(() => {
    const bump = () => {
      if (left === null) last.current = Date.now();
    };
    const evs = ["mousedown", "keydown", "scroll", "touchstart"];
    evs.forEach((e) => window.addEventListener(e, bump, { passive: true }));
    const t = setInterval(() => {
      const idle = (Date.now() - last.current) / 1000;
      const remain = Math.ceil(timeout - idle);
      if (remain <= 0) {
        setLeft(null);
        signOut("You were signed out after 15 minutes without activity. Sign in again to carry on where you left off.");
      } else if (remain <= WARN_SECONDS) setLeft(remain);
      else setLeft(null);
    }, 1000);
    return () => {
      evs.forEach((e) => window.removeEventListener(e, bump));
      clearInterval(t);
    };
  }, [timeout, signOut, left]);
  return (
    <Modal
      open={left !== null}
      onClose={() => undefined}
      title="Are you still there?"
      size="sm"
      footer={
        <>
          <button className="btn" onClick={() => signOut("You are signed out.")}>Sign out</button>
          <button className="btn btn-primary" data-autofocus onClick={async () => { last.current = Date.now(); setLeft(null); await post("/auth/ping").catch(() => undefined); }}>
            Stay signed in
          </button>
        </>
      }
    >
      <p>For your security you will be signed out in <span className="num font-semibold" aria-live="polite">{left}</span> seconds.</p>
    </Modal>
  );
}
