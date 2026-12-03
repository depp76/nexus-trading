"""tests/test_kis_error_text.py — the one-line KIS failure text (user direction 2026-12-03)."""
import json
import logging
import unittest

import requests

from data.collectors.kis import is_expected_kis_failure, kis_error_text


def _http_error(status, body, url):
    r = requests.Response()
    r.status_code = status
    r._content = body.encode("utf-8")
    r.url = url
    return requests.HTTPError(f"{status} Server Error: Internal Server Error for url: {url}", response=r)


class TestKisErrorText(unittest.TestCase):

    def test_http_error_names_status_endpoint_and_reply_code(self):
        e = _http_error(500, json.dumps({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}),
                        "https://openapi.koreainvestment.com:9443/uapi/domestic-stock/v1/trading/inquire-balance?CANO=1")
        self.assertEqual(kis_error_text(e), "KIS 500 inquire-balance: EGW00201 초당 거래건수를 초과하였습니다.")
        self.assertTrue(is_expected_kis_failure(e))

    def test_non_json_body_and_transport_errors(self):
        e = _http_error(500, "<html>oops</html>", "https://x/uapi/domestic-stock/v1/trading/inquire-balance")
        self.assertEqual(kis_error_text(e), "KIS 500 inquire-balance")
        self.assertEqual(kis_error_text(requests.ReadTimeout("read timed out")), "KIS timeout")
        self.assertEqual(kis_error_text(requests.ConnectionError("refused")), "KIS connection failed")
        self.assertEqual(kis_error_text(RuntimeError("[x] KIS API error: no")), "[x] KIS API error: no")
        self.assertFalse(is_expected_kis_failure(KeyError("deposit")))      # a bug keeps its traceback

    def test_thread_logs_one_line_without_traceback(self):
        from threads.account_threads import _kis_failed
        e = _http_error(500, "{}", "https://x/uapi/v1/trading/inquire-balance?CANO=1")
        with self.assertLogs("threads.account_threads", logging.WARNING) as logs:
            self.assertEqual(_kis_failed("KIS account balance fetch failed", e), "KIS 500 inquire-balance")
        self.assertEqual(logs.records[0].exc_info, None)
        self.assertEqual(logs.records[0].getMessage(), "KIS account balance fetch failed: KIS 500 inquire-balance")
