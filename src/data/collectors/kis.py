"""data/collectors/kis.py — Korea Investment & Securities (KIS) REST client:
the account (balance, CMA, executions, trade costs, rights), the KSD dividend
schedule, the KRX holidays, and the quotes and investor trend that data.quotes /
data.flows.fetch_investor_trend fall back to when Naver fails (docs/ui.md 8.102, 8.103).

Replaces data/collectors/kiwoom.py. Real (live) trading environment only. The
WebSocket tick feed (H0STCNT0) was removed on 2026-12-08 (8.102): the live
displays take Naver's quotes, so KIS is called for the account, not every minute.
"""
import math
import os
import re
import threading
import time
import logging
from datetime import datetime, timedelta, timezone, time as dt_time

import requests

from paths import KIS_KEY_DIR_DEFAULT, KIS_TOKEN_CACHE_FILE
from data.cache import PAYLOAD_ERRORS, _KIS_SESSION, load_json_cache, save_json_cache

logger = logging.getLogger(__name__)

_KIS_BASE_URL = "https://openapi.koreainvestment.com:9443"

_KIS_KEYS_CACHE: dict = {}
_KIS_TOKEN_CACHE: dict = {"token": None, "expires": 0}
_KIS_TOKEN_LOCK = threading.Lock()
# _get_kis_keys has its own lock: two threads could otherwise see "appkey"
# cached before "appsecret" was stored (review_agy M4).
_KIS_KEYS_LOCK = threading.Lock()

_KIS_TOKEN_CACHE_PATH = KIS_TOKEN_CACHE_FILE

# Proactively reissue the access token this long before its actual expiry,
# rather than waiting until it is about to lapse. _get_kis_token() is called on
# every REST call, so any call inside this window renews it -- no separate
# scheduler needed.
_KIS_TOKEN_REFRESH_MARGIN_SEC = 6 * 3600
# After a failed token issuance no new one is asked for this long: KIS allows
# one issuance a minute per appkey and refuses the next with HTTP 403
# (EGW00133). Without the pause every waiting thread asked again in turn and
# the burst kept hitting the limit (2026-12-16: 30 s of "KIS 403 tokenP").
_KIS_TOKEN_FAIL_PAUSE_SEC = 65
_KIS_TOKEN_FAIL: dict = {"until": 0.0, "error": None}

_KST = timezone(timedelta(hours=9))

# What one KIS REST call can raise on an expected failure: PAYLOAD_ERRORS for the HTTP
# round trip and the reply, OSError for missing key/account files (FileNotFoundError),
# ValueError for a refused token, and RuntimeError for an rt_cd error reply.
KIS_ERRORS = (*PAYLOAD_ERRORS, OSError, RuntimeError)


def is_krx_market_open() -> bool:
    """Check if the Korean stock market (KRX) is currently open for regular trading.
    Regular trading hours: Monday through Friday, 09:00 - 15:30 KST.

    Weekday and time only: a weekday holiday reads as open here. The KRX
    calendar (the KIS holiday API and its cache) lives a layer above this
    module, in data.krx_calendar -- ``krx_calendar.is_krx_session_open()`` is
    this check plus the calendar, and what a caller that must tell a holiday
    from a session (data.quotes' KIS fallback, the NXT switch) uses.
    """
    now_kst = datetime.now(_KST)
    if now_kst.weekday() >= 5:  # Saturday (5) or Sunday (6)
        return False
    current_time = now_kst.time()
    return dt_time(9, 0) <= current_time <= dt_time(15, 30)


class KisDisabled(RuntimeError):
    """KIS is not called from this process (disable_kis): a KIS_ERRORS member, so every
    caller treats it as a KIS failure."""


# Only the Mac mini server uses the KIS token (user decision 2026-12-17, roadmap 4-1). A
# process that must not -- a preview server on another machine, a tool -- calls
# disable_kis() first: no key file is read and no token is asked for or read from
# kis_token_cache.json; every KIS call raises KisDisabled (the desktop app did this at
# start until its removal on 2026-12-18).
_KIS_DISABLED = {"reason": ""}


def disable_kis(reason: str) -> None:
    """Refuse every KIS call from now on ("" lifts it)."""
    _KIS_DISABLED["reason"] = str(reason or "")


def kis_disabled_reason() -> str:
    return _KIS_DISABLED["reason"]


def _check_enabled() -> None:
    if _KIS_DISABLED["reason"]:
        raise KisDisabled(_KIS_DISABLED["reason"])


def _get_kis_keys():
    """Reads appkey and appsecret from the KIS_KEY_PATH folder (default: the
    Trading MCP sibling folder, an external-secrets location shared across
    brokerage-API projects on this machine), using an in-memory cache to avoid
    repeated disk I/O."""
    _check_enabled()
    with _KIS_KEYS_LOCK:
        cached = _KIS_KEYS_CACHE.get("keys")
        if cached is not None:
            return cached
        keys = _read_kis_keys()
        _KIS_KEYS_CACHE["keys"] = keys
        return keys


def _kis_key_dir() -> str:
    """The folder of kis_appkey.txt / kis_secretkey.txt / kis_account.txt: KIS_KEY_PATH,
    else paths.KIS_KEY_DIR_DEFAULT (the Windows PC's folder there, ~/.config/nexus-trading/kis
    elsewhere). `~` is expanded."""
    return os.path.expanduser(os.environ.get("KIS_KEY_PATH") or KIS_KEY_DIR_DEFAULT)


def _read_kis_keys():
    """(appkey, appsecret) from the key files; see _get_kis_keys."""
    key_dir = _kis_key_dir()
    appkey_path = os.path.join(key_dir, "kis_appkey.txt")
    secret_path = os.path.join(key_dir, "kis_secretkey.txt")
    if not os.path.exists(appkey_path) or not os.path.exists(secret_path):
        raise FileNotFoundError(f"KIS API key files not found in {key_dir}")
    with open(appkey_path, encoding="utf-8") as f:
        appkey = f.read().strip()
    with open(secret_path, encoding="utf-8") as f:
        appsecret = f.read().strip()
    return appkey, appsecret


def _get_kis_account():
    """Reads the account number (10 digits: 8-digit CANO + 2-digit product code)
    from kis_account.txt in the KIS_KEY_PATH folder, and splits it into
    (cano, acnt_prdt_cd).

    Re-read from disk on every call rather than cached forever: unlike appkey/
    appsecret (used on every request but never edited live), this file is the one
    most likely to get corrected in place after a first-time typo, and KIS's deposit
    API has no equivalent to the old Kiwoom flow's live ka00001 account-list lookup
    to catch that — the file read itself is a few bytes and negligible overhead next
    to the network call each caller makes right after this.
    """
    _check_enabled()
    key_dir = _kis_key_dir()
    account_path = os.path.join(key_dir, "kis_account.txt")
    if not os.path.exists(account_path):
        raise FileNotFoundError(f"KIS account number file not found: {account_path}")
    with open(account_path, encoding="utf-8") as f:
        acct = f.read().strip().replace("-", "").replace(" ", "")
    if len(acct) != 10 or not acct.isdigit():
        raise ValueError(
            f"{account_path} must contain 10 digits (8-digit CANO + 2-digit "
            f"product code, e.g. 1234567801 or 12345678-01) — found {len(acct)} characters."
        )
    return acct[:8], acct[8:]


