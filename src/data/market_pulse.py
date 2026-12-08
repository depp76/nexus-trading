"""data/market_pulse.py — KOSPI / KOSDAQ breadth and foreign net buying for the
Dashboard's market strip (docs/ui.md 8.108).

One Naver call per market a refresh: ``m.stock.naver.com/api/index/<M>/integration``
carries the day's up / steady / down counts (``upDownStockInfo``) and the
investor groups' net buying (``dealTrendInfo``, 억원, provisional in the
session; the foreign and, since 8.110, the institutional figure). The five-session sums add the four sessions before it from
``/api/index/<M>/trend?bizdate=`` -- a past session never changes, so each is
asked once a process; the session dates come from ``/price`` once a day.

Breadth is Naver's count of the market's listed issues, preferred shares
included (not common shares alone): the ratio is up / (up + steady + down).

Also the US high-yield credit spread (ICE BofA US High Yield OAS, FRED
``BAMLH0A0HYM2``) for the US 10Y cell's tooltip: FRED's CSV needs no key,
is asked once a day (a failure again after 30 minutes), and runs a session or two behind (its date is shown).

Sits at the collectors' level (imports only ``data.collectors.naver`` and
``data.cache``); ``data.market`` and the Universe threads call it.
"""
from __future__ import annotations

import datetime as _dt
import logging
import threading
import time

import requests

from data.cache import PAYLOAD_ERRORS, SharedTlsAdapter
from data.collectors.naver import _NAVER_SESSION

logger = logging.getLogger(__name__)

MARKETS = ("KOSPI", "KOSDAQ")
# The Universe index row each market's figures ride on (dashboard_calc reads them there).
INDEX_TICKER = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11"}
FLOW_SESSIONS = 5
_BASE = "https://m.stock.naver.com/api/index"

_LOCK = threading.Lock()
# (market, YYYYMMDD) -> {"foreign", "institutional"} in 억원, past sessions only.
_PAST_FLOWS: dict[tuple[str, str], dict] = {}
FLOW_GROUPS = (("foreign", "foreignValue"), ("institutional", "institutionalValue"))
_DATES: dict[str, tuple[str, list[str]]] = {}        # market -> (asked on, [YYYYMMDD newest first])

_FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=BAMLH0A0HYM2"
_FRED_SESSION = requests.Session()
_FRED_SESSION.mount("https://", SharedTlsAdapter(pool_maxsize=2))
# No browser User-Agent: FRED holds a "Mozilla/5.0" request until it times out
# (seen 2026-12-08) and answers the library's own at once.
_HY: dict[str, object] = {}       # {"asked": YYYYMMDD of the last success, "retry_at": monotonic s, "value"}


def _int(text) -> int | None:
    t = str(text if text is not None else "").replace(",", "").replace("+", "").strip()
    try:
        return int(t)
    except ValueError:
        return None


def _get(url: str):
    r = _NAVER_SESSION.get(url, timeout=5)
    r.raise_for_status()
    return r.json()


def _session_dates(market: str, today: str) -> list[str]:
    """The last sessions' dates (YYYYMMDD, newest first), asked once a day."""
    with _LOCK:
        asked, dates = _DATES.get(market, ("", []))
    if asked == today and dates:
        return dates
    rows = _get(f"{_BASE}/{market}/price?pageSize={FLOW_SESSIONS + 1}&page=1")
    dates = [str(r.get("localTradedAt") or "")[:10].replace("-", "") for r in rows or []]
    dates = [d for d in dates if len(d) == 8]
    with _LOCK:
        _DATES[market] = (today, dates)
    return dates


def _past_flows(market: str, bizdate: str) -> dict:
    """{"foreign", "institutional"} (억원, None when missing) of a past session,
    asked once a process when both came back."""
    with _LOCK:
        if (market, bizdate) in _PAST_FLOWS:
            return _PAST_FLOWS[(market, bizdate)]
    body = _get(f"{_BASE}/{market}/trend?bizdate={bizdate}") or {}
    flows = {key: _int(body.get(field)) for key, field in FLOW_GROUPS}
    if None not in flows.values():
        with _LOCK:
            _PAST_FLOWS[(market, bizdate)] = flows
    return flows


