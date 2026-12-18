// The entry window (ported from the desktop's ui/dialogs/cash_flow.py CashFlowDialog): date,
// kind, amount, stock, memo. The server checks the entry with the dialog's own rules
// (services/assets.py check_cash_flow) and its refusal is shown under the fields. While a save
// is under way the window cannot be closed or saved again.
import { useRef, useState } from "react";
import { errorText } from "../api";
import { todayKst } from "../time";
import Modal from "../ui/Modal";

export interface Kind { key: string; label: string; move: boolean }
export interface EntryValues { date: string; kind: string; amount: string; name: string; memo: string }

/** Today as the server counts it (Seoul), "YYYY-MM-DD": the date fields' default and limit. */
export function todayIso(): string {
  return todayKst();
}

export default function EntryDialog({ title, kinds, initial, onSave, onClose }: {
  title: string; kinds: Kind[]; initial?: Partial<EntryValues>;
  /** Resolves "" when saved, else why not. */
  onSave: (values: EntryValues) => Promise<string>;
  onClose: () => void;
}) {
  const [values, setValues] = useState<EntryValues>({
    date: initial?.date ?? todayIso(), kind: initial?.kind ?? kinds[0]?.key ?? "deposit",
    amount: initial?.amount ?? "", name: initial?.name ?? "", memo: initial?.memo ?? "",
  });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);        // set at once: a fast second Enter sees it before a re-render
  const set = (key: keyof EntryValues) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setValues((v) => ({ ...v, [key]: e.target.value }));
  const save = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    let why: string;
    try {
      why = await onSave(values);
    } catch (err) {
      why = `기록을 저장하지 못했습니다 (${errorText(err)})`;
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
    if (why) setError(why); else onClose();
  };
  const close = () => { if (!busyRef.current) onClose(); };
  return (
    <Modal title={title} onClose={close} className="entry-dialog">
      <form onSubmit={save} className="dialog-body">
        <div className="form-grid">
          <label>날짜</label>
          <input type="date" value={values.date} max={todayIso()} onChange={set("date")} required />
          <label>종류</label>
          <select value={values.kind} onChange={set("kind")}>
            {kinds.map((k) => <option key={k.key} value={k.key}>{k.label}</option>)}
          </select>
          <label>금액</label>
          <input autoFocus placeholder="금액 (원)" value={values.amount} onChange={set("amount")} inputMode="decimal" />
          <label>종목</label>
          <input placeholder="배당이면 종목명" value={values.name} onChange={set("name")} />
          <label>메모</label>
          <input value={values.memo} onChange={set("memo")} />
        </div>
        <div className={error ? "form-hint error" : "form-hint"}>
          {error || "수익(배당·이자·기타)은 세금처럼 빠진 돈이면 음수로 입력합니다."}
        </div>
        <div className="dialog-foot">
          <button type="button" disabled={busy} onClick={close}>취소</button>
          <button type="submit" className="primary" disabled={busy}>{busy ? "저장 중..." : "저장"}</button>
        </div>
      </form>
    </Modal>
  );
}
