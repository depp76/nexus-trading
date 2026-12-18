"""services/dart_sync.py — DART auto collection without Qt (desktop removal stage A, 2026-12-18).

The desktop app's `ui/dart_sync_thread.py` (`DartSyncThread` + `DartAutoSync`,
docs/dart_db_plan_2026-11-26.md 11, docs/ui.md 8.33) moved here for the web server
(`server/dart_state.py`), rule for rule:

- `run_once`: one run -- bring dart.db's schema up to date, read the collection
  status, stop at once when today's calls are spent, ask the daily rule
  (`data.dart.sync.is_due`: at start unless a run finished after 19:00 KST today,
  later only after 19:00) unless `force`, then `run_sync("auto", "server")`;
- `next_run`: what follows a run -- a run that got anything is followed by
  another a minute later (`CONTINUE_S`, keep collecting while there is work); today's
  limit spent (our count or DART's 020) waits for a minute past midnight KST; a run
  skipped because another collector held the lock looks again in 5 minutes; else
  the 30-minute check;
- `view`: the status line the page shows (the desktop's header label and the limit
  line), Korean only (user decision 2026-12-18: the web has no English).

Nothing here starts a thread or sleeps: the server's loop does (server/app.py).
"""
from __future__ import annotations

import datetime as _dt
import logging

from data_fetcher import (
    DART_DAILY_LIMIT, dart_collection_status, dart_is_due, dart_is_initial_load, ensure_dart_schema, kst_now,
    run_dart_sync,
)

logger = logging.getLogger(__name__)

TRIGGER = "server"                # sync_run.trigger of the server's runs
START_DELAY_S = 10                # plan 11-1: after the first Universe load, 10 s more
CHECK_INTERVAL_S = 30 * 60        # plan 11-2
RETRY_AFTER_SKIP_S = 5 * 60       # another collector held the lock
CONTINUE_S = 60                   # pause between runs while there is still work
AFTER_MIDNIGHT_S = 60             # the limit resets at 00:00 KST; resume a minute later


def run_once(at_start: bool, force: bool = False, *, cancel=None, on_started=None, on_progress=None,
             universe_codes=None, runner=None, status_reader=None, due=None, schema_check=None) -> dict:
    """One collection run (the server's DartState.run). Returns {"status", "error", "result", "info"}:
    `status` is run_sync's ("done", "partial", "skipped", "no_key", "failed"), "limit" when
    today's calls were already spent or "not_due"; `info` the status read after the run.
    `on_started(info)` is called once a run really starts, `on_progress(done, total, msg)`
    with run_sync's progress. Never raises."""
    runner = runner or run_dart_sync
    status_reader = status_reader or dart_collection_status
    due = due or dart_is_due
    schema_check = schema_check or ensure_dart_schema
    out = {"status": "failed", "error": None, "result": None, "info": None}
    try:
        schema_check()            # readers never migrate dart.db (review fable 2026-12-12 #11)
        info = status_reader()
        out["info"] = info
        if info.get("calls_left", 1) <= 0:
            out["status"] = "limit"
            return out
        due_error = info.get("last_auto_error")
        if due_error is None:
            due_error = info.get("last_error")
        # A start with a backlog left (periods without financials, the list backfill not
        # done) runs even after tonight's run: the "carry on" state of the server that just
        # restarted lived only in its memory (Fable review 2026-12-18). One run; what follows
        # it is next_run's (got something -> carry on forced, else the daily rule).
        backlog = at_start and (info.get("periods_pending", 0) > 0 or not info.get("list_done", True))
        if not force and not backlog and not due(info.get("last_run"), info.get("last_status"), kst_now(),
                                                 at_start, due_error):
            out["status"] = "not_due"
            return out
        if on_started is not None:
            on_started(info)
        kwargs = {"cancel": cancel, "on_progress": on_progress}
        if universe_codes is not None:
            kwargs["universe_codes"] = universe_codes
        res = runner("auto", TRIGGER, **kwargs)
        out.update(status=res.status, error=res.error, result=res)
        out["info"] = status_reader()
    except Exception as e:
        # boundary: a run's failure is its outcome, shown on the page; the loop goes on.
        logger.exception("DART auto sync failed")
        out.update(status="failed", error=f"{type(e).__name__}: {e}")
    return out