def _kis_oauth_post(path: str, json_payload: dict, max_attempts: int = 3):
    """POST to a KIS OAuth endpoint (token issuance) with a short
    retry for transient network errors, mirroring naver._fast_kr_history's
    retry pattern (roadmap 2026-09-18, review.md 3-3).

    Only connection errors/timeouts and 5xx replies are retried. A 4xx reply
    is raised at once: KIS refuses an issuance within a minute of the last
    one with HTTP 403 (EGW00133) and bad keys with 4xx too, and retrying
    those a second later only fails again and keeps the limit hit.
    """
    last_exc = None
    for attempt in range(max_attempts):
        try:
            res = _KIS_SESSION.post(
                f"{_KIS_BASE_URL}{path}",
                headers={"content-type": "application/json; charset=utf-8"},
                json=json_payload,
                timeout=5,
            )
            res.raise_for_status()
            return res
        except requests.RequestException as e:
            last_exc = e
            status = getattr(getattr(e, "response", None), "status_code", None)
            if attempt == max_attempts - 1 or (status is not None and status < 500):
                raise
            logger.debug(
                "KIS OAuth POST %s failed (attempt %d/%d), retrying: %s",
                path, attempt + 1, max_attempts, e,
            )
            time.sleep(1)
    raise last_exc


def _load_kis_token_cache() -> dict:
    return load_json_cache(_KIS_TOKEN_CACHE_PATH, log=logger, what="KIS token")


def _save_kis_token_cache(cache: dict):
    save_json_cache(_KIS_TOKEN_CACHE_PATH, cache, log=logger, what="KIS token", ensure_ascii=False,
                    private=True)


def _get_kis_token():
    """Returns a cached or newly-fetched KIS REST API access token.

    KIS rate-limits token issuance to roughly once per minute per appkey, so the
    token is persisted to disk (kis_token_cache.json) in addition to the in-memory
    cache, to survive app restarts within the ~24h token lifetime. The cached
    "expires" is set _KIS_TOKEN_REFRESH_MARGIN_SEC (6h) before the token's real
    expiry, so any call made within that window transparently reissues a fresh
    token instead of risking one that expires mid-session.
    """
    _check_enabled()
    with _KIS_TOKEN_LOCK:
        now = time.time()
        if _KIS_TOKEN_CACHE["token"] and now < _KIS_TOKEN_CACHE["expires"]:
            appkey, appsecret = _get_kis_keys()
            return _KIS_TOKEN_CACHE["token"], appkey, appsecret

        appkey, appsecret = _get_kis_keys()

        disk_cache = _load_kis_token_cache()
        if disk_cache.get("token") and now < disk_cache.get("expires", 0):
            _KIS_TOKEN_CACHE["token"] = disk_cache["token"]
            _KIS_TOKEN_CACHE["expires"] = disk_cache["expires"]
            return disk_cache["token"], appkey, appsecret

        if now < _KIS_TOKEN_FAIL["until"] and _KIS_TOKEN_FAIL["error"] is not None:
            raise _KIS_TOKEN_FAIL["error"]
        try:
            return _issue_kis_token(now, appkey, appsecret)
        except (requests.RequestException, ValueError) as e:
            _KIS_TOKEN_FAIL["until"] = now + _KIS_TOKEN_FAIL_PAUSE_SEC
            _KIS_TOKEN_FAIL["error"] = e
            logger.warning(
                "KIS token issuance failed; no new request for %ds: %s",
                _KIS_TOKEN_FAIL_PAUSE_SEC, kis_error_text(e),
            )
            raise


def _issue_kis_token(now: float, appkey: str, appsecret: str):
    """Asks KIS for a new access token and caches it (memory and disk).
    Called by _get_kis_token under _KIS_TOKEN_LOCK."""
    res = _kis_oauth_post(
        "/oauth2/tokenP",
        {"grant_type": "client_credentials", "appkey": appkey, "appsecret": appsecret},
    )
    data = res.json()
    token = data.get("access_token")
    if not token:
        reason = data.get("error_description") or data.get("msg1") or str(data)
        raise ValueError(
            f"Failed to issue KIS access token: {reason} "
            "(check kis_appkey.txt/kis_secretkey.txt in the KIS_KEY_PATH folder are "
            "correct and current, that the account is registered for real/live "
            "Open API access, and that token issuance hasn't been rate-limited — "
            "KIS allows roughly one issuance per minute per appkey)."
        )
    expires_in = int(data.get("expires_in", 86400))
    expires = now + max(expires_in - _KIS_TOKEN_REFRESH_MARGIN_SEC, 60)
    _KIS_TOKEN_CACHE["token"] = token
    _KIS_TOKEN_CACHE["expires"] = expires
    _save_kis_token_cache({"token": token, "expires": expires})
    _KIS_TOKEN_FAIL["until"] = 0.0
    _KIS_TOKEN_FAIL["error"] = None
    return token, appkey, appsecret


# KIS reply codes for a token the server no longer accepts (EGW00121 invalid,
# EGW00123 expired). Seen when another process reissued the token or the
# server expired it before our cached "expires" (review_agy M4).
_KIS_TOKEN_REJECTED_CODES = frozenset({"EGW00121", "EGW00123"})
# The per-second limits: EGW00201 counts the app key's calls (docs/ui.md 8.101),
# EGW00215 ("원장에서 허용 가능한 초당 거래건수를 초과") the account ledger's (8.226).
_KIS_RATE_LIMITED_CODES = frozenset({"EGW00201", "EGW00215"})

# One pace for every KIS REST call of the process (docs/ui.md 8.101). KIS
# counts the calls per app key per second (about 20 on a real account), but
# the app's callers ran unpaced side by side -- the realtime REST fallback's
# five workers (two calls a stock in NXT hours), History's KIS 조회 and Total
# Asset's cash check with a dividend call per stock back to back -- and the
# bursts drew EGW00201. Calls are spaced _KIS_MIN_INTERVAL apart across all
# threads (10 a second, half the limit), and a call refused with EGW00201 (or EGW00215) is
# sent again after each of _KIS_RATE_RETRY_WAITS.
_KIS_MIN_INTERVAL = 0.1
_KIS_RATE_RETRY_WAITS = (0.5, 1.0)
_KIS_RATE_LOCK = threading.Lock()
_KIS_NEXT_SLOT = [0.0]          # time.monotonic() of the next free slot


