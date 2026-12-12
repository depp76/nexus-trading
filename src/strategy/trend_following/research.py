"""strategy/trend_following/research.py — Runs the 6-2 comparison matrix
(A0..A5, B) against the 6-3 benchmarks under the 4-1 cost scenarios and the
6-1 event study, and renders the report the spec asks to keep per version.
"""
from __future__ import annotations

from i18n import tr

from dataclasses import dataclass, field, replace
from datetime import date, datetime

import numpy as np

from strategy.trend_following.backtest import BacktestResult
from strategy.trend_following.runner import run_backtest
from strategy.trend_following.benchmarks import run_benchmarks
from strategy.trend_following.config import (
    SPEC_VERSION, COST_MULTIPLIERS, PERIODS, RESEARCH_VARIANTS, VARIANTS, StrategyParams, get_variant,
    normalize_markets, US_MARKETS,
)
from strategy.trend_following.costs import CostModel
from strategy.trend_following.dataset import ResearchCancelled, check_dev_window
from strategy.trend_following.event_study import run_event_study, HORIZONS
from strategy.trend_following.metrics import summarize_run
from strategy.trend_following.scoring import ScoreMemo, compute_scores
from strategy.trend_following.signals import compute_features

BENCHMARK_LABELS = {
    "BM1": "BM1: KOSPI 200 TR buy & hold",
    "BM2": "BM2: universe equal weight",
    "BM3": "BM3: KOSPI 200 ETF above MA200",
    "BM4": "BM4: risk-free (CD 91d)",
}


@dataclass(frozen=True)
class ResearchRequest:
    start: date
    end: date | None = None
    params: StrategyParams = field(default_factory=StrategyParams)
    variant_ids: tuple[str, ...] = tuple(VARIANTS)
    cost_multipliers: tuple[float, ...] = COST_MULTIPLIERS
    cost_model: CostModel = field(default_factory=CostModel)
    include_flows: bool = False
    run_backtests: bool = True
    run_event_study: bool = True
    allow_holdout: bool = False     # explicit switch for dates after config.DEV_END (default: blocked)
    markets: tuple[str, ...] = ("KOSPI",)   # universe markets (spec 9-25); KOSPI alone = the original spec

    def __post_init__(self):
        object.__setattr__(self, "markets", normalize_markets(self.markets))
        check_dev_window(self.start, self.allow_holdout, "start date")
        check_dev_window(self.end, self.allow_holdout, "end date")


@dataclass
class RunSummary:
    id: str
    label: str
    kind: str                 # "strategy" | "benchmark"
    cost_mult: float
    metrics: dict
    nav: np.ndarray
    dates: list[date]
    notes: list[str] = field(default_factory=list)
    rf_period: np.ndarray | None = None     # per-session risk-free return (period Sharpe in robustness.py)
    trades: list = field(default_factory=list)   # strategy runs only (checklist E4)


@dataclass
class ResearchResult:
    spec_version: str
    created_at: datetime
    request: ResearchRequest
    dataset_info: dict
    runs: list[RunSummary]
    event_study: list[dict]
    warnings: list[str]
    # Variants that were requested but not run, with the reason (e.g. A3-A5 without
    # investor-flow data), so a reader can tell "not run" from "ran and did nothing".
    skipped: dict[str, str] = field(default_factory=dict)

    def runs_at(self, mult: float, kind: str | None = None) -> list[RunSummary]:
        return [r for r in self.runs if abs(r.cost_mult - mult) < 1e-9 and (kind is None or r.kind == kind)]

    def to_markdown(self, header: list[str] | None = None) -> str:
        return render_markdown(self, header)


def _say(progress, msg):
    if progress is not None:
        progress(msg)


def _check_stop(should_stop) -> None:
    if should_stop is not None and should_stop():
        raise ResearchCancelled("cancelled")


def score_cache_key(params: StrategyParams) -> StrategyParams:
    """Key of a 2-5 ScoreBook in a shared cache: the variant-applied params with the weekly
    check weekday set to its default, because ``compute_scores`` never reads it (the C-series
    weekday only picks the rebalance sessions, in ScoringPolicy). The robustness runner's E1
    weekday runs and cash-interest-0 reruns reuse the base matrix's score books this way
    (review 2026-11-20 M11); every other field is part of the key."""
    return replace(params, check_weekday=StrategyParams().check_weekday)


# The cache's entry for the ScoreMemo its score books share (spec 9-37); every other key is a StrategyParams.
SCORE_MEMO_KEY = "score_memo"


