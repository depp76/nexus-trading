"""server/state.py — the server's one copy of the Universe rows.

Every browser reads the same rows; only the minute loop (app.py) writes them. The
full load and the tick are the desktop's (services.universe): load_universe at
start, then refresh_quotes every minute. A tick still running when the next minute
comes is skipped, not stacked. A failed part of a full load keeps the rows it had
(docs/ui.md 8.8); a failed tick keeps the rows and records the error.

The full load runs again after a load that missed a part or gave nothing (indices
alone used to count as loaded, and KOSPI / KOSDAQ never came) and at the first tick of
a new day (the members and the daily indicators move with the day). A missed part is
tried again RETRY_FIRST_S later, then twice as long each time up to RETRY_MAX_S, and
for as long as it takes; the minute loop wakes for that time, between the minutes'
:00 (app.py). At a boot the server used to start before the Mac's network, every
list and quote failed with a NameResolutionError, and the 10-minute retry hit the
failures the data layer remembers (an empty listing for 30 minutes, the quote and
daily-bar feeds put aside for 10): when the network was down at the failed load and
is up at the retry, those are forgotten first (services.network.forget_failures).
"Down at the failed load" is asked before the load and after it: a network that came
up while the load ran failed it all the same (code review/codex.md, gemini.md
2026-12-17). retry_status() says where it stands, for /api/health and the page.

One index without a row is no failed part (docs/ui.md 8.136): a load that brings
fewer index rows keeps the others' previous rows, as the desktop did, and the
indices with no row at all -- Yahoo's, when only Naver answered at the start -- are
asked again alone on the same schedule (services.universe.load_indices; the markets
are not loaded again for them), until each has a row.

The index rows' PER / PBR are summed here as on the desktop (services.index_valuation,
UniverseTab._value_indices): from the rows of a market that is on, from the members
fetched for one that is off (refresh_index_members: hourly, ten minutes after a
failure, docs/ui.md 8.131).

Two locks: `_lock` is held over a whole load or tick (network inside) so they never
overlap; `_state_lock` only over the fields snapshot() reads, so a reader gets one
consistent set and never iterates a dict a worker is writing (code review 2026-12-17).
"""
import datetime as _dt
import logging
import threading

from services import highlights as settings
from services import network as net
from services import universe as svc
from services.index_valuation import MEMBER_MARKETS, apply_index_valuation, has_members

logger = logging.getLogger(__name__)


def retry_delay(failures: int, first: float, most: float) -> float:
    """Seconds before the next try after `failures` failed loads in a row: `first`,
    then twice as long each time, never more than `most`."""
    return min(most, first * 2 ** max(0, failures - 1))


