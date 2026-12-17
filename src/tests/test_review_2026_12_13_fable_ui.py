"""tests/test_review_2026_12_13_fable_ui.py — the Universe findings of the
fable review of 2026-12-13: an unreadable custom_settings.json is never
replaced by the defaults (#1), the index PER / PBR counts a market's members
as the valuation does (#2), and a language switch keeps the re-fetches and
the market waiting behind a toggle fetch (#3). No network: workers never start."""
import datetime as dt
import json
import os

import pytest
from PyQt6.QtCore import QThread
from PyQt6.QtWidgets import QApplication

import ui.universe_tab as ut

# Every test here builds Qt widgets (TESTING.md 1: `-m "not ui"` leaves them out).
pytestmark = pytest.mark.ui

app = QApplication.instance() or QApplication([])


@pytest.fixture
def started(monkeypatch):
    """Workers are recorded, never run; a recorded one counts as running."""
    got = []
    monkeypatch.setattr(QThread, "start", lambda self, *a: got.append(self))
    monkeypatch.setattr(QThread, "isRunning", lambda self: self in got)
    return got


def _stock(t, market="KOSPI", i=0, also=None):
    r = {"ticker": t, "name": t, "market": market, "price": 1000.0 + i, "market_cap": 1e12 - i,
         "changes": {}, "change_mode": "pct"}
    if also:
        r["also_in"] = list(also)
    return r


GOOD = {"added": [{"market": "KOSPI", "ticker": "111111"}], "deleted": ["222222"],
        "highlights": {"333333": "Tg"}, "markets": ["KOSPI"], "dart_auto_sync": False}


def test_an_unreadable_settings_file_is_set_aside_not_overwritten(started):
    path = ut.CUSTOM_SETTINGS_FILE
    broken = json.dumps(GOOD)[:-1] + ",}"           # a hand edit's trailing comma
    with open(path, "w", encoding="utf-8") as f:
        f.write(broken)
    tab = ut.UniverseTab()
    tab.sync_held_tickers(["005930"])               # MainWindow does this at every start
    folder = os.path.dirname(path)
    kept = [n for n in os.listdir(folder) if n.startswith("custom_settings.json.corrupt-")]
    assert len(kept) == 1
    with open(os.path.join(folder, kept[0]), encoding="utf-8") as f:
        assert f.read() == broken


def test_a_failed_re_read_keeps_the_settings_in_memory(started):
    with open(ut.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(GOOD, f)
    tab = ut.UniverseTab()
    with open(ut.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
        f.write("{")
    tab.load_custom_settings()                       # add_ticker / a refresh re-read it
    assert tab.custom_settings["deleted"] == ["222222"]
    assert tab.custom_settings["dart_auto_sync"] is False


def test_index_members_listed_under_another_market_count(started):
    tab = ut.UniverseTab()
    tab._markets = {"NASDAQ 100", "S&P500"}
    # After a toggle fetch with S&P 500 on, most NASDAQ 100 names sit under S&P500.
    rows = [_stock(f"N{i}", "S&P500", i, also=["NASDAQ 100"]) for i in range(85)]
    rows += [_stock(f"M{i}", "NASDAQ 100", i) for i in range(15)]
    tab.all_data = rows
    tab._index_members["NASDAQ 100"] = [_stock("OLD", "NASDAQ 100")]
    seen = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(ut, "apply_index_valuation", lambda data, members: seen.update(members) or data)
        tab._value_indices()
    assert "NASDAQ 100" not in seen                  # valued from its 100 live rows


def test_a_switch_re_fetches_added_tickers_the_old_window_had_in_flight(started):
    with open(ut.CUSTOM_SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(GOOD, f)
    tab = ut.UniverseTab()
    tab.all_data = [_stock("000001"), _stock("111111")]
    tab._prev_data = list(tab.all_data)
    tab.refresh_data()
    tab._full_failure = None
    tab.on_finished_all([_stock("000001")])          # 111111 is re-fetched on its own
    state = tab.export_state()
    assert not state["refreshing"]
    before = len(started)
    new = ut.UniverseTab()
    new.import_state(state)
    again = [t for t in started[before:] if type(t).__name__ == "SingleStockFetchThread"]
    assert [t.ticker for t in again] == ["111111"]


def test_a_market_waiting_behind_a_toggle_fetch_is_carried(started):
    tab = ut.UniverseTab()
    tab.all_data = [_stock("000001")]
    tab._full_ok_day = dt.date.today()
    tab._full_started_at = dt.datetime.now()
    tab.set_markets(["KOSPI", "KOSDAQ"])              # a toggle fetch starts
    tab.set_markets(["KOSPI", "KOSDAQ", "S&P500"])    # waits behind it
    assert tab._markets_pending
    assert "S&P500" in tab.export_state()["market_retry"]
