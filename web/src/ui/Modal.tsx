// A window over the page (the desktop's QDialog): Esc and a click outside close it.
import { useEffect, type ReactNode } from "react";

export default function Modal({ title, onClose, children, className = "", footer }: {
  title: string; onClose: () => void; children: ReactNode; className?: string; footer?: ReactNode;
}) {
  useEffect(() => {
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); onClose(); } };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);
  return (
    <div className="modal-back" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal dialog ${className}`} role="dialog" aria-label={title}>
        <div className="dialog-title">{title}</div>
        <div className="dialog-body">{children}</div>
        {footer && <div className="dialog-foot">{footer}</div>}
      </div>
    </div>
  );
}