def fetch_market_pulse(market: str, today: str | None = None) -> dict | None:
    """{"rise", "steady", "fall", "upper", "lower", "ratio" (0-1), "bizdate"
    (YYYY-MM-DD), "foreign" (억원, that session), "foreign_5d" (억원, the five
    sessions to it; None when one of them did not come back), "institutional"
    and "institutional_5d" alike (docs/ui.md 8.110)} of one market; None when
    Naver gave nothing usable."""
    today = today or _dt.date.today().strftime("%Y%m%d")
    try:
        body = _get(f"{_BASE}/{market}/integration") or {}
    except PAYLOAD_ERRORS as e:
        logger.info("[market_pulse] %s integration failed: %s", market, e)
        return None
    ud = body.get("upDownStockInfo") or {}
    counts = {k: _int(ud.get(f"{k}Count")) for k in ("rise", "steady", "fall", "upper", "lower")}
    if any(counts[k] is None for k in ("rise", "steady", "fall")):
        return None
    total = counts["rise"] + counts["steady"] + counts["fall"]
    deal = body.get("dealTrendInfo") or {}
    bizdate = str(deal.get("bizdate") or "")
    today_flows = {key: _int(deal.get(field)) for key, field in FLOW_GROUPS}
    out = {**counts, "ratio": counts["rise"] / total if total else None,
           "bizdate": f"{bizdate[:4]}-{bizdate[4:6]}-{bizdate[6:]}" if len(bizdate) == 8 else None}
    for key, _field in FLOW_GROUPS:
        out[key], out[f"{key}_5d"] = today_flows[key], None
    if all(v is None for v in today_flows.values()) or len(bizdate) != 8:
        return out
    try:
        before = [d for d in _session_dates(market, today) if d < bizdate][:FLOW_SESSIONS - 1]
        past = [_past_flows(market, d) for d in before]
        if len(before) == FLOW_SESSIONS - 1:
            for key, _field in FLOW_GROUPS:
                values = [today_flows[key], *(f[key] for f in past)]
                if None not in values:
                    out[f"{key}_5d"] = sum(values)
    except PAYLOAD_ERRORS as e:
        logger.info("[market_pulse] %s past flows failed: %s", market, e)
    return out


def parse_hy_oas(text: str) -> dict | None:
    """FRED's CSV ("observation_date,BAMLH0A0HYM2" then "2026-12-04,3.55"; "."
    for a missing day) -> {"date", "bp" (level), "chg_5d" (bp over the five
    observations before)}; None when there is no value."""
    obs = []
    for line in (text or "").splitlines()[1:]:
        day, _, val = line.partition(",")
        try:
            obs.append((day.strip(), float(val) * 100))
        except ValueError:
            continue
    if not obs:
        return None
    day, bp = obs[-1]
    chg = bp - obs[-6][1] if len(obs) >= 6 else None
    return {"date": day, "bp": bp, "chg_5d": chg}


_HY_RETRY_S = 1800     # FRED is slow at times: a failed ask is tried again after 30 minutes


def get_hy_oas(today: str | None = None, now: float | None = None) -> dict | None:
    """The latest US high-yield OAS, asked of FRED once a day; a failure is
    asked again after _HY_RETRY_S and the last value stays meanwhile."""
    today = today or _dt.date.today().strftime("%Y%m%d")
    now = time.monotonic() if now is None else now
    with _LOCK:
        if _HY.get("asked") == today or now < float(_HY.get("retry_at") or 0.0):
            return _HY.get("value")
        _HY["retry_at"] = now + _HY_RETRY_S
    try:
        r = _FRED_SESSION.get(_FRED_URL, timeout=5)
        r.raise_for_status()
        value = parse_hy_oas(r.text)
    except PAYLOAD_ERRORS as e:
        logger.info("[market_pulse] FRED HY OAS failed: %s", e)
        value = None
    with _LOCK:
        if value is not None:
            _HY["value"] = value
            _HY["asked"] = today
        return _HY.get("value")


def attach_market_pulse(rows: list) -> bool:
    """Write each market's pulse into its index row (``row["pulse"]``) and
    the HY OAS into the US 10Y row (``row["hy_oas"]``) of a Universe row
    list, in place; what did not come back keeps the row's previous value.
    True when any market came back."""
    by_ticker = {r.get("ticker"): r for r in rows or [] if r.get("is_index")}
    got = False
    for market in MARKETS:
        row = by_ticker.get(INDEX_TICKER[market])
        if row is None:
            continue
        pulse = fetch_market_pulse(market)
        if pulse is not None:
            row["pulse"] = pulse
            got = True
    tnx = by_ticker.get("^TNX")
    if tnx is not None:
        hy = get_hy_oas()
        if hy is not None:
            tnx["hy_oas"] = hy
    return got


def reset() -> None:
    """Forget the cached sessions (tests)."""
    with _LOCK:
        _PAST_FLOWS.clear()
        _DATES.clear()
        _HY.clear()
