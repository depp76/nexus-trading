"""services/strategy.py — the Strategy tab's work without Qt (roadmap 4-1 step 3).

What `TrendFollowingResearchThread` and the Trend Following screen did that is not
drawing, shared by the desktop and the web server (server/strategy_state.py):

- `TrendConditions`, the rules and run conditions of "매매전략..." (was in
  ui/dialogs/trend_conditions.py; that module re-exports it), `build_request` and
  `validation_errors` -- the form's request and its checks;
- `run_research_job`: the dataset load and the research matrix of one run. A run
  past DEV_END is the hold-out (trend_following.md 6-5, 9-23): `load_dataset`
  writes the ledger line itself before its first fetch, with `holdout_record`'s
  fields, whichever screen started it;
- `result_view` / `run_detail` / `report_markdown`: a finished ResearchResult as
  plain values for the web page and as the saved markdown;
- the labels the screens show for a run, a benchmark and an exit reason.

The targets (criterion H: Sharpe >= the form's target, |MDD| <= 15 %) live here too;
ui/strategy_widgets.py imports them.

The language switch re-imports `ui` and `threads`, not this module: every label is
made by a function call, never a module-level tr() constant (as portfolio/).
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import math
from dataclasses import dataclass

from i18n import tr
from strategy.common.prices import ResearchCancelled
from strategy.trend_following import (
    COST_MULTIPLIERS, DEV_END, MARKETS, SPEC_VERSION, VARIANTS, ResearchRequest, ResearchResult, StrategyParams,
    describe_variant, load_dataset, run_research,
)
from strategy.trend_following.metrics import monthly_returns, yearly_returns
from strategy.trend_following.research import SUMMARY_COLUMNS

__all__ = ["ResearchCancelled"]

# ---------------------------------------------------------------------------
# Targets (the user's performance bar, Nexus README "H")
# ---------------------------------------------------------------------------
DEFAULT_TARGET_SHARPE = 1.0
TARGET_SHARPE_RANGE = (0.1, 3.0)
TARGET_MDD = 0.15
DEV_START = _dt.date(2021, 1, 1)      # the development window's default start (spec 6-5)

# The ranges of the conditions' inputs (TrendConditionsDialog's spin boxes).
UNIVERSE_RANGE = (20, 300)
LIQUIDITY_RANGE = (0, 5000)
POSITIONS_RANGE = (3, 12)


def cancelled_message() -> str:
    return tr("취소됨", "Cancelled")


def weekdays() -> list[str]:
    return [tr("월요일", "Monday"), tr("화요일", "Tuesday"), tr("수요일", "Wednesday"),
            tr("목요일", "Thursday"), tr("금요일", "Friday")]


def cost_choices() -> list[tuple[str, tuple[float, ...]]]:
    """The 거래비용 choices: (label, cost multipliers); TrendConditions.cost_choice indexes it."""
    return [(tr("0·1·2배 비교", "0x / 1x / 2x"), COST_MULTIPLIERS), (tr("1배만", "1x only"), (1.0,))]


@dataclass(frozen=True)
class TrendConditions:
    """Everything a Trend Following run takes besides markets and the window."""
    variant_ids: tuple[str, ...] = ()
    universe_size: int = StrategyParams.universe_size
    min_liquidity_eok: int = int(StrategyParams.min_avg_trading_value / 1e8)
    max_positions: int = StrategyParams.max_positions
    check_weekday: int = StrategyParams.check_weekday
    cost_choice: int = 0                  # index into cost_choices()
    target_sharpe: float = DEFAULT_TARGET_SHARPE

    def __post_init__(self):
        # VARIANTS order, unknown ids dropped: the request and the summary
        # never depend on the order the boxes were ticked.
        ids = set(self.variant_ids)
        object.__setattr__(self, "variant_ids", tuple(v for v in VARIANTS if v in ids))

    def params(self) -> StrategyParams:
        return StrategyParams(universe_size=int(self.universe_size),
                              min_avg_trading_value=float(self.min_liquidity_eok) * 1e8,
                              max_positions=int(self.max_positions),
                              check_weekday=int(self.check_weekday))

    def cost_multipliers(self) -> tuple[float, ...]:
        return tuple(cost_choices()[self.cost_choice][1])

    def cost_label(self) -> str:
        return cost_choices()[self.cost_choice][0]

    @classmethod
    def from_dict(cls, values: dict) -> TrendConditions:
        """A browser's conditions, checked: ValueError names the field out of range."""
        def whole(key, lo, hi):
            raw = values.get(key, getattr(cls, key))
            try:
                v = int(raw)
            except (TypeError, ValueError):
                raise ValueError(f"{key}: {raw!r}") from None
            if not lo <= v <= hi:
                raise ValueError(f"{key}: {v} not in {lo}..{hi}")
            return v
        ids = values.get("variant_ids") or ()
        # A list (or tuple) of strings: a number here raised TypeError -> 500 (Fable review 2026-12-18).
        if not isinstance(ids, (list, tuple)) or not all(isinstance(v, str) for v in ids):
            raise ValueError("variant_ids: a list of ids")
        unknown = [v for v in ids if v not in VARIANTS]
        if unknown:
            raise ValueError(f"variant_ids: unknown {', '.join(unknown)}")
        try:
            target = round(float(values.get("target_sharpe", DEFAULT_TARGET_SHARPE)), 1)
        except (TypeError, ValueError):
            raise ValueError("target_sharpe") from None
        if not (math.isfinite(target) and TARGET_SHARPE_RANGE[0] <= target <= TARGET_SHARPE_RANGE[1]):
            raise ValueError(f"target_sharpe: {target} not in {TARGET_SHARPE_RANGE[0]}..{TARGET_SHARPE_RANGE[1]}")
        return cls(variant_ids=tuple(ids), universe_size=whole("universe_size", *UNIVERSE_RANGE),
                   min_liquidity_eok=whole("min_liquidity_eok", *LIQUIDITY_RANGE),
                   max_positions=whole("max_positions", *POSITIONS_RANGE),
                   check_weekday=whole("check_weekday", 0, 4),
                   cost_choice=whole("cost_choice", 0, len(cost_choices()) - 1), target_sharpe=target)