def _kis_pace() -> None:
    """Wait for this call's slot: _KIS_MIN_INTERVAL after the previous one,
    whichever thread made it. The slot is taken under the lock, the wait is
    outside it."""
    with _KIS_RATE_LOCK:
        now = time.monotonic()
        slot = max(now, _KIS_NEXT_SLOT[0])
        _KIS_NEXT_SLOT[0] = slot + _KIS_MIN_INTERVAL
    if slot > now:
        time.sleep(slot - now)


def kis_error_text(e: BaseException) -> str:
    """One short line for a failed KIS call, for the log and the screen
    (user direction 2026-12-03: the full HTTPError text with its URL was too
    long). An HTTP error names the status, the endpoint's last path part and
    the reply's own code and message when it sent one, e.g.
    "KIS 500 inquire-balance: EGW00201 초당 거래건수를 초과하였습니다." --
    the reply code is what tells a rate limit from a server fault."""
    r = getattr(e, "response", None)
    if isinstance(e, requests.HTTPError) and r is not None:
        path = str(getattr(r, "url", "") or "").split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        text = f"KIS {r.status_code} {path}".rstrip()
        try:
            d = r.json()
        except ValueError:
            d = None
        if isinstance(d, dict):
            # The OAuth endpoints answer with error_code / error_description.
            code = d.get("msg_cd") or d.get("error_code")
            msg = d.get("msg1") or d.get("error_description")
            if code or msg:
                text += f": {str(code or '').strip()} {str(msg or '').strip()}".rstrip()
        return text
    if isinstance(e, requests.Timeout):
        return "KIS timeout"
    if isinstance(e, requests.ConnectionError):
        return "KIS connection failed"
    return _without_query(str(e)) or type(e).__name__


def is_expected_kis_failure(e: BaseException) -> bool:
    """A failure that is KIS's or the network's, not a bug of ours: logged in
    one line without a traceback."""
    return isinstance(e, (requests.RequestException, RuntimeError))


def _token_rejected(r) -> bool:
    """True when reply `r` says the access token itself was refused."""
    if getattr(r, "status_code", None) == 401:
        return True
    try:
        d = r.json()
    except ValueError:
        return False
    return isinstance(d, dict) and str(d.get("msg_cd", "")).strip() in _KIS_TOKEN_REJECTED_CODES


def _rate_limited(r) -> bool:
    """True when reply `r` is over one of KIS's per-second limits (_KIS_RATE_LIMITED_CODES)."""
    try:
        d = r.json()
    except ValueError:
        return False
    return isinstance(d, dict) and str(d.get("msg_cd", "")).strip() in _KIS_RATE_LIMITED_CODES


def _drop_kis_token(token: str) -> None:
    """Forget `token` in memory and on disk (only if it is still the cached
    one), so the next _get_kis_token issues or reloads a fresh token."""
    with _KIS_TOKEN_LOCK:
        if _KIS_TOKEN_CACHE["token"] == token:
            _KIS_TOKEN_CACHE["token"] = None
            _KIS_TOKEN_CACHE["expires"] = 0
        if _load_kis_token_cache().get("token") == token:
            _save_kis_token_cache({})


_URL_QUERY = re.compile(r"\?[^\s'\")>]*")


def _without_query(text: str) -> str:
    """`text` with every URL query string cut off: the account calls carry
    CANO / ACNT_PRDT_CD there, and a requests error message quotes the URL."""
    return _URL_QUERY.sub("", text)


def _kis_get(path: str, tr_id: str, params: dict, timeout: float, tr_cont: str = ""):
    """GET a KIS REST endpoint with fresh headers, paced with every other KIS
    call (`_kis_pace`). A reply refusing the token (HTTP 401 / EGW00121 /
    EGW00123) drops the cached token and retries once with a new one; one
    over a per-second limit (EGW00201 / EGW00215) is sent again after each of
    _KIS_RATE_RETRY_WAITS (docs/ui.md 8.101). Returns the response unchecked
    (callers raise_for_status).

    The account number never reaches a log or an error window through the
    request URL (review 2026-12-02): a transport error is raised again with
    the query string cut from its message, and the response's url loses it,
    so raise_for_status() names the path only."""
    r = None
    token_retried = False
    rate_waits = list(_KIS_RATE_RETRY_WAITS)
    while True:
        headers = _kis_headers(tr_id)
        if tr_cont:
            headers["tr_cont"] = tr_cont
        _kis_pace()
        try:
            r = _KIS_SESSION.get(f"{_KIS_BASE_URL}{path}", headers=headers, params=params, timeout=timeout)
        except requests.RequestException as e:
            if "?" not in str(e):
                raise
            try:
                clean = type(e)(_without_query(str(e)))
            except TypeError:                # a subclass with its own constructor
                clean = requests.RequestException(_without_query(str(e)))
            raise clean from None            # the chained original would print the URL again
        url = getattr(r, "url", None)
        if isinstance(url, str) and "?" in url:
            r.url = url.split("?", 1)[0]
        if not token_retried and _token_rejected(r):
            token_retried = True
            logger.warning("[KIS %s] access token refused; reissuing and retrying once", tr_id)
            _drop_kis_token(str(headers.get("authorization", "")).removeprefix("Bearer "))
            continue
        if rate_waits and _rate_limited(r):
            wait = rate_waits.pop(0)
            logger.info("[KIS %s] over the per-second limit; retrying in %.1fs", tr_id, wait)
            # Hold every thread's next slot back too: the others kept sending at
            # the pace during this back-off and drew EGW00201 in turn (code
            # review/gemini.md 2026-12-08 P1).
            with _KIS_RATE_LOCK:
                _KIS_NEXT_SLOT[0] = max(_KIS_NEXT_SLOT[0], time.monotonic() + wait)
            time.sleep(wait)
            continue
        return r


def _kis_headers(tr_id: str) -> dict:
    token, appkey, appsecret = _get_kis_token()
    return {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {token}",
        "appkey": appkey,
        "appsecret": appsecret,
        "tr_id": tr_id,
        "custtype": "P",
    }


# KIS 관심종목(멀티종목) 시세 (intstock-multprice, FHKST11300006): up to 30
# stocks a call, each with its own market code -- "J" KRX, "NX" NXT (0 for a
# stock NXT does not trade; checked against the live API on 2026-12-08). The
# fallback of data.quotes when Naver's quotes fail (docs/ui.md 8.102).
_MULTI_QUOTE_MAX = 30


