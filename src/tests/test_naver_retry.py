"""tests/test_naver_retry.py — the Naver session tries a GET once more on a new
connection when the server had closed the pooled one (docs/ui.md 8.164)."""
import socket
import threading
import unittest

import requests
import urllib3

from data.cache import _NAVER_SESSION, DroppedConnectionRetry, SharedTlsAdapter, dropped_connection_retry

_REPLY = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\n\r\nok"


class _DroppingServer:
    """A local HTTP server: the first connection answers one request and then
    closes without answering the next (a keep-alive connection the server let go
    of); every later connection answers each request. `hang` instead never
    answers on the first connection's second request (a read timeout)."""

    def __init__(self, hang=False):
        self.hang = hang
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.connections = 0
        self._stop = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._handle, args=(conn, self.connections == 1), daemon=True).start()

    def _handle(self, conn, first):
        with conn:
            answered = 0
            while True:
                try:
                    data = conn.recv(4096)
                except OSError:
                    return
                if not data:
                    return
                if first and answered == 1:
                    if self.hang:
                        self._stop.wait(5)
                    return                     # close without a reply
                conn.sendall(_REPLY)
                answered += 1

    def close(self):
        self._stop.set()
        self.sock.close()


def _session(retry):
    s = requests.Session()
    s.mount("http://", SharedTlsAdapter(max_retries=retry))
    return s


class TestDroppedConnectionRetry(unittest.TestCase):

    def _server(self, **kw):
        server = _DroppingServer(**kw)
        self.addCleanup(server.close)
        return server, f"http://127.0.0.1:{server.port}/"

    def test_a_dropped_pooled_connection_is_tried_again(self):
        server, url = self._server()
        s = _session(dropped_connection_retry())
        self.assertEqual(s.get(url, timeout=2).text, "ok")
        self.assertEqual(s.get(url, timeout=2).text, "ok")      # first connection dropped it
        self.assertEqual(server.connections, 2)

    def test_without_the_retry_it_fails(self):
        _server, url = self._server()
        s = _session(0)
        s.get(url, timeout=2)
        with self.assertRaises(requests.ConnectionError):
            s.get(url, timeout=2)

    def test_a_read_timeout_is_not_tried_again(self):
        server, url = self._server(hang=True)
        s = _session(dropped_connection_retry())
        s.get(url, timeout=2)
        with self.assertRaises(requests.ReadTimeout):
            s.get(url, timeout=0.3)
        self.assertEqual(server.connections, 1)

    def test_one_retry_only_and_get_only(self):
        retry = dropped_connection_retry()
        err = urllib3.exceptions.ProtocolError("Connection aborted.")
        again = retry.increment("GET", "/", error=err)
        self.assertIsInstance(again, DroppedConnectionRetry)
        with self.assertRaises(urllib3.exceptions.MaxRetryError):
            again.increment("GET", "/", error=err)
        with self.assertRaises(urllib3.exceptions.ProtocolError):
            retry.increment("POST", "/", error=err)

    def test_the_naver_session_has_it(self):
        self.assertIsInstance(_NAVER_SESSION.get_adapter("https://m.stock.naver.com").max_retries,
                              DroppedConnectionRetry)


if __name__ == "__main__":
    unittest.main()
