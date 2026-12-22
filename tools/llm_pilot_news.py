"""The news pilot (docs/news_llm_plan.md 9-10). Writes only to its own folder (default cache/news_pilot/).

    python tools/llm_pilot_news.py collect --stocks 005930 053800 006110   # titles from KIS (the Mac mini only)
    python tools/llm_pilot_news.py sheet [--stocks ...] [--from D --to D]  # all titles, to mark the real events on
    python tools/llm_pilot_news.py run [--stocks ...] [--from D --to D] [--model M ...] [--labels sheet.csv]

`collect` asks KIS only when NEXUS_NEWS_KIS=1 (KIS's terms confirmed, plan 8); run it again to go on where
it stopped. Fill the sheet's 사건번호 (one number per real event) before reading any model answer. `run` asks
the models one after another (default: NEXUS_LLM_MODEL, then qwen3.8:27b-mlx) and writes one report each.
The folder holds the titles and the answers: delete it when the pilot is over (six months at most, plan 8).
"""
import argparse
import datetime as _dt
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

import paths  # noqa: E402
from data.news import kis_titles  # noqa: E402
from data.news.pilot_store import PilotStore  # noqa: E402
from llm import news_pilot  # noqa: E402
from llm.client import LlmError, OllamaClient, Settings  # noqa: E402
from llm.store import LlmStore  # noqa: E402
from services import news  # noqa: E402

COMPARE_MODEL = "qwen3.8:27b-mlx"
MAX_CALLS = 500              # a stock and a run; the walk goes on from there the next time


def _listed_names() -> dict:
    """{code: name} of the KRX listing."""
    from data.listing import get_stock_listing
    listing = get_stock_listing("KRX-DESC")
    return {str(c): str(n) for c, n in zip(listing["Code"], listing["Name"])}


def collect(args, store: PilotStore) -> int:
    if os.name == "nt":
        print("KIS는 맥미니에서만 조회합니다.")
        return 1
    if not kis_titles.allowed():
        print(f"{kis_titles.ALLOW_ENV}=1이 없습니다. KIS 이용 조건을 확인한 뒤 설정하세요(docs/news_llm_plan.md 8장).")
        return 1
    have = {s.code for s in store.stocks()}
    wanted = [c for c in args.stocks or [] if c not in have]
    if wanted:
        names = _listed_names()
        unknown = [c for c in wanted if c not in names]
        if unknown:
            print("상장 목록에 없는 코드: " + " ".join(unknown))
            return 1
        now = _dt.datetime.now(kis_titles.KST).replace(microsecond=0)
        start = _dt.datetime.combine(news.window_start(now.date()), _dt.time(), kis_titles.KST)
        for code in wanted:
            longer = sorted(n for n in set(names.values()) if names[code] in n and n != names[code])
            store.add_stock(code, names[code], longer, start, now)
    failed = 0
    for s in _chosen(store, args):
        if s.progress.status == "partial":
            seen = {t.id for t in store.titles(s.code)}
            try:
                kis_titles.collect(s.code, s.start, s.progress, max_calls=args.max_calls, seen=seen,
                                   on_page=lambda new, progress, code=s.code: store.save_page(code, new, progress))
            except kis_titles.RateLimited as e:
                print(f"{s.name}: {e}. 여기서 멈춥니다. 나중에 다시 실행하면 이어 받습니다.")
                return 1
        p = s.progress
        failed += p.status == "partial"
        print(f"{s.code} {s.name}: 제목 {len(store.titles(s.code))} · 호출 {p.calls} · {p.status}"
              + (f" · 제외 행 {p.dropped}" if p.dropped else "") + (f" · 공백 {len(p.gaps)}초" if p.gaps else "")
              + (f" · {p.error}" if p.error else ""))
    return 1 if failed else 0


def _chosen(store: PilotStore, args) -> list:
    return [s for s in store.stocks() if not args.stocks or s.code in args.stocks]


def _inputs(store: PilotStore, args) -> list:
    """(StockRow, Company, titles of the asked dates) of each chosen stock."""
    out = []
    for s in _chosen(store, args):
        titles = [t for t in store.titles(s.code)
                  if (args.start is None or t.at.date() >= args.start) and (args.end is None or t.at.date() <= args.end)]
        out.append((s, news.Company(s.code, s.name, tuple(s.longer_names)), titles))
    return out


def _period(args, inputs: list) -> str:
    first = args.start or min(s.start.date() for s, _, _ in inputs)
    last = args.end or max(s.end.date() for s, _, _ in inputs)
    return f"{first}_{last}"


