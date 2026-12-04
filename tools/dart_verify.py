"""Check the collected dart.db against the 2025 figures of the plan-7 verification stocks
(docs/dart_db_plan_2026-11-26.md 8). Moved here from tests/test_dart.py on 2026-12-01:
a unit test may not read the user's dart.db or DART key (TESTING.md 4; reviews/codex.md and
gemini.md 2026-12-01), so this check runs on request against the real data instead.

    python tools/dart_verify.py [--db PATH]

Fill the DB first with `tools/dart_sync.py --backfill --tickers 005930 000660 005380 043260 036930`.
Read-only: no API call, nothing written, the DB is never migrated (works on a read-only copy).
Exit code 0 when every value matches, 1 on a mismatch, 2 when the check cannot run.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.dart import query, readonly, store  # noqa: E402

# 2025 quarterly revenue / operating income (KRW, consolidated) of the plan-7
# verification stocks, checked on 2026-11-26 against each report's own income
# statement table (document.xml; Q4 = annual - Q3 cumulative of those tables).
EXPECTED_2025 = {
    "000660": {"revenue": [17639141000000, 22231952000000, 24448929000000, 32826653000000],
               "op_income": [7440504000000, 9212851000000, 11383390000000, 19169574000000]},
    "005380": {"revenue": [44407761000000, 48286677000000, 46721448000000, 46838586000000],
               "op_income": [3633609000000, 3601597000000, 2537266000000, 1695379000000]},
    "005930": {"revenue": [79140503000000, 74566317000000, 86061747000000, 93837371000000],
               "op_income": [6685272000000, 4676057000000, 12166062000000, 20073660000000]},
    "036930": {"revenue": [120846474023, 78792213478, 58773454725, 52280442586],
               "op_income": [33907650658, 6575447323, 3355821494, -12581107733]},
    "043260": {"revenue": [59265858353, 56551289696, 55603044857, 60156842864],
               "op_income": [1599388705, 1322860055, 539736800, 4089437148]},
}


def verify(conn) -> tuple[list[str], list[str]]:
    """(mismatches, stocks not collected yet) of `conn` against EXPECTED_2025."""
    bad, missing = [], []
    for code, metrics in EXPECTED_2025.items():
        rows = query.get_financials(code, conn=conn)
        if not rows:
            missing.append(code)
            continue
        got = {(r["metric"], r["fiscal_q"]): r["value_q"] for r in rows if r["fiscal_year"] == 2025}
        for metric, values in metrics.items():
            for q, want in enumerate(values, start=1):
                if got.get((metric, q)) != want:
                    bad.append(f"{code} {metric} 2025 Q{q}: {got.get((metric, q))} != {want}")
    return bad, missing


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check dart.db against the 2025 verification figures.")
    ap.add_argument("--db", default=paths.DART_DB_FILE, help="dart.db to check (default: the app's)")
    args = ap.parse_args(argv)
    conn = readonly.open_readonly(args.db, migrate=False)      # the user's data: never migrated here
    if conn is None:
        print(f"no dart.db at {args.db}")
        return 2
    try:
        if not store.schema_is_current(conn):
            print("dart.db is at an older schema; run the collector once to migrate it")
            return 2
        bad, missing = verify(conn)
    finally:
        conn.close()
    for line in bad:
        print("MISMATCH", line)
    if missing:
        print("not collected yet:", ", ".join(missing))
    checked = len(EXPECTED_2025) - len(missing)
    print(f"{checked} stocks checked, {len(bad)} mismatches")
    if bad:
        return 1
    return 2 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
