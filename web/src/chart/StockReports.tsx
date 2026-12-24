// The MA chart's 리포트 tab (docs/ui.md 8.238): the brokers' opinions and target prices of a KOSPI / KOSDAQ stock in
// the last year, asked from KIS when the tab opens (services/opinion_view.py). The reports themselves are behind the
// Hankyung Consensus link: nothing is collected from there.
import { useEffect, useMemo, useState } from "react";
import { api, errorText, LoginRequired } from "../api";
import DataTable, { type Column } from "../ui/DataTable";
import EChart from "../ui/EChart";
import { WARN } from "../theme";
import { changeText, consensusUrl, opinionText, pct, signColor, targetsOption, won, type Opinion, type StockOpinions } from "./reports";
import "./reports.css";

const COLUMNS: Column<Opinion>[] = [
  { key: "date", header: "날짜", align: "center", width: 90, cell: (o) => ({ text: o.date }), sort: (o) => o.date },
  { key: "broker", header: "증권사", align: "left", width: 120, cell: (o) => ({ text: o.broker }), sort: (o) => o.broker },
  { key: "opinion", header: "투자의견", align: "left", width: 140, cell: (o) => ({ text: opinionText(o) }), sort: (o) => o.opinion },
  { key: "target", header: "목표가", width: 100, sort: (o) => o.target,
    cell: (o) => (o.split ? { text: `${won(o.target)} *`, title: "액면분할 등으로 주식 수가 바뀌기 전의 목표가" } : { text: won(o.target) }) },
  { key: "change", header: "직전 대비", headerTitle: "같은 증권사의 바로 앞 목표가와 비교. 최근 1년 안에 없으면 -", width: 90,
    cell: (o) => ({ text: changeText(o), color: signColor(o.change) }), sort: (o) => o.change },
  { key: "upside", header: "현재가 대비", width: 90, cell: (o) => ({ text: pct(o.upside), color: signColor(o.upside) }), sort: (o) => o.upside },
];

function Kpi({ label, value, help, color }: { label: string; value: string; help: string; color?: string }) {
  return (
    <div className="fin-kpi" title={help}>
      <div className="kpi-caption">{label}</div>
      <div className="fin-kpi-value" style={{ color }}>{value}</div>
      <div className="fin-kpi-help">{help}</div>
    </div>
  );
}

export default function StockReportsPage({ ticker, name, onLoginRequired }: {
  ticker: string; name: string; onLoginRequired: () => void;
}) {
  const [view, setView] = useState<StockOpinions | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.opinions(ticker).then(
      (got) => { if (live) { setView(got); setError(""); } },
      (e) => { if (!live) return; if (e instanceof LoginRequired) onLoginRequired(); else setError(errorText(e)); },
    );
    return () => { live = false; };
  }, [ticker, onLoginRequired]);
  const option = useMemo(() => (view?.status === "ok" ? targetsOption(view) : null), [view]);

  const link = (
    <a className="reports-link" href={consensusUrl(name || ticker)} target="_blank" rel="noopener noreferrer"
       title="이 종목의 리포트 원문 검색 (새 창)">한경 컨센서스에서 원문 보기 ↗</a>
  );
  const failed = error || (view?.status === "failed" ? view.message || "KIS" : "");
  if (failed) return <div className="fin-message"><div><div className="page-error">투자의견을 읽지 못했습니다 ({failed})</div>{link}</div></div>;
  if (!view) return <div className="fin-message">투자의견을 불러오는 중…</div>;
  if (view.status !== "ok") return <div className="fin-message"><div><div>{view.message}</div>{link}</div></div>;
  const s = view.summary!;
  return (
    <div className="reports-page">
      <div className="fin-head">
        <span className="muted">최근 1년 {view.rows!.length}건 · {view.at} KIS 조회</span>
        <span style={{ color: view.stale ? WARN : undefined }} title={view.stale ? "한 달 넘게 새 의견이 없습니다. KIS에 아직 없는 리포트가 있을 수 있습니다." : undefined}>
          마지막 의견 {view.latest}</span>
        <span className="spacer" />
        {link}
      </div>
      <div className="fin-kpis">
        <Kpi label="평균 목표가" value={won(s.mean)} help={`최근 3개월 증권사 ${s.brokers}곳의 최신 목표가`} />
        <Kpi label="현재가 대비" value={pct(s.upside)} color={signColor(s.upside)} help={`현재가 ${won(view.price)}`} />
        <Kpi label="최고 / 최저" value={`${won(s.high)} / ${won(s.low)}`} help={`${s.since} 이후`} />
        <Kpi label="상향 / 유지 / 하향" value={`${s.up} / ${s.same} / ${s.down}`}
             help={s.unknown ? `직전 목표가 대비 · 비교 없음 ${s.unknown}곳` : "직전 목표가 대비"} />
      </div>
      <EChart option={option!} className="reports-chart" />
      <DataTable columns={COLUMNS} rows={view.rows!} rowKey={(_o, i) => i} className="reports-table" />
    </div>
  );
}
