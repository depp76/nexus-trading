// 종목 추가 (src/ui/dialogs/add_ticker.py AddTickerDialog): a market and a code; the server
// fetches the stock, adds its row to the Universe and saves it (custom_settings.json added).
import { useState } from "react";
import { api, LoginRequired } from "../api";
import Modal from "../ui/Modal";

const MARKETS: [string, string][] = [["KOSPI", "KOSPI"], ["KOSDAQ", "KOSDAQ"], ["US", "미국"]];

export default function AddTickerDialog({ market: initial, onClose, onAdded, onLoginRequired }: {
  market: string;
  onClose: () => void;
  onAdded: (market: string, text: string) => void;
  onLoginRequired: () => void;
}) {
  const [market, setMarket] = useState(initial);
  const [ticker, setTicker] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (e?: React.FormEvent) => {
    e?.preventDefault();
    const code = ticker.trim().toUpperCase();
    if (!code || busy) return;
    setBusy(true);
    setError("");
    try {
      const got = await api.addTicker(market, code);
      onAdded(market, `'${got.name}' (${got.ticker})을(를) 추가했습니다.`);
    } catch (err) {
      if (err instanceof LoginRequired) { onLoginRequired(); return; }
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  };
  return (
    <Modal title="종목 추가" onClose={onClose} footer={<>
      <button onClick={onClose}>취소</button>
      <button className="primary" disabled={busy || !ticker.trim()} onClick={() => void submit()}>
        {busy ? "받는 중..." : "추가"}
      </button>
    </>}>
      <form className="form-grid" onSubmit={submit}>
        <label>추가할 시장</label>
        <select value={market} onChange={(e) => setMarket(e.target.value)} title="추가할 종목의 시장(툴바의 시장 필터와 별개)">
          {MARKETS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
        </select>
        <label>종목코드</label>
        <input autoFocus value={ticker} onChange={(e) => setTicker(e.target.value)}
               placeholder={market === "US" ? "티커 예: AAPL" : "코드 예: 005930"} />
      </form>
      <div className="muted">유니버스에 없는 종목을 표에 추가합니다.</div>
      {error && <div className="page-error">{error}</div>}
    </Modal>
  );
}