# ---------------------------------------------------------------------------
# The request
# ---------------------------------------------------------------------------
def date_error() -> str:
    return tr("시작일이 종료일보다 앞이어야 합니다", "Start must be before End")


def rules_required() -> str:
    return tr("매매전략에서 규칙을 1개 이상 선택하세요", "Select at least one rule in Trading Strategy")


def validation_errors(conditions: TrendConditions, start: _dt.date, end: _dt.date) -> dict[str, str]:
    """What keeps the form from running, by field ('period', 'rules')."""
    errors = {}
    if start >= end:
        errors["period"] = date_error()
    if not conditions.variant_ids:
        errors["rules"] = rules_required()
    return errors


def normalize_markets(markets) -> tuple[str, ...]:
    """The chosen markets in MARKETS order; ValueError for none or an unknown one."""
    chosen = set(markets or ())
    unknown = chosen - set(MARKETS)
    if unknown:
        raise ValueError(f"markets: unknown {', '.join(sorted(unknown))}")
    if not chosen:
        raise ValueError("markets: at least one")
    return tuple(m for m in MARKETS if m in chosen)


def build_request(conditions: TrendConditions, markets, start: _dt.date, end: _dt.date) -> ResearchRequest:
    """The research request of the form (TrendFollowingTab.build_request): flows only when
    a chosen rule needs them (A3-A5), no event study, the hold-out allowed exactly when
    the end is past DEV_END."""
    return ResearchRequest(
        start=start, end=end, params=conditions.params(), variant_ids=conditions.variant_ids,
        cost_multipliers=conditions.cost_multipliers(),
        include_flows=any(VARIANTS[v].needs_flows for v in conditions.variant_ids),
        run_backtests=True, run_event_study=False, allow_holdout=end > DEV_END,
        markets=normalize_markets(markets))


def holdout_record(req: ResearchRequest, source: str = "strategy_tab", settings: dict | None = None) -> dict:
    """The Strategy tab's fields for the hold-out ledger line the load layer writes when
    `req` reaches past DEV_END (``dataset.record_holdout_open``, trend_following.md 9-23,
    10-7, 10-15): the source, the variants and the cost multipliers (start, end, markets
    and the spec version come from ``load_dataset`` itself). `settings` (the web tab: the
    conditions as sent and when the confirmation window was accepted, docs/ui.md 8.185) is
    added as its own key when given."""
    rec = {"source": source, "variants": list(req.variant_ids),
           "cost_multipliers": list(req.cost_multipliers)}
    if settings:
        rec["settings"] = settings
    return rec


def run_research_job(req: ResearchRequest, progress=None, should_stop=None,
                     source: str = "strategy_tab", settings: dict | None = None) -> ResearchResult:
    """Load the dataset for `req` and run the 6-2 matrix (what the research thread ran).
    `progress(text)` gets the short status lines; ResearchCancelled when `should_stop()`
    turns true at a check. `source` names the screen in the hold-out ledger, `settings`
    adds the screen's settings to its line."""
    ds = load_dataset(
        req.start, req.end, universe_size=req.params.universe_size, include_flows=req.include_flows,
        params=req.params, progress=progress, should_stop=should_stop, allow_holdout=req.allow_holdout,
        markets=req.markets, holdout_record=holdout_record(req, source, settings))
    return run_research(ds, req, progress=progress, should_stop=should_stop)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------
