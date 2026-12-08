"""data/provider_check.py — one live call per data provider, side by side (docs/ui.md 8.105).

    python -m data.provider_check [CODE ...]

For each feed the app reads -- live quotes, index levels, daily bars, investor
trend -- calls every provider directly (not through the chains, so a provider
put aside is still asked) and prints whether it answered, how long it took and
the value, so a blocked or changed Naver API is seen in one run, with KIS's
answer beside it. Read-only: no cache file, no DB, nothing the app keeps.
KIS calls need the key folder (collectors.kis); they count against its limits
like any other call (about ten here).
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
import time

from data.cache import PAYLOAD_ERRORS
from data.collectors import kis, naver
from data.raw_prices import get_kis_daily_history

_ERRORS = (*PAYLOAD_ERRORS, *kis.KIS_ERRORS)


def _probe(feed: str, provider: str, call, show) -> dict:
    t = time.monotonic()
    try:
        got = call()
        ok, value = bool(got) if not hasattr(got, "is_empty") else not got.is_empty(), show(got)
    except _ERRORS as e:
        ok, value = False, f"{type(e).__name__}: {kis.kis_error_text(e)}"
    return {"feed": feed, "provider": provider, "ok": ok, "ms": round((time.monotonic() - t) * 1000), "value": value}


def _last_bar(df) -> str:
    if df is None or df.is_empty():
        return "no rows"
    last = df.tail(1).row(0, named=True)
    return f"{df.height} rows, {last['Date']} close {last['Close']:,.0f}"


_DEFAULT_CODES = ["005930", "069500"]


def run_checks(codes: list[str]) -> list[dict]:
    """One row per (feed, provider). No codes: _DEFAULT_CODES. KIS's quotes are
    asked with the same NXT rule as Naver's (NXT's price outside the KRX
    session, what data.quotes' fallback asks), so the two compare like for like
    (code review/gemini.md 2026-12-08 P2)."""
    from data.krx_calendar import is_krx_session_open
    codes = list(codes) or list(_DEFAULT_CODES)
    start = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    code = codes[0]
    kis_nxt = not is_krx_session_open()
    return [
        _probe("stock quote", "naver", lambda: naver.fetch_naver_realtime_quotes(codes, nxt=True),
               lambda g: ", ".join(f"{c} {q.price:,.0f}" for c, q in g.items()) or "nothing"),
        _probe("stock quote", "kis", lambda: kis.fetch_kis_multi_quotes(codes, nxt=kis_nxt),
               lambda g: ", ".join(f"{c} {p:,.0f}" for c, (p, _k) in g.items()) or "nothing"),
        _probe("index", "naver", lambda: {n: v for n, v in naver.fetch_naver_realtime_index_prices(["KOSPI", "KOSDAQ"]).items()
                                         if n in ("KOSPI", "KOSDAQ")},
               lambda g: ", ".join(f"{n} {v:,.2f}" for n, v in g.items()) or "nothing"),
        _probe("index", "kis", kis.fetch_kis_index_prices,
               lambda g: ", ".join(f"{n} {v:,.2f}" for n, v in g.items()) or "nothing"),
        _probe("daily bars", "naver", lambda: naver._fast_kr_history(code, start), _last_bar),
        _probe("daily bars", "kis", lambda: get_kis_daily_history(code, start), _last_bar),
        _probe("investor trend", "naver", lambda: naver._fetch_investor_trend_naver(code, 5),
               lambda g: f"{len(g)} rows, newest {g[0]['Date']}" if g else "nothing"),
        _probe("investor trend", "kis", lambda: kis.fetch_kis_investor_trend(code, 5),
               lambda g: f"{len(g)} rows, newest {g[0]['Date']}" if g else "nothing"),
    ]


def render(rows: list[dict]) -> str:
    lines = [f"{'feed':<15} {'provider':<8} {'ok':<4} {'ms':>6}  value"]
    for r in rows:
        lines.append(f"{r['feed']:<15} {r['provider']:<8} {'ok' if r['ok'] else 'FAIL':<4} {r['ms']:>6}  {r['value']}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="One live call per data provider (docs/ui.md 8.105).")
    ap.add_argument("codes", nargs="*", default=_DEFAULT_CODES, help="KR codes (the first one for bars/trend)")
    args = ap.parse_args(argv)
    rows = run_checks(args.codes)
    print(render(rows))
    return 0 if all(r["ok"] for r in rows if r["provider"] == "naver") else 1


if __name__ == "__main__":
    sys.exit(main())
