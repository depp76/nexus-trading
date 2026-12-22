"""The local LLM's labels of the news titles (docs/news_llm_plan.md 10.8), by hand. On the Mac mini.

    python tools/news_labels.py run                       # label what is not yet, as the server does at night
    python tools/news_labels.py sheet [-n 300] [--from D] [--to D]   # a random sample to mark, without the labels
    python tools/news_labels.py score cache/news_label/sheet_....csv

In the sheet's 표시: x = 투자와 무관, ! = 숨기면 안 되는 중요한 기사, 비움 = 어느 쪽도 아님.
`run` can be stopped (Ctrl+C) and run again: what is labelled is kept.
"""
import argparse
import datetime as _dt
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data_fetcher import kr_stock_names, news_labels_of_stock, now_kst  # noqa: E402
from data.news.store import NewsStore  # noqa: E402
from llm import news_labels  # noqa: E402
from llm.client import Settings  # noqa: E402
from llm.tasks.news_label import TASK_VERSION  # noqa: E402
from services import news  # noqa: E402

MAX_HIDDEN_VITAL, MIN_FOUND = 0.02, 0.80          # when the labels may fold titles (plan 10.8)


def _day(text: str) -> _dt.datetime:
    return _dt.datetime.combine(_dt.date.fromisoformat(text), _dt.time(), news.KST)


def _score_text(s: news_labels.Score) -> str:
    hidden = len(s.hidden_vital) / s.vital if s.vital else None
    found = s.folded_useless / s.useless if s.useless else None
    lines = [f"행 {s.rows} · 중요(!) {s.vital} · 무관(x) {s.useless}",
             f"중요한 기사를 접음: {len(s.hidden_vital)}/{s.vital}" + ("" if hidden is None else f" = {hidden:.1%} (기준 {MAX_HIDDEN_VITAL:.0%} 이하)"),
             f"무관한 기사를 접음: {s.folded_useless}/{s.useless}" + ("" if found is None else f" = {found:.1%} (기준 {MIN_FOUND:.0%} 이상)"),
             f"표시하지 않은 기사를 접음: {s.folded_other}"]
    if s.missing or s.changed:
        lines.append(f"채점하지 못한 행: 기사 없음 {s.missing} · 제목 바뀜 {s.changed}")
    if s.unlabelled:
        lines.append(f"아직 AI 판정이 없는 행 {s.unlabelled}: `run`을 먼저 끝내세요. 3개월이 지난 기사는 `run`도 분류하지 않습니다.")
    if s.missing or s.changed or s.unlabelled:
        lines.append("판정 보류: 표본이 온전하지 않습니다. 채울 수 없는 행이면 새 표본(`sheet`)을 만드세요.")
    elif hidden is not None and found is not None:
        lines.append("기준 통과" if hidden <= MAX_HIDDEN_VITAL and found >= MIN_FOUND else "기준 미달")
    for head, rows in (("접힌 중요 기사", s.hidden_vital), ("놓친 무관 기사", s.missed)):
        lines += ["", head, *("- " + r for r in rows)] if rows else []
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("run")
    sheet = sub.add_parser("sheet")
    sheet.add_argument("-n", type=int, default=300)
    sheet.add_argument("--from", dest="start", type=_day)
    sheet.add_argument("--to", dest="end", type=_day, help="this day is not included")
    sheet.add_argument("--seed", type=int, default=0)
    sub.add_parser("score").add_argument("sheet")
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
            folder = os.path.join(paths.CACHE_DIR, "news_label")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, f"sheet_{now:%Y%m%d_%H%M%S}.csv")
            n = news_labels.write_sheet(path, store, companies, args.start or start,
                                        args.end or now.replace(tzinfo=news.KST), args.n, args.seed)
            print(f"{n}행: {path}")
            return 0
        if args.command == "score":
            try:
                model = Settings.from_env().model
                got = news_labels.score(args.sheet, store, companies, lambda c: news_labels_of_stock(c, TASK_VERSION, model))
            except (OSError, ValueError) as e:
                print(e)
                return 1
            print(f"모델 {model} · 작업 버전 {TASK_VERSION}")
            print(_score_text(got))
            return 0
    result = news_labels.LabelResult()
    try:
        news_labels.run(companies, start, result=result)
    except KeyboardInterrupt:
        result.status = "cancelled"
    print(f"{result.status}: 분류 {result.labelled} · 남음 {result.waiting}" + (f" · {result.error}" if result.error else ""))
    return 0 if result.status == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
