"""server/auth.py — one user, one password, a signed session cookie.

The server is reached over Tailscale only and binds to 127.0.0.1; the login is the
second layer (a lost Tailscale device still needs the password). The password is
NEXUS_WEB_PASSWORD (environment or .env). Unset, nobody can log in: the server
still starts and says so in its log. A session is `<expiry>.<HMAC-SHA256>` signed
with NEXUS_WEB_SECRET, or a random key per process (a restart then logs everyone
out). The signing key is derived from that secret and the password, so a session
ends when the password is changed, and none is valid while no password is set
(code review/codex.md 2026-12-17: with the secret kept, an old cookie outlived the
password). No third-party dependency.
"""
import hashlib
import hmac
import os
import secrets
import threading
import time

COOKIE = "nexus_session"
SESSION_SECONDS = 30 * 24 * 3600
# Wrong passwords (Fable review 2026-12-18): after LOCK_AFTER failures within LOCK_WINDOW_S,
# every login is refused for LOCK_S seconds -- a lost or borrowed device on the tailnet gets
# a handful of guesses, not an unlimited run.
LOCK_AFTER = 5
LOCK_WINDOW_S = 15 * 60
LOCK_S = 15 * 60


class Auth:
    def __init__(self, password: str | None = None, secret: str | None = None,
                 clock=time.time):
        self._password = password if password is not None else os.environ.get("NEXUS_WEB_PASSWORD", "")
        key = secret if secret is not None else os.environ.get("NEXUS_WEB_SECRET", "")
        base = key.encode("utf-8") if key else secrets.token_bytes(32)
        # The password is part of the key: changing it ends every session.
        self._key = hmac.new(base, b"nexus-session:" + self._password.encode("utf-8"), hashlib.sha256).digest()
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: list[float] = []
        self._locked_until = 0.0

    def now(self) -> float:
        """This Auth's clock (epoch seconds): what session ends are measured against."""
        return self._clock()

    def locked_for(self) -> float:
        """Seconds the login stays refused after too many wrong passwords (0: open)."""
        with self._lock:
            return max(0.0, self._locked_until - self._clock())

    def note_login(self, ok: bool) -> None:
        """Count a wrong password; a right one clears the count."""
        now = self._clock()
        with self._lock:
            self._count(ok, now)

    def _count(self, ok: bool, now: float) -> None:      # under _lock
        if ok:
            self._failures.clear()
            return
        self._failures = [t for t in self._failures if now - t < LOCK_WINDOW_S] + [now]
        if len(self._failures) >= LOCK_AFTER:
            self._locked_until = now + LOCK_S
            self._failures.clear()

    def try_login(self, given: str) -> tuple[bool, float]:
        """One login attempt: (ok, seconds locked). The lock is asked, the password compared
        and the result counted in one hold of the lock, so concurrent requests cannot all
        pass the check before any failure is counted (code review/codex.md 2026-12-19:
        separate calls let a burst try more than LOCK_AFTER passwords). While locked the
        password is not compared: (False, seconds > 0)."""
        with self._lock:
            now = self._clock()
            wait = self._locked_until - now
            if wait > 0:
                return False, wait
            ok = self.check_password(given)
            self._count(ok, now)
            return ok, 0.0

    @property
    def enabled(self) -> bool:
        """False when no password is set: every login fails."""
        return bool(self._password)

    def check_password(self, given: str) -> bool:
        if not self._password:
            return False
        return hmac.compare_digest(given.encode("utf-8"), self._password.encode("utf-8"))

    def _sign(self, text: str) -> str:
        return hmac.new(self._key, text.encode("ascii"), hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        expiry = str(int(self._clock()) + SESSION_SECONDS)
        return f"{expiry}.{self._sign(expiry)}"

    def valid(self, token: str | None) -> bool:
        return self.expiry(token) is not None

    def expiry(self, token: str | None) -> float | None:
        """When a valid session ends (epoch seconds), None when `token` is no valid session."""
        if not self._password or not token or "." not in token:
            return None
        expiry, sig = token.split(".", 1)
        # ASCII digits only: str.isdigit() alone takes "\u00b2" or "\u0662", which _sign
        # cannot encode (a 500 from one made-up cookie) and int() cannot always read.
        if not (expiry.isascii() and expiry.isdigit() and sig.isascii()):
            return None
        if not hmac.compare_digest(sig, self._sign(expiry)):
            return None
        end = int(expiry)
        return float(end) if end > self._clock() else None
