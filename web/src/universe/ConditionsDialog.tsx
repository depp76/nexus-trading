// 조건 추가 (ported from the desktop's ui/dialogs/signal_conditions.py SignalConditionsDialog): the min / max grid of
// every range-filterable column; each filled row is one condition. Opened with the conditions
// already added, so it also edits and removes them (empty a row to remove it).
import { useState } from "react";
import type { Bounds, Ranges } from "../api";
import Modal from "../ui/Modal";
import { cleanBounds, formatBound, parseBound, RANGE_FIELDS } from "./filters";

export default function ConditionsDialog({ conditions, onClose, onSave }: {
  conditions: Ranges; onClose: () => void; onSave: (conditions: Ranges) => void;
}) {
  const [text, setText] = useState<Record<string, [string, string]>>(() => Object.fromEntries(
    RANGE_FIELDS.filter((f) => !f.choices).map((f) => {
      const [lo, hi] = conditions[f.key] ?? [null, null];
      return [f.key, [formatBound(lo), formatBound(hi)]];
    })));
  const [choice, setChoice] = useState<Record<string, number | null>>(() => Object.fromEntries(
    RANGE_FIELDS.filter((f) => f.choices).map((f) => [f.key, conditions[f.key]?.[0] ?? null])));

  const parsed: Record<string, Bounds> = {};
  const bad = new Set<string>();
  for (const [key, [lo, hi]] of Object.entries(text)) {
    const a = parseBound(lo), b = parseBound(hi);
    if (Number.isNaN(a)) bad.add(`${key}:0`);
    if (Number.isNaN(b)) bad.add(`${key}:1`);
    parsed[key] = [Number.isNaN(a) ? null : a, Number.isNaN(b) ? null : b];
  }
  for (const [key, v] of Object.entries(choice)) if (v !== null) parsed[key] = [v, null];

  const save = () => { if (!bad.size) onSave(cleanBounds(parsed)); };
  const field = (key: string, i: 0 | 1) => (
    <input className={`num-input${bad.has(`${key}:${i}`) ? " invalid" : ""}`} placeholder={i ? "최대" : "최소"}
      value={text[key][i]} title={bad.has(`${key}:${i}`) ? "숫자를 입력하세요" : undefined}
      onChange={(e) => setText((cur) => {
        const next: [string, string] = [...cur[key]];
        next[i] = e.target.value;
        return { ...cur, [key]: next };
      })}
      onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
  );
  return (
    <Modal title="조건 추가" onClose={onClose} footer={<>
      <button onClick={onClose}>취소</button>
      <button className="primary" disabled={bad.size > 0} onClick={save}>저장</button>
    </>}>
      <div className="muted">값을 넣은 행이 조건으로 추가됩니다. 빈 칸은 제한 없음, 두 칸을 모두 비우면 삭제.</div>
      <div className="cond-grid">
        {RANGE_FIELDS.map((f) => f.choices ? (
          <div className="cond-row" key={f.key}>
            <span>{f.label}</span>
            <select className="cond-choice" value={choice[f.key] ?? ""}
              onChange={(e) => setChoice((cur) => ({ ...cur, [f.key]: e.target.value === "" ? null : Number(e.target.value) }))}>
              <option value="">사용 안 함</option>
              {f.choices.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
            </select>
          </div>
        ) : (
          <div className="cond-row" key={f.key}>
            <span>{f.label}</span>
            {field(f.key, 0)}<span>–</span>{field(f.key, 1)}
            <span className="faint">{f.unit}</span>
          </div>
        ))}
      </div>
    </Modal>
  );
}
