"""The segment_locate pilot (docs/dart_llm_plan.md 6). Writes nothing to dart.db.

    python tools/llm_pilot_segments.py [-n 30] [--model qwen3.8:27b-mlx]
    python tools/llm_pilot_segments.py --regression [--receipts FILE]

Takes up to N periods, S2 first and then S1 periods with nothing in (data.dart.gaps), asks the local LLM
where each period's segment table is, reads the amounts there with the note parser and runs its check; with --regression, rule-ok note readings
instead (58, or the receipt numbers in FILE, one a line), to see whether the LLM would read them otherwise.
Each answer is kept in llm.db (the same input is not asked again). Report: report/llm_pilot_<date>.md
(…_regression_… for --regression; the model's name is added when it is not the default). Periods whose
document slice is not saved are skipped: DART is not asked for documents here.
"""
import argparse
import datetime as _dt
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.dart import gaps  # noqa: E402
from data.dart.readonly import open_readonly  # noqa: E402
from llm import pilot  # noqa: E402
from llm.client import DEFAULT_MODEL, OllamaClient, Settings  # noqa: E402
from llm.store import LlmStore  # noqa: E402

REPORT_DIR = os.path.join(paths.BASE_DIR, "report")


def _run(args, conn, client, store, today) -> list:
    """The cases of this run, each asked and read in turn."""
    targets = args.tickers or gaps.default_targets()
    if args.regression:
        receipts = None
        if args.receipts:
            with open(args.receipts, encoding="utf-8") as f:
                receipts = [line.strip() for line in f if line.strip()]
        cases = pilot.regression_cases(conn, targets, receipts=receipts)
    else:
        cases = pilot.problem_cases(conn, targets, args.n, today)
    print(f"{len(cases)}건, 모델 {client.model}")
    results = []
    for i, case in enumerate(cases, 1):
        r = pilot.run_case(conn, paths.DART_CACHE_DIR, client, store, case, regression=args.regression)
        secs = "캐시" if r.cached else ("" if r.seconds is None else f"{r.seconds:.1f}s")
        print(f"[{i}/{len(cases)}] {case.stock} {case.name} {case.fiscal_year} Q{case.fiscal_q} "
              f"{case.rule}: {r.outcome} {secs} {r.detail[:80]}")
        results.append(r)
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pilot: the LLM places segment tables, the parser reads and checks.")
    ap.add_argument("-n", type=int, default=30, help="periods at most (default 30): S2 first, then S1 with nothing in")
    ap.add_argument("--model", help="model (default NEXUS_LLM_MODEL or qwen4:35b-a3b)")
    ap.add_argument("--regression", action="store_true", help="rule-ok note readings instead of S1 / S2")
    ap.add_argument("--receipts", help="with --regression: a file of receipt numbers, one a line")
    ap.add_argument("--tickers", nargs="*", help="stock codes (default: the segment targets)")
    ap.add_argument("--out", help="report file")
    args = ap.parse_args(argv)
    try:
        client = OllamaClient(Settings.from_env(model=args.model))
    except ValueError as e:
        print(f"설정 오류: {e}")
        return 1
    today = _dt.date.today()
    with client:
        conn = open_readonly(paths.DART_DB_FILE)
        if conn is None:
            print(f"dart.db 없음: {paths.DART_DB_FILE}")
            return 1
        try:
            paths.ensure_runtime_dirs()
            store = LlmStore(paths.LLM_DB_FILE)
            try:
                results = _run(args, conn, client, store, today)
            finally:
                store.close()
        finally:
            conn.close()
    text = pilot.render_markdown(results, client.model, args.regression, today)
    suffix = "_regression" if args.regression else ""
    if client.model != DEFAULT_MODEL:
        suffix += "_" + re.sub(r"[^\w.-]+", "-", client.model)
    out = args.out or os.path.join(REPORT_DIR, f"llm_pilot{suffix}_{today.isoformat()}.md")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    print(f"\n보고서: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
