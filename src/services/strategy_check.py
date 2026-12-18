"""services/strategy_check.py — the MA chart's 전략 점검 without Qt (desktop removal stage A,
2026-12-18; ui/strategy_check_section.py StrategyCheckSection, user direction 2026-11-16).

One stock under one strategy variant, through strategy.signal_api only, so a newly
registered strategy shows up without touching this file:

- the variants offered are those that apply to the stock's market (`signal_api.variants`);
- a variant that needs the whole universe (a rank within it; trend following C1-C3) reads
  today's universe run of that variant (the Trading Universe's 전략 신호 run on the server,
  server/signals_state.py) and is answered "needs a run" without one -- the page then
  starts that run;
- any other variant is checked for this stock alone (`signal_api.run_check`: its daily
  history and the index, plus investor flows for the F rows), with today's run's ranks
  when there is one.

`check_view` is blocking (it may load prices): the route calls it in a worker thread.
"""
from __future__ import annotations

import dataclasses
import logging

from strategy import signal_api

logger = logging.getLogger(__name__)


def offered(market: str) -> list[dict]:
    """The variants that apply to `market`: [{"id", "title"}]."""
    return [{"id": v, "title": signal_api.title(v)} for v in signal_api.variants(market)]


def pick_variant(market: str, wanted: str = "") -> str:
    """`wanted` when it applies to the market, else the default variant when it does, else the first."""
    ids = signal_api.variants(market)
    if not ids:
        return ""
    if wanted in ids:
        return wanted
    default = signal_api.default_variant()
    return default if default in ids else ids[0]


def check_dict(check) -> dict:
    """A signal_api.StockCheck as plain data (rows, metrics; as_of a date)."""
    return dataclasses.asdict(check)


def check_view(ticker: str, market: str, name: str = "", variant: str = "", picks_for=None,
               run_check=None, check_from_picks=None) -> dict:
    """{"variants", "variant", "markets", "check", "needs_run", "error"} for one stock.
    `picks_for(vid)` gives today's universe run of `vid` or None."""
    picks_for = picks_for or (lambda _vid: None)
    run_check = run_check or signal_api.run_check
    check_from_picks = check_from_picks or signal_api.check_from_picks
    vid = pick_variant(market, variant)
    out = {"variants": offered(market), "variant": vid, "markets": "", "check": None, "needs_run": False,
           "error": ""}
    if not vid:
        return out
    out["markets"] = "/".join(signal_api.markets(vid))
    picks = picks_for(vid)
    try:
        if signal_api.needs_universe(vid):
            if picks is None:
                out["needs_run"] = True
                return out
            check = check_from_picks(vid, ticker, picks)
        else:
            check = run_check({"ticker": ticker, "name": name, "market": market}, vid, picks)
        out["check"] = check_dict(check)
    except Exception as e:
        # boundary: one stock's check (any strategy's loader / provider) fails into its message.
        logger.warning("Strategy check failed for %s under %s", ticker, vid, exc_info=True)
        out["error"] = f"계산 실패: {e}" if str(e) else f"계산 실패: {type(e).__name__}"
    return out
