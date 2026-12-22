"""tests/test_kis_rate.py — one pace for every KIS REST call and the EGW00201
retry (docs/ui.md 8.101)."""
import json
import threading
import unittest
from unittest.mock import MagicMock, patch

import data.collectors.kis as kis


def _reply(body: dict, status: int = 200):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    r.url = "https://x/uapi/path"
    r.text = json.dumps(body, ensure_ascii=False)
    return r


_LIMIT = {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}
_OK = {"rt_cd": "0"}


class TestKisPace(unittest.TestCase):

    def setUp(self):
        p = patch.object(kis, "_kis_headers", return_value={"authorization": "Bearer t"})
        p.start()
        self.addCleanup(p.stop)

    def test_calls_from_several_threads_are_spaced(self):
        # The pace hands out slots; what the OS does when a thread wakes is not
        # ours to test, so the clock is frozen and the waits asked for are checked
        # (the wall-clock version failed now and then under a loaded test run).
        waits, lock = [], threading.Lock()

        def sleep(sec):
            with lock:
                waits.append(round(sec, 6))
        with patch.object(kis, "_KIS_MIN_INTERVAL", 0.05), patch.object(kis, "_KIS_NEXT_SLOT", [0.0]),                 patch.object(kis.time, "monotonic", return_value=100.0),                 patch.object(kis.time, "sleep", side_effect=sleep),                 patch.object(kis._KIS_SESSION, "get", return_value=_reply(_OK)) as get:
            threads = [threading.Thread(target=kis._kis_get, args=("/p", "TR", {}, 1)) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(get.call_count, 6)
        self.assertEqual(sorted(waits), [0.05, 0.1, 0.15, 0.2, 0.25])     # the first goes at once

    def test_a_rate_limited_reply_is_sent_again(self):
        replies = [_reply(_LIMIT, 500), _reply(_OK)]
        with patch.object(kis._KIS_SESSION, "get", side_effect=replies) as get:
            r = kis._kis_get("/p", "TR", {}, 1)
        self.assertEqual(get.call_count, 2)
        self.assertEqual(r.json(), _OK)

    def test_the_account_ledgers_limit_is_sent_again_too(self):
        # docs/ui.md 8.226: inquire-balance answers EGW00215, not EGW00201.
        limit = _reply(dict(_LIMIT, msg_cd="EGW00215"), 500)
        with patch.object(kis._KIS_SESSION, "get", side_effect=[limit, _reply(_OK)]) as get:
            self.assertEqual(kis._kis_get("/p", "TR", {}, 1).json(), _OK)
        self.assertEqual(get.call_count, 2)

    def test_the_retries_end(self):
        with patch.object(kis._KIS_SESSION, "get", side_effect=[_reply(_LIMIT, 500) for _ in range(5)]) as get:
            r = kis._kis_get("/p", "TR", {}, 1)
        self.assertEqual(get.call_count, 1 + len(kis._KIS_RATE_RETRY_WAITS))
        self.assertEqual(r.json()["msg_cd"], "EGW00201")

    def test_a_refused_token_still_retries_once(self):
        replies = [_reply({"msg_cd": "EGW00123"}, 500), _reply(_OK)]
        with patch.object(kis._KIS_SESSION, "get", side_effect=replies) as get, \
                patch.object(kis, "_drop_kis_token") as drop:
            kis._kis_get("/p", "TR", {}, 1)
        self.assertEqual(get.call_count, 2)
        drop.assert_called_once_with("t")


if __name__ == "__main__":
    unittest.main()
