"""data/market_pulse.py — KOSPI / KOSDAQ breadth, investor flows and program
trading, and the KOSPI 200 futures' investor flows, for the Dashboard's
Korea strip (docs/ui.md 8.108, 8.110, 8.114).

One Naver call per market a refresh: ``m.stock.naver.com/api/index/<M>/integration``
carries the day's up / steady / down counts (``upDownStockInfo``) and the
investor groups' net buying (``dealTrendInfo``, 억원, provisional in the
session; the foreign and, since 8.110, the institutional figure) and, since
8.114, the program trading (``programTrendInfo``: arbitrage, non-arbitrage
and their total, 억원). The five-session sums add the four sessions before it from
``/api/index/<M>/trend?bizdate=`` -- a past session never changes, so each is
asked once a process; the session dates come from ``/price`` once a day.

The KOSPI 200 futures (``FUT``, the front month) answer the same
``integration`` / ``trend`` / ``price`` calls with ``dealTrendInfo`` only: the
investors' net buying in 억원 (checked against KIS's investor-by-market
reply on 2026-12-08: foreigners -2,917 contracts, -623,829 백만원 against
Naver's -6,238), one call more a refresh (8.114).

Breadth is Naver's count of the market's listed issues, preferred shares
included (not common shares alone): the ratio is up / (up + steady + down).

Also the US high-yield credit spread (ICE BofA US High Yield OAS, FRED
``BAMLH0A0HYM2``) for the US 10Y cell's tooltip: FRED's CSV needs no key,
is asked once a day (a failure again after 30 minutes), and runs a session or two behind (its date is shown).

And the US Treasury yield curve (``data.yield_curve``, docs/ui.md 8.171) on the
same US 10Y row, for the Dashboard's curve chart.

Sits at the collectors' level (imports only ``data.collectors.naver``,
``data.yield_curve`` and ``data.cache``); ``data.market`` and the Universe threads call it.
"""
from __future__ import annotations

import datetime as _dt
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

from data.cache import PAYLOAD_ERRORS, SharedTlsAdapter, now_kst
from data.collectors.naver import _NAVER_SESSION
from data.yield_curve import get_yield_curve

logger = logging.getLogger(__name__)

MARKETS = ("KOSPI", "KOSDAQ")
# The Universe index row each market's figures ride on (dashboard_calc reads them there).
INDEX_TICKER = {"KOSPI": "^KS11", "KOSDAQ": "^KQ11"}
FLOW_SESSIONS = 5
_BASE = "https://m.stock.naver.com/api/index"

_LOCK = threading.Lock()
# (market, YYYYMMDD) -> {"foreign", "institutional", "personal"} in 억원, past sessions only.
_PAST_FLOWS: dict[tuple[str, str], dict] = {}
# Sessions kept per market: only the last FLOW_SESSIONS are ever asked for; the
# rest went on growing on a 24/7 server (code review 2026-12-18).
_PAST_FLOWS_KEEP = 2 * FLOW_SESSIONS
FLOW_GROUPS = (("foreign", "foreignValue"), ("institutional", "institutionalValue"))
# The futures' flows show the retail side too (8.114).
FUTURES_GROUPS = (*FLOW_GROUPS, ("personal", "personalValue"))
FUTURES = "FUT"           # Naver's code of the KOSPI 200 front-month future
# programTrendInfo field -> pulse key (억원).
PROGRAM_FIELDS = (("program", "indexTotalReal"), ("program_arb", "indexDifferenceReal"),
                  ("program_nonarb", "indexBiDifferenceReal"))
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
    """{"foreign", "institutional", "personal"} (억원, None when missing) of a
    past session, asked once a process when the foreign and institutional
    figures came back (the retail one shows only in the futures' tooltip)."""
    with _LOCK:
        if (market, bizdate) in _PAST_FLOWS:
            return _PAST_FLOWS[(market, bizdate)]
    body = _get(f"{_BASE}/{market}/trend?bizdate={bizdate}") or {}
    flows = {key: _int(body.get(field)) for key, field in FUTURES_GROUPS}
    if all(flows[key] is not None for key, _field in FLOW_GROUPS):
        with _LOCK:
            _PAST_FLOWS[(market, bizdate)] = flows
            kept = sorted((d for m, d in _PAST_FLOWS if m == market), reverse=True)
            for old in kept[_PAST_FLOWS_KEEP:]:
                _PAST_FLOWS.pop((market, old), None)
    return flows


def _bizdate(deal: dict) -> str:
    return str(deal.get("bizdate") or "")


def _iso(bizdate: str) -> str | None:
    return f"{bizdate[:4]}-{bizdate[4:6]}-{bizdate[6:]}" if len(bizdate) == 8 else None


def _flows(market: str, deal: dict, today: str, groups) -> dict:
    """{key, key + "_5d"} for each of `groups` from one ``dealTrendInfo``:
    that session's net buying and the five sessions to it (None when one of
    them did not come back), 억원."""
    bizdate = _bizdate(deal)
    now = {key: _int(deal.get(field)) for key, field in groups}
    out = {}
    for key, _field in groups:
        out[key], out[f"{key}_5d"] = now[key], None
    if all(v is None for v in now.values()) or len(bizdate) != 8:
        return out
    try:
        before = [d for d in _session_dates(market, today) if d < bizdate][:FLOW_SESSIONS - 1]
        past = [_past_flows(market, d) for d in before]
        if len(before) == FLOW_SESSIONS - 1:
            for key, _field in groups:
                values = [now[key], *(f[key] for f in past)]
                if None not in values:
                    out[f"{key}_5d"] = sum(values)
    except PAYLOAD_ERRORS as e:
        logger.info("[market_pulse] %s past flows failed: %s", market, e)
    return out


