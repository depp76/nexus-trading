// A window over the page (ported from the desktop's QDialog): Esc and a click outside close it.
// Windows stack: Esc closes the top one only (ui/modalStack.ts).
import { useEffect, useRef, type ReactNode } from "react";
import { createModalStack } from "./modalStack";

const stack = createModalStack();

function onKey(e: KeyboardEvent) {
  if (e.key !== "Escape") return;
  if (stack.escape()) { e.stopPropagation(); e.preventDefault(); }
}

/** Puts a window on the page's stack while it is mounted: Escape calls `onClose` when it is the top one. */
export function useModalLayer(onClose: () => void): void {
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    if (!stack.size()) window.addEventListener("keydown", onKey);
    const pop = stack.push(() => closeRef.current());
    return () => {
      pop();
      if (!stack.size()) window.removeEventListener("keydown", onKey);
    };
  }, []);
}

/** `actions`: buttons at the right end of the title row (the 주간 등락 window's 닫기, docs/ui.md 8.182). */
export default function Modal({ title, onClose, children, className = "", footer, actions }: {
  title: string; onClose: () => void; children: ReactNode; className?: string; footer?: ReactNode; actions?: ReactNode;
}) {
  useModalLayer(onClose);
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal dialog ${className}`} role="dialog" aria-label={title}>
        {actions ? (
          <div className="dialog-head"><span className="dialog-title">{title}</span><span className="spacer" />{actions}</div>
        ) : <div className="dialog-title">{title}</div>}
        <div className="dialog-body">{children}</div>
        {footer && <div className="dialog-foot">{footer}</div>}
      </div>
    </div>
  );
}
