// `계정 ▾` at the header's right end (docs/ui.md 8.192): the server's nightly news-title collection on or off
// (8.228), then 로그아웃 -- in a menu, so it is not one stray click away. Enter / Space / ↓ open it on its first
// item, ↑ ↓ Home End move, Esc closes back to the button. The switch leaves it open: the check mark is the answer.
import { useEffect, useRef, useState } from "react";
import { api, errorText, LoginRequired, type Notice } from "../api";
import { nextIndex } from "./menu";
import { newsLine, newsOn } from "./news";

export default function AccountMenu({ onLogout, news, onNews, onLoginRequired }: {
  onLogout: () => void; news: Notice | undefined; onNews: (notice: Notice) => void; onLoginRequired: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const box = useRef<HTMLSpanElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLDivElement>(null);
  const items = () => [...(menu.current?.querySelectorAll<HTMLButtonElement>("button") ?? [])];
  useEffect(() => {
    if (!open) return;
    setError("");
    items()[0]?.focus();
    const away = (e: Event) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    window.addEventListener("mousedown", away);
    return () => window.removeEventListener("mousedown", away);
  }, [open]);

  const on = newsOn(news);
  const toggleNews = async () => {
    if (busy) return;
    setBusy(true);
    try {
      onNews(await api.setNewsCollect(!on));
      setError("");
    } catch (e) {
      if (e instanceof LoginRequired) { onLoginRequired(); return; }
      setError(`저장하지 못했습니다 (${errorText(e)})`);
    } finally {
      setBusy(false);
    }
  };

  const onMenuKey = (e: React.KeyboardEvent) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); setOpen(false); button.current?.focus(); }
    if (e.key === "Tab") setOpen(false);
    if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) {
      e.preventDefault();
      const all = items();
      all[nextIndex(all.indexOf(document.activeElement as HTMLButtonElement), all.length, e.key)]?.focus();
    }
  };

  return (
    <span className="menu-anchor account-menu" ref={box}>
      <button ref={button} className="account-btn" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen((o) => !o)}
              onKeyDown={(e) => { if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); } }}>
        계정 ▾
      </button>
      {open && (
        <div ref={menu} className="row-menu toolbar-menu" role="menu" aria-label="계정" onKeyDown={onMenuKey}>
          {on !== null && (
            <>
              <button role="menuitemcheckbox" aria-checked={on} className="menu-item" onClick={() => void toggleNews()}
                      title={"국내 Universe 종목의 뉴스 제목을 KIS에서 매일 밤 01:00~06:00에 받아 6개월 보관합니다.\n"
                             + "수집 중에 끄면 바로 멈추고, 이미 받은 제목은 남습니다."}>
                <span className="menu-check">{on ? "✓" : ""}</span>뉴스 제목 수집</button>
              <div className="menu-note" role="status" style={error ? { color: "var(--danger)" } : undefined}>
                {error || newsLine(news)}</div>
              <div className="menu-sep" />
            </>
          )}
          <button role="menuitem" className="menu-item" onClick={() => { setOpen(false); onLogout(); }}>
            <span className="menu-check" />로그아웃</button>
        </div>
      )}
    </span>
  );
}
