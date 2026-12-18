"""server/signals_state.py — the Trading Universe's 전략 신호 runs on the server (docs/ui.md 8.95).

What UniverseTab's SignalPicksThread and SignalCache do, without widgets: one universe run
of a strategy variant at a time (strategy.signal_api.run_picks in a worker thread) over the
server's Universe rows, its progress line, and each variant's last run for the day it was
computed on (prices move overnight). Which variant a browser pins is the page's own state
(the desktop pins nothing at start either); the runs are shared by every browser.

Locks: `_lock` over every field; the run itself holds none.
"""
from __future__ import annotations

import datetime as _dt
import logging
import threading

from i18n import tr
from strategy import signal_api

logger = logging.getLogger(__name__)

TOP_N = 10          # UniverseTab.SIGNAL_TOP_N


def picks_view(picks) -> dict:
    """A SignalPicks as the page shows it: the two lists' tickers with their tags and
    tooltips (UniverseTab._on_signals_finished) and the status line (_signal_status)."""
    vid = picks.variant_id
    words = signal_api.labels(vid)

    def side(names, tag):
        return [{"ticker": s.ticker, "name": s.name, "rank": i, "tag": f"{vid} {tag} {i}", "tip": s.value_label}
                for i, s in enumerate(names, 1)]
    regime = ""
    if picks.uses_regime and picks.regime_on is not None and words.regime_name:
        regime = (tr(f" · {words.regime_name} 켜짐", f" · {words.regime_name} on") if picks.regime_on else
                  tr(f" · {words.regime_name} 꺼짐: 전략상 신규 매수 보류",
                     f" · {words.regime_name} off: no new entries under this strategy"))
    status = tr(
        f"{vid} 전략 신호 {picks.as_of:%Y-%m-%d} 기준: {words.top_what} {len(picks.top)}/{picks.n_top_candidates}, "
        f"{words.bottom_what} {len(picks.bottom)}/{picks.n_bottom_candidates} 고정 (유니버스 {picks.n_universe}, "
        f"유동성 통과 {picks.n_liquid}){regime}. 연구용 신호이며 매매 권유가 아닙니다.",
        f"{vid} signals as of {picks.as_of:%Y-%m-%d}: {words.top_what} {len(picks.top)}/{picks.n_top_candidates}, "
        f"{words.bottom_what} {len(picks.bottom)}/{picks.n_bottom_candidates} pinned (universe {picks.n_universe}, "
        f"liquid {picks.n_liquid}){regime}. Research signals, not advice.")
    return {"variant": vid, "as_of": picks.as_of, "top": side(picks.top, words.top_tag),
            "bottom": side(picks.bottom, words.bottom_tag), "status": status}


class SignalsState:
    def __init__(self, rows, clock=_dt.datetime.now, runner=None):
        """`rows()` gives the Universe's stock rows (UniverseState.stock_rows)."""
        self._rows = rows
        self._clock = clock
        self._runner = runner or signal_api.run_picks
        self._lock = threading.Lock()
        self.version = 0
        self.running = ""               # the variant being computed, "" for none
        self.progress = ""
        self.error = ""                 # the last run's failure ("" after a success)
        self._runs: dict[str, tuple[_dt.date, dict]] = {}
        self._picks: dict[str, tuple[_dt.date, object]] = {}   # the SignalPicks behind each view (전략 점검's ranks)

    def notice(self) -> dict:
        with self._lock:
            return {"type": "signals", "version": self.version, "running": self.running,
                    "progress": self.progress, "error": self.error}

    def variants(self) -> list[dict]:
        return [{"id": v, "title": signal_api.title(v), "markets": list(signal_api.markets(v))}
                for v in signal_api.variants()]

    def view(self) -> dict:
        """GET /api/universe/signals (before to_jsonable): today's runs by variant."""
        today = self._clock().date()
        with self._lock:
            runs = {v: view for v, (day, view) in self._runs.items() if day == today}
            return {"version": self.version, "running": self.running, "progress": self.progress,
                    "error": self.error, "runs": runs}

    def picks_for(self, vid: str):
        """Today's universe run of `vid` (a SignalPicks), or None: the MA chart's 전략 점검 reads a
        stock's rank from it (ui/strategy_check_section.py read the Universe tab's SignalCache)."""
        today = self._clock().date()
        with self._lock:
            hit = self._picks.get(vid)
            return hit[1] if hit and hit[0] == today else None

    def start(self, vid: str) -> str:
        """"started" (the caller schedules run()), "running" (this variant is already being
        computed: wait for its notice, schedule nothing -- codex.md 2026-12-18 P1), "cached"
        (today's run is there) or "busy" (another variant runs). ValueError for an unknown variant."""
        if vid not in signal_api.variants():
            raise ValueError(f"unknown variant {vid}")
        with self._lock:
            hit = self._runs.get(vid)
            if hit and hit[0] == self._clock().date():
                return "cached"
            if self.running:
                return "running" if self.running == vid else "busy"
            self.running, self.progress, self.error = vid, "", ""
            self.version += 1
        return "started"

    def run(self, vid: str) -> None:
        """The run start() accepted, in a worker thread."""
        def progress(text: str) -> None:
            with self._lock:
                self.progress = text
        try:
            items = signal_api.universe_rows(self._rows(), vid)
            if not items:
                ms = "/".join(signal_api.markets(vid))
                raise ValueError(tr(f"계산할 {ms} 종목이 없습니다 -- 유니버스 시세를 받은 뒤 다시 시도하세요",
                                    f"no {ms} rows to compute -- try again once the universe has loaded"))
            picks = self._runner(items, vid, n=TOP_N, progress=progress)
            view = picks_view(picks)
            with self._lock:
                self._runs[vid] = (self._clock().date(), view)
                self._picks[vid] = (self._clock().date(), picks)
                self.error = ""
        except Exception as e:
            # boundary: the run must always end; the error is shown on the page.
            logger.warning("Signal run %s failed", vid, exc_info=True)
            with self._lock:
                self.error = str(e) or type(e).__name__
        finally:
            with self._lock:
                self.running, self.progress = "", ""
                self.version += 1
