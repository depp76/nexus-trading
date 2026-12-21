"""Check Trading History's 주간 수익률 (docs/ui.md 8.221) against the user's 2026-12-20 export: lot 2256's weekly
and cumulative returns and P/L from the brief, the week counts of the closed lots, and that every closed lot's
weekly returns compound to its realized return. Moved out of tests/test_weekly_returns.py on 2026-12-21: a unit
test may not read the user's trades or prices (TESTING.md 4; code review/codex.md 2026-12-21 #2), so this runs on
request against the export instead; the same rules are tested on synthetic lots.

    python tools/weekly_returns_verify.py [--export export/pnl_analysis/20261220]

Read-only: the export's portfolio_snapshot.db is opened read-only, nothing is fetched or written.
Exit code 0 when every value matches, 1 on a mismatch, 2 when the check cannot run.
"""
import argparse
import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from portfolio import weekly_returns as calc  # noqa: E402

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
DEFAULT_EXPORT = os.path.join(ROOT, "export", "pnl_analysis", "20261220")

# The brief of 2026-12-21: lot 2256 (005930, 2025-02-24 -> 2025-05-12, 35 shares at 57,300).
LOT_2256_WK = ["-4.90", "-1.47", "+1.86", "+12.80", "-2.43", "-6.81", "-1.60", "+0.18", "+0.72", "-2.51", "+0.92",
               "+1.11"]
LOT_2256_CUM = ["-4.90", "-6.30", "-4.55", "+7.66", "+5.05", "-2.11", "-3.68", "-3.50", "-2.81", "-5.25", "-4.38",
                "-3.31"]
LOT_2256_PL = -66481
CLOSED_LOTS, CLOSED_WEEKS, FRIDAY_CLOSED = 94, 779, 30


def load(export: str) -> tuple[list[dict], dict]:
    import polars as pl
    conn = sqlite3.connect(f"file:{os.path.join(export, 'portfolio_snapshot.db')}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        trades = [dict(r) for r in conn.execute("SELECT * FROM trades ORDER BY buy_date, id")]
    finally:
        conn.close()
    raw = pl.read_parquet(os.path.join(export, "prices_daily_raw.parquet"))
    closes: dict = {}
    for (ticker,), g in raw.group_by("ticker"):
        closes[ticker] = {str(d)[:10]: float(c) for d, c in zip(g["date"], g["close"])}
    return trades, closes


def check(trades: list[dict], closes: dict) -> list[str]:
    lots = calc.weekly_lots(trades, closes)
    bad: list[str] = []

    lot = next((x for x in lots if x.trade_id == 2256), None)
    if lot is None:
        return ["lot 2256 not in the export"]
    wk = [f"{w.wk * 100:+.2f}" for w in lot.weeks]
    cum = [f"{w.cum * 100:+.2f}" for w in lot.weeks]
    if wk != LOT_2256_WK:
        bad.append(f"lot 2256 weekly {wk} != {LOT_2256_WK}")
    if cum != LOT_2256_CUM:
        bad.append(f"lot 2256 cumulative {cum} != {LOT_2256_CUM}")
    if not lot.weeks or round(lot.weeks[-1].pl) != LOT_2256_PL or lot.weeks[-1].kind != "sell":
        bad.append(f"lot 2256 last P/L {lot.weeks[-1].pl if lot.weeks else None} != {LOT_2256_PL} (sell)")

    closed = [x for x in lots if x.closed]
    weeks = sum(len(x.weeks) for x in closed)
    holidays = sum(1 for x in closed for w in x.weeks if w.friday_closed)
    if (len(closed), weeks, holidays) != (CLOSED_LOTS, CLOSED_WEEKS, FRIDAY_CLOSED):
        bad.append(f"closed lots / weeks / Friday closed {len(closed)} / {weeks} / {holidays} "
                   f"!= {CLOSED_LOTS} / {CLOSED_WEEKS} / {FRIDAY_CLOSED}")
    for x in closed:
        if not x.weeks:
            bad.append(f"lot {x.trade_id}: no weeks ({x.note})")
            continue
        product = 1.0
        for w in x.weeks:
            product *= 1 + w.wk
        realized = (x.sell_amount - x.cost) / x.cost
        if abs(product - 1 - realized) > 1e-6 or abs(x.weeks[-1].cum - realized) > 1e-6:
            bad.append(f"lot {x.trade_id}: compounded {product - 1:.8f}, last cum {x.weeks[-1].cum:.8f}, "
                       f"realized {realized:.8f}")
    for x in lots:
        if not x.closed and not x.weeks:
            bad.append(f"held lot {x.trade_id}: no weeks ({x.note})")
    return bad


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--export", default=DEFAULT_EXPORT, help="the export folder (portfolio_snapshot.db, "
                                                                 "prices_daily_raw.parquet)")
    args = parser.parse_args()
    if not os.path.exists(os.path.join(args.export, "portfolio_snapshot.db")):
        print(f"no export at {args.export}")
        return 2
    trades, closes = load(args.export)
    bad = check(trades, closes)
    for line in bad:
        print("MISMATCH", line)
    if not bad:
        print(f"OK: lot 2256 and {CLOSED_LOTS} closed lots ({CLOSED_WEEKS} weeks, {FRIDAY_CLOSED} with Friday closed)")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
