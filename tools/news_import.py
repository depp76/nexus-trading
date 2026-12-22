"""Take the pilot's titles into news.db, so the nightly collection does not ask KIS for them again.

    python tools/news_import.py [cache/news_pilot/titles.db]

Run it once, after KIS's terms are confirmed and before NEXUS_NEWS_KIS=1 is set for the server
(docs/news_llm_plan.md 10.3): what is in news.db is backed up every week. A stock news.db already has is
left alone, so running it twice changes nothing.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.news.store import NewsStore  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Import the news pilot's titles into news.db.")
    ap.add_argument("path", nargs="?", default=os.path.join(paths.CACHE_DIR, "news_pilot", "titles.db"))
    args = ap.parse_args(argv)
    if not os.path.isfile(args.path):
        print(f"파일 없음: {args.path}")
        return 1
    paths.ensure_runtime_dirs()
    with NewsStore() as store:
        stocks, titles = store.import_pilot(args.path)
    print(f"{stocks}종목, 제목 {titles}건을 옮겼습니다: {paths.NEWS_DB_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
