"""The Universe rows' status button on the web (docs/ui.md 1.7; user direction 2026-12-17).

services.highlights reads and cycles custom_settings.json `highlights` as the desktop's
UniverseTab.toggle_highlight does (- -> On -> Tg -> -) and keeps every other key; the
server's /api/highlights routes need the session and tell the other browsers.
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import paths
from server.app import create_app
from server.auth import Auth
from server.state import UniverseState
from services import highlights as hl


class _TempSettings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "custom_settings.json")
        patcher = patch.object(paths, "CUSTOM_SETTINGS_FILE", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.dir.cleanup)

    def write(self, data):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return json.load(f)


class TestHighlightService(_TempSettings):
    def test_the_cycle_is_the_desktops(self):
        self.assertEqual([hl.next_state(s) for s in ("-", "On", "Tg", "??")], ["On", "Tg", "-", "On"])

    def test_cycling_keeps_the_other_keys(self):
        self.write({"added": ["AAPL"], "deleted": ["000660"], "atr_period": 14, "highlights": {"005930": "Tg"}})
        self.assertEqual(hl.cycle_highlight("035420"), "On")
        self.assertEqual(hl.cycle_highlight("035420"), "Tg")
        self.assertEqual(hl.cycle_highlight("005930"), "-")
        data = self.read()
        self.assertEqual(data["highlights"], {"035420": "Tg"})
        self.assertEqual((data["added"], data["deleted"], data["atr_period"]), (["AAPL"], ["000660"], 14))
        self.assertEqual(hl.load_highlights(), {"035420": "Tg"})

    def test_no_file_is_no_status_and_the_first_change_makes_it(self):
        self.assertEqual(hl.load_highlights(), {})
        self.assertEqual(hl.cycle_highlight("005930"), "On")
        self.assertEqual(self.read(), {"highlights": {"005930": "On"}})

    def test_an_unreadable_file_is_never_overwritten(self):
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("{not json")
        self.assertEqual(hl.load_highlights(), {})
        with self.assertRaises(ValueError):
            hl.cycle_highlight("005930")
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "{not json")

    def test_only_known_states_are_read(self):
        self.write({"highlights": {"A": "On", "B": "Tg", "C": "-", "D": "x"}})
        self.assertEqual(hl.load_highlights(), {"A": "On", "B": "Tg"})


class _Socket:
    def __init__(self):
        self.got = []

    async def send_json(self, message):
        self.got.append(message)

    async def close(self):
        pass


class TestHighlightRoutes(_TempSettings):
    def setUp(self):
        super().setUp()
        self.app = create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), start_loop=False)
        self.client = TestClient(self.app)

    def login(self):
        self.assertEqual(self.client.post("/api/login", json={"password": "pw"}).status_code, 200)

    def test_both_need_the_session(self):
        self.assertEqual(self.client.get("/api/highlights").status_code, 401)
        self.assertEqual(self.client.post("/api/highlights/cycle", json={"ticker": "005930"}).status_code, 401)
        self.assertFalse(os.path.exists(self.path))

    def test_cycle_saves_and_tells_the_other_browsers(self):
        self.login()
        socket = _Socket()
        self.app.state.hub.sockets.add(socket)
        got = [self.client.post("/api/highlights/cycle", json={"ticker": "005930"}).json()["status"] for _ in range(3)]
        self.assertEqual(got, ["On", "Tg", "-"])
        self.assertEqual(socket.got, [{"type": "highlights"}] * 3)
        self.client.post("/api/highlights/cycle", json={"ticker": "005930"})
        self.assertEqual(self.client.get("/api/highlights").json(), {"005930": "On"})

    def test_a_bad_ticker_is_refused(self):
        self.login()
        for ticker in ("", "   ", "X" * 33):
            self.assertEqual(self.client.post("/api/highlights/cycle", json={"ticker": ticker}).status_code, 400)
        self.assertFalse(os.path.exists(self.path))

    def test_a_file_that_cannot_be_read_is_a_500_and_left_alone(self):
        self.login()
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("[1, 2]")
        self.assertEqual(self.client.post("/api/highlights/cycle", json={"ticker": "005930"}).status_code, 500)
        with open(self.path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "[1, 2]")


if __name__ == "__main__":
    unittest.main()
