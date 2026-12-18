// The 입출금 장부 window (ported from the desktop's ui/dialogs/cash_ledger.py CashLedgerDialog):
// the ledger newest first with the running 원금 / 출금 누계 / CMA 투입금, its totals, and add /
// edit / delete. Every write goes to the server's portfolio.db (roadmap 4-1: the one place written).
// A new entry carries a request_id (the server saves one id once): sent again after an answer that
// never came, it cannot be recorded twice.
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ApiError, call, errorText, LoginRequired, newRequestId, outcomeUnknown, send } from "../api";
import { createGate } from "../requests";
import { amountColor, amountInput, fmtAmount } from "../numbers";
import DataTable, { type Column } from "../ui/DataTable";
import KpiStrip from "../ui/KpiStrip";
import ConfirmDialog from "../ui/ConfirmDialog";
import Modal from "../ui/Modal";
import EntryDialog, { type EntryValues, type Kind } from "./EntryDialog";

interface LedgerRow {
  id: number; date: string; kind: string; kind_label: string; amount: number; signed: boolean;
  principal: number; withdrawal_total: number; cma_principal: number; name: string; memo: string; memo_text: string;
}
interface Ledger { rows: LedgerRow[]; totals: Record<string, number>; count: number; kinds: Kind[] }

const TOTALS: [string, string][][] = [
  [["principal", "원금"], ["withdrawal", "출금"], ["cma_principal", "CMA 투입금"]],
  [["deposits", "입금 합계"], ["withdrawals", "출금 합계"]],
  [["dividend", "배당"], ["interest", "예탁금 이자"], ["cma_interest", "CMA 이자"]],
];

/** A row as this window read it: the server changes or deletes it only while it still holds
 *  these (409 otherwise -- another window changed it first). */
function readOf(r: LedgerRow) {
  return { date: r.date, kind: r.kind, amount: r.amount, name: r.name ?? "", memo: r.memo ?? "" };
}

