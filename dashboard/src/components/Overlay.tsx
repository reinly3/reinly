import { useEffect, useId, useRef, type ReactNode } from "react";

/** Keep focus inside an open overlay, close on Esc and give focus back when it closes. */
function useOverlayFocus(open: boolean, onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement as HTMLElement | null;
    const root = ref.current;
    const focusables = () =>
      Array.from(
        root?.querySelectorAll<HTMLElement>(
          'input:not([disabled]), textarea:not([disabled]), select:not([disabled]), button:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])',
        ) ?? [],
      );
    const field = root?.querySelector<HTMLElement>("input, textarea, select");
    (field ?? focusables()[0] ?? root)?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onCloseRef.current();
      } else if (event.key === "Tab") {
        const items = focusables();
        const first = items[0];
        const last = items[items.length - 1];
        if (!first || !last) return;
        if (event.shiftKey && document.activeElement === first) {
          event.preventDefault();
          last.focus();
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault();
          first.focus();
        }
      }
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
      previous?.focus?.();
    };
  }, [open]);
  return ref;
}

export function Drawer({
  open,
  title,
  onClose,
  children,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useOverlayFocus(open, onClose);
  const titleId = useId();
  if (!open) return null;
  return (
    <>
      <div className="scrim open" onClick={onClose} aria-hidden="true" />
      <div ref={ref} className="drawer open" role="dialog" aria-modal="true" aria-labelledby={titleId} tabIndex={-1}>
        <button type="button" className="close" onClick={onClose} aria-label="Close">
          ✕
        </button>
        <h2 id={titleId}>{title}</h2>
        {children}
      </div>
    </>
  );
}

export function Modal({
  open,
  title,
  danger = false,
  onClose,
  children,
}: {
  open: boolean;
  title: string;
  danger?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useOverlayFocus(open, onClose);
  const titleId = useId();
  if (!open) return null;
  return (
    <>
      <div className="scrim open" onClick={onClose} aria-hidden="true" />
      <div
        ref={ref}
        className={`modal open${danger ? " danger" : ""}`}
        role={danger ? "alertdialog" : "dialog"}
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <h2 id={titleId}>{title}</h2>
        {children}
      </div>
    </>
  );
}
