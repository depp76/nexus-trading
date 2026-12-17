"""services/network.py — is the network there yet, and forgetting what failed without it.

On the Mac mini the server is a LaunchDaemon and starts at boot before Wi-Fi and DNS
are up: every list and quote failed with a NameResolutionError, and the Universe kept
the two index rows only. The server waits for DNS before its first load
(wait_for_dns, with a time limit: past it the load runs anyway and the retries take
over), and UniverseState asks dns_ready() after a failed load to tell a network that
is not there from a source that failed.

The data layer remembers failures so a broken source is not asked hundreds of times
(an empty listing for 30 minutes, a quote or daily-bar feed put aside for 10, the
empty-history memo). After the network comes back those are not failures of the
source: forget_failures() drops them before the retry.

A lookup is a blocking getaddrinfo that can take the resolver's own timeout (tens of
seconds a host with an interface up and no DNS server answering): dns_ready() asks in
a daemon thread and waits DNS_CHECK_S at most, so the start's limit holds and a check
after a failed load does not hold the load's status back (code review/codex.md
2026-12-17). A lookup still under way is the one the next check waits for: they never
pile up. wait_for_dns(stop=) ends at once when `stop` is set, so a restart during the
wait is not held up by it (code review/gemini.md 2026-12-17).

Plain functions, no Qt; time, sleep and the resolver are parameters for the tests.
"""
import logging
import socket
import threading
import time

logger = logging.getLogger(__name__)

# The hosts the first load needs: Naver's stock lists and quotes, Yahoo's index quotes.
DNS_HOSTS = ("m.stock.naver.com", "query1.finance.yahoo.com")
DNS_WAIT_S = 180            # the start waits this long at most for DNS
DNS_POLL_S = 5
DNS_CHECK_S = 10            # one check waits this long at most for the resolver's answer
_LAST_CHECK_S = 0.2         # the check at the wait's time limit: long enough for a resolver that answers


def _resolve(host, port):
    """The resolver dns_ready() asks by default (the tests' conftest replaces it: no lookups)."""
    return socket.getaddrinfo(host, port)


def _resolves(hosts, resolve) -> bool:
    for host in hosts:
        try:
            if not resolve(host, 443):
                return False
        except (OSError, UnicodeError):     # socket.gaierror is an OSError
            return False
    return True


class _Lookup:
    """One pass over `hosts` in a daemon thread: `done` is set when it has ended, `ok` says how."""

    def __init__(self, hosts, resolve):
        self.done = threading.Event()
        self.ok = False
        self._hosts, self._resolve = hosts, resolve
        threading.Thread(target=self._run, name="dns-check", daemon=True).start()

    def _run(self):
        try:
            self.ok = _resolves(self._hosts, self._resolve)
        except Exception:
            # boundary: a resolver that raises something else is a network that is not there.
            logger.warning("DNS check failed", exc_info=True)
        finally:
            self.done.set()


_lookups: dict = {}                 # {(hosts, resolver): the lookup under way}
_lookups_lock = threading.Lock()


def dns_ready(hosts=DNS_HOSTS, resolve=None, timeout_s: float | None = None) -> bool:
    """True when every host in `hosts` resolves within `timeout_s` (DNS_CHECK_S). A
    lookup that has not answered by then counts as no network and is left running;
    the next call waits for that one instead of starting another."""
    resolve = resolve or _resolve
    timeout_s = DNS_CHECK_S if timeout_s is None else timeout_s
    key = (tuple(hosts), resolve)
    with _lookups_lock:
        lookup = _lookups.get(key)
        if lookup is None or lookup.done.is_set():      # an answer nobody waited for is old: ask again
            lookup = _lookups[key] = _Lookup(tuple(hosts), resolve)
    if not lookup.done.wait(timeout_s):
        return False
    with _lookups_lock:
        if _lookups.get(key) is lookup:
            del _lookups[key]
    return lookup.ok


def wait_for_dns(timeout_s: float | None = None, poll_s: float | None = None, hosts=DNS_HOSTS,
                 resolve=None, sleep=None, clock=time.monotonic, stop: threading.Event | None = None) -> bool:
    """Wait until `hosts` resolve, at most `timeout_s` seconds (DNS_WAIT_S) -- a lookup
    that hangs included; True when they do. False at the limit, or as soon as `stop`
    is set (the server is going down)."""
    timeout_s = DNS_WAIT_S if timeout_s is None else timeout_s
    poll_s = DNS_POLL_S if poll_s is None else poll_s
    pause = sleep or (stop.wait if stop is not None else time.sleep)
    start = clock()
    tries = 0
    while True:
        tries += 1
        left = timeout_s - (clock() - start)
        if dns_ready(hosts, resolve, timeout_s=min(DNS_CHECK_S, max(_LAST_CHECK_S, left))):
            if tries > 1:
                logger.info("DNS is up after %.0f s (%d tries)", clock() - start, tries)
            return True
        if stop is not None and stop.is_set():
            return False
        waited = clock() - start
        if waited >= timeout_s:
            logger.warning("DNS still down after %.0f s; loading anyway, the retries will follow", waited)
            return False
        if tries == 1:
            logger.info("DNS is not up yet (%s); waiting up to %.0f s", ", ".join(hosts), timeout_s)
        pause(min(poll_s, max(0.0, timeout_s - waited)))
        if stop is not None and stop.is_set():
            return False


def forget_failures() -> None:
    """Drop the failures the data layer remembers (data.recovery)."""
    from data_fetcher import forget_network_failures
    forget_network_failures()
