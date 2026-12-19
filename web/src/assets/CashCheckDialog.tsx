// The 입출금 확인 window (ported from the desktop's ui/dialogs/cash_check.py CashCheckDialog): the rows a KIS cash
// check proposes (the ledger does not explain these balances yet). The ticked rows are
// recorded; a row can be edited first. The server checks again that each is still proposed.
import { useEffect, useRef, useState } from "react";
import { ApiError, call, errorText, LoginRequired, outcomeUnknown, send } from "../api";
import { amountInput } from "../numbers";
import Modal from "../ui/Modal";
import EntryDialog, { type EntryValues, type Kind } from "./EntryDialog";

// `memo` is the row as it will be saved; `memo_text` its wording on the screen (storage rule
// 2026-12-18: saved in one language, translated only when shown).
interface PendingRow {
  date: string; kind: string; kind_label: string; amount: number; name?: string; memo?: string; memo_text?: string;
}
interface Pending { rows: PendingRow[]; summary: string; token: string; kinds: Kind[] }

export default function CashCheckDialog({ onClose, onLoginRequired, onRecorded }: {
  onClose: () => void; onLoginRequired: () => void; onRecorded: (text: string) => void;
}) {
  const [pending, setPending] = useState<Pending | null>(null);
  const [checked, setChecked] = useState<boolean[]>([]);
  const [edits, setEdits] = useState<Record<number, EntryValues>>({});
  const [editing, setEditing] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);        // set at once: a record under way keeps the window (its answer lands here)

  const load = async () => {
    try {
      const got = await call<Pending>("/api/cash-check");
      setPending(got);
      setChecked(got.rows.map(() => true));
      setEdits({});
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired(); else setError(errorText(e));
    }
  };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { void load(); }, []);

  const shown = (i: number): EntryValues => edits[i] ?? {
    date: pending!.rows[i].date, kind: pending!.rows[i].kind, amount: amountInput(pending!.rows[i].amount),
    name: pending!.rows[i].name ?? "", memo: pending!.rows[i].memo ?? "",
  };
  const kinds = pending?.kinds ?? [];
  const label = (key: string) => kinds.find((k) => k.key === key)?.label ?? key;

  const record = async () => {
    if (!pending || busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      const out = await send<{ saved: number; dropped: number; recheck?: boolean }>("/api/cash-check/record", {
        token: pending.token,
        picks: pending.rows.map((_r, i) => ({ checked: checked[i], values: edits[i] ?? null })),
      });
      onRecorded(`입출금 ${out.saved}건 기록${out.dropped ? ` · ${out.dropped}건은 장부에 이미 있어 제외` : ""}`
        + (out.recheck ? " · 남은 항목을 확인하지 못했습니다. KIS 잔고 확인을 다시 실행하세요" : ""));
      busyRef.current = false;
      onClose();
    } catch (e) {
      if (e instanceof LoginRequired) onLoginRequired();
      else if (e instanceof ApiError && e.status === 409) { setError("목록이 바뀌었습니다. 다시 확인하세요."); await load(); }
      else {
        setError(errorText(e));
        // The record may have been saved without its answer: the list is read again (as LedgerDialog does).
        if (outcomeUnknown(e)) await load();
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };
  // Not while a record is under way (as LedgerDialog's close).
  const close = () => { if (!busyRef.current) onClose(); };

  return (
    <Modal title="입출금 확인" onClose={close} className="cash-check-dialog" footer={<>
      <span className="lead">{error && <span className="page-error">{error}</span>}</span>
      <button disabled={busy} onClick={close}>나중에</button>
      <button className="primary" disabled={busy || !checked.some(Boolean)} onClick={() => void record()}>기록</button>
    </>}>
      <div className="pre-line faint">{pending?.summary}</div>
      <div className="data-table-wrap">
        <table className="data-table">
          <thead><tr><th /><th>날짜</th><th>종류</th><th>금액</th><th>종목</th><th>메모</th></tr></thead>
          <tbody>
            {pending?.rows.map((_row, i) => {
              const v = shown(i);
              return (
                <tr key={i} onDoubleClick={() => setEditing(i)}>
                  <td style={{ textAlign: "center" }}>
                    <input type="checkbox" checked={checked[i] ?? false}
                           onChange={(e) => setChecked((c) => c.map((x, j) => (j === i ? e.target.checked : x)))} />
                  </td>
                  <td style={{ textAlign: "center" }}>{v.date}</td>
                  <td style={{ textAlign: "center" }}>{label(v.kind)}</td>
                  <td style={{ textAlign: "right" }}>{v.amount}</td>
                  <td style={{ textAlign: "center" }}>{v.name}</td>
                  <td style={{ textAlign: "left" }}>{edits[i] ? v.memo : (pending!.rows[i].memo_text ?? v.memo)}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        {pending && !pending.rows.length && <div className="data-table-empty">확인할 입출금이 없습니다</div>}
      </div>
      <div className="form-hint">체크한 줄만 기록합니다. 더블클릭하면 고칠 수 있습니다.</div>
      {editing !== null && pending && (
        <EntryDialog title="입출금 확인: 수정" kinds={kinds} initial={shown(editing)}
                     onSave={async (values) => { setEdits((e) => ({ ...e, [editing]: values })); return ""; }}
                     onClose={() => setEditing(null)} />
      )}
    </Modal>
  );
}
