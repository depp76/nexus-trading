"""fetch_naver_per_batch keeps Naver's PER / EPS replies for 30 minutes (docs/ui.md 8.149)."""
import unittest
from unittest import mock

import requests

from data.collectors import naver


def _reply(eps):
    r = mock.Mock(status_code=200)
    r.json.return_value = {"totalInfos": [{"code": "eps", "key": "EPS", "value": f"{eps:,}원"}]}
    return r


class PerCacheTest(unittest.TestCase):
    def setUp(self):
        naver._PER_CACHE.clear()
        self.addCleanup(naver._PER_CACHE.clear)

    def _batch(self, get, now):
        with mock.patch.object(naver._NAVER_SESSION, "get", side_effect=get) as g, \
                mock.patch.object(naver.time, "monotonic", return_value=now):
            out = naver.fetch_naver_per_batch(["005930", "000660"], max_workers=2)
        return out, g.call_count

    def test_answers_are_kept_for_the_ttl(self):
        first, calls = self._batch(lambda url, timeout: _reply(1000), 100.0)
        self.assertEqual(calls, 2)
        again, calls = self._batch(lambda url, timeout: _reply(2000), 100.0 + naver._PER_CACHE_TTL - 1)
        self.assertEqual(calls, 0)
        self.assertEqual(again, first)
        self.assertEqual(again["005930"]["eps"], first["005930"]["eps"])

    def test_after_the_ttl_naver_is_asked_again(self):
        self._batch(lambda url, timeout: _reply(1000), 100.0)
        later, calls = self._batch(lambda url, timeout: _reply(2000), 100.0 + naver._PER_CACHE_TTL)
        self.assertEqual(calls, 2)
        self.assertEqual(later["005930"]["eps"], 2000)

    def test_a_failed_request_is_not_kept(self):
        def fail(url, timeout):
            raise requests.ConnectionError("down")
        out, _ = self._batch(fail, 100.0)
        self.assertIsNone(out["005930"]["eps"])
        self.assertEqual(naver._PER_CACHE, {})
        out, calls = self._batch(lambda url, timeout: mock.Mock(status_code=503), 101.0)
        self.assertEqual(naver._PER_CACHE, {})
        out, calls = self._batch(lambda url, timeout: _reply(1000), 102.0)
        self.assertEqual(calls, 2)
        self.assertEqual(out["005930"]["eps"], 1000)

    def test_a_returned_dict_does_not_change_the_cache(self):
        out, _ = self._batch(lambda url, timeout: _reply(1000), 100.0)
        out["005930"]["eps"] = -1
        again, _ = self._batch(lambda url, timeout: _reply(2000), 101.0)
        self.assertEqual(again["005930"]["eps"], 1000)

    def test_single_fetch_is_unchanged(self):
        with mock.patch.object(naver._NAVER_SESSION, "get", return_value=_reply(1500)):
            code, vals = naver._fetch_naver_per_single("005930")
        self.assertEqual(code, "005930")
        self.assertEqual(vals["eps"], 1500)
        self.assertEqual(naver._PER_CACHE, {})


if __name__ == "__main__":
    unittest.main()
