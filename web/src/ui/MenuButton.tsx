// A toolbar menu button (docs/ui.md 8.189): the shared toolbar width, a list of choices under it. Keyboard: Enter /
// Space / ↓ open it on the checked item, ↑ ↓ Home End move, Enter / Space pick (and close), Esc closes back to the
// button, Tab closes. The choices are menuitemradio with aria-checked, in a role="group" per group.
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { flatItems, nextIndex, startIndex, type MenuGroup } from "./menu";

export default function MenuButton({ label, title, groups, onPick, on = false, ariaLabel, compact = false, disabled = false }: {
  label: string; title?: string; groups: MenuGroup[]; onPick: (key: string) => void;
  /** Drawn as pressed: a choice other than the default is in effect. */
  on?: boolean; ariaLabel?: string;
  /** Its label's own width instead of the shared toolbar width: a menu inside a line of segments (docs/ui.md 8.199). */
  compact?: boolean;
  /** Keeps its place and its label, but does not open. */
  disabled?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [focus, setFocus] = useState(0);
  const box = useRef<HTMLSpanElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const items = useRef<(HTMLButtonElement | null)[]>([]);
  const flat = flatItems(groups);

  useEffect(() => {
    if (!open) return;
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("mousedown", away);
    return () => window.removeEventListener("mousedown", away);
  }, [open]);
  useEffect(() => { if (open) items.current[focus]?.focus(); }, [open, focus]);

  const show = () => { setFocus(startIndex(groups)); setOpen(true); };
  const close = (back: boolean) => { setOpen(false); if (back) button.current?.focus(); };
  const pick = (key: string) => { close(true); onPick(key); };

  const onButtonKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); show(); }
  };
  const onMenuKey = (e: KeyboardEvent) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(true); return; }
    if (e.key === "Tab") { close(false); return; }
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); const it = flat[focus]; if (it) pick(it.key); return; }
    const next = nextIndex(focus, flat.length, e.key);
    if (next !== focus || ["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) { e.preventDefault(); setFocus(next); }
  };

  let n = -1;
  return (
    <span className="menu-anchor" ref={box}>
      <button ref={button} className={`${compact ? "menu-btn compact" : "toolbar-btn menu-btn"}${on ? " on" : ""}`} title={title} disabled={disabled}
              aria-haspopup="menu" aria-expanded={open} aria-label={ariaLabel}
              onClick={() => (open ? close(false) : show())} onKeyDown={onButtonKey}>
        {label}
      </button>
      {open && !disabled && (
        <div className="row-menu toolbar-menu" role="menu" aria-label={ariaLabel ?? label} onKeyDown={onMenuKey}>
          {groups.map((g, gi) => (
            <div key={g.label ?? gi} role="group" aria-label={g.label}>
              {gi > 0 && <div className="menu-sep" />}
              {g.label && <div className="menu-group-label">{g.label}</div>}
              {g.items.map((it) => {
                const i = ++n;
                return (
                  <button key={it.key} ref={(el) => { items.current[i] = el; }} role="menuitemradio" aria-checked={it.checked}
                          tabIndex={i === focus ? 0 : -1} className={it.checked ? "menu-item checked" : "menu-item"}
                          onMouseEnter={() => setFocus(i)} onClick={() => pick(it.key)}>
                    <span className="menu-check">{it.checked ? "✓" : ""}</span>{it.label}
                  </button>
                );
              })}
            </div>
          ))}
        </div>
      )}
    </span>
  );
}
