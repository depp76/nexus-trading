// "매매전략..." (ported from the desktop's ui/dialogs/trend_conditions.py TrendConditionsDialog over
// variant_picker.py VariantPickerDialog): the rules by group with a tick each and the
// highlighted rule's description beside them, then the run conditions. The descriptions
// quote the conditions' numbers, so they are asked again when those change. 취소 keeps the
// tab's conditions; 적용 replaces them.
import { useEffect, useMemo, useState } from "react";
import { call, LoginRequired } from "../api";
import Modal from "../ui/Modal";
import { orderedRules, type Conditions, type Meta, type Variant } from "./model";

function clamp(v: number, [lo, hi]: [number, number]): number {
  return Number.isFinite(v) ? Math.min(hi, Math.max(lo, v)) : lo;
}

export default function ConditionsDialog({ meta, value, onApply, onClose, onLoginRequired }: {
  meta: Meta; value: Conditions; onApply: (c: Conditions) => void; onClose: () => void; onLoginRequired: () => void;
}) {
  const [c, setC] = useState<Conditions>(value);
  const [variants, setVariants] = useState<Variant[]>(meta.variants);
  const order = useMemo(() => meta.variants.map((v) => v.id), [meta]);
  const [current, setCurrent] = useState<string>(value.variant_ids[0] ?? order[0]);
  const chosen = new Set(c.variant_ids);

  // The descriptions at the conditions being edited (a moment after the last change). A change or
  // the window closing cancels the wait and the request under way.
  useEffect(() => {
    const abort = new AbortController();
    const timer = window.setTimeout(() => {
      const q = new URLSearchParams({
        universe_size: String(clamp(c.universe_size, meta.ranges.universe_size)),
        min_liquidity_eok: String(clamp(c.min_liquidity_eok, meta.ranges.min_liquidity_eok)),
        max_positions: String(clamp(c.max_positions, meta.ranges.max_positions)),
        check_weekday: String(c.check_weekday),
      });
      call<Meta>(`/api/strategy/meta?${q}`, { signal: abort.signal }).then((m) => {
        if (!abort.signal.aborted) setVariants(m.variants);
      }).catch((e) => {
        if (!abort.signal.aborted && e instanceof LoginRequired) onLoginRequired();
      });
    }, 300);
    return () => { window.clearTimeout(timer); abort.abort(); };
  }, [c.universe_size, c.min_liquidity_eok, c.max_positions, c.check_weekday, meta, onLoginRequired]);

  const groups = useMemo(() => {
    const out: [string, Variant[]][] = [];
    for (const v of variants) {
      const last = out[out.length - 1];
      if (last && last[0] === v.group) last[1].push(v);
      else out.push([v.group, [v]]);
    }
    return out;
  }, [variants]);
  const shown = variants.find((v) => v.id === current);

  const tick = (id: string, on: boolean) =>
    setC((x) => ({ ...x, variant_ids: orderedRules(on ? [...x.variant_ids, id] : x.variant_ids.filter((v) => v !== id), order) }));
  const num = (key: "universe_size" | "min_liquidity_eok" | "max_positions") => (e: React.ChangeEvent<HTMLInputElement>) =>
    setC((x) => ({ ...x, [key]: Number(e.target.value) }));
  const apply = () => {
    const r = meta.ranges;
    onApply({
      ...c, universe_size: Math.round(clamp(c.universe_size, r.universe_size)),
      min_liquidity_eok: Math.round(clamp(c.min_liquidity_eok, r.min_liquidity_eok)),
      max_positions: Math.round(clamp(c.max_positions, r.max_positions)),
      target_sharpe: Math.round(clamp(c.target_sharpe, r.target_sharpe) * 10) / 10,
    });
  };

  const field = (name: string, input: React.ReactNode, title?: string) => (
    <label className="cond-field" title={title}><span className="cond-name">{name}</span>{input}</label>
  );
  return (
    <Modal title="매매전략 — 추세추종" onClose={onClose} className="conditions-dialog" footer={<>
      <button onClick={onClose}>취소</button>
      <button className="primary" onClick={apply}>적용</button>
    </>}>
      <div className="cond-bulk">
        <button onClick={() => setC((x) => ({ ...x, variant_ids: [...order] }))}>전체 선택</button>
        <button onClick={() => setC((x) => ({ ...x, variant_ids: [] }))}>전체 해제</button>
      </div>
      <div className="cond-picker">
        <div className="cond-list">
          {groups.map(([group, items]) => (
            <div key={group}>
              <div className="cond-group">{group}</div>
              {items.map((v) => (
                <div key={v.id} className={v.id === current ? "cond-item on" : "cond-item"} onClick={() => setCurrent(v.id)}>
                  <input type="checkbox" checked={chosen.has(v.id)} onChange={(e) => tick(v.id, e.target.checked)}
                         onClick={(e) => e.stopPropagation()} />
                  <span className="cond-id">{v.id}</span> {v.title}
                </div>
              ))}
            </div>
          ))}
        </div>
        <div className="cond-detail">
          {shown && (<>
            <h3>{shown.id} — {shown.title}</h3>
            <p className="sub">{shown.summary}</p>
            {shown.sections.map((s) => (
              <div key={s.heading}>
                <p className="muted"><b>{s.heading}</b></p>
                <ul>{s.lines.map((line, i) => <li key={i}>{line}</li>)}</ul>
              </div>
            ))}
          </>)}
        </div>
      </div>
      <div className="muted">{order.length}개 중 {c.variant_ids.length}개 선택</div>
      <div className="cond-grid">
        {field("시가총액 상위", <span className="cond-input"><input type="number" step={10} min={meta.ranges.universe_size[0]}
          max={meta.ranges.universe_size[1]} value={c.universe_size} onChange={num("universe_size")} /> 개</span>,
          "선택한 시장 전체에서 시가총액(원화 환산) 상위 N개 종목")}
        {field("20일 평균 거래대금 하한", <span className="cond-input"><input type="number" step={10}
          min={meta.ranges.min_liquidity_eok[0]} max={meta.ranges.min_liquidity_eok[1]} value={c.min_liquidity_eok}
          onChange={num("min_liquidity_eok")} /> 억 원</span>, "20일 평균 거래대금 하한")}
        {field("최대 보유 종목 수", <span className="cond-input"><input type="number" step={1} min={meta.ranges.max_positions[0]}
          max={meta.ranges.max_positions[1]} value={c.max_positions} onChange={num("max_positions")} /> 종목</span>)}
        {field("주간 점검 요일", <select value={c.check_weekday} onChange={(e) => setC((x) => ({ ...x, check_weekday: Number(e.target.value) }))}>
          {meta.weekdays.map((d, i) => <option key={d} value={i}>{d}</option>)}
        </select>, "주간 신호 점검 요일")}
        {field("거래비용", <select value={c.cost_choice} onChange={(e) => setC((x) => ({ ...x, cost_choice: Number(e.target.value) }))}>
          {meta.cost_choices.map((d, i) => <option key={d} value={i}>{d}</option>)}
        </select>, "비용 민감도(trend_following.md 4-1): 0·1·2배 함께 또는 1배만")}
        {field("평가 기준 · 목표 Sharpe", <span className="cond-input"><input type="number" step={0.1}
          min={meta.ranges.target_sharpe[0]} max={meta.ranges.target_sharpe[1]} value={c.target_sharpe}
          onChange={(e) => setC((x) => ({ ...x, target_sharpe: Number(e.target.value) }))} /></span>,
          `결과를 판정할 Sharpe 목표(기본 1.0). MDD 목표는 ${meta.target_mdd * 100}% 고정.`)}
      </div>
      <div className="muted">여러 시장을 고르면 원화 시가총액 합산 순위에서 상위 N개를 고릅니다.</div>
    </Modal>
  );
}
