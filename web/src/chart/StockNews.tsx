// The MA chart's 뉴스 tab (docs/ui.md 8.230): a KOSPI / KOSDAQ stock's news titles of the last three months by
// week, similar ones as one row that opens to its titles. The server picks and groups them (services/news_view.py);
// titles are other people's text and drawn as text only.
import { useEffect, useState } from "react";
import { api, errorText, LoginRequired } from "../api";
import { droppedText, kindText, missingText, newsBasis, outletsText, searchUrl, weekText, type NewsGroup, type StockNews } from "./news";
import { WARN } from "../theme";
import "./news.css";

function Search({ title }: { title: string }) {
  return (
    <a className="news-search" href={searchUrl(title)} target="_blank" rel="noopener noreferrer"
       title="이 제목으로 뉴스 검색 (새 창)">검색</a>
  );
}

function GroupRow({ group }: { group: NewsGroup }) {
  const [open, setOpen] = useState(false);
  const first = group.titles[0];
  const many = group.count > 1;
  return (
    <>
      <div className={group.folded ? "news-row folded" : "news-row"}>
        <span className="news-at">{first.at.slice(5)}</span>
        <span className={group.disclosure ? "news-kind disclosure" : "news-kind"}>{kindText(group)}</span>
        {many
          ? <button className="news-title" aria-expanded={open} title={first.title} onClick={() => setOpen((o) => !o)}>
              <span className="news-mark">{open ? "▾" : "▸"}</span>{first.title}</button>
          : <span className="news-title" title={first.title}><span className="news-mark" />{first.title}</span>}
        <span className="news-outlets">{outletsText(group)}</span>
        <Search title={first.title} />
      </div>
      {open && group.titles.slice(1).map((t) => (
        <div key={t.id} className="news-row sub">
          <span className="news-at">{t.at.slice(5)}</span>
          <span />
          <span className="news-title" title={t.title}><span className="news-mark" />{t.title}</span>
          <span className="news-outlets">{t.outlet}</span>
          <Search title={t.title} />
        </div>
      ))}
      {open && group.count > group.titles.length && (
        <div className="news-row sub"><span /><span /><span className="news-title"><span className="news-mark" />
          외 {group.count - group.titles.length}건</span></div>
      )}
    </>
  );
}

/** `version` changes when a night's collection ends: the list is read again. */
export default function StockNewsPage({ ticker, name, version, onLoginRequired }: {
  ticker: string; name: string; version: string; onLoginRequired: () => void;
}) {
  const [all, setAll] = useState(false);
  const [news, setNews] = useState<StockNews | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.news(ticker, name, all).then(
      (got) => { if (live) { setNews(got); setError(""); } },
      (e) => { if (!live) return; if (e instanceof LoginRequired) onLoginRequired(); else setError(errorText(e)); },
    );
    return () => { live = false; };
  }, [ticker, name, all, version, onLoginRequired]);

  if (error) return <div className="fin-message page-error">뉴스를 읽지 못했습니다 ({error})</div>;
  if (!news) return <div className="fin-message">뉴스를 불러오는 중…</div>;
  if (news.status !== "ok") return <div className="fin-message">{news.message}</div>;
  const missing = missingText(news);
  return (
    <div className="news-page">
      <div className="fin-head">
        <span className="muted" title={droppedText(news)}>{newsBasis(news)}</span>
        {missing && <span style={{ color: WARN }}>{missing}</span>}
        <span className="spacer" />
        <button className={all ? "seg" : "seg on"} title="여러 언론사가 다룬 순으로 한 주에 8묶음, 공시는 모두. 홍보 · 인사 · 게시판 · 시황 칼럼 · 계열사 기사는 접음"
                onClick={() => setAll(false)}>주요</button>
        <button className={all ? "seg on" : "seg"} title="접은 기사까지 모두 (규칙으로 제외한 제목만 빼고)" onClick={() => setAll(true)}>전체</button>
      </div>
      {news.weeks!.length === 0 ? (
        <div className="fin-message">보여 줄 뉴스가 없습니다.</div>
      ) : (
        <div className="news-list">
          {news.weeks!.map((w) => (
            <section key={w.start}>
              <div className="news-week">{weekText(w)}</div>
              {w.groups.map((g) => <GroupRow key={g.titles[0].id} group={g} />)}
            </section>
          ))}
        </div>
      )}
    </div>
  );
}
