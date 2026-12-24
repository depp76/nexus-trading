"""Which news groups tell one event, by the local LLM (docs/news_llm_plan.md 10.11), by hand. On the Mac mini.

    python tools/news_stories.py run              # ask about the weeks not asked yet, as the server does at night
    python tools/news_stories.py sheet [-n 200]   # a random sample of the joins, to be checked

In the sheet's 표시: x = 다른 사건인데 합쳐짐. `run` can be stopped (Ctrl+C) and run again.
"""
import argparse
import datetime as _dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.news.store import NewsStore  # noqa: E402
from data_fetcher import kr_stock_names, now_kst  # noqa: E402
from llm import news_stories  # noqa: E402
from llm.client import Settings  # noqa: E402
from llm.news_labels import LabelResult  # noqa: E402
from services import news  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    sheet = sub.add_parser("sheet")
    sheet.add_argument("-n", type=int, default=200)
    sheet.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if not os.path.exists(paths.NEWS_DB_FILE):
        print(f"news.db가 없습니다: {paths.NEWS_DB_FILE}")
        return 1
    names = kr_stock_names()
    if not names:
        print("상장 목록을 받지 못했습니다. 잠시 뒤 다시 실행하세요.")
        return 1
    now = now_kst()
    start = _dt.datetime.combine(news.window_start(now.date()), _dt.time(), news.KST)
    with NewsStore() as store:
        companies = [news.company_of(c, names) for c in store.codes()]
        if args.command == "sheet":
            folder = os.path.join(paths.CACHE_DIR, "news_story")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"sheet_{now:%Y%m%d_%H%M%S}.csv")
            n, joins, before, after = news_stories.write_sheet(path, store, companies, start, Settings.from_env().model,
                                                               args.n, args.seed)
            print(f"기사 묶음 {before:,} → {after:,} · 합친 {joins:,}건 중 {n}행: {path}")
            return 0
    result = LabelResult()
    try:
        news_stories.run(companies, start, result=result)
    except KeyboardInterrupt:
        result.status = "cancelled"
    print(f"{result.status}: 주 {result.weeks} · 남음 {result.weeks_waiting}" + (f" · {result.error}" if result.error else ""))
    return 0 if result.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