def cached_scores(ds, applied: StrategyParams, cache: dict | None):
    """``compute_scores(ds.stocks, applied)``, looked up in / stored into `cache` (keyed by
    ``score_cache_key``; None computes without caching). Score books are read-only.

    The books are for the backtest only: they leave out the reference-only R10 percentile, and
    the books of one cache share their intermediate arrays through one ``ScoreMemo`` (stored
    under ``SCORE_MEMO_KEY``), which leaves every array bit-identical (spec 9-37)."""
    if cache is None:
        return compute_scores(ds.stocks, applied, include_reference_r10=False)
    key = score_cache_key(applied)
    if key not in cache:
        memo = cache.setdefault(SCORE_MEMO_KEY, ScoreMemo())
        cache[key] = compute_scores(ds.stocks, applied, memo=memo, include_reference_r10=False)
    return cache[key]


def run_research(ds, req: ResearchRequest, progress=None, should_stop=None, features=None,
                 score_cache: dict | None = None) -> ResearchResult:
    """`should_stop` (no-arg callable) is polled before every backtest and the
    event study; True raises ResearchCancelled. `features` is ``compute_features(ds,
    req.params)`` when the caller already has it, and `score_cache` a dict shared with
    later runs (``cached_scores``); both only save work (the robustness runner, M11)."""
    p = req.params
    warnings: list[str] = []
    if ds.dates:
        check_dev_window(ds.dates[-1], req.allow_holdout, "dataset last date")
    _say(progress, tr("신호 계산 중...", "Computing signals..."))
    feats = features if features is not None else compute_features(ds, p)

    price_only = [str(t) for t in ds.info.get("bm_price_only") or []]
    if ds.bm is not None and price_only:
        # Multi-market mix (9-36): name the ETFs that are price-only (KODEX 코스닥150, or KODEX 200 as fallback).
        warnings.append(f"BM1/BM3 mix holds price-only ETF series ({', '.join(price_only)}): those parts "
                        "understate total return by their dividend yield (6-3 forbids price indices).")
    elif not ds.info.get("bm_is_total_return", True):
        warnings.append("BM1/BM3 use a price-only ETF series (KODEX 200TR unavailable): benchmarks understate "
                        "total return by the dividend yield (6-3 forbids price indices).")
    bm_missing = ds.info.get("bm_missing") or []
    if bm_missing:
        warnings.append(f"Benchmark ETF history missing for {', '.join(bm_missing)}: the equal-weight mix of the "
                        "selected markets' ETFs (9-25) could not be built, so BM1, BM3 and every BM-relative "
                        "metric are N/A rather than a mix of the ETFs that did load.")
    elif ds.bm is None:
        warnings.append("No benchmark ETF history: BM1 and BM3 were skipped.")
    if ds.bm is not None and ds.info.get("bm_is_total_return", True):
        # Spec 9-31: the stock series are price-only (split-adjusted, not dividend-adjusted).
        warnings.append("Dividends (9-31): the strategy rows and BM2 hold price-only stock series and receive no "
                        "cash dividends, while BM1/BM3 (KODEX 200TR) are total return -- a conservative bias "
                        "against the strategy of about dividend yield x average exposure.")
    if req.run_backtests and any(ds.stocks.market_of(tk) not in US_MARKETS for tk in ds.stocks.tickers):
        outside = req.cost_model.years_outside_tax_table(d.year for d in ds.dates[ds.start_idx:])
        if outside:
            # 9-36: such a year borrows the nearest row's transaction-tax rate; the true rate may differ.
            warnings.append(f"Transaction tax (4-1, 9-36): the tax table has no row for "
                            f"{', '.join(str(y) for y in outside)}; those fills use the nearest year's rate "
                            f"({min(req.cost_model.tax_table)}-{max(req.cost_model.tax_table)} are tabled).")
    if not feats.has_flows:
        warnings.append("Investor-flow data not loaded: A3/A4/A5 (F, FX) and the flow groups of the event study "
                        "were skipped.")
    else:
        if feats.flow_coverage < 0.5:
            warnings.append(f"Investor-flow coverage is only {feats.flow_coverage:.0%} of date x ticker cells.")
        warnings.append("Investor-flow limits (9-10): the institution column is one total, so pension/trust/"
                        "private-fund sub-investors cannot be separated; foreigner + institution + retail does "
                        "not sum to zero (other corporations, the state), so retail is an independent series. "
                        "Snapshots built before NEX-23 carry no flows.")
    warnings.append(ds.info.get("universe", ""))

    runs: list[RunSummary] = []
    skipped: dict[str, str] = {}
    if req.run_backtests and not feats.has_flows:
        skipped.update({vid: "no investor-flow data" for vid in req.variant_ids if get_variant(vid).needs_flows})
    score_books = {} if score_cache is None else score_cache   # C-series ScoreBooks: independent of the cost multiplier
    if req.run_backtests:
        for mult in req.cost_multipliers:
            cm = req.cost_model.scaled(mult)
            _check_stop(should_stop)
            _say(progress, tr(f"벤치마크 (비용 {mult:g}x)...", f"Benchmarks at {mult:g}x costs..."))
            bms = run_benchmarks(ds, feats, p, cm)
            bm1, bm3 = bms.get("BM1"), bms.get("BM3")
            for vid in req.variant_ids:
                v = get_variant(vid)
                if v.needs_flows and not feats.has_flows:
                    continue
                _check_stop(should_stop)
                _say(progress, tr(f"백테스트 {vid} (비용 {mult:g}x)...", f"Backtest {vid} at {mult:g}x costs..."))
                scores = cached_scores(ds, v.apply(p), score_books) if v.mode == "score" else None
                res: BacktestResult = run_backtest(ds, feats, p, v, cm, scores=scores)
                runs.append(RunSummary(vid, v.label, "strategy", mult, summarize_run(res, bm1, bm3),
                                       res.nav, res.dates, res.notes, res.rf_period, res.trades))
            for bid, res in bms.items():
                runs.append(RunSummary(bid, BENCHMARK_LABELS.get(bid, bid), "benchmark", mult,
                                       summarize_run(res, bm1, bm3), res.nav, res.dates, res.notes, res.rf_period))

    events: list[dict] = []
    if req.run_event_study:
        _check_stop(should_stop)
        _say(progress, tr("이벤트 스터디...", "Event study..."))
        events = run_event_study(ds, feats, p)

    info = dict(ds.info)
    info["names"] = dict(ds.stocks.names)      # display only (the Strategy tab's trade list, spec 9-24)
    info["ticker_markets"] = dict(ds.stocks.markets)    # display only (the trade list popup, spec 9-24)
    info["flow_coverage"] = feats.flow_coverage
    info["regime_on_share"] = float(np.mean(feats.regime_on[ds.start_idx:])) if ds.stocks.T > ds.start_idx else 0.0
    return ResearchResult(SPEC_VERSION, datetime.now(), req, info, runs, events, [w for w in warnings if w],
                          skipped)


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
def _pct(x, digits=1) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "-"
    return f"{x * 100:.{digits}f}%"


