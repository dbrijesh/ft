import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, AlertOctagon, X } from "lucide-react";

/* ------------------------------------------------------------------ focus trap */
function useFocusTrap(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const prev = document.activeElement as HTMLElement | null;
    const el = ref.current;
    const focusables = () =>
      Array.from(el?.querySelectorAll<HTMLElement>('a[href],button:not([disabled]),input:not([disabled]),select,textarea,[tabindex]:not([tabindex="-1"])') || []);
    (el?.querySelector<HTMLElement>("[data-autofocus]") || focusables()[0] || el)?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
      if (e.key !== "Tab") return;
      const f = focusables();
      if (!f.length) return;
      if (e.shiftKey && document.activeElement === f[0]) {
        e.preventDefault();
        f[f.length - 1].focus();
      } else if (!e.shiftKey && document.activeElement === f[f.length - 1]) {
        e.preventDefault();
        f[0].focus();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      prev?.focus?.();
    };
  }, [open, onClose]);
  return ref;
}

/* ------------------------------------------------------------------ modal */
const SIZES = { sm: "sm:max-w-sm", md: "sm:max-w-lg", lg: "sm:max-w-2xl", xl: "sm:max-w-4xl" };
export function Modal({ open, onClose, title, children, footer, size = "md" }: {
  open: boolean; onClose: () => void; title: string; children: ReactNode; footer?: ReactNode; size?: keyof typeof SIZES;
}) {
  const id = useId();
  const ref = useFocusTrap(open, onClose);
  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/35 sm:items-center sm:p-4" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div
        ref={ref}
        role="dialog"
        aria-modal="true"
        aria-labelledby={id}
        tabIndex={-1}
        className={`fade-in flex max-h-[92vh] w-full flex-col rounded-t-2xl bg-white shadow-pop sm:rounded-2xl ${SIZES[size]}`}
      >
        <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
          <h2 id={id} className="text-[16px] font-semibold">{title}</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close">
            <X size={16} aria-hidden />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t border-line px-5 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/* ------------------------------------------------------------------ drawer */
export function Drawer({ open, onClose, title, children, footer, width = "max-w-xl" }: {
  open: boolean; onClose: () => void; title: ReactNode; children: ReactNode; footer?: ReactNode; width?: string;
}) {
  const id = useId();
  const ref = useFocusTrap(open, onClose);
  if (!open) return null;
  return createPortal(
    <div className="fixed inset-0 z-40 flex justify-end bg-black/25" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <aside ref={ref} role="dialog" aria-modal="true" aria-labelledby={id} tabIndex={-1} className={`flex h-full w-full ${width} flex-col bg-white shadow-pop`}>
        <div className="flex items-center justify-between gap-3 border-b border-line px-5 py-3">
          <h2 id={id} className="truncate text-[16px] font-semibold">{title}</h2>
          <button type="button" className="btn btn-ghost btn-sm" onClick={onClose} aria-label="Close panel">
            <X size={16} aria-hidden />
          </button>
        </div>
        <div className="flex-1 overflow-y-auto px-5 py-4">{children}</div>
        {footer && <div className="flex justify-end gap-2 border-t border-line px-5 py-3">{footer}</div>}
      </aside>
    </div>,
    document.body,
  );
}

/* ------------------------------------------------------------------ confirm with optional reason */
export function Confirm({ open, title, children, confirmLabel, danger, reason, busy, onCancel, onConfirm }: {
  open: boolean; title: string; children?: ReactNode; confirmLabel: string; danger?: boolean; reason?: "required" | "optional";
  busy?: boolean; onCancel: () => void; onConfirm: (reason: string) => void;
}) {
  const [text, setText] = useState("");
  const [touched, setTouched] = useState(false);
  useEffect(() => {
    if (open) {
      setText("");
      setTouched(false);
    }
  }, [open]);
  const missing = reason === "required" && text.trim().length < 3;
  return (
    <Modal
      open={open}
      onClose={onCancel}
      title={title}
      size="sm"
      footer={
        <>
          <button className="btn" onClick={onCancel}>Cancel</button>
          <button
            className={`btn ${danger ? "btn-danger" : "btn-primary"}`}
            disabled={busy}
            onClick={() => {
              setTouched(true);
              if (!missing) onConfirm(text.trim());
            }}
          >
            {confirmLabel}
          </button>
        </>
      }
    >
      {children && <div className="mb-3 text-ink-soft">{children}</div>}
      {reason && (
        <label className="block">
          <span className="label">Reason{reason === "required" ? " (required)" : ""}</span>
          <textarea className="input" rows={3} value={text} onChange={(e) => setText(e.target.value)} aria-invalid={touched && missing} data-autofocus />
          {touched && missing && <div className="error-text">Give a reason of at least 3 characters.</div>}
        </label>
      )}
    </Modal>
  );
}

/* ------------------------------------------------------------------ toasts */
type Toast = { id: number; text: string; tone: "ok" | "bad" };
const ToastCtx = createContext<(text: string, tone?: "ok" | "bad") => void>(() => undefined);
export const useToast = () => useContext(ToastCtx);

/* ------------------------------------------------------------------ help panel */
type HelpState = { title: string; body?: ReactNode } | null;
const HelpCtx = createContext<(title: string, body?: ReactNode) => void>(() => undefined);
export const useHelp = () => useContext(HelpCtx);

export function OverlayProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [help, setHelp] = useState<HelpState>(null);
  const push = useCallback((text: string, t: "ok" | "bad" = "ok") => {
    const id = Date.now() + Math.random();
    setToasts((x) => [...x, { id, text, tone: t }]);
    setTimeout(() => setToasts((x) => x.filter((y) => y.id !== id)), t === "bad" ? 8000 : 5000);
  }, []);
  const openHelp = useCallback((title: string, body?: ReactNode) => setHelp({ title, body }), []);
  return (
    <ToastCtx.Provider value={push}>
      <HelpCtx.Provider value={openHelp}>
        {children}
        <div aria-live="polite" className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(28rem,calc(100vw-2rem))] flex-col gap-2">
          {toasts.map((t) => (
            <div key={t.id} role={t.tone === "bad" ? "alert" : "status"} className="pointer-events-auto fade-in flex items-start gap-2 rounded-lg border border-line bg-white p-3 shadow-pop">
              {t.tone === "ok" ? <CheckCircle2 size={18} className="mt-[1px] shrink-0 text-ok" aria-hidden /> : <AlertOctagon size={18} className="mt-[1px] shrink-0 text-bad" aria-hidden />}
              <div className="flex-1">{t.text}</div>
              <button className="btn btn-ghost btn-sm" aria-label="Dismiss" onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}>
                <X size={14} aria-hidden />
              </button>
            </div>
          ))}
        </div>
        <Drawer open={!!help} onClose={() => setHelp(null)} title={help ? `Help: ${help.title}` : ""} width="max-w-md">
          <div className="space-y-3 text-ink-soft">
            {help?.body || (
              <>
                <p>This page follows the same pattern as the rest of TreasuryHub: filters at the top, a table you can sort and page, and a panel with details when you open a row.</p>
                <p>Anything that moves money or changes access needs a second person to approve it. You will see who did what, and when, on the item.</p>
                <p>If something does not look right, note the reference shown in the message and contact your bank.</p>
              </>
            )}
          </div>
        </Drawer>
      </HelpCtx.Provider>
    </ToastCtx.Provider>
  );
}