export default function LedgerDialog({ onClose, onLoginRequired }: {
  onClose: () => void; onLoginRequired: () => void;
}) {
  const [ledger, setLedger] = useState<Ledger | null>(null);
  const [message, setMessage] = useState("");
  const [selected, setSelected] = useState<Set<string | number>>(new Set());
  const [editing, setEditing] = useState<LedgerRow | "new" | null>(null);
  const [removing, setRemoving] = useState(false);
  const removingRef = useRef(false);    // set at once: a double click deletes once
  // The new entry whose save got no answer: the same values saved again reuse its id.
  const unanswered = useRef<{ fields: string; id: string } | null>(null);
  // Answers are taken in the order asked (a slow plain read must not cover the detailed one after it).
  const gate = useRef(createGate()).current;
  useEffect(() => () => gate.reset(), [gate]);

  const fail = useCallback((what: string, e: unknown) => {
    if (e instanceof LoginRequired) onLoginRequired(); else setMessage(`${what} (${errorText(e)})`);
  }, [onLoginRequired]);

  const load = useCallback(async (details: boolean) => {
    const ticket = gate.begin();
    try {
      const got = await call<Ledger>(`/api/ledger${details ? "?details=1" : ""}`);
      if (ticket.take()) setLedger(got);
      return true;
    } catch (e) {
      if (!ticket.live()) return false;
      if (e instanceof LoginRequired) { onLoginRequired(); return false; }
      if (ticket.take()) fail("장부를 읽지 못했습니다", e);
      return false;
    }
  }, [gate, fail, onLoginRequired]);

  // The rows at once, then again with the dividends' shares x per-share details (KIS, slower).
  useEffect(() => { void load(false).then((ok) => { if (ok) void load(true); }); }, [load]);

  const columns = useMemo((): Column<LedgerRow>[] => [
    { key: "date", header: "날짜", align: "center", cell: (r) => ({ text: r.date }) },
    { key: "kind", header: "종류", align: "center", cell: (r) => ({ text: r.kind_label }) },
    { key: "amount", header: "금액",
      cell: (r) => ({ text: fmtAmount(r.amount, r.signed), color: r.signed ? amountColor(r.amount) : undefined }) },
    { key: "principal", header: "원금", cell: (r) => ({ text: fmtAmount(r.principal) }) },
    { key: "withdrawal_total", header: "출금 누계", cell: (r) => ({ text: fmtAmount(r.withdrawal_total) }) },
    { key: "cma_principal", header: "CMA 투입금", cell: (r) => ({ text: fmtAmount(r.cma_principal) }) },
    { key: "memo", header: "메모", align: "left", cell: (r) => ({ text: r.memo_text }) },
  ], []);

  const select = (key: string | number, e: React.MouseEvent) => setSelected((prev) => {
    if (!(e.ctrlKey || e.metaKey)) return new Set([key]);
    const next = new Set(prev);
    if (next.has(key)) next.delete(key); else next.add(key);
    return next;
  });

  const save = async (values: EntryValues): Promise<string> => {
    try {
      if (editing === "new") {
        // One id per save intent: kept while the values stay the same, new when they change.
        const fields = JSON.stringify(values);
        if (unanswered.current?.fields !== fields) unanswered.current = { fields, id: newRequestId() };
        await send("/api/ledger", { ...values, request_id: unanswered.current.id });
        unanswered.current = null;
      } else if (editing) {
        await send(`/api/ledger/${editing.id}`, { ...values, read: readOf(editing) }, "PUT");
      }
    } catch (e) {
      if (e instanceof LoginRequired) { onLoginRequired(); return "로그인이 필요합니다"; }
      if (e instanceof ApiError && e.status === 409) {
        unanswered.current = null;
        await load(true);
        return editing === "new"
          ? "같은 요청이 다른 내용으로 이미 저장되었습니다. 장부를 다시 읽었으니 확인하세요"
          : "그사이 다른 곳에서 이 기록이 바뀌었거나 삭제되었습니다. 장부를 다시 읽었으니 확인 후 다시 수정하세요";
      }
      if (e instanceof ApiError && e.status === 422) return e.message;
      if (outcomeUnknown(e)) {
        // The save may have reached the server: the ledger as it is now, and the same id for a retry.
        await load(true);
        return `서버 응답을 받지 못했습니다 (${errorText(e)}). 이미 저장되었을 수 있으니 장부를 확인하세요`
          + (editing === "new" ? ". 같은 내용으로 다시 저장해도 한 번만 기록됩니다" : "");
      }
      return `기록을 저장하지 못했습니다 (${errorText(e)})`;
    }
    setMessage("");
    await load(true);
    return "";
  };

  // 삭제 asks in the app's window first (docs/ui.md 8.197): the rows as they were when it opened.
  const [confirmRows, setConfirmRows] = useState<LedgerRow[] | null>(null);
  const askRemove = () => {
    const rows = (ledger?.rows ?? []).filter((r) => selected.has(r.id));
    if (rows.length && !removingRef.current) setConfirmRows(rows);
  };
  const remove = async (rows: LedgerRow[]) => {
    setConfirmRows(null);
    if (removingRef.current || !rows.length) return;
    removingRef.current = true;
    setRemoving(true);
    try {
      try {
        await send("/api/ledger/delete", { ids: rows.map((r) => r.id), read: rows.map(readOf) });
      } catch (e) {
        if (e instanceof ApiError && e.status === 409) {
          setSelected(new Set());
          await load(true);
          setMessage("그사이 다른 곳에서 바뀌었거나 삭제된 기록이 있어 삭제하지 않았습니다. 다시 확인하세요");
          return;
        }
        fail("기록을 삭제하지 못했습니다", e);
        if (outcomeUnknown(e)) await load(true);
        return;
      }
      setSelected(new Set());
      setMessage("");
      await load(true);
    } finally {
      removingRef.current = false;
      setRemoving(false);
    }
  };
  // Not while a delete is under way (its answer would land in a window already gone).
  const close = () => { if (!removingRef.current) onClose(); };

  const one = selected.size === 1 ? ledger?.rows.find((r) => selected.has(r.id)) : undefined;
  return (
    <Modal title="입출금 장부" onClose={close} className="ledger-dialog" footer={<>
      <span className="lead">{message ? <span className="page-error">{message}</span> : `기록 ${ledger?.count ?? "-"}건 · 더블클릭: 수정 · Ctrl+클릭: 여러 줄 선택`}</span>
      <button disabled={!one} onClick={() => one && setEditing(one)}>수정</button>
      <button className="danger" disabled={!selected.size || removing} onClick={askRemove}>삭제</button>
      <button className="primary" onClick={() => setEditing("new")}>입출금 추가</button>
      <button disabled={removing} onClick={close}>닫기</button>
    </>}>
      <KpiStrip groups={TOTALS.map((group) => group.map(([key, caption]) => ({
        key, caption, value: fmtAmount(ledger?.totals[key]),
      })))} cellWidth={112} />
      <DataTable columns={columns} rows={ledger?.rows ?? []} rowKey={(r) => r.id} sortable={false}
                 selected={selected} onSelect={select} onActivate={setEditing}
                 empty={ledger ? "기록이 없습니다. 입출금 추가로 채웁니다." : "불러오는 중..."} />
      {editing && ledger && (
        <EntryDialog title={editing === "new" ? "입출금 추가" : "입출금 수정"} kinds={ledger.kinds}
                     initial={editing === "new" ? undefined : {
                       date: editing.date, kind: editing.kind, amount: amountInput(editing.amount),
                       name: editing.name, memo: editing.memo,
                     }}
                     onSave={save}
                     // A window closed ends the intent: an equal entry added later is a new one.
                     onClose={() => { unanswered.current = null; setEditing(null); }} />
      )}
      {confirmRows && (
        <ConfirmDialog title="기록 삭제" action="삭제" danger onCancel={() => setConfirmRows(null)}
                       onConfirm={() => void remove(confirmRows)}>
          <div>선택한 기록 {confirmRows.length}건을 삭제합니다. 되돌릴 수 없습니다.</div>
        </ConfirmDialog>
      )}
    </Modal>
  );
}
