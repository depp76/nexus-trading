"""server/strategy_state.py — the Strategy tab's research run on the server (roadmap 4-1 step 3).

What TrendFollowingTab and its TrendFollowingResearchThread keep, without widgets:
one research run at a time (services.strategy.run_research_job in a worker thread),
its progress line, a cancel that stops it at the loader's or the matrix's next check,
and the last finished result, which every browser sees until the next run replaces it
or 초기화 clears it. A failed or cancelled run keeps the last result, as on the desktop.

A run whose end is past DEV_END is the hold-out (trend_following.md 6-5, 9-23): the
load layer writes the ledger line (holdout_ledger.jsonl) before its first fetch, with
source "web_strategy_tab", exactly as the desktop's run does with "strategy_tab". Since
2026-12-18 (docs/ui.md 8.185) such a run is accepted only with `holdout_confirmed` -- the
page's confirmation window, which shows `holdout_history()` -- and its line carries the
conditions as sent and the confirmation time (`settings`).

The result lives in memory only (the desktop's did too): a server restart forgets it;
리포트 저장 is how a result is kept.

Locks: `_lock` over every field; the run itself holds none (it reads only its request).
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
import logging
import threading

from i18n import tr
from services import strategy as svc
from strategy.trend_following import DEV_END, MARKETS, SPEC_VERSION, StrategyParams, holdout_history

logger = logging.getLogger(__name__)

HOLDOUT_SOURCE = "web_strategy_tab"


class HoldoutNotConfirmed(ValueError):
    """A run past DEV_END without the page's confirmation (docs/ui.md 8.185)."""