def _multi_quote_batch(codes: list, market_div: str) -> dict:
    """{code: price} of one intstock-multprice call (at most _MULTI_QUOTE_MAX
    codes); a price of 0 (no trade on that market) is left out. Raises a
    KIS_ERRORS member on failure."""
    params = {}
    for i, code in enumerate(codes, 1):
        params[f"FID_COND_MRKT_DIV_CODE_{i}"] = market_div
        params[f"FID_INPUT_ISCD_{i}"] = code
    r = _kis_get("/uapi/domestic-stock/v1/quotations/intstock-multprice", "FHKST11300006", params, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[intstock-multprice] KIS API error: {d.get('msg1', d)}")
    out = {}
    for row in d.get("output") or []:
        price = _to_float_or_none(row.get("inter2_prpr"))
        code = str(row.get("inter_shrn_iscd", "")).strip()
        if code and price is not None and price > 0:
            out[code] = price
    return out


def fetch_kis_multi_quotes(codes: list, nxt: bool = False) -> dict:
    """{code: (price, krx_price)} for KR stocks, _MULTI_QUOTE_MAX a call.
    `nxt` (the live displays outside the KRX session, docs/ui.md 8.97): the
    price is NXT's where NXT trades the stock, the KRX one otherwise;
    krx_price is always KRX's. A failed NXT call leaves the KRX prices
    (code review/codex.md 2026-12-07 P1 4). A chunk whose KRX call fails is
    left out and the others are returned (code review/gemini.md 2026-12-08
    P1); the first failure is raised only when every chunk failed."""
    codes = list(dict.fromkeys(c for c in codes if c))
    out: dict = {}
    first_error = None
    for start in range(0, len(codes), _MULTI_QUOTE_MAX):
        chunk = codes[start:start + _MULTI_QUOTE_MAX]
        try:
            krx = _multi_quote_batch(chunk, "J")
        except KIS_ERRORS as e:
            logger.warning("[intstock-multprice] %d quotes failed: %s", len(chunk), kis_error_text(e))
            first_error = first_error or e
            continue
        nx = {}
        if nxt:
            try:
                nx = _multi_quote_batch(chunk, "NX")
            except KIS_ERRORS as e:
                logger.info("[intstock-multprice] NXT quotes failed, keeping KRX's: %s", kis_error_text(e))
        for code in chunk:
            k = krx.get(code)
            p = nx.get(code) or k
            if p is not None:
                out[code] = (p, k)
    if first_error is not None and not out:
        raise first_error
    return out


# KIS 업종 현재지수 (inquire-index-price, FHPUP02100000) codes. VKOSPI is 0503 in
# KIS's index master (idxcode.mst); its figures match KRX's derivative-index
# service to the cent (docs/ui.md 8.141). Naver has no VKOSPI, so data.quotes'
# Naver -> KIS index chain is never asked for it: callers call KIS directly.
_KIS_INDEX_CODES = {"KOSPI": "0001", "KOSDAQ": "1001", "VKOSPI": "0503"}
# inquire-daily-indexchartprice answers at most this many bars a call, newest first.
_KIS_INDEX_DAILY_PAGE = 50
_KIS_INDEX_DAILY_MAX_PAGES = 20


def fetch_kis_index_prices(names=("KOSPI", "KOSDAQ")) -> dict:
    """{name: level} of KOSPI / KOSDAQ now (the fallback of data.quotes'
    index quotes, docs/ui.md 8.102); an unreadable or failed one is left out
    (code review/gemini.md 2026-12-08 P1). Raises the first KIS_ERRORS member
    when no index was read and a call failed."""
    out = {}
    first_error = None
    for name in names:
        code = _KIS_INDEX_CODES.get(name)
        if code is None:
            continue
        try:
            r = _kis_get("/uapi/domestic-stock/v1/quotations/inquire-index-price", "FHPUP02100000",
                         {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code}, timeout=10)
            r.raise_for_status()
            d = r.json()
            if d.get("rt_cd") != "0":
                raise RuntimeError(f"[inquire-index-price] KIS API error: {d.get('msg1', d)}")
        except KIS_ERRORS as e:
            logger.warning("[inquire-index-price] %s failed: %s", name, kis_error_text(e))
            first_error = first_error or e
            continue
        level = _to_float_or_none((d.get("output") or {}).get("bstp_nmix_prpr"))
        if level is not None and level > 0:
            out[name] = level
    if first_error is not None and not out:
        raise first_error
    return out


def _signed_change(value, sign) -> float | None:
    """A KIS "vs the previous day" figure with its direction from the sign code
    (1 limit up, 2 up, 3 unchanged, 4 limit down, 5 down), whichever way the
    figure itself is written."""
    v = _to_float_or_none(value)
    if v is None:
        return None
    sign = str(sign or "").strip()
    if sign in ("1", "2"):
        return abs(v)
    if sign in ("4", "5"):
        return -abs(v)
    if sign == "3":
        return 0.0
    return v


def fetch_kis_index_quote(name: str) -> tuple[float, float | None] | None:
    """(level, change vs the previous session) of the KIS index `name`
    (_KIS_INDEX_CODES) now; None when KIS has no positive level. The change is
    KIS's own (``bstp_nmix_prdy_vrss``): VKOSPI's card takes it while the
    session runs, so a daily series one session short cannot make it a
    two-session change (docs/ui.md 8.153). Raises KIS_ERRORS."""
    r = _kis_get("/uapi/domestic-stock/v1/quotations/inquire-index-price", "FHPUP02100000",
                 {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": _KIS_INDEX_CODES[name]}, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[inquire-index-price] KIS API error: {d.get('msg1', d)}")
    out = d.get("output") or {}
    level = _to_float_or_none(out.get("bstp_nmix_prpr"))
    if level is None or level <= 0:
        return None
    return level, _signed_change(out.get("bstp_nmix_prdy_vrss"), out.get("prdy_vrss_sign"))


def fetch_kis_index_daily(name: str, start: str, end: str) -> dict:
    """{YYYYMMDD: (open, high, low, close)} of the KIS index `name`
    (_KIS_INDEX_CODES) for the sessions in [start, end] (YYYYMMDD), from
    inquire-daily-indexchartprice (FHKUP03500100). The service answers the
    newest _KIS_INDEX_DAILY_PAGE bars up to its end date, so older ones are
    asked page by page. A bar without a close is left out. Raises KIS_ERRORS
    (RuntimeError for a refused call) when the first page fails; a later page's
    failure keeps what was read."""
    code = _KIS_INDEX_CODES[name]
    out: dict = {}
    page_end = end
    for page in range(_KIS_INDEX_DAILY_MAX_PAGES):
        try:
            r = _kis_get("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100",
                         {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                          "FID_INPUT_DATE_2": page_end, "FID_PERIOD_DIV_CODE": "D"}, timeout=10)
            r.raise_for_status()
            d = r.json()
            if d.get("rt_cd") != "0":
                raise RuntimeError(f"[inquire-daily-indexchartprice] KIS API error: {d.get('msg1', d)}")
        except KIS_ERRORS:
            if page == 0:
                raise
            logger.warning("[inquire-daily-indexchartprice] %s: page ending %s failed; keeping %d bars",
                           name, page_end, len(out), exc_info=True)
            break
        days = []
        for row in d.get("output2") or []:
            day = str(row.get("stck_bsop_date") or "")
            close = _to_float_or_none(row.get("bstp_nmix_prpr"))
            if len(day) != 8 or not day.isdigit() or close is None or close <= 0:
                continue
            days.append(day)
            if start <= day <= end:
                out[day] = (_to_float_or_none(row.get("bstp_nmix_oprc")), _to_float_or_none(row.get("bstp_nmix_hgpr")),
                            _to_float_or_none(row.get("bstp_nmix_lwpr")), close)
        oldest = min(days, default=None)
        if oldest is None or oldest <= start or len(days) < _KIS_INDEX_DAILY_PAGE:
            break
        page_end = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
    return out


def fetch_kis_holiday_page(base_date: str) -> list:
    """One page of KIS chk-holiday (CTCA0903R): about 24 consecutive calendar days starting at
    `base_date` (YYYYMMDD), weekends included, each with bass_dt and the opnd_yn open-day flag.
    Page forward by asking again from the day after the last row (data/krx_calendar.py caches
    the result; KIS asks callers to keep this TR to about one use a day)."""
    r = _kis_get("/uapi/domestic-stock/v1/quotations/chk-holiday", "CTCA0903R",
                 {"BASS_DT": base_date, "CTX_AREA_NK": "", "CTX_AREA_FK": ""}, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[chk-holiday] KIS API error: {d.get('msg1', d)}")
    return d.get("output") or []


def _to_float(s) -> float:
    try:
        return float(str(s).replace(",", "").strip() or "0")
    except (ValueError, TypeError):
        return 0.0


# inquire-balance pages hold up to 50 names each; this many pages is far more
# than a personal account needs and only stops a server that keeps answering
# "more data".
_BALANCE_MAX_PAGES = 20


def _to_float_or_none(s) -> float | None:
    """A numeric KIS field, or None when it is missing or not a number."""
    if s is None:
        return None
    try:
        text = str(s).replace(",", "").strip()
        return float(text) if text else None
    except (ValueError, TypeError):
        return None


def _deposit_of(summary) -> float:
    """The deposit from an inquire-balance output2 row; NaN when the row has no
    readable deposit field at all, so the caller can keep the value it has
    instead of storing a 0 KIS never reported (review_codex.md 2026-11-20 #3).
    A real "0" is returned as 0.0.

    The D+2 deposit (prvs_rcdl_excc_amt) comes first, dnca_tot_amt (D+0) only
    when it is missing: KR trades settle two business days later, so the D+0
    figure still holds the cash of a buy from the last two days (and lacks a
    sell's proceeds) while Trading History already lists the lot as held /
    sold -- the total assets counted a recent buy twice and dropped a recent
    sell (review 2026-11-23 #1)."""
    if not isinstance(summary, dict):
        return float("nan")
    settled = _to_float_or_none(summary.get("prvs_rcdl_excc_amt"))
    if settled is not None:
        return settled
    current = _to_float_or_none(summary.get("dnca_tot_amt"))
    return current if current is not None else float("nan")


def fetch_account_balance() -> dict:
    """The account's deposit and stock holdings via KIS inquire-balance (TTTC8434R).

    Returns {"deposit": float KRW, "holdings": [{"ticker", "name", "qty", "avg_price"}],
    "holdings_complete": bool}: holdings with a positive quantity from every page
    (continuation via tr_cont / ctx_area_*; review_codex.md 2026-11-20 #4), and
    holdings_complete False when paging stopped at _BALANCE_MAX_PAGES. The
    deposit is NaN when the reply carries no readable deposit field (an empty
    output2), never a made-up 0. Unlike the old Kiwoom flow, KIS balance
    inquiry needs no account password/OTP. Raises a KIS_ERRORS member on failure."""
    cano, acnt_prdt_cd = _get_kis_account()
    base = {
        "CANO": cano,
        "ACNT_PRDT_CD": acnt_prdt_cd,
        "AFHR_FLPR_YN": "N",
        "OFL_YN": "",
        "INQR_DVSN": "02",
        "UNPR_DVSN": "01",
        "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N",
        "PRCS_DVSN": "01",
    }
    holdings: list = []
    summary = None
    complete = False
    fk = nk = ""
    for _page in range(_BALANCE_MAX_PAGES):
        params = dict(base, CTX_AREA_FK100=fk, CTX_AREA_NK100=nk)
        r = _kis_get("/uapi/domestic-stock/v1/trading/inquire-balance", "TTTC8434R", params, timeout=5,
                     tr_cont="N" if (fk or nk) else "")
        r.raise_for_status()
        d = r.json()
        if d.get("rt_cd") != "0":
            raise RuntimeError(f"[inquire-balance] KIS API error: {d.get('msg1', d)}")
        for row in d.get("output1") or []:
            qty = _to_float(row.get("hldg_qty"))
            if qty > 0:
                holdings.append({"ticker": str(row.get("pdno", "")).strip(),
                                 "name": str(row.get("prdt_name", "")).strip(),
                                 "qty": qty, "avg_price": _to_float(row.get("pchs_avg_pric"))})
        if summary is None:
            output2 = d.get("output2") or []
            if output2:
                summary = output2[0]
        if r.headers.get("tr_cont") not in ("M", "F"):
            complete = True
            break
        fk, nk = d.get("ctx_area_fk100", ""), d.get("ctx_area_nk100", "")
    if not complete:
        logger.warning("[inquire-balance] stopped after %d pages; holdings may be incomplete", _BALANCE_MAX_PAGES)
    return {"deposit": _deposit_of(summary), "holdings": holdings, "holdings_complete": complete}


# The CMA (docs/ui.md 8.37): a separate KIS account under the same 8-digit CANO
# as kis_account.txt, told apart by its product code -- "21" for the user's
# account (checked against the live API on 2026-12-01: -21 answers
# inquire-account-balance with the CMA balance, -01 is the stock account).
# KIS_CMA_PRDT_CD overrides it.
_CMA_PRDT_CD_DEFAULT = "21"


def _cma_product_code() -> str:
    code = os.environ.get("KIS_CMA_PRDT_CD", _CMA_PRDT_CD_DEFAULT).strip()
    if len(code) != 2 or not code.isdigit():
        raise ValueError(f"KIS_CMA_PRDT_CD must be two digits, found {code!r}")
    return code


def _cma_balance_of(summary) -> float:
    """The CMA account's total from an inquire-account-balance output2 object:
    tot_asst_amt (cash + whatever the CMA holds, RP / 발행어음 included), NaN
    when the reply has no readable figure -- never a made-up 0."""
    if not isinstance(summary, dict):
        return float("nan")
    total = _to_float_or_none(summary.get("tot_asst_amt"))
    return total if total is not None else float("nan")


def fetch_cma_balance() -> float:
    """The CMA balance in KRW via KIS 투자계좌자산현황조회 (inquire-account-balance,
    CTRP6548R) on the CMA product code (_cma_product_code). NaN when KIS sends
    no readable total. Raises a KIS_ERRORS member on failure (a CMA account that
    does not exist answers rt_cd != "0")."""
    cano, _ = _get_kis_account()
    params = {"CANO": cano, "ACNT_PRDT_CD": _cma_product_code(),
              "INQR_DVSN_1": "", "BSPR_BF_DT_APLY_YN": ""}
    r = _kis_get("/uapi/domestic-stock/v1/trading/inquire-account-balance", "CTRP6548R", params, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[inquire-account-balance] KIS API error: {d.get('msg1', d)}")
    summary = d.get("output2")
    if isinstance(summary, list):            # documented as an object; accept a one-row list too
        summary = summary[0] if summary else None
    return _cma_balance_of(summary)


def _ymd(day: str) -> str:
    return day.replace("-", "")


def fetch_ksd_dividends(code: str, start: str, end: str) -> list[dict]:
    """One stock's dividend schedule from KIS 예탁원정보(배당일정)
    (ksdinfo/dividend, HHKDB669102C0): market-wide data, not the account's.
    Returns [{"record_date", "pay_date" (YYYY-MM-DD, "" before it is set),
    "per_share", "kind", "name"}] for record dates in start..end; a stock has
    a handful a year, so one page is enough. Raises a KIS_ERRORS member on
    failure. Checked live on 2026-12-02: per_sto_divi_amt is KRW per share,
    divi_pay_dt "YYYY/MM/DD"."""
    params = {"CTS": " ", "GB1": "0", "F_DT": _ymd(start), "T_DT": _ymd(end), "SHT_CD": code, "HIGH_GB": " "}
    r = _kis_get("/uapi/domestic-stock/v1/ksdinfo/dividend", "HHKDB669102C0", params, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[ksdinfo/dividend] KIS API error: {d.get('msg1', d)}")
    out = []
    for row in d.get("output1") or []:
        rec = row.get("record_date") or ""
        if len(rec) != 8 or row.get("sht_cd") != code:
            continue
        out.append({"record_date": f"{rec[:4]}-{rec[4:6]}-{rec[6:]}",
                    "pay_date": (row.get("divi_pay_dt") or "").replace("/", "-"),
                    "per_share": _to_float(row.get("per_sto_divi_amt")),
                    "kind": row.get("divi_kind") or "", "name": row.get("isin_name") or ""})
    return out


_OPINION_PAGE = 100            # rows one invest-opinion reply holds at most (seen live 2026-12-24)
_OPINION_MAX_PAGES = 4


def _opinion_page(code: str, start: str, end: str) -> list:
    r = _kis_get("/uapi/domestic-stock/v1/quotations/invest-opinion", "FHKST663300C0",
                 {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "16633", "FID_INPUT_ISCD": code,
                  "FID_INPUT_DATE_1": f"00{start}", "FID_INPUT_DATE_2": f"00{end}"}, timeout=10)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(f"[invest-opinion] KIS API error: {d.get('msg1', d)}")
    return d.get("output") or []


def fetch_kis_opinions(code: str, start: str, end: str) -> list[dict]:
    """The brokers' opinions on a KR stock dated [start, end] (YYYYMMDD), newest first, from 종목투자의견
    (FHKST663300C0): {"date" (YYYY-MM-DD), "broker", "opinion", "prev_opinion" (as KIS words them), "target"
    (KRW; None when the broker gave none: KIS sends 0, as for NotRated), "prev_close" (the close before that day,
    or None)}. KIS's opinion codes are left out: BUY is 2 as the opinion and 3 as the previous one.

    A reply holds the newest _OPINION_PAGE rows and names no next page: older ones are asked again up to the
    oldest day read, whose rows may be cut. Raises KIS_ERRORS when the first page fails; a later page's
    failure keeps what was read."""
    out: dict = {}
    page_end = end
    for page in range(_OPINION_MAX_PAGES):
        try:
            rows = _opinion_page(code, start, page_end)
        except KIS_ERRORS:
            if page == 0:
                raise
            logger.warning("[invest-opinion] %s: page ending %s failed; keeping %d rows", code, page_end, len(out),
                           exc_info=True)
            break
        days = []
        for row in rows:
            day, broker = str(row.get("stck_bsop_date") or ""), str(row.get("mbcr_name") or "").strip()
            if len(day) != 8 or not day.isdigit() or not broker:
                continue
            days.append(day)
            target, close = _to_float(row.get("hts_goal_prc")), _to_float(row.get("stck_prdy_clpr"))
            item = {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "broker": broker,
                    "opinion": str(row.get("invt_opnn") or "").strip(),
                    "prev_opinion": str(row.get("rgbf_invt_opnn") or "").strip(),
                    "target": target if target > 0 else None, "prev_close": close if close > 0 else None}
            out.setdefault(tuple(item.values()), item)
        oldest = min(days, default=None)
        if len(rows) < _OPINION_PAGE or oldest is None or oldest <= start or oldest >= page_end:
            break
        page_end = oldest
    return sorted(out.values(), key=lambda x: x["date"], reverse=True)


_RIGHTS_MAX_PAGES = 20


def fetch_kis_period_rights(start: str, end: str) -> list[dict]:
    """The stock account's rights (dividends among them) from KIS
    기간별계좌권리현황조회 (period-rights, CTRGA011R), raw rows.

    Not yet seen with data (2026-12-02: the account had held no stock over a
    record date, KIS answers KIER2620 "no data", returned here as []). All pages, or a
    RuntimeError: a dividend on a page not read would pass for interest in the unattended
    cash check (code review/codex.md 2026-12-22 R03). The
    fields the KIS example names -- prdt_name, pdno, rght_type_cd,
    cash_dfrm_dt (cash payment day), last_alct_amt, tax_amt -- are read by
    portfolio.cash_flow_calc.rights_dividends. The log gets the number of rows and the names
    of the fields that hold something, never a value: the rows are the account's (which stock,
    how much, the tax), and the log is kept (code review/codex.md 2026-12-22 R04)."""
    cano, prdt = _get_kis_account()
    rows: list = []
    cursor = ("", "")
    seen = {cursor}
    for _page in range(_RIGHTS_MAX_PAGES):
        params = {"INQR_DVSN": "03", "CUST_RNCNO25": "", "HMID": "", "CANO": cano, "ACNT_PRDT_CD": prdt,
                  "INQR_STRT_DT": _ymd(start), "INQR_END_DT": _ymd(end), "RGHT_TYPE_CD": "", "PDNO": "",
                  "PRDT_TYPE_CD": "", "CTX_AREA_NK100": cursor[1], "CTX_AREA_FK100": cursor[0]}
        r = _kis_get("/uapi/domestic-stock/v1/trading/period-rights", "CTRGA011R", params, timeout=10,
                     tr_cont="N" if _page else "")
        r.raise_for_status()
        d = r.json()
        if d.get("msg_cd") == "KIER2620":                 # 조회할 자료가 없습니다
            return rows
        if d.get("rt_cd") != "0":
            raise RuntimeError(f"[period-rights] KIS API error: {d.get('msg1') or d.get('msg_cd') or 'no message'}")
        page = d.get("output") or []
        if page:
            logger.info("[period-rights] %d rows; fields with a value: %s", len(page),
                        " ".join(sorted({k for row in page for k, v in row.items() if str(v or "").strip()})))
        rows += page
        if r.headers.get("tr_cont") not in ("F", "M"):
            return rows
        cursor = (str(d.get("ctx_area_fk100") or "").strip(), str(d.get("ctx_area_nk100") or "").strip())
        if cursor in seen:
            raise RuntimeError("[period-rights] KIS says more pages follow but gives no new cursor")
        seen.add(cursor)
    raise RuntimeError(f"[period-rights] more than {_RIGHTS_MAX_PAGES} pages")


# inquire-daily-ccld comes as two TRs: TTTC0081R for the last three months and
# CTSC9215R for anything older. Days at or after today - _CCLD_RECENT_DAYS go to
# the first (a little inside three months, so a range edge never falls between).
_CCLD_RECENT_DAYS = 89
_CCLD_MAX_PAGES = 50
_SIDE_CODES = {"01": "sell", "02": "buy"}


class _CcldPageLimit(RuntimeError):
    """start..end holds more than _CCLD_MAX_PAGES pages of inquire-daily-ccld rows."""


def _fetch_ccld_range(tr_id: str, cano: str, prdt: str, start, end) -> list:
    """Every executed-order row of inquire-daily-ccld for start..end (dates), all pages.

    A range past the page limit is split in two halves, each read the same way,
    down to single days; only one day that still does not fit raises (a
    _CcldPageLimit, a KIS_ERRORS member). A cut-off list would lose the pages
    after it for good -- the import moves its next start past them -- and
    failing the whole range instead would fail every later run on the same
    range too (reviews/codex.md 2026-12-01 P1, PR #106 review)."""
    try:
        return _fetch_ccld_pages(tr_id, cano, prdt, start, end)
    except _CcldPageLimit:
        if start >= end:
            raise
        mid = start + (end - start) // 2
        logger.info("[inquire-daily-ccld %s] %s..%s split at %s (page limit)", tr_id, start, end, mid)
        return (_fetch_ccld_range(tr_id, cano, prdt, start, mid)
                + _fetch_ccld_range(tr_id, cano, prdt, mid + timedelta(days=1), end))


def _fetch_ccld_pages(tr_id: str, cano: str, prdt: str, start, end) -> list:
    """The rows of one inquire-daily-ccld query for start..end, following the
    continuation up to _CCLD_MAX_PAGES pages; _CcldPageLimit past that."""
    rows: list = []
    fk = nk = ""
    for _page in range(_CCLD_MAX_PAGES):
        params = {
            "CANO": cano, "ACNT_PRDT_CD": prdt,
            "INQR_STRT_DT": start.strftime("%Y%m%d"), "INQR_END_DT": end.strftime("%Y%m%d"),
            "SLL_BUY_DVSN_CD": "00",      # both sides
            "INQR_DVSN": "00",            # oldest first
            "PDNO": "", "CCLD_DVSN": "01",   # executed orders only
            "ORD_GNO_BRNO": "", "ODNO": "", "INQR_DVSN_3": "00", "INQR_DVSN_1": "",
            "CTX_AREA_FK100": fk, "CTX_AREA_NK100": nk,
            "EXCG_ID_DVSN_CD": "ALL",     # KRX and NXT
        }
        r = _kis_get("/uapi/domestic-stock/v1/trading/inquire-daily-ccld", tr_id, params, timeout=10,
                     tr_cont="N" if (fk or nk) else "")
        r.raise_for_status()
        d = r.json()
        if d.get("rt_cd") != "0":
            raise RuntimeError(f"[inquire-daily-ccld {tr_id}] KIS API error: {d.get('msg1', d)}")
        rows.extend(d.get("output1") or [])
        if r.headers.get("tr_cont") not in ("M", "F"):
            return rows
        fk, nk = d.get("ctx_area_fk100", ""), d.get("ctx_area_nk100", "")
    raise _CcldPageLimit(f"[inquire-daily-ccld {tr_id}] more than {_CCLD_MAX_PAGES} pages for "
                         f"{start:%Y-%m-%d}..{end:%Y-%m-%d}; executions not imported")


def parse_execution(row: dict) -> dict | None:
    """One inquire-daily-ccld output1 row -> {"date" (YYYY-MM-DD), "time", "order_no",
    "ticker", "name", "side" ("buy"/"sell"), "qty", "amount", "price"} with the
    order's cumulative fill so far; None for a row with no fill or an unknown side."""
    side = _SIDE_CODES.get(str(row.get("sll_buy_dvsn_cd", "")).strip())
    qty = _to_float(row.get("tot_ccld_qty"))
    ord_dt = str(row.get("ord_dt", "")).strip()
    if side is None or qty <= 0 or len(ord_dt) != 8:
        return None
    amount = _to_float(row.get("tot_ccld_amt"))
    price = _to_float(row.get("avg_prvs")) or (amount / qty)
    if amount <= 0:
        amount = price * qty
    return {
        "date": f"{ord_dt[:4]}-{ord_dt[4:6]}-{ord_dt[6:]}",
        "time": str(row.get("ord_tmd", "")).strip(),
        "order_no": str(row.get("odno", "")).strip(),
        "ticker": str(row.get("pdno", "")).strip(),
        "name": str(row.get("prdt_name", "")).strip(),
        "side": side, "qty": qty, "amount": amount, "price": price,
    }


_TRADE_PROFIT_MAX_PAGES = 50


def _cost_or_none(value) -> float | None:
    """A charged amount; None when it is missing or not a finite number."""
    got = _to_float_or_none(value)
    return got if got is not None and math.isfinite(got) else None


def parse_trade_cost(row: dict) -> dict | None:
    """One inquire-period-trade-profit output1 row -> {"date", "ticker", "buy_amount",
    "sell_amount", "fee", "tax"} (the trade amounts before costs, the commission and
    the taxes the account was charged); None for a row with no date, ticker or trade, and for
    one whose fee or tax cannot be read: taken as 0 it was saved as settled for good, while a
    missing row holds the fill until the next query (code review/codex.md 2026-12-22 R02).
    A blank tax is 0 (a buy has none)."""
    trad_dt = str(row.get("trad_dt", "")).strip()
    ticker = str(row.get("pdno", "")).strip()
    buy, sell = _to_float(row.get("buy_amt")), _to_float(row.get("sll_amt"))
    if len(trad_dt) != 8 or not ticker or (buy <= 0 and sell <= 0):
        return None
    fee, raw_tax = _cost_or_none(row.get("fee")), row.get("tl_tax")
    tax = 0.0 if raw_tax is None or not str(raw_tax).strip() else _cost_or_none(raw_tax)
    if fee is None or tax is None:
        logger.warning("[inquire-period-trade-profit] %s %s: unreadable fee or tax, not settled yet", trad_dt, ticker)
        return None
    return {"date": f"{trad_dt[:4]}-{trad_dt[4:6]}-{trad_dt[6:]}", "ticker": ticker,
            "buy_amount": buy, "sell_amount": sell, "fee": fee, "tax": tax}


def fetch_kis_trade_costs(start, end=None, today=None) -> list:
    """The commission and taxes KIS charged per trade day and stock between
    `start` and `end` (dates, inclusive; end defaults to today), from
    기간별매매손익현황조회 (inquire-period-trade-profit, TTTC8715R), each row parsed
    by parse_trade_cost. inquire-daily-ccld carries no fee or tax, so Trading
    History's KIS import takes them from here (docs/ui.md 8.28). Raises a
    KIS_ERRORS member on failure."""
    today = today or datetime.now(_KST).date()
    end = min(end or today, today)
    if start > end:
        return []
    cano, prdt = _get_kis_account()
    rows: list = []
    fk = nk = ""
    for _page in range(_TRADE_PROFIT_MAX_PAGES):
        params = {
            "CANO": cano, "ACNT_PRDT_CD": prdt,
            "SORT_DVSN": "01",            # oldest first
            "INQR_STRT_DT": start.strftime("%Y%m%d"), "INQR_END_DT": end.strftime("%Y%m%d"),
            "CBLC_DVSN": "00", "PDNO": "",
            "CTX_AREA_FK100": fk, "CTX_AREA_NK100": nk,
        }
        r = _kis_get("/uapi/domestic-stock/v1/trading/inquire-period-trade-profit", "TTTC8715R", params,
                     timeout=10, tr_cont="N" if (fk or nk) else "")
        r.raise_for_status()
        d = r.json()
        if d.get("rt_cd") != "0":
            raise RuntimeError(f"[inquire-period-trade-profit] KIS API error: {d.get('msg1', d)}")
        rows.extend(d.get("output1") or [])
        if r.headers.get("tr_cont") not in ("M", "F"):
            break
        fk, nk = d.get("ctx_area_fk100", ""), d.get("ctx_area_nk100", "")
    else:
        logger.warning("[inquire-period-trade-profit] stopped after %d pages", _TRADE_PROFIT_MAX_PAGES)
    return [c for c in (parse_trade_cost(r) for r in rows) if c is not None]


def fetch_kis_executions(start, end=None, today=None) -> list:
    """The account's executed orders between `start` and `end` (dates, inclusive;
    end defaults to today), oldest first, each parsed by parse_execution. Splits
    the range over the recent / older TRs. Raises a KIS_ERRORS member on failure."""
    today = today or datetime.now(_KST).date()
    end = min(end or today, today)
    if start > end:
        return []
    cano, prdt = _get_kis_account()
    recent_from = today - timedelta(days=_CCLD_RECENT_DAYS)
    raw: list = []
    if start < recent_from:
        raw += _fetch_ccld_range("CTSC9215R", cano, prdt, start, min(end, recent_from - timedelta(days=1)))
    if end >= recent_from:
        raw += _fetch_ccld_range("TTTC0081R", cano, prdt, max(start, recent_from), end)
    out = [e for e in (parse_execution(r) for r in raw) if e is not None]
    if any(not e["order_no"] for e in out):
        # Orders are told apart by day and number: two without one became a single order and the
        # other was lost (code review/codex.md 2026-12-22 R01). Nothing is imported this time.
        raise RuntimeError("[inquire-daily-ccld] an executed order came without its number; executions not imported")
    out.sort(key=lambda e: (e["date"], e["time"], e["order_no"]))
    return out


def fetch_kis_investor_trend(ticker: str, days: int = 60) -> list:
    """Investor net purchases of one stock via KIS inquire-investor
    (FHKST01010900), newest first, up to `days` rows; data.flows.fetch_investor_trend
    asks it when Naver gives nothing (docs/ui.md 8.103; it was the first source
    until then). Raises a KIS_ERRORS member on failure.

    Confirmed against live output (2026-09-13): this TR only breaks investors into
    Foreigner/Institution/Retail (frgn_ntby_qty/orgn_ntby_qty/prsn_ntby_qty) — unlike
    Kiwoom's ka10059, it has no separate InvestmentTrust/PrivateEquity sub-fields, so
    those two columns are always 0 here (the desktop's StockMaDialog hid zero-only columns).
    """
    r = _kis_get("/uapi/domestic-stock/v1/quotations/inquire-investor", "FHKST01010900",
                 {"FID_INPUT_ISCD": ticker, "FID_COND_MRKT_DIV_CODE": "J"}, timeout=8)
    r.raise_for_status()
    d = r.json()
    if d.get("rt_cd") != "0":
        raise RuntimeError(d.get("msg1", "unknown error"))
    items = d.get("output", [])
    if not isinstance(items, list):      # "output": null with rt_cd 0: no usable reply
        raise ValueError(f"unexpected inquire-investor output: {type(items).__name__}")

    rows = []
    for item in items[:days]:
        dt_raw = str(item.get("stck_bsop_date", "")).strip()
        if len(dt_raw) < 8:
            continue
        date_str = f"{dt_raw[:4]}.{dt_raw[4:6]}.{dt_raw[6:8]}"
        try:
            close_price = abs(int(item.get("stck_clpr", "0") or "0"))
        except ValueError:
            close_price = 0

        def _signed(key, item=item):
            try:
                return int(str(item.get(key, "0") or "0").replace(",", "").strip())
            except ValueError:
                return 0

        rows.append({
            "Date": date_str,
            "Close": close_price,
            "Foreigner": _signed("frgn_ntby_qty"),
            "Institution": _signed("orgn_ntby_qty"),
            "Retail": _signed("prsn_ntby_qty"),
            "InvestmentTrust": _signed("ivtr_ntby_qty"),
            "PrivateEquity": _signed("orgn_prvt_ntby_qty"),
        })

    return rows