def universe_codes(rows) -> list[str]:
    """The Universe rows' KOSPI/KOSDAQ stock codes in the table's order (what
    data.dart.sync.universe_priority reads from the desktop's universe_cache.json)."""
    out, seen = [], set()
    for r in rows or ():
        if isinstance(r, dict) and not r.get("is_index") and r.get("market") in ("KOSPI", "KOSDAQ") and r.get("ticker"):
            code = str(r["ticker"]).zfill(6)
            if code not in seen:
                seen.add(code)
                out.append(code)
    return out


# ---- what follows a run ----------------------------------------------------------------

def seconds_until_limit_reset(now: _dt.datetime | None = None) -> float:
    """Seconds from `now` (KST) to AFTER_MIDNIGHT_S past the next 00:00 KST."""
    now = now or kst_now()
    nxt = ((now + _dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
           + _dt.timedelta(seconds=AFTER_MIDNIGHT_S))
    return max(1.0, (nxt - now).total_seconds())


def stop_reason(out: dict) -> str | None:
    res = out.get("result")
    return getattr(res, "stop_reason", None) if res is not None else None


def limit_reached(out: dict) -> bool:
    """Whether a run's outcome means today's API limit is spent: our own count
    (daily_limit) or DART's 020 (server_limit), from the run's structured stop
    reason (review_codex 4 P2); without a result, from the status read."""
    if out.get("status") == "limit":
        return True
    if out.get("status") != "partial":
        return False
    reason = stop_reason(out)
    if reason is not None:
        return reason in ("daily_limit", "server_limit")
    info = out.get("info") or {}
    return "daily limit" in (out.get("error") or "") or info.get("calls_left", 1) <= 0


def got_something(out: dict) -> bool:
    """A run that brought filings, financial periods or segments (and was not cut short
    by the shutdown): there may be more, so the next one follows soon."""
    res = out.get("result")
    if out.get("status") not in ("done", "partial") or res is None:
        return False
    if out.get("status") == "partial" and (stop_reason(out) == "cancelled" or (out.get("error") or "").lower()
                                           .startswith(("cancelled", "interrupted"))):
        return False
    return bool(res.filings_added or res.periods_fetched or res.segments_done)


def next_run(out: dict, now: _dt.datetime | None = None, forced: bool = False) -> tuple[float, bool, bool]:
    """(seconds to wait, at_start, force) for the run after `out` (DartAutoSync._on_done
    and its timers). `forced`: `out` was a forced run (a backlog carried on); a lock
    collision keeps it forced, or the retry would meet the daily rule -- tonight's run
    already done -- and leave the backlog to the next evening (codex.md 2026-12-18 P1;
    the desktop's DartAutoSync had the same gap). The limit and a cancel are checked by
    the retried run itself."""
    if out.get("status") == "skipped":
        return float(RETRY_AFTER_SKIP_S), True, forced
    if limit_reached(out):
        return seconds_until_limit_reset(now), False, True
    if got_something(out):
        return float(CONTINUE_S), False, True
    if forced and out.get("status") == "failed":
        # A forced run (the backlog carried on) that failed -- list.json down for a moment,
        # five period errors in a row: try again forced, or the daily rule (tonight's run
        # done) would leave the backlog to the next evening (Fable review 2026-12-18). The
        # retried run checks the limit and a cancel itself.
        return float(CHECK_INTERVAL_S), False, True
    return float(CHECK_INTERVAL_S), False, False


# ---- the page's status line ------------------------------------------------------------

_TRIGGER_NAMES = {"app": "앱", "cli": "CLI", "scheduler": "스케줄러", TRIGGER: "서버"}


def _short_time(iso: str | None) -> str:
    try:
        t = _dt.datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return "-"
    return f"{t:%m-%d %H:%M}"


def initial_pct(info: dict, done=None, total=None) -> int:
    """Share of all periods that have financials during the initial load (DartAutoSync._initial_pct):
    the periods fetched before this run from the status read at start, plus this run's backfill
    progress (`done` of `total`)."""
    fetched_before = max(0, (info.get("periods_total") or 0) - (info.get("periods_pending") or 0))
    if done is None or not total:
        all_ = info.get("periods_total") or 0
        return max(0, min(99, int(100 * fetched_before / all_))) if all_ > 0 else 0
    return max(0, min(99, int(100 * (fetched_before + done) / (fetched_before + total))))


def running_view(info: dict, progress: tuple | None) -> dict:
    """The line while a run goes: the initial load's share, else the count of new periods.
    Only the backfill ("financials ...") moves the share; "new financials ..." counts (the
    daily phase's handful would swing the share to 99 % and back)."""
    initial = dart_is_initial_load(info or {})
    done, total, msg = progress if progress else (None, None, "")
    if initial:
        backfill = msg.startswith("financials")
        pct = initial_pct(info or {}, done if backfill else None, total if backfill else None)
        return {"text": f"DART 초기 수집 {pct}%", "tip": "", "tone": ""}
    if msg.startswith(("financials", "new financials")) and done is not None:
        return {"text": f"DART 수집 중 {done:,}건", "tip": "", "tone": ""}
    return {"text": "DART 수집 중", "tip": "", "tone": ""}


def _limit_line(out: dict) -> str:
    if not limit_reached(out):
        return ""
    if stop_reason(out) == "server_limit":
        return "DART 서버가 오늘 호출 한도 초과(020)를 알려 수집을 멈췄습니다 · 자정(KST) 이후 자동으로 이어서 수집합니다"
    used = (out.get("info") or {}).get("calls_today") or DART_DAILY_LIMIT
    return f"DART 오늘 API 한도({used:,}건)를 모두 사용해 수집을 멈췄습니다 · 자정(KST) 이후 자동으로 이어서 수집합니다"


def done_view(out: dict, shown: str = "") -> dict:
    """The line for a finished run (DartAutoSync._render / _show_run). `shown` is the text
    on the page before (a skipped run keeps it). `limit` is the long limit line, or ""."""
    status = out.get("status")
    info = out.get("info") or {}
    res = out.get("result")
    err = out.get("error") or ""
    limit = _limit_line(out)
    if status == "limit":
        return {"text": "DART 한도 소진", "tip": "오늘 API 한도를 모두 사용함 · 자정(KST) 이후 이어서 수집",
                "tone": "warn", "limit": limit}
    if status == "partial" and limit:
        return {"text": "DART 한도 소진", "tip": f"오늘 API 한도를 모두 사용해 멈춤 · 자정(KST) 이후 이어서 수집 · {err}",
                "tone": "warn", "limit": limit}
    if status == "skipped":
        return {"text": shown or "DART 대기",
                "tip": "다른 수집(CLI·스케줄러·앱)이 진행 중이라 이번 실행은 건너뜀 · 5분 뒤 다시 확인",
                "tone": "", "limit": ""}
    from_db = status == "not_due"
    if from_db:
        # Nothing to do now: the newest finished run, whoever ran it (plan 12).
        status, res, err = info.get("last_run_status") or "", None, info.get("last_error") or ""
    who = _TRIGGER_NAMES.get(info.get("last_trigger") or "", "")
    by = f" · 실행: {who}" if from_db and who else ""
    if status == "done":
        added = res.filings_added if res is not None else (info.get("last_added") or 0)
        calls = res.calls if res is not None else (info.get("last_calls") or 0)
        tip = f"새 공시 {added:,}건 · 호출 {calls:,}건 · 오늘 남은 한도 {info.get('calls_left', 0):,}건" + by
        if info.get("periods_pending"):
            tip += f"\n재무 미수집 {info['periods_pending']:,}기간 (다음 실행에서 이어 받음)"
        return {"text": f"DART {_short_time(info.get('last_run'))}", "tip": tip, "tone": "", "limit": ""}
    if status == "partial":
        return {"text": "DART 일부 수집",
                "tip": f"한도·종료로 멈췄거나 일부 요청이 실패함, 다음 실행에서 이어 받음 · {err}" + by,
                "tone": "warn", "limit": ""}
    if status == "no_key":
        return {"text": "DART 키 없음", "tip": ".env에 DART_API_KEY를 넣으면 다음 실행부터 수집합니다.",
                "tone": "", "limit": ""}
    if status == "failed":
        return {"text": "DART 실패", "tip": (err.splitlines()[0] if err else "") + by, "tone": "danger", "limit": ""}
    return {"text": shown, "tip": "", "tone": "", "limit": ""}
