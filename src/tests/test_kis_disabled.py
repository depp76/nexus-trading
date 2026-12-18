"""tests/test_kis_disabled.py — data.collectors.kis.disable_kis: a process that must not use the
KIS token (only the Mac mini server does, user decision 2026-12-17) reads no key and no token and
leaves KIS out of the quotes chain. The desktop's read-only switches (trade_db.set_read_only) went
with the desktop on 2026-12-18. Every test lifts the switch again."""
import unittest
from unittest.mock import patch

from data import quotes
from data.collectors import kis

REASON = "KIS 사용 안 함"


class _Switches(unittest.TestCase):
    def setUp(self):
        self.addCleanup(kis.disable_kis, "")


class TestKis(_Switches):
    def test_no_key_and_no_token_read(self):
        kis.disable_kis(REASON)
        with patch.object(kis, "_read_kis_keys") as keys, patch.object(kis, "_load_kis_token_cache") as cache:
            for fn in (kis._get_kis_keys, kis._get_kis_token, kis._get_kis_account):
                with self.assertRaises(kis.KisDisabled):
                    fn()
            keys.assert_not_called()
            cache.assert_not_called()
        self.assertIsInstance(kis.KisDisabled(REASON), kis.KIS_ERRORS)

    def test_quotes_chain_skips_kis(self):
        kis.disable_kis(REASON)
        called = []

        def naver():
            called.append("naver")
            raise ValueError("naver down")

        def kis_call():
            called.append("kis")
            return {"005930": 1}
        got, _ = quotes._chain("stock", {"naver": naver, "kis": kis_call}, 2)
        self.assertEqual(got, {})
        self.assertNotIn("kis", called)