def fetch_market_pulse(market: str, today: str | None = None) -> dict | None:
    """{"rise", "steady", "fall", "upper", "lower", "ratio" (0-1), "bizdate"
    (YYYY-MM-DD), "foreign" (억원, that session), "foreign_5d" (억원, the five
    sessions to it; None when one of them did not come back), "institutional"
    and "institutional_5d" alike (docs/ui.md 8.110), "program", "program_arb"
    and "program_nonarb" (억원, that session; 8.114)} of one market; None
    when Naver gave nothing usable."""
    today = today or now_kst().strftime("%Y%m%d")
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
    program = body.get("programTrendInfo") or {}
    out = {**counts, "ratio": counts["rise"] / total if total else None,
           "bizdate": _iso(_bizdate(deal)),
           **{key: _int(program.get(field)) for key, field in PROGRAM_FIELDS}}
    out.update(_flows(market, deal, today, FLOW_GROUPS))
    return out


def fetch_futures_flows(today: str | None = None) -> dict | None:
    """The KOSPI 200 front-month future's investor flows (docs/ui.md 8.114):
    {"bizdate" (YYYY-MM-DD), "foreign", "foreign_5d", "institutional",
    "institutional_5d", "personal", "personal_5d"} in 억원 as in
    fetch_market_pulse; None when Naver gave nothing usable."""
    today = today or now_kst().strftime("%Y%m%d")
    try:
        body = _get(f"{_BASE}/{FUTURES}/integration") or {}
    except PAYLOAD_ERRORS as e:
        logger.info("[market_pulse] futures integration failed: %s", e)
        return None
    deal = body.get("dealTrendInfo") or {}
    flows = _flows(FUTURES, deal, today, FUTURES_GROUPS)
    if all(flows[key] is None for key, _field in FUTURES_GROUPS):
        return None
    return {"bizdate": _iso(_bizdate(deal)), **flows}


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
# (connect, read) seconds. FRED took 8-10 s to answer the CSV from 2026-12-11 on, so the old
# 5 s read limit failed every ask and the US 10Y card's HY tooltip stayed empty (docs/ui.md
# 8.152). Asked once a day on a worker thread, a longer wait costs the screen nothing.
_HY_TIMEOUT = (5, 25)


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
        r = _FRED_SESSION.get(_FRED_URL, timeout=_HY_TIMEOUT)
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
    """Write each market's pulse into its index row (``row["pulse"]``), the
    futures' flows into the KOSPI pulse (``pulse["futures"]``, 8.114) and
    the HY OAS and the Treasury yield curve into the US 10Y row (``row["hy_oas"]``,
    ``row["yield_curve"]``, docs/ui.md 8.171) of a Universe row
    list, in place; what did not come back keeps the row's previous value.
    True when any market came back.

    The sources are asked at once (code review/gemini.md 2026-12-12 P0: up to
    19 calls in a row on the first refresh of a day) and read in the order
    they used to be asked, so a failure surfaces where it did. The futures are
    asked whenever the KOSPI row is there; they are put on its pulse only when
    it has one, as before."""
    by_ticker = {r.get("ticker"): r for r in rows or [] if r.get("is_index")}
    markets = [m for m in MARKETS if INDEX_TICKER[m] in by_ticker]
    tnx = by_ticker.get("^TNX")
    tasks = {m: (fetch_market_pulse, m) for m in markets}
    if "KOSPI" in markets:
        tasks[FUTURES] = (fetch_futures_flows,)
    if tnx is not None:
        tasks["hy_oas"] = (get_hy_oas,)
        tasks["yield_curve"] = (get_yield_curve,)
    if not tasks:
        return False
    got = False
    with ThreadPoolExecutor(max_workers=len(tasks)) as exe:
        asked = {key: exe.submit(*call) for key, call in tasks.items()}
        for market in markets:
            row = by_ticker[INDEX_TICKER[market]]
            old = row.get("pulse") or {}
            pulse = asked[market].result()
            if pulse is not None:
                row["pulse"] = pulse
                got = True
            if market == "KOSPI" and row.get("pulse"):
                futures = asked[FUTURES].result() or old.get("futures")
                if futures:
                    # A new dict: when the pulse above failed, row["pulse"] is still the one
                    # the rows being served hold (the 60 s tick copies rows shallowly).
                    row["pulse"] = {**row["pulse"], "futures": futures}
        if tnx is not None:
            hy = asked["hy_oas"].result()
            if hy is not None:
                tnx["hy_oas"] = hy
            curve = asked["yield_curve"].result()
            if curve is not None:
                tnx["yield_curve"] = curve
    return got


def reset() -> None:
    """Forget the cached sessions (tests)."""
    with _LOCK:
        _PAST_FLOWS.clear()
        _DATES.clear()
        _HY.clear()