_BENCHMARK_LABELS_KO = {
    "BM1": "BM1: KOSPI 200 TR 매수 후 보유",
    "BM2": "BM2: 유니버스 동일 비중",
    "BM3": "BM3: KOSPI 200 ETF, MA200 위에서만 보유",
    "BM4": "BM4: 무위험 수익 (CD 91일)",
}


def run_label(run) -> str:
    """A run's one-line label for tooltips and titles: run.label in English;
    in Korean the variant's picker title or the benchmark's Korean label."""
    if run.kind == "strategy" and run.id in VARIANTS:
        ko = f"{run.id}: {describe_variant(run.id).title}"
    else:
        ko = _BENCHMARK_LABELS_KO.get(run.id, run.label)
    return tr(ko, run.label)


def entry_label(run) -> str:
    """Short description of a run for the comparison table: the variant's picker title,
    or the benchmark's label in the UI language (run.label is the English report's)."""
    if run.kind == "strategy" and run.id in VARIANTS:
        return describe_variant(run.id).title
    return run_label(run)


def exit_reasons() -> dict[str, str]:
    """Exit reasons the engine and the policies record -> the label the trade lists show."""
    return {
        "channel": tr("채널 이탈", "Channel exit"),
        "stop": tr("손절", "Stop loss"),
        "flow": tr("수급 이탈", "Flow exit"),
        "rank_out": tr("순위 탈락", "Ranked out"),
        "weight_trim": tr("비중 축소", "Weight trim"),
        "year_end_trim": tr("연말 정산", "Year-end trim"),
        "ma50_exit": tr("추세선 이탈", "Below trend line"),    # key kept from v06; the line is score_ma_long (60)
        "score_rank_out": tr("점수 순위 탈락", "Score ranked out"),
        "delisted": tr("시세 없음(상장폐지)", "No price (delisted)"),
        "below_ma": tr("MA 이탈", "Below MA"),
        "ineligible": tr("편입 제외", "Ineligible"),
        "equal_weight": tr("동일 비중 조정", "Equal-weight rebalance"),
    }


def reason_label(reason: str) -> str:
    return exit_reasons().get(reason, reason)


def holdout_note_en() -> str:
    return (f"This result includes the hold-out (after {DEV_END:%Y-%m-%d}). Treat the spec 6-5 hold-out "
            "as opened by this run (trend_following.md 9-23).")


def holdout_note() -> str:
    return tr(f"홀드아웃 구간({DEV_END:%Y-%m-%d} 이후)이 포함된 결과입니다. 스펙 6-5의 홀드아웃은 이 실행으로 열린 것으로 "
              "봐야 합니다 (trend_following.md 9-23).", holdout_note_en())


def warning_lines(result: ResearchResult) -> list[str]:
    """The Warnings tab's lines (plain text): the hold-out note first, then the rules not
    run and the result's own warnings."""
    lines = [tr(f"{vid} 미실행: {why}", f"{vid} not run: {why}") for vid, why in result.skipped.items()]
    lines += list(result.warnings)
    if result.request.allow_holdout:
        lines.insert(0, holdout_note())
    return lines


# ---------------------------------------------------------------------------
# Plain values for the web page
# ---------------------------------------------------------------------------
SUMMARY_LABELS = {
    "Trades": ("매매 수", "Trades"), "Win": ("승률", "Win"), "Hold(d)": ("보유(일)", "Hold(d)"),
    "Turnover": ("회전율", "Turnover"), "Cost/yr": ("연 비용", "Cost/yr"), "Cash": ("현금", "Cash"),
    "vs BM1": ("BM1 대비", "vs BM1"), "Up cap": ("상승 포착", "Up cap"), "Down cap": ("하락 포착", "Down cap"),
}


def summary_headers() -> list[str]:
    """The All Metrics table's header labels: ID, cost, then SUMMARY_COLUMNS."""
    return ["ID", tr("비용", "Cost")] + [tr(*SUMMARY_LABELS[h]) if h in SUMMARY_LABELS else h
                                       for h, _ in SUMMARY_COLUMNS[1:]]


