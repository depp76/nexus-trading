// AI 종목 리포트 (ported from the desktop's ui/dialogs/stock_report.py): Gemini's report on one Universe row, asked
// from the server (gemini_helper.stock_report_summary). Escaped text; **bold** drawn bold.
import { Fragment, useEffect, useState } from "react";
import { api, errorText, LoginRequired, type Row } from "../api";
import Modal from "../ui/Modal";

function line(text: string, key: number) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return (
    <Fragment key={key}>
      {parts.map((p, i) => (i % 2 ? <b key={i}>{p}</b> : <Fragment key={i}>{p}</Fragment>))}
      <br />
    </Fragment>
  );
}

export default function StockReport({ row, onClose, onLoginRequired }: {
  row: Row; onClose: () => void; onLoginRequired: () => void;
}) {
  const [text, setText] = useState<string | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.stockReport(row.ticker).then(
      (got) => { if (live) setText(got.text); },
      (e) => {
        if (!live) return;
        if (e instanceof LoginRequired) { onLoginRequired(); return; }
        setError(errorText(e));
      });
    return () => { live = false; };
  }, [row.ticker, onLoginRequired]);
  const name = row.name || row.ticker;
  return (
    <Modal title={`AI 종목 리포트 — ${name} (${row.ticker})`} className="report-dialog" onClose={onClose}
           footer={<><span className="lead">※ 이 분석은 참고용이며 투자 권유가 아닙니다.</span><button onClick={onClose}>닫기</button></>}>
      <div className="report-title">{name} ({row.ticker})</div>
      <div className="report-body">
        {error ? <span className="page-error">AI 종목 리포트 생성 실패: {error}</span>
          : text === null ? <span className="muted">{name} ({row.ticker}) AI 리포트 생성 중...</span>
          : text.split("\n").map(line)}
      </div>
    </Modal>
  );
}