def _num(x, digits=2) -> str:
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "-"
    return f"{x:.{digits}f}"


def _won(x) -> str:
    return "-" if x is None else f"{x:,.0f}"


SUMMARY_COLUMNS = [
    ("ID", lambda r: r.id),
    ("CAGR", lambda r: _pct(r.metrics["cagr"])),
    ("Vol", lambda r: _pct(r.metrics["vol"])),
    ("Sharpe", lambda r: _num(r.metrics["sharpe"])),
    ("MDD", lambda r: _pct(r.metrics["mdd"])),
    ("Calmar", lambda r: _num(r.metrics["calmar"])),
    ("Trades", lambda r: str(r.metrics["n_trades"])),
    ("Win", lambda r: _pct(r.metrics["win_rate"], 0)),
    ("Hold(d)", lambda r: _num(r.metrics["avg_holding_days"], 0)),
    ("Turnover", lambda r: _num(r.metrics["turnover"], 1)),     # round trips per year (6-4)
    ("Cost/yr", lambda r: _pct(r.metrics["cost_pct_per_year"], 2)),
    ("Cash", lambda r: _pct(r.metrics["avg_cash_weight"], 0)),
    ("vs BM1", lambda r: _pct(r.metrics.get("bm1_excess_cagr"))),
    ("IR", lambda r: _num(r.metrics.get("bm1_ir"))),
    ("Beta", lambda r: _num(r.metrics.get("bm1_beta"))),
    ("Alpha", lambda r: _pct(r.metrics.get("bm1_alpha"))),      # checklist D3: annualised, vs BM1
    ("Up cap", lambda r: _pct(r.metrics.get("bm1_up_capture"), 0)),
    ("Down cap", lambda r: _pct(r.metrics.get("bm1_down_capture"), 0)),
] + [(label, (lambda r, k=label: _pct(r.metrics["periods"].get(k)))) for label, _, _ in PERIODS]