class UniverseState:
    RETRY_FIRST_S = 30              # a full load that missed a part is tried again this much later,
    RETRY_MAX_S = 300               # doubling each time up to this
    RETRY_BUSY_S = 5                # a retry that met a load under way looks again this much later
    INDEX_MEMBERS_S = 3600          # a switched-off market's members are fetched again after an hour,
    US_VALUATION_S = 6 * 3600       # the US indices' ratios (docs/ui.md 8.245), whatever markets are on
    INDEX_MEMBERS_RETRY_S = 600     # or after ten minutes when that failed

    def __init__(self, markets=None, clock=_dt.datetime.now, network_ok=None):
        # None: the markets saved in custom_settings.json (the page's toggles), else the default.
        self.markets = tuple(settings.load_markets() if markets is None else markets)
        self.rows: list = []
        self.updated_at: _dt.datetime | None = None
        self.error: str = ""          # the load's and the tick's, joined
        self.version = 0              # +1 whenever rows change: what the WebSocket announces
        self.loaded = False           # a full load has given rows
        self._clock = clock
        self._lock = threading.Lock()         # one load / tick at a time
        self._state_lock = threading.Lock()   # the fields below and above, never held over I/O
        self._progress: dict = {}
        self._load_error = ""
        self._tick_error = ""
        self._full_day: _dt.date | None = None        # the day of the last full load without a failed part
        self._retry_at: _dt.datetime | None = None    # when a load that missed a part is tried again
        self._failures = 0                            # full loads in a row that missed a part
        self._failed_parts: list = []
        self._missing_indices: list = []              # INDEX_TICKERS labels with no row after the last load
        # Called, in the load's thread, when a full load has put its index rows in before its
        # markets are done: app.py tells the browsers (docs/ui.md 8.243).
        self.on_indices = lambda: None
        self._stop = threading.Event()                # set at the server's shutdown: ends the wait for DNS
        # Looked up at the call, so a test's patch of services.network.dns_ready applies.
        self._network_ok = network_ok or (lambda: net.dns_ready())
        self._network_down = False                    # the network was down at the last failed load
        self.network_wait_since: _dt.datetime | None = None   # set while the start waits for DNS (app.py)
        self._members_lock = threading.Lock()         # one members fetch at a time
        self._index_members: dict = {"US": svc.load_us_valuation()}     # KR: rows; "US": the ratios themselves
        self._index_members_due: dict = {}
        # The user's 종목 추가 rows ({ticker: row}, custom_settings.json `added`): a full load
        # fetches the ones its markets did not bring, a market switched off keeps them
        # (UniverseTab.on_finished_all, _refetch_missing_added); the newest copy is in `rows`.
        self._added_rows: dict = {}

    def snapshot(self) -> dict:
        """What GET /api/universe answers (before to_jsonable)."""
        with self._state_lock:
            return {"rows": self.rows, "version": self.version, "loaded": self.loaded,
                    "updated_at": self.updated_at, "error": self.error, "markets": list(self.markets),
                    "progress": dict(self._progress), "retry": self._retry_status()}

    def notice(self) -> dict:
        """What the WebSocket announces: the rows' version and the error text. A browser
        asks for the rows again when either differs from what it shows, so a failure and
        a recovery reach it even when no row changed."""
        with self._state_lock:
            return {"type": "universe", "version": self.version, "error": self.error,
                    "status": self._status_key()}

    def retry_status(self) -> dict:
        """Where the start and the retries stand: waiting for the network, the failed
        loads in a row, the parts missing and when the next try is (None: none due)."""
        with self._state_lock:
            return self._retry_status()

    def seconds_to_retry(self, now: _dt.datetime | None = None) -> float | None:
        """Seconds until the next try of a load that missed a part, by this state's own
        clock (the one the retry's time was set with); None when none is due."""
        now = self._clock() if now is None else now
        with self._state_lock:
            at = self._retry_at
        return None if at is None else max(0.0, (at - now).total_seconds())

    def now(self) -> _dt.datetime:
        """This state's clock: what the minute loop reads, so its waits and the retry's
        time are on one clock."""
        return self._clock()

    def stop(self) -> None:
        """The server is going down: a wait for DNS under way ends now."""
        self._stop.set()

    def set_network_wait(self, since: _dt.datetime | None) -> None:
        with self._state_lock:
            self.network_wait_since = since

    # --- under _state_lock ---
    def _retry_status(self) -> dict:
        return {"waiting_for_network": self.network_wait_since is not None,
                "waiting_since": self.network_wait_since,
                "failures": self._failures, "failed_parts": list(self._failed_parts),
                "missing_indices": list(self._missing_indices),
                "network_down": self._network_down, "next_retry_at": self._retry_at}

    def _status_key(self) -> str:
        """What the WebSocket notice carries of retry_status(): it changes with every
        try, so the page asks again and shows the new count and time."""
        if self.network_wait_since is not None:
            return "network-wait"
        if self._retry_at is None:
            return ""
        return f"retry {self._failures} {self._retry_at.isoformat(timespec='seconds')}"

    def _on_progress(self, part: str, done: int, total: int) -> None:
        with self._state_lock:
            self._progress[part] = [done, total]

    def full_load(self) -> bool:
        """The whole Universe (indices + markets); True when the rows changed.
        Skipped (False) while another load or tick runs."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            return self._full_load()
        finally:
            self._lock.release()

    def set_markets(self, markets) -> None:
        """The page's market toggles (docs/ui.md 2.1): the markets switched on from now on.
        Rows are not touched here -- a load or tick may be running; apply_markets() moves
        them. The version moves, so every browser asks for the new list."""
        with self._state_lock:
            markets = tuple(markets)
            if markets == self.markets:
                return
            self.markets = markets
            self.version += 1

    def apply_markets(self) -> bool:
        """After set_markets: the rows of a market switched off go and the markets switched on with no rows are loaded
        alone (no indices). Waits for a load or tick under way; True when the rows changed.
        A market that failed is a failed part: the full load's retry brings it, after the
        network check a full load makes. A switched-off market's failure is no longer one
        (code review/gemini.md 2026-12-17 P1)."""
        with self._lock:
            with self._state_lock:
                markets, before = self.markets, self.rows
                rows = svc.rows_for_markets(before, markets)
                if self._added_rows:            # an added name stays, whatever its market
                    added = {t: svc.as_added(r, markets) for t, r in self._added_now(before).items()}
                    rows = svc.with_user_rows(rows, added, ())
                missing = svc.missing_markets(rows, markets) if self.loaded else []
            changed = len(rows) != len(before) or any(a is not b for a, b in zip(rows, before))
            failed: list = []
            network_down = False
            if missing:
                up_before = self._network_before_load()
                try:
                    got, failed = svc.load_universe(missing, include_indices=False, on_progress=self._on_progress)
                finally:
                    with self._state_lock:
                        self._progress = {}
                if got:
                    rows = svc.add_market_rows(rows, got, markets)
                    changed = True
                network_down = bool(failed) and not (up_before and self._network_ok())
            with self._state_lock:
                if self.markets != markets:      # switched again meanwhile: the next apply_markets moves them
                    return False
                # The failed parts: the indices' and the markets' still on and not loaded now.
                loaded_now = [m for m in missing if m not in failed]
                kept = [p for p in self._failed_parts
                        if (p == "Indices" or p in markets) and p not in loaded_now]
                parts = list(dict.fromkeys([*kept, *failed]))
                if failed:
                    self._failed_parts = parts
                    self._schedule(network_down)
                elif parts != self._failed_parts:
                    self._failed_parts = parts
                    if parts or self._missing_indices:
                        self._load_error = "; ".join(text for text in (
                            svc.failed_parts_text(parts) if parts else "",
                            svc.missing_indices_text(self._missing_indices) if self._missing_indices else "")
                            if text)
                        self._join_errors()
                    else:
                        self._schedule(False)    # nothing left to retry: the retry and its error end
                    self.version += 1            # the error text changed
                if not changed:
                    return False
                # A members refresh may have replaced the rows meanwhile: only the index
                # rows' sums, which _valued works out again.
                self.rows = self._valued(rows)
                self._changed()
                return True

    def _network_before_load(self) -> bool:
        """Is the network there before a load; the data layer's remembered failures are
        forgotten first when it is back after a load that failed without it."""
        up = self._network_ok()
        if self._network_down and up:
            # What failed then is not remembered now. The switched-off markets' members
            # too: their ten-minute wait after a failure started without a network.
            logger.info("Network is back: forgetting the data layer's failures before the retry")
            net.forget_failures()
            with self._state_lock:
                self._index_members_due.clear()
        return up

    def _full_load(self) -> bool:
        up_before = self._network_before_load()
        started = self._clock()
        brought = {}                    # {part: the rows the load itself brought for it}
        # One reading of the markets for the load and its merge: set_markets may switch them
        # meanwhile (apply_markets, waiting on _lock, moves the rows after this load), and a
        # second reading mixed the two (code review/gemini.md 2026-12-18 P1).
        with self._state_lock:
            markets = self.markets
        def on_part(part: str, got: list) -> None:
            brought[part] = got
            if part == "Indices" and got:
                self._put_indices(got)

        try:
            rows, failed = svc.load_universe(markets, include_indices=True, on_progress=self._on_progress,
                                             on_part=on_part)
        finally:
            with self._state_lock:
                self._progress = {}
        with self._state_lock:
            if rows and self.rows:
                rows = _merge_rows(self.rows, rows, failed, markets)
            # Some index rows came and others did not: those with no row (no previous one
            # either) are asked again alone. An index part that failed whole is a failed part.
            missing = svc.missing_indices(rows) if brought.get("Indices") and "Indices" not in failed else []
        if rows:
            rows = self._user_rows(rows)
        # Down before the load or after it: one that came up while the load ran failed it too.
        network_down = bool(failed or missing) and not (up_before and self._network_ok())
        with self._state_lock:
            self._failed_parts, self._missing_indices = list(failed), missing
            if not failed:
                self._full_day = started.date()     # every part came, whatever single index did not
            if rows:
                self._tick_error = ""
            self._schedule(network_down)
            if not rows:                # nothing came: the rows and their time stay as they are
                return False
            self.rows = self._valued(rows)
            self.loaded = True
            self._changed()
            saved = self.rows
        svc.save_universe_list(saved)     # outside the state lock: a file write
        return True

    def _put_indices(self, got: list) -> None:
        """A full load's index rows, shown as soon as they are in: the markets take most of a
        minute more (code review/codex.md 2026-12-26 P1). The stock rows stay as they are and
        `loaded` waits for the whole load, as its failed parts and the retry do."""
        with self._state_lock:
            self.rows = self._valued(_with_indices(self.rows, got))
            self._changed()
        self.on_indices()

    def _added_now(self, rows: list) -> dict:
        """{ticker: row} of the added tickers: the copy in `rows`, else the last one kept."""
        here = {r.get("ticker"): r for r in rows if r.get("ticker") in self._added_rows}
        return {t: here.get(t, r) for t, r in self._added_rows.items()}

    def _user_rows(self, rows: list) -> list:
        """A full load's `rows` without the deleted tickers and with the added ones: those
        its markets did not bring are fetched (a failed fetch keeps the row they had)."""
        added, deleted = settings.load_added_deleted()
        with self._state_lock:
            kept = self._added_now(self.rows)
        have = {r.get("ticker") for r in rows}
        want = [x for x in added if x["ticker"] not in have and x["ticker"] not in deleted]
        for ticker, (row, error) in svc.fetch_added(want).items():
            if row is not None:
                kept[ticker] = row
            else:
                logger.warning("Added ticker %s not loaded: %s", ticker, error or "no data")
        names = {x["ticker"] for x in added}
        with self._state_lock:
            self._added_rows = {t: r for t, r in kept.items() if t in names and t not in deleted}
            return svc.with_user_rows(rows, self._added_rows, deleted)

    def add_ticker(self, market: str, ticker: str) -> tuple[dict | None, str]:
        """종목 추가 (UniverseTab.add_ticker): fetch the stock, then put its row in.
        (row, "") when added, (None, error) when not found; "already" when it is there.
        The fetch runs before the load / tick lock, the change under it."""
        with self._state_lock:
            if any(r.get("ticker") == ticker and not r.get("is_index") for r in self.rows):
                return None, "already"
        row, error = svc.fetch_single(market, ticker)
        if row is None:
            return None, error or "not found"
        ticker = row.get("ticker", ticker)
        with self._lock:
            with self._state_lock:
                if any(r.get("ticker") == ticker for r in self.rows):
                    return None, "already"
                self._added_rows[ticker] = row
                self.rows = self._valued(svc.sort_rows([*self.rows, row]))
                self._changed()
        return row, ""

    def remove_ticker(self, ticker: str) -> bool:
        """유니버스에서 제거 (UniverseTab.delete_stock): the row goes; True when it was there.
        Index rows are no members and are never removed."""
        with self._lock:
            with self._state_lock:
                self._added_rows.pop(ticker, None)
                rows = [r for r in self.rows if r.get("is_index") or r.get("ticker") != ticker]
                if len(rows) == len(self.rows):
                    return False
                self.rows = self._valued(rows)
                self._changed()
                return True

    def row(self, ticker: str) -> dict | None:
        with self._state_lock:
            return next((r for r in self.rows if r.get("ticker") == ticker), None)

    def stock_rows(self) -> list:
        with self._state_lock:
            return [r for r in self.rows if not r.get("is_index")]

    def _load_missing_indices(self) -> bool:
        """The retry of the indices that have no row, alone (the markets are not loaded
        again for them); True when a row came."""
        up_before = self._network_before_load()
        with self._state_lock:
            asked = list(self._missing_indices)
        got = svc.load_indices(asked)
        with self._state_lock:
            # The index rows only: a market's rows are not this step's to move.
            rows = _with_indices(self.rows, got) if got else self.rows
            missing = svc.missing_indices(rows)
        network_down = bool(missing) and not (up_before and self._network_ok())
        with self._state_lock:
            self._missing_indices = missing
            self._schedule(network_down)
            if not got:
                return False
            self.rows = self._valued(rows)
            self._changed()
            return True

    # --- under _state_lock ---
    def _schedule(self, network_down: bool) -> None:
        """After a load: the next try when a part or an index is missing, else none."""
        failed, missing = self._failed_parts, self._missing_indices
        if failed or missing:
            self._failures += 1
            delay = retry_delay(self._failures, self.RETRY_FIRST_S, self.RETRY_MAX_S)
            # From the end of this load, not its start: a load can take longer than the delay.
            self._retry_at = self._clock() + _dt.timedelta(seconds=delay)
            self._network_down = network_down
            logger.warning("Universe load missed %s (%d in a row%s); trying again in %d s",
                           ", ".join([*failed, *(f"index {m}" for m in missing)]), self._failures,
                           ", network down" if network_down else "", delay)
        else:
            if self._failures:
                logger.info("Universe load complete after %d failed in a row", self._failures)
            self._retry_at, self._failures, self._network_down = None, 0, False
        self._load_error = "; ".join(text for text in (
            svc.failed_parts_text(failed) if failed else "",
            svc.missing_indices_text(missing) if missing else "") if text)
        self._join_errors()

    def _due(self, now: _dt.datetime) -> str:
        """What is due at `now`: "full" (no rows yet, the retry of a load that missed a
        part, a new day), "indices" (the retry of the indices without a row) or ""."""
        full_retry = bool(self._failed_parts) or not self.loaded
        if self._retry_at is not None and now >= self._retry_at:
            return "full" if full_retry else "indices"
        if self._retry_at is None and not self.loaded:
            return "full"
        # A full retry keeps its own time; the indices' retry does not put the new day off.
        if not (self._retry_at is not None and full_retry) \
                and self._full_day is not None and now.date() != self._full_day:
            return "full"
        return ""

    def retry(self) -> bool:
        """The loop's wake between the minutes: the load that is due for a retry, else nothing."""
        return self.tick(quotes=False)

    def wait_for_network(self) -> bool:
        """The start's wait for DNS (services.network.wait_for_dns), shown by retry_status();
        stop() ends it."""
        self.set_network_wait(self._clock())
        try:
            return net.wait_for_dns(stop=self._stop)
        finally:
            self.set_network_wait(None)

    def tick(self, quotes: bool = True) -> bool:
        """The minute's step: the quote refresh, or the load that is due (no rows yet,
        a retry's time, a new day). `quotes` False is the loop waking between the
        minutes for a retry: the load when due, else nothing. With no rows there is
        nothing to refresh (a first load that gave nothing, before its retry). True
        when the rows changed; False when skipped or failed."""
        if not self._lock.acquire(blocking=False):
            if not quotes:
                # The loop woke for a retry while a load / tick / market switch holds the lock:
                # put the retry a little later, or the loop -- seeing it still due -- woke
                # again at once, about 20 times a second (Fable review 2026-12-18).
                with self._state_lock:
                    if self._retry_at is not None:
                        self._retry_at = max(self._retry_at, self._clock() + _dt.timedelta(seconds=self.RETRY_BUSY_S))
                return False
            logger.info("Universe tick skipped: the previous one is still running")
            return False
        try:
            with self._state_lock:
                due = self._due(self._clock())
            if due:
                return self._full_load() if due == "full" else self._load_missing_indices()
            if not quotes:
                return False
            with self._state_lock:
                rows = [dict(r) for r in self.rows]
            if not rows:
                return False
            error = svc.refresh_quotes(rows)
            with self._state_lock:
                self._tick_error = error
                self._join_errors()
                if error:
                    return False
                self.rows = self._valued(rows)
                self._changed()
                return True
        finally:
            self._lock.release()

    def refresh_index_members(self) -> bool:
        """Fetch the members of the KR index markets that are switched off and due and, when due,
        the US indices' ratios, and value the index rows again; True when a row changed.
        Skipped while one is running."""
        if not self._members_lock.acquire(blocking=False):
            return False
        try:
            now = self._clock()
            with self._state_lock:      # set_markets and the network check change these (gemini.md 2026-12-18 P1)
                due = [m for m in MEMBER_MARKETS
                       if (m == "US" or m not in self.markets) and now >= self._index_members_due.get(m, now)]
                for m in due:
                    self._index_members_due[m] = now + _dt.timedelta(seconds=self.INDEX_MEMBERS_RETRY_S)
            if not due:
                return False
            fetched = svc.index_members(due)
            us, complete = fetched.pop("US", None) or ({}, False)
            with self._state_lock:
                if us:
                    self._index_members["US"] = us
                    if complete:                # else what is missing is asked again in ten minutes
                        self._index_members_due["US"] = self._clock() + _dt.timedelta(seconds=self.US_VALUATION_S)
                for m, rows in fetched.items():
                    if rows:                    # a failed market keeps its last members
                        self._index_members[m] = rows
                        self._index_members_due[m] = self._clock() + _dt.timedelta(seconds=self.INDEX_MEMBERS_S)
                if not self.rows:
                    return False
                rows = self._valued(self.rows)
                if all(a is b or a == b for a, b in zip(rows, self.rows)):
                    return False
                self.rows = rows
                self._changed()
                return True
        finally:
            self._members_lock.release()

    # --- under _state_lock ---
    def _valued(self, rows: list) -> list:
        """`rows` with the index rows' PER / PBR summed (UniverseTab._value_indices).
        The index rows are copies: a reader may still hold the ones in `rows`."""
        rows = [dict(r) if r.get("is_index") else r for r in rows]
        members = {"US": self._index_members["US"]}
        for m in MEMBER_MARKETS:
            if m == "US":
                continue
            if m not in self.markets:
                members[m] = self._index_members.get(m, [])
            elif self._index_members.get(m) and not has_members(rows, m):
                members[m] = self._index_members[m]
        apply_index_valuation(rows, members)
        return rows

    def _join_errors(self) -> None:
        self.error = "; ".join(e for e in (self._load_error, self._tick_error) if e)

    def _changed(self) -> None:
        self.version += 1
        self.updated_at = self._clock()


