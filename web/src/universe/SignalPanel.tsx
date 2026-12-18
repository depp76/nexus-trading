// The 전략 신호 panel (ported from the desktop's ui/filter_popups.py SignalPanel, docs/ui.md 8.95), a pop-up under its
// button with two parts:
//   전략 -- the strategy variants as radios after "선택 안 함"; picking one pins its Top / Bottom
//           lists to the top of the table (the run happens on the server);
//   조건 -- the added range conditions as check boxes, each with the rows it alone would show;
//           the ticked ones filter the table (AND). "추가" opens the conditions dialog.
import { useEffect, useRef } from "react";
import type { Ranges } from "../api";
import { describeRanges, RANGE_FIELDS } from "./filters";

export default function SignalPanel({ variants, current, busy, on, off, counts, onPick, onConditions, onAdd, onClose }: {
  variants: { id: string; title: string }[];
  current: string | null;
  busy: boolean;
  on: Ranges;
  off: Ranges;
  counts: Record<string, number>;
  onPick: (vid: string | null) => void;
  onConditions: (on: Ranges, off: Ranges) => void;
  onAdd: () => void;
  onClose: () => void;
}) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const away = (e: MouseEvent) => {
      const t = e.target as HTMLElement;
      if (box.current && !box.current.contains(t) && !t.closest(".signal-btn")) onClose();
    };
    const esc = (e: KeyboardEvent) => { if (e.key === "Escape") onClose(); };
    window.addEventListener("mousedown", away);
    window.addEventListener("keydown", esc);
    return () => { window.removeEventListener("mousedown", away); window.removeEventListener("keydown", esc); };
  }, [onClose]);

  const toggle = (key: string, checked: boolean) => {
    const nextOn = { ...on }, nextOff = { ...off };
    const bounds = on[key] ?? off[key];
    delete nextOn[key];
    delete nextOff[key];
    (checked ? nextOn : nextOff)[key] = bounds;
    onConditions(nextOn, nextOff);
  };
  const remove = (key: string) => {
    const nextOn = { ...on }, nextOff = { ...off };
    delete nextOn[key];
    delete nextOff[key];
    onConditions(nextOn, nextOff);
  };
  const keys = RANGE_FIELDS.map((f) => f.key).filter((k) => on[k] || off[k]);
  return (
    <div className="signal-panel" ref={box}>
      <div className="sp-head"><b>전략</b></div>
      <div className="sp-cap">하나만 선택 · 매수 후보와 매도·회피 신호를 최대 10개씩 표 맨 위에 고정 (KOSPI/KOSDAQ)</div>
      {[{ id: null as string | null, title: "선택 안 함" }, ...variants].map((v) => (
        <label key={v.id ?? "none"} className="sp-radio">
          <input type="radio" name="signal-variant" checked={current === v.id} disabled={busy}
                 onChange={() => onPick(v.id)} />
          {v.id ? `${v.id}  ${v.title}` : v.title}
        </label>
      ))}
      <div className="sp-rule" />
      <div className="sp-head">
        <b>조건</b>
        <span className="spacer" />
        <button className="primary sp-add" title="조건 추가: 범위 조건 입력 창을 엽니다" onClick={onAdd}>추가</button>
      </div>
      <div className="sp-cap">켠 조건을 모두 만족하는 종목만 표시 (괄호: 그 조건 하나만 켰을 때)</div>
      {keys.length === 0 && <div className="sp-cap muted">추가한 조건이 없습니다. '추가'로 조건을 넣으세요.</div>}
      {keys.map((k) => (
        <div key={k} className="sp-cond">
          <label className="sp-radio">
            <input type="checkbox" checked={k in on} onChange={(e) => toggle(k, e.target.checked)} />
            {describeRanges({ [k]: (on[k] ?? off[k])! })}{k in counts ? `  (${counts[k]})` : ""}
          </label>
          <span className="spacer" />
          <button className="sp-remove" title="이 조건 지우기" onClick={() => remove(k)}>×</button>
        </div>
      ))}
    </div>
  );
}
