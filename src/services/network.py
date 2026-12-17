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

Plain functions, no Qt; time, sleep and the resolver are parameters for the tests.
"""
import logging
import socket
import time

logger = logging.getLogger(__name__)

# The hosts the first load needs: Naver's stock lists and quotes, Yahoo's index quotes.
DNS_HOSTS = ("m.stock.naver.com", "query1.finance.yahoo.com")
DNS_WAIT_S = 180            # the start waits this long at most for DNS
DNS_POLL_S = 5


def _resolve(host, port):
    """The resolver dns_ready() asks by default (the tests' conftest replaces it: no lookups)."""
    return socket.getaddrinfo(host, port)


def dns_ready(hosts=DNS_HOSTS, resolve=None) -> bool:
    """True when every host in `hosts` resolves."""
    resolve = resolve or _resolve
    for host in hosts:
        try:
            if not resolve(host, 443):
                return False
        except (OSError, UnicodeError):     # socket.gaierror is an OSError
            return False
    return True


def wait_for_dns(timeout_s: float | None = None, poll_s: float | None = None, hosts=DNS_HOSTS,
                 resolve=None, sleep=time.sleep, clock=time.monotonic) -> bool:
    """Wait until `hosts` resolve, at most `timeout_s` seconds (DNS_WAIT_S); True when they do."""
    timeout_s = DNS_WAIT_S if timeout_s is None else timeout_s
    poll_s = DNS_POLL_S if poll_s is None else poll_s
    start = clock()
    tries = 0
    while True:
        tries += 1
        if dns_ready(hosts, resolve):
            if tries > 1:
                logger.info("DNS is up after %.0f s (%d tries)", clock() - start, tries)
            return True
        waited = clock() - start
        if waited >= timeout_s:
            logger.warning("DNS still down after %.0f s; loading anyway, the retries will follow", waited)
            return False
        if tries == 1:
            logger.info("DNS is not up yet (%s); waiting up to %.0f s", ", ".join(hosts), timeout_s)
        sleep(min(poll_s, max(0.0, timeout_s - waited)))


def forget_failures() -> None:
    """Drop the failures the data layer remembers (data.recovery)."""
    from data_fetcher import forget_network_failures
    forget_network_failures()