def _with_indices(rows: list, got: list) -> list:
    """`rows` with the index rows `got` in place of theirs, the indices first in their order;
    every stock row stays, one the user added in a market that is off too."""
    have = {r.get("ticker") for r in got}
    indices = [*got, *(r for r in rows if r.get("is_index") and r.get("ticker") not in have)]
    return sorted(indices, key=lambda r: r.get("index_order", 99)) + [r for r in rows if not r.get("is_index")]


def _merge_rows(old: list, new: list, failed: list, markets) -> list:
    """`new` plus the old rows of the parts that failed this time ("Indices" or a
    market) and the old row of each index `new` has none for (one index failing is
    no failed part, docs/ui.md 8.136; the tick updates the kept row); the indices
    first, in their order, and the markets in display order."""
    def part(row):
        return "Indices" if row.get("is_index") else row.get("market")
    failed = set(failed)
    have = {r.get("ticker") for r in new if r.get("is_index")}
    rows = [r for r in new if part(r) not in failed]
    rows += [r for r in old if part(r) in failed or (r.get("is_index") and r.get("ticker") not in have)]
    order = {name: i for i, name in enumerate(("Indices", *markets))}
    return sorted(rows, key=lambda r: (order.get(part(r), len(order)),
                                       r.get("index_order", 99) if r.get("is_index") else 0))
