"""tests/test_dropped_connections.py — docs/ui.md 8.202: the pooled connections a
server has closed are closed on our side too (data.cache.prune_dropped_connections).

On 2026-12-19 the web server held 195 such connections (CLOSE_WAIT, mostly Naver),
reached launchd's limit of 256 open files and could open no database. A local HTTP
server stands in for Naver: it closes an idle keep-alive connection after 0.2 s.
No network beyond 127.0.0.1."""
import http.server
import queue
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import requests

import data.cache as dcache


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"          # keep-alive
    timeout = 0.2                          # the server closes an idle connection after this

    def do_GET(self):
        time.sleep(0.05)                   # long enough for the requests to overlap
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _Server(http.server.ThreadingHTTPServer):
    # The burst connects up to 8 at once. socketserver's listen backlog is 5, and macOS
    # answers a connect past a full backlog with a reset (Errno 54) where Windows and Linux
    # let it wait: the burst failed now and then on the Mac mini (2026-12-21).
    request_queue_size = 64
    daemon_threads = True


def _idle(pool) -> int:
    """Connections (not placeholders) waiting in a pool."""
    return sum(1 for c in list(pool.pool.queue) if c is not None)


class TestPruneDroppedConnections(unittest.TestCase):
    def setUp(self):
        self.server = _Server(("127.0.0.1", 0), _Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/"
        self.session = requests.Session()
        self.adapter = dcache.SharedTlsAdapter(pool_maxsize=20)
        self.session.mount("http://", self.adapter)
        self.addCleanup(self.session.close)

    def _burst(self, n):
        with ThreadPoolExecutor(max_workers=n) as exe:
            codes = list(exe.map(lambda _i: self.session.get(self.url, timeout=5).status_code, range(n)))
        self.assertEqual(codes, [200] * n)
        pools = self.adapter.poolmanager.pools
        return pools[next(iter(pools.keys()))]

    def test_a_burst_s_connections_closed_by_the_server_are_closed(self):
        pool = self._burst(8)
        self.assertGreaterEqual(_idle(pool), 2)             # a burst leaves several in the pool
        kept = _idle(pool)
        time.sleep(0.6)                                     # the server closes them: CLOSE_WAIT here
        self.assertEqual(dcache.prune_dropped_connections(), kept)
        self.assertEqual(_idle(pool), 0)
        self.assertEqual(pool.pool.qsize(), 20)             # placeholders back: the pool still serves
        self.assertEqual(self.session.get(self.url, timeout=5).status_code, 200)

    def test_live_connections_stay(self):
        pool = self._burst(4)
        kept = _idle(pool)
        self.assertEqual(dcache.prune_dropped_connections(), 0)
        self.assertEqual(_idle(pool), kept)

    def test_the_pool_s_order_is_kept(self):
        """A LifoQueue: the newest connection stays on top after the prune."""
        class _Pool:
            pool = None

        class _Conn:
            def __init__(self, name):
                self.name, self.closed = name, False

            def close(self):
                self.closed = True
        q2 = queue.LifoQueue(maxsize=4)
        objs = [_Conn("old"), _Conn("dropped"), _Conn("new")]
        for c in [None] + objs:
            q2.put(c)
        _Pool.pool = q2
        with patch.object(dcache, "is_connection_dropped", side_effect=lambda c: c.name == "dropped"):
            self.assertEqual(dcache._prune_pool(_Pool), 1)
        self.assertTrue(objs[1].closed)
        order = [q2.get_nowait() for _ in range(4)]
        self.assertEqual([getattr(c, "name", None) for c in order], ["new", None, "old", None])

    def test_a_closed_pool_is_skipped(self):
        class _Pool:
            pool = None
        self.assertEqual(dcache._prune_pool(_Pool), 0)

    def test_open_file_count(self):
        n = dcache.open_file_count()
        self.assertTrue(n is None or n > 0)                 # None on Windows


class TestLaunchdFileLimit(unittest.TestCase):
    def test_the_plist_raises_the_open_file_limit(self):
        text = (Path(__file__).resolve().parents[2] / "deploy" / "macos"
                / "com.nexus-trading.server.plist.template").read_text(encoding="utf-8")
        for key in ("SoftResourceLimits", "HardResourceLimits"):
            block = text.split(f"<key>{key}</key>", 1)[1].split("</dict>", 1)[0]
            self.assertIn("<key>NumberOfFiles</key>", block)
            self.assertIn("<integer>4096</integer>", block)


if __name__ == "__main__":
    unittest.main()