class StrategyState:
    def __init__(self, clock=_dt.datetime.now, runner=None):
        self.version = 0                  # +1 whenever the result or the run's state changes
        self.running = False
        self.progress = ""                # the running job's last status line
        self.message = tr("준비됨", "Ready")   # the footer's line when no job runs
        self.error = ""                   # why the last run failed ("" after a success or a cancel)
        self.result = None                # the last finished ResearchResult
        self.target_sharpe = svc.DEFAULT_TARGET_SHARPE     # what the shown result is judged against
        self._view: dict | None = None
        self._clock = clock
        self._runner = runner or svc.run_research_job
        self._lock = threading.Lock()
        self._cancel = False
        self._job: tuple | None = None    # (request, target Sharpe) of the run start() accepted

    # --- readers ---
    def notice(self) -> dict:
        with self._lock:
            return {"type": "strategy", "version": self.version, "running": self.running,
                    "progress": self.progress, "error": self.error}

    def is_running(self) -> bool:
        with self._lock:
            return self.running

    def view(self) -> dict:
        """GET /api/strategy (before to_jsonable)."""
        with self._lock:
            return {"version": self.version, "running": self.running, "progress": self.progress,
                    "message": self.message, "error": self.error, "target_sharpe": self.target_sharpe,
                    "result": self._view}

    def detail(self, run_id: str, mult: float) -> dict | None:
        with self._lock:
            result = self.result
        return None if result is None else svc.run_detail(result, run_id, mult)

    def report(self) -> tuple[str, str] | None:
        """(file name, markdown) of the shown result; None without one."""
        with self._lock:
            result = self.result
        if result is None:
            return None
        return svc.report_filename(self._clock()), svc.report_markdown(result)

    def meta(self, params: StrategyParams | None = None) -> dict:
        """What the form needs: the rules with their descriptions at `params`, the markets,
        the condition choices and ranges, the windows."""
        return {
            "spec_version": SPEC_VERSION, "markets": list(MARKETS), "dev_start": svc.DEV_START, "dev_end": DEV_END,
            "today": self._clock().date(), "variants": svc.variants_view(params),
            "weekdays": svc.weekdays(), "cost_choices": [label for label, _ in svc.cost_choices()],
            "defaults": dataclasses.asdict(svc.TrendConditions()),
            "ranges": {"universe_size": svc.UNIVERSE_RANGE, "min_liquidity_eok": svc.LIQUIDITY_RANGE,
                       "max_positions": svc.POSITIONS_RANGE, "target_sharpe": svc.TARGET_SHARPE_RANGE},
            "target_mdd": svc.TARGET_MDD,
        }

    # --- a run ---
    def holdout_history(self) -> dict:
        """The hold-out ledger's openings so far (GET /api/strategy/holdout)."""
        return {**holdout_history(), "dev_end": DEV_END}

    def start(self, conditions: dict, markets, start: _dt.date, end: _dt.date,
              holdout_confirmed: bool = False) -> None:
        """Accept a run (TrendFollowingTab._on_run_clicked): ValueError for a form that
        cannot run, HoldoutNotConfirmed for one past DEV_END the page did not confirm,
        RuntimeError while another run goes. `run()` then does the work."""
        cond = svc.TrendConditions.from_dict(conditions)
        today = self._clock().date()
        if end > today:
            raise ValueError(tr(f"종료일은 오늘({today:%Y-%m-%d}) 이후일 수 없습니다",
                                f"The end cannot be after today ({today:%Y-%m-%d})"))
        errors = svc.validation_errors(cond, start, end)
        if errors:
            raise ValueError(" · ".join(errors.values()))
        req = svc.build_request(cond, markets, start, end)
        settings = None
        if req.allow_holdout:
            if not holdout_confirmed:
                raise HoldoutNotConfirmed(tr(f"{DEV_END:%Y-%m-%d} 이후를 포함한 실행은 홀드아웃 확인이 필요합니다",
                                             f"A run past {DEV_END:%Y-%m-%d} needs the hold-out confirmation"))
            settings = {"conditions": dataclasses.asdict(cond),
                        "confirmed_at": self._clock().isoformat(timespec="seconds")}
        with self._lock:
            if self.running:
                raise RuntimeError("a run is under way")
            self.running = True
            self._cancel = False
            self._job = (req, float(cond.target_sharpe), settings)
            self.progress = tr("시작하는 중...", "Starting...")
            self.error = ""
            self.version += 1

    def _say(self, text: str) -> None:
        with self._lock:
            self.progress = str(text)

    def _stopped(self) -> bool:
        return self._cancel

    def run(self) -> None:
        """The run start() accepted, in a worker thread; never raises."""
        with self._lock:
            job, self._job = self._job, None
        if job is None:
            return
        req, target, settings = job
        try:
            result = self._runner(req, progress=self._say, should_stop=self._stopped, source=HOLDOUT_SOURCE,
                                  **({"settings": settings} if settings else {}))
        except svc.ResearchCancelled:
            logger.info("Web Strategy run cancelled")
            self._finish(None, svc.cancelled_message(), "")
            return
        except Exception as e:
            # boundary: the run spans data loading and the engine; its text goes to the page.
            logger.warning("Web Strategy run failed", exc_info=True)
            self._finish(None, tr(f"실행 실패: {e}", f"Run failed: {e}"), str(e))
            return
        try:
            view = svc.result_view(result)
            # The message inside the try too: an error here left `running` set and every later
            # run refused with 409 until a restart (Fable review 2026-12-18).
            n_names = result.dataset_info.get("n_tickers", 0)
            window = f"{result.dataset_info.get('eval_start', '')} → {result.dataset_info.get('eval_end', '')}"
            skipped_ids = ", ".join(result.skipped)
            skipped = tr(f" · 건너뜀 {skipped_ids}", f" · skipped {skipped_ids}") if result.skipped else ""
            message = tr(f"완료 {result.created_at:%H:%M:%S} · 실행 {len(result.runs)}개 · 종목 {n_names}개 · {window}{skipped}",
                         f"Done {result.created_at:%H:%M:%S} · {len(result.runs)} runs · {n_names} names · {window}{skipped}")
        except Exception as e:
            # boundary: a result the page cannot show is a failed run, not a dead server.
            logger.error("Web Strategy result could not be shown", exc_info=True)
            self._finish(None, tr(f"실행 실패: {e}", f"Run failed: {e}"), str(e))
            return
        self._finish((result, view, target), message, "")

    def _finish(self, done, message: str, error: str) -> None:
        with self._lock:
            self.running = False
            self.progress = ""
            self.message = message
            self.error = error
            if done is not None:
                self.result, self._view, self.target_sharpe = done
            self.version += 1

    def cancel(self) -> bool:
        """Ask the run to stop at its next check; False when none runs."""
        with self._lock:
            if not self.running:
                return False
            self._cancel = True
            self.progress = tr("현재 단계가 끝나면 중지합니다...", "Stopping after the current step...")
            self.version += 1
            return True

    def clear(self) -> None:
        """초기화: back to the screen before any run; RuntimeError while one runs."""
        with self._lock:
            if self.running:
                raise RuntimeError("a run is under way")
            self.result = None
            self._view = None
            self.target_sharpe = svc.DEFAULT_TARGET_SHARPE
            self.message = tr("준비됨", "Ready")
            self.error = ""
            self.version += 1

    def stop(self) -> None:
        """At the server's shutdown: a run under way stops at its next check."""
        self._cancel = True
