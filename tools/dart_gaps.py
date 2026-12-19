"""Why DART data is missing from the 기업 정보 tab, by cause (docs/dart_llm_plan.md 2). No LLM.

    python tools/dart_gaps.py [--tickers 005930 ...] [--out report/dart_gaps_2026-12-19.md]

Reads dart.db read-only (and KRX's stock listing, to set ETFs, preferred shares and SPACs apart) and writes the counts (E1-E3, S1-S7: stocks and periods, reasons, five example
stocks each) to report/dart_gaps_<date>.md. Targets: the Universe's KOSPI / KOSDAQ stocks and
segment_targets.json, as the collector takes them. All logic is in data.dart.gaps.
"""
import argparse
import datetime as _dt
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.dart import gaps  # noqa: E402
from data.dart.readonly import open_readonly  # noqa: E402

REPORT_DIR = os.path.join(paths.BASE_DIR, "report")


def krx_listing() -> dict | None:
    """KRX's stock listing {code: name} (ETFs are not in it; codes as six characters), None when it cannot
    be read."""
    try:
        from data.listing import get_stock_listing
        df = get_stock_listing("KRX")
        return dict(zip(df["Code"].astype(str).str.zfill(6), df["Name"])) or None
    except Exception:  # kept broad: FinanceDataReader / network raise arbitrary types; the report goes on without
        logging.getLogger(__name__).warning("KRX stock listing not read", exc_info=True)
        return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Count why DART data is missing, by cause.")
    ap.add_argument("--tickers", nargs="*", help="stock codes (default: the segment targets)")
    ap.add_argument("--out", help="report file (default report/dart_gaps_<date>.md)")
    args = ap.parse_args(argv)
    conn = open_readonly(paths.DART_DB_FILE)
    if conn is None:
        print(f"dart.db 없음: {paths.DART_DB_FILE}")
        return 1
    targets = args.tickers or gaps.default_targets()
    if not targets:
        print("대상 종목 없음: Universe 캐시(universe_cache.json)와 segment_targets.json이 비어 있습니다.")
        return 1
    today = _dt.date.today()
    listing = krx_listing()
    if listing is None:
        print("KRX 상장 목록을 못 읽어 ETF · 우선주 · 스팩을 따로 세지 않습니다.")
    try:
        result = gaps.count_gaps(conn, targets, today, listing=listing)
    finally:
        conn.close()
    text = gaps.render_markdown(result, today)
    out = args.out or os.path.join(REPORT_DIR, f"dart_gaps_{today.isoformat()}.md")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    print(text.split("\n\n## ")[0])
    print(f"\n보고서: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
