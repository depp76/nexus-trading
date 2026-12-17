// One run's closed trades (src/ui/dialogs/strategy_trades.py StrategyTradesView): the stock,
// then the buy side, the sell side, cost and exit reason, newest exit first, with the summary
// line. The result screen's 매매 내역 tab shows it without filters and with 자세히; the
// larger window (TradesDialog) has the name search and the exit-reason filter. Prices and
// amounts are KRW (US names converted at the day's USD/KRW, spec 9-25). Read-only.
import { useMemo, useState } from "react";
import { fixed, signColor } from "../numbers";
import DataTable, { type Column } from "../ui/DataTable";
import Modal from "../ui/Modal";
import { tradeSummary, type Trade } from "./model";

function signedText(v: number, digits = 0, unit = ""): string {
  const t = fixed(v, digits);
  return `${t.startsWith("-") ? t : `+${t}`}${unit}`;
}

const COLUMNS: Column<Trade>[] = [
  { key: "name", header: "종목명", align: "left", width: 120, cell: (t) => ({ text: t.name, title: t.name }), sort: (t) => t.name },
  { key: "market", header: "시장", align: "center", cell: (t) => ({ text: t.market }), sort: (t) => t.market },
  { key: "ticker", header: "티커", align: "left", cell: (t) => ({ text: t.ticker }), sort: (t) => t.ticker },
  { key: "entry", header: "진입일", align: "center", cell: (t) => ({ text: t.entry_date }), sort: (t) => t.entry_date },
  { key: "buy_px", header: "매입가", cell: (t) => ({ text: fixed(t.entry_price) }), sort: (t) => t.entry_price },
  { key: "qty", header: "수량", cell: (t) => ({ text: fixed(t.qty) }), sort: (t) => t.qty },
  { key: "buy_amt", header: "매입금액", cell: (t) => ({ text: fixed(t.entry_price * t.qty) }), sort: (t) => t.entry_price * t.qty },
  { key: "exit", header: "청산일", align: "center", cell: (t) => ({ text: t.exit_date }), sort: (t) => t.exit_date },
  { key: "days", header: "보유일", cell: (t) => ({ text: String(t.holding_days) }), sort: (t) => t.holding_days },
  { key: "sell_px", header: "매도가", cell: (t) => ({ text: fixed(t.exit_price) }), sort: (t) => t.exit_price },
  { key: "sell_amt", header: "매도금액", cell: (t) => ({ text: fixed(t.exit_price * t.qty) }), sort: (t) => t.exit_price * t.qty },
  { key: "pnl", header: "손익(원)", cell: (t) => ({ text: signedText(t.pnl), color: signColor(t.pnl) }), sort: (t) => t.pnl },
  { key: "ret", header: "수익률", cell: (t) => ({ text: signedText(t.ret_pct, 1, "%"), color: signColor(t.ret_pct) }), sort: (t) => t.ret_pct },
  { key: "cost", header: "비용(원)", cell: (t) => ({ text: fixed(t.cost) }), sort: (t) => t.cost },
  { key: "reason", header: "청산 사유", align: "left", cell: (t) => ({ text: t.reason_label, title: t.reason }), sort: (t) => t.reason_label },
];

export function TradesView({ trades, empty, filters, extra, onOpen }: {
  trades: Trade[]; empty: string; filters: boolean; extra?: React.ReactNode; onOpen?: () => void;
}) {
  const [search, setSearch] = useState("");
  const [reason, setReason] = useState("");
  const reasons = useMemo(() => {
    const seen = new Map<string, string>();
    for (const t of trades) seen.set(t.reason, t.reason_label);
    return [...seen.entries()].sort((a, b) => a[1].localeCompare(b[1]));
  }, [trades]);
  const shown = useMemo(() => {
    const q = search.trim().toLowerCase();
    return trades.filter((t) => (!q || t.ticker.toLowerCase().includes(q) || t.name.toLowerCase().includes(q))
      && (!reason || t.reason === reason));
  }, [trades, search, reason]);
  let line = trades.length ? tradeSummary(shown) : "";
  if (trades.length && shown.length !== trades.length) line = `필터 ${shown.length}/${trades.length}건 · ${line}`;
  return (
    <div className="trades-view">
      {filters ? (<>
        <div className="toolbar">
          <input className="search" placeholder="종목명 또는 티커 검색" value={search} onChange={(e) => setSearch(e.target.value)} />
          <select value={reason} onChange={(e) => setReason(e.target.value)}>
            <option value="">전체 사유</option>
            {reasons.map(([code, label]) => <option key={code} value={code}>{label}</option>)}
          </select>
          <span className="spacer" />
          {extra}
        </div>
        <div className="muted trades-line">{line}</div>
      </>) : (
        <div className="toolbar"><span className="muted trades-line">{line}</span><span className="spacer" />{extra}</div>
      )}
      <DataTable columns={COLUMNS} rows={shown} rowKey={(t, i) => `${t.ticker}-${t.exit_date}-${i}`}
                 initialSort={{ key: "exit", desc: true }} empty={empty} onActivate={onOpen && (() => onOpen())} />
    </div>
  );
}

export function TradesDialog({ title, trades, onClose }: { title: string; trades: Trade[]; onClose: () => void }) {
  return (
    <Modal title={title} onClose={onClose} className="trades-dialog" footer={<button onClick={onClose}>닫기</button>}>
      <TradesView trades={trades} filters empty="이 변형은 기간 중 청산한 매매가 없습니다" />
    </Modal>
  );
}
