// The one confirmation window (docs/ui.md 8.197; was the browser's own confirm box in five places): the title and the confirming
// button name the action, 취소 → <action> at the bottom right, a risky action in the warning colour's border.
// Esc and a click outside cancel; Enter does nothing until a button has the focus (8.17: no default button).
import { useEffect, useRef, type ReactNode } from "react";
import { confirmButtonClass, confirmKey } from "./confirm";
import Modal from "./Modal";

export default function ConfirmDialog({ title, action, onConfirm, onCancel, danger = false, busy = false, className = "",
  children }: {
  title: string; action: string; onConfirm: () => void; onCancel: () => void; danger?: boolean; busy?: boolean;
  className?: string; children: ReactNode;
}) {
  const body = useRef<HTMLDivElement>(null);
  // The focus on the window itself, not on a button: Enter there does nothing.
  useEffect(() => { body.current?.focus(); }, []);
  return (
    <Modal title={title} onClose={onCancel} className={`confirm-dialog ${className}`} footer={<>
      <button onClick={onCancel}>취소</button>
      <button className={confirmButtonClass(danger)} disabled={busy} onClick={onConfirm}>{action}</button>
    </>}>
      <div ref={body} tabIndex={-1} className="confirm-body"
           onKeyDown={(e) => { if (confirmKey(e.key, false) === "swallow") e.preventDefault(); }}>
        {children}
      </div>
    </Modal>
  );
}