def variants_view(params: StrategyParams | None = None) -> list[dict]:
    """Every matrix row for the rule picker, with its description at `params`."""
    groups = {"breakout": tr("A 계열 — Donchian 돌파", "A series — Donchian breakout"),
              "high52": tr("B — 52주 고가 보유", "B — 52-week high hold"),
              "score": tr("C 계열 — 추세 + 눌림 점수", "C series — trend + pullback score")}
    out = []
    for vid, v in VARIANTS.items():
        d = describe_variant(vid, params)
        out.append({"id": vid, "title": d.title, "summary": d.summary, "group": groups.get(v.mode, v.mode),
                    "needs_flows": bool(d.needs_flows),
                    "sections": [{"heading": h, "lines": list(lines)} for h, lines in d.sections]})
    return out


def _metric(value):
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    item = getattr(value, "item", None)
    return _metric(item()) if callable(item) else None


def _run_view(run) -> dict:
    m = run.metrics
    keep = ("cagr", "vol", "sharpe", "mdd", "calmar", "n_trades", "bm1_excess_cagr")
    return {
        "id": run.id, "kind": run.kind, "cost_mult": float(run.cost_mult), "label": run_label(run),
        "entry": entry_label(run), "metrics": {k: _metric(m.get(k)) for k in keep},
        "dates": [d.isoformat() for d in run.dates],
        "nav": [round(float(x), 6) if math.isfinite(float(x)) else None for x in run.nav],
        "summary": [run.id, f"{run.cost_mult:g}x"] + [fn(run) for _, fn in SUMMARY_COLUMNS[1:]],
        "n_trades": len(run.trades or []) if run.kind == "strategy" else 0,
    }


def result_view(result: ResearchResult) -> dict:
    """GET /api/strategy's result: what the request was, the data window, every run's
    metrics, NAV and All Metrics row, the warnings. Trades and monthly returns come per
    run (`run_detail`)."""
    req, info = result.request, result.dataset_info
    return {
        "created_at": result.created_at, "spec_version": result.spec_version,
        "request": {"start": req.start, "end": req.end, "variant_ids": list(req.variant_ids),
                    "cost_multipliers": list(req.cost_multipliers), "markets": list(req.markets),
                    "allow_holdout": bool(req.allow_holdout), "universe_size": req.params.universe_size,
                    "params": dataclasses.asdict(req.params)},
        "info": {"eval_start": info.get("eval_start"), "eval_end": info.get("eval_end"),
                 "markets": list(info.get("markets") or req.markets), "n_tickers": info.get("n_tickers", 0)},
        "runs": [_run_view(r) for r in result.runs],
        "summary_headers": summary_headers(),
        "warnings": warning_lines(result),
        "skipped": dict(result.skipped),
    }


def _ratio(value):
    return value if value is not None and math.isfinite(value) else None


def run_detail(result: ResearchResult, run_id: str, mult: float) -> dict | None:
    """One run's monthly and yearly returns and its closed trades (newest exit first,
    names and markets from the dataset); None when the result has no such run."""
    run = next((r for r in result.runs_at(mult) if r.id == run_id), None)
    if run is None:
        return None
    monthly = monthly_returns(run.nav, run.dates) if len(run.nav) else {}
    yearly = yearly_returns(run.nav, run.dates) if len(run.nav) else {}
    names = result.dataset_info.get("names") or {}
    markets = result.dataset_info.get("ticker_markets") or {}
    trades = list(run.trades or []) if run.kind == "strategy" else []
    trades.sort(key=lambda t: (t.exit_date, t.entry_date), reverse=True)
    return {
        "id": run.id, "cost_mult": float(run.cost_mult), "kind": run.kind, "label": run_label(run),
        "years": [{"year": y, "months": [_ratio(monthly.get((y, mth))) for mth in range(1, 13)],
                   "total": _ratio(yearly.get(y))} for y in sorted(yearly)],
        "trades": [{"ticker": t.ticker, "name": names.get(t.ticker, ""), "market": markets.get(t.ticker, ""),
                    "entry_date": t.entry_date, "exit_date": t.exit_date, "entry_price": t.entry_price,
                    "exit_price": t.exit_price, "qty": t.qty, "pnl": t.pnl, "ret_pct": t.ret_pct,
                    "reason": t.reason, "reason_label": reason_label(t.reason),
                    "holding_days": t.holding_days, "cost": t.cost.total} for t in trades],
    }


def report_filename(now: _dt.datetime) -> str:
    return f"trend_following_{SPEC_VERSION}_{now:%Y%m%d_%H%M}.md"


def report_markdown(result: ResearchResult) -> str:
    """The saved report: English in either UI language, the hold-out line first when the
    run reached past DEV_END (as the desktop's Save Report)."""
    header = [f"- **{holdout_note_en()}**"] if result.request.allow_holdout else None
    return result.to_markdown(header)