def sheet(args, store: PilotStore) -> int:
    inputs = _inputs(store, args)
    if not inputs:
        print("수집한 종목이 없습니다. 먼저 collect를 실행하세요.")
        return 1
    path = os.path.join(args.work, f"sheet_{_period(args, inputs)}.csv")
    if os.path.exists(path):
        print(f"이미 있습니다(덮어쓰지 않음): {path}")
        return 1
    n = news_pilot.write_sheet(path, [(company, titles) for _, company, titles in inputs])
    print(f"제목 {n}건: {path}\n주요 사건마다 번호를 정해 사건번호 칸에 적으세요(종목당 최대 10건, 같은 사건은 같은 번호).")
    return 0


def run(args, store: PilotStore) -> int:
    if not kis_titles.allowed():                      # KIS's titles go to no model without leave either (plan 6)
        print(f"{kis_titles.ALLOW_ENV}=1이 없습니다. 저장된 KIS 제목도 모델에 넘기지 않습니다(docs/news_llm_plan.md 6장).")
        return 1
    inputs = _inputs(store, args)
    if not inputs:
        print("수집한 종목이 없습니다. 먼저 collect를 실행하세요.")
        return 1
    try:
        marked = news_pilot.read_sheet(args.labels) if args.labels else None
        settings = [Settings.from_env(model=m) for m in args.model or (None, COMPARE_MODEL)]
    except (OSError, ValueError) as e:
        print(f"설정 오류: {e}")
        return 1
    failed = 0
    llm = LlmStore(os.path.join(args.work, "llm.db"))
    try:
        for s in {s.model: s for s in settings}.values():
            failed += _run_model(args, s, llm, inputs, marked)
    finally:
        llm.close()
    return 1 if failed else 0


def _run_model(args, settings: Settings, llm: LlmStore, inputs: list, marked) -> int:
    results, peak, stopped = [], 0, 0
    with OllamaClient(settings) as client:
        asker = news_pilot.Asker(client, llm)
        for row, company, titles in inputs:
            try:
                r = news_pilot.run_stock(asker, company, titles, settings.num_ctx)
            except news_pilot.ModelStopped as e:
                print(f"{settings.model}: 응답이 없어 멈춥니다 — {e}")
                stopped = 1
                break
            r.status, r.gaps = row.progress.status, row.progress.gaps
            results.append(r)
            try:
                peak = max([peak] + [int(m.get("size") or 0) for m in client.loaded()])
            except LlmError:
                pass                                  # the memory figure only
            print(f"{settings.model} {company.name}: 제목 {len(titles)} → 묶음 {len(r.selection.groups)} → "
                  f"사건 {len(r.final)} (탈락 {len(r.rejected)}, 실패 {r.failed})")
    if not results:
        return 1
    model = re.sub(r"[^\w.-]+", "-", settings.model)
    path = os.path.join(args.work, f"report_{_period(args, inputs)}_{model}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write(news_pilot.render_markdown(results, settings.model, _period(args, inputs).replace("_", " ~ "), peak, marked))
    print(f"보고서: {path}")
    failed = sum(r.failed for r in results)
    if failed:
        print(f"{settings.model}: 답을 얻지 못한 요청 {failed}건. 보고서는 일부 결과입니다.")
    return 1 if stopped or failed else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pilot: major news per stock from titles, by the local LLM.")
    ap.add_argument("command", choices=("collect", "sheet", "run"))
    ap.add_argument("--stocks", nargs="*", help="KR stock codes (default: every stock collected)")
    ap.add_argument("--from", dest="start", type=_dt.date.fromisoformat, help="first day (sheet, run)")
    ap.add_argument("--to", dest="end", type=_dt.date.fromisoformat, help="last day (sheet, run)")
    ap.add_argument("--model", nargs="*", help="models, asked one after another")
    ap.add_argument("--labels", help="the filled sheet (run): adds the share of missed events")
    ap.add_argument("--max-calls", type=int, default=MAX_CALLS, help="KIS calls a stock at most (collect)")
    ap.add_argument("--work", default=os.path.join(paths.CACHE_DIR, "news_pilot"), help="the pilot's folder")
    args = ap.parse_args(argv)
    paths.ensure_runtime_dirs()
    store = PilotStore(os.path.join(args.work, "titles.db"))
    try:
        return {"collect": collect, "sheet": sheet, "run": run}[args.command](args, store)
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