def _table(headers: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(lines)


def _man(x, signed: bool = True) -> str:
    """KRW in 만 원 (10,000 KRW), rounded; "0" without a sign."""
    if x is None or not np.isfinite(x):
        return "-"
    v = round(x / 1e4)
    if v == 0:
        return "0"
    return f"{v:+,.0f}" if signed else f"{v:,.0f}"


CASH_FLOW_EXCLUDED = ("BM4",)
"""BM4 is a risk-free constant with no account ledger (spec 9-27)."""


def cash_flow_table(runs: list[RunSummary], korean: bool = False) -> list[str]:
    """The yearly withdrawal/deposit table (spec 9-27), 만 원: one column per
    reset year with the net flow (+ banked, - topped up), the last year's
    "final value - seed", the totals, the whole-window P&L and the leftover
    after the last reset. Empty when no run has a ledger."""
    rows_in = [r for r in runs if r.id not in CASH_FLOW_EXCLUDED and r.metrics.get("cash_flows_by_year")]
    if not rows_in:
        return []
    ledgers = {r.id: r.metrics["cash_flows_by_year"] for r in rows_in}
    years = sorted({y for led in ledgers.values() for y in led["years"]})
    final_year = max((led["final_year"] for led in ledgers.values() if led["final_year"] is not None), default=None)
    reset_years = [y for y in years if y != final_year]
    last_reset = reset_years[-1] if reset_years else None
    n_years = len(years)
    if korean:
        heads = (["ID"] + [str(y) for y in reset_years]
                 + ([f"{final_year} 평가 종료 차액"] if final_year is not None else [])
                 + ["인출 합", "입금 합", f"{n_years}년 손익"]
                 + ([f"{last_reset} 말 잔여"] if last_reset is not None else []))
    else:
        heads = (["ID"] + [str(y) for y in reset_years]
                 + ([f"{final_year} end vs seed"] if final_year is not None else [])
                 + ["Banked", "Topped up", f"{n_years}y P&L"]
                 + ([f"{last_reset} leftover"] if last_reset is not None else []))
    rows = []
    for r in rows_in:
        led = ledgers[r.id]
        ys = led["years"]
        row = [r.id] + [_man(ys[y]["net_flow"]) if y in ys else "-" for y in reset_years]
        if final_year is not None:
            row.append(_man(led["final_diff"]))
        row += [_man(led["banked"], signed=False), _man(led["topped_up"], signed=False), _man(led["total_pnl"])]
        if last_reset is not None:
            res_v = ys.get(last_reset, {}).get("residual")
            row.append(_man(res_v, signed=False))
        rows.append(row)
    return [_table(heads, rows)]


def _md_header(result: ResearchResult, header: list[str] | None) -> list[str]:
    """Title, the caller's provenance lines and the run's settings block."""
    req = result.request
    p = req.params
    info = result.dataset_info
    out = [f"# Trend Following backtest report — spec {result.spec_version}", ""]
    if header:
        out += list(header)
        out.append("")
    out.append(f"- Generated: {result.created_at:%Y-%m-%d %H:%M}")
    out.append(f"- Window: {info.get('eval_start', '')} → {info.get('eval_end', '')}")
    mk = "+".join(info.get("markets") or ["KOSPI"])
    out.append(f"- Universe: {info.get('n_tickers', 0)} {mk} names "
               f"(requested top {info.get('universe_size_requested', p.universe_size)}), "
               f"liquidity floor {p.min_avg_trading_value / 1e8:,.0f}억 KRW (20d avg value)")
    out.append(f"- Benchmark ETF: {info.get('bm_ticker', '-')} "
               f"({'total return' if info.get('bm_is_total_return') else 'PRICE ONLY'}); "
               f"risk-free: {info.get('rf_source', '-')}")
    out.append(f"- Flows loaded: {info.get('has_flows', False)} "
               f"(coverage {_pct(info.get('flow_coverage', 0.0), 0)}); "
               f"{'KOSPI' if mk == 'KOSPI' else 'any-market'} risk-on share of sessions: "
               f"{_pct(info.get('regime_on_share', 0.0), 0)}")
    if mk != "KOSPI":
        by_m = info.get("names_by_market") or {}
        out.append(f"- Markets (spec 9-25): {', '.join(f'{m} {n}' for m, n in by_m.items()) or mk}; each name's L1/RS on "
                   f"its own market index; US prices in KRW ({info.get('fx_source', '-')}); "
                   f"US costs: commission {_pct(req.cost_model.us_commission_rate, 2)}/side + SEC fee on sales, "
                   "no tax, no tick/limit")
    out.append(f"- Seed {p.seed_krw:,.0f} KRW, annual reset {p.annual_reset}, max positions {p.max_positions}, "
               f"risk/trade {_pct(p.risk_per_trade)}, single-name cap {_pct(p.max_weight, 0)}, "
               f"check weekday {p.check_weekday}")
    cm = req.cost_model
    tax_desc = ", ".join(f"{y}: {_pct(v.get('KOSPI', 0.0), 2)}" for y, v in sorted(cm.tax_table.items()))
    out.append(f"- Costs (1x): commission {_pct(cm.commission_rate, 3)}, slippage {_pct(cm.slippage_rate, 2)}, "
               f"tax by year {{{tax_desc}}}, ETF slippage 0.02%, tick rounding {cm.round_to_tick}, "
               f"limit-move block {cm.block_limit_up_down}")
    if result.skipped:
        out.append("- Requested but not run: " + ", ".join(f"{v} ({why})" for v, why in result.skipped.items()))
    return out


def _md_warnings(result: ResearchResult) -> list[str]:
    if not result.warnings:
        return []
    return ["", "## Warnings"] + [f"- {w}" for w in result.warnings]


def _md_results(result: ResearchResult) -> list[str]:
    """One 6-4 summary table per 4-1 cost multiplier."""
    out: list[str] = []
    for mult in result.request.cost_multipliers:
        rows = result.runs_at(mult)
        if not rows:
            continue
        out.append("")
        out.append(f"## Results at {mult:g}x costs" + (" (base case)" if abs(mult - 1.0) < 1e-9 else ""))
        out.append("")
        out.append(_table([h for h, _ in SUMMARY_COLUMNS],
                          [[fn(r) for _, fn in SUMMARY_COLUMNS] for r in rows]))
    return out


def _md_verdict(result: ResearchResult) -> list[str]:
    """6-4 verdict of each strategy row against BM1 / BM3 at 1x costs."""
    strat_1x = result.runs_at(1.0, "strategy")
    if not strat_1x:
        return []
    return ["", "## 6-4 verdict (1x costs)", "", _table(
        ["ID", "Sharpe & Calmar > BM1", "Sharpe & Calmar > BM3", "Up/Down capture shape (60-80% / 30-50%)",
         "Period wins vs BM1"],
        [[r.id,
          "yes" if r.metrics.get("bm1_beats_risk_adjusted") else "no",
          "yes" if r.metrics.get("bm3_beats_risk_adjusted") else "no",
          _shape_ok(r.metrics),
          ", ".join(f"{k}:{'W' if v else ('L' if v is False else '-')}"
                    for k, v in (r.metrics.get("bm1_period_win") or {}).items())]
         for r in strat_1x])]


def _md_cost_sensitivity(result: ResearchResult) -> list[str]:
    """CAGR / Sharpe of every run id under each 4-1 cost multiplier."""
    ids = []
    for r in result.runs:
        if r.id not in ids:
            ids.append(r.id)
    mults = list(result.request.cost_multipliers)
    return ["", "## Cost sensitivity (CAGR / Sharpe by multiplier)", "",
            _table(["ID"] + [f"{m:g}x" for m in mults],
                   [[i] + [_cell_for(result, i, m) for m in mults] for i in ids])]


def _md_cost_breakdown(result: ResearchResult) -> list[str]:
    """4-1 cost components and the 9-2 banked / topped-up totals at 1x."""
    return ["", "## Cost breakdown (1x, whole window)", "",
            _table(["ID", "Commission", "Tax", "Slippage", "Total", "Turnover/yr", "Banked", "Topped up"],
                   [[r.id, _won(r.metrics["cost_commission"]), _won(r.metrics["cost_tax"]),
                     _won(r.metrics["cost_slippage"]), _won(r.metrics["cost_total"]),
                     _num(r.metrics["turnover"], 1), _won(r.metrics["banked"]), _won(r.metrics["topped_up"])]
                    for r in result.runs_at(1.0)])]


def _md_c_series(result: ResearchResult) -> list[str]:
    """6-2 / 9-16: turnover and holding period of the score-mode (C-series) rows."""
    c_rows = [r for r in result.runs_at(1.0, "strategy") if RESEARCH_VARIANTS.get(r.id) is not None
              and RESEARCH_VARIANTS[r.id].mode == "score"]
    if not c_rows:
        return []
    return ["", "## 6-2 C-series turnover and holding period (1x)", "",
            "Weekly rank-based rules trade more than the breakout rows, so turnover and holding period are "
            "reported next to the cost they drive (round trips per year, calendar days).",
            "",
            _table(["ID", "Trades", "Turnover (round trips/yr)", "Avg hold (d)", "Cost/yr", "Win"],
                   [[r.id, str(r.metrics["n_trades"]), _num(r.metrics["turnover"], 1),
                     _num(r.metrics["avg_holding_days"], 0), _pct(r.metrics["cost_pct_per_year"], 2),
                     _pct(r.metrics["win_rate"], 0)] for r in c_rows])]


def _md_yearly_returns(result: ResearchResult) -> list[str]:
    yearly_rows = result.runs_at(1.0)
    if not yearly_rows:
        return []
    years = sorted({y for r in yearly_rows for y in r.metrics["yearly"]})
    return ["", "## Yearly returns (1x)", "",
            _table(["ID"] + [str(y) for y in years],
                   [[r.id] + [_pct(r.metrics["yearly"].get(y)) for y in years] for r in yearly_rows])]


def _md_cash_flows(result: ResearchResult) -> list[str]:
    """The 9-2 / 9-27 yearly withdrawal/deposit table with its explanation."""
    flows = cash_flow_table(result.runs_at(1.0))
    if not flows:
        return []
    seed_man = result.request.params.seed_krw / 1e4
    return ["", "## Yearly cash flows (1x, KRW 만 원)", "",
            f"Spec 9-2 / 9-27: each year starts from {seed_man:,.0f}만 원; at the year's last close the excess "
            "is withdrawn (+, after the year-end trim's costs) or the shortfall deposited (-). The last year "
            "is not reset (the data ends), so its column is the final value minus the seed. P&L = banked - "
            "topped up + that difference. Leftover = value right after the last reset minus the seed "
            "(integer shares). BM4 has no account and is left out.",
            ""] + flows


def _md_event_study(result: ResearchResult) -> list[str]:
    """6-1 forward returns after Donchian-20 breakouts, per group and horizon."""
    if not result.event_study:
        return []
    headers = ["Group", "n"] + [f"{s} {h}d" for h in HORIZONS for s in ("mean", "hit", "excess")]
    rows = []
    for e in result.event_study:
        row = [e["group"], str(e.get("n", 0))]
        for h in HORIZONS:
            row += [_pct(e.get(f"mean_{h}")), _pct(e.get(f"hit_{h}"), 0), _pct(e.get(f"excess_{h}"))]
        rows.append(row)
    return ["", "## 6-1 event study: forward returns after Donchian-20 breakouts (from next open)", "",
            _table(headers, rows)]


def _md_variants(result: ResearchResult) -> list[str]:
    """The 6-2 labels of the requested variants, then the closing blank line."""
    return (["", "## Variants", ""]
            + [f"- {RESEARCH_VARIANTS[v].label}" for v in result.request.variant_ids if v in RESEARCH_VARIANTS]
            + [""])


def render_markdown(result: ResearchResult, header: list[str] | None = None) -> str:
    """`header` lines (provenance block from run.py) go right under the title;
    the sections follow in a fixed order, each one empty when it has no rows."""
    out: list[str] = []
    out += _md_header(result, header)
    out += _md_warnings(result)
    out += _md_results(result)
    out += _md_verdict(result)
    out += _md_cost_sensitivity(result)
    out += _md_cost_breakdown(result)
    out += _md_c_series(result)
    out += _md_yearly_returns(result)
    out += _md_cash_flows(result)
    out += _md_event_study(result)
    out += _md_variants(result)
    return "\n".join(out)


def _shape_ok(m: dict) -> str:
    up, down = m.get("bm1_up_capture"), m.get("bm1_down_capture")
    if up is None or down is None or not (np.isfinite(up) and np.isfinite(down)):
        return "-"
    ok = 0.6 <= up <= 0.8 and 0.3 <= down <= 0.5
    return f"{'yes' if ok else 'no'} ({_pct(up, 0)} / {_pct(down, 0)})"


def _cell_for(result: ResearchResult, run_id: str, mult: float) -> str:
    for r in result.runs_at(mult):
        if r.id == run_id:
            return f"{_pct(r.metrics['cagr'])} / {_num(r.metrics['sharpe'])}"
    return "-"
