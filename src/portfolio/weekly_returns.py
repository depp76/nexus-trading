"""portfolio/weekly_returns.py — Trading History's 주간 수익률 (docs/ui.md 8.221): every lot's weekly and
cumulative return, week by week, at the Friday close (the week's last session when Friday is closed).

Pure: the trades and their closes in, the lots out. The server (server/weekly_state.py) reads the trades,
fetches the closes (KRX regular-session closes as traded, data.raw_prices.get_krx_raw_closes; a US ticker's
listed close, data.history.get_valuation_history) and calls `weekly_lots`; nothing here touches a database,
a file or the network.

Rules (the user's brief of 2026-12-21):
- Lots in buy order: buy date, then the trade id. That position is the screen's `#`. A row partly sold is
  two lots, the part sold (closed) and the rest (held), the cost split by quantity, the same `#`.
- A lot's value on a session d is shares(d) x close(d) (x the buy day's KRW/USD rate for a US ticker, fixed
  for the whole holding: buy price in KRW / that day's close in USD). Its cost C is buy_amount (the buy fee
  in). KRX closes are as traded, so shares(d) follows the splits in the holding (`share_factors`); a US
  ticker's listed closes are split-adjusted, so its shares are the record's.
- Weeks are ISO weeks (Mon-Fri). A week's reference day is the lot's last session in it; a week whose
  reference is not a Friday (Friday a holiday) says so ("금 휴장 → 목").
- wk_n = V(ref_n) / V(ref_{n-1}) - 1 with V(ref_0) = C. A closed lot's last week ends at sell_amount (the
  sell fee and tax in, "매도"); a held lot's last week ends at the newest close ("평가(미확정)", no sell fee).
- While a session trades, a held lot also has that day at its live price (`weekly_lots` `live`, docs/ui.md
  8.227): the last week then ends at it, and a new week starts with its first quote. Only a day after the
  ticker's newest close counts, so the close replaces it; a closed lot never changes.
- cum_n = (V(ref_n) - C) / C, so a closed lot's last cum is its realized return exactly; the P/L is
  V(ref_n) - C in KRW.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass, field

from i18n import tr
from portfolio.split_calc import split_factor


def _weekday(day: _dt.date) -> str:
    return tr("월화수목금토일"[day.weekday()], day.strftime("%a"))


@dataclass
class Week:
    n: int                      # 1-based
    ref: str                    # the reference day (YYYY-MM-DD): the week's last session held, or the sell day
    kind: str                   # "week" | "sell" | "open"
    wk: float                   # this week's return
    cum: float                  # the return since the buy
    pl: float                   # V(ref) - C, KRW
    friday_closed: bool = False  # a "week" whose reference is not a Friday
    live: str = ""              # an "open" week valued at a live quote: when it was read (YYYY-MM-DD HH:MM, KST)

    @property
    def label(self) -> str:
        """The reference day as the tooltip words it: "2025-06-05 (금 휴장 → 목)", "2025-05-12 매도"."""
        day = _dt.date.fromisoformat(self.ref)
        if self.kind == "sell":
            return f"{self.ref} " + tr("매도", "sold")
        if self.live:
            return f"{self.ref} " + tr(f"현재가 ({self.live[11:]} 조회)", f"live price (read {self.live[11:]})")
        if self.kind == "open":
            return f"{self.ref} " + tr("평가(미확정)", "valued (not final)")
        if self.friday_closed:
            return f"{self.ref} (" + tr(f"금 휴장 → {_weekday(day)}", f"Fri closed → {_weekday(day)}") + ")"
        return f"{self.ref} ({_weekday(day)})"


@dataclass
class Lot:
    seq: int                    # the screen's #: the place in buy order
    trade_id: int
    part: str                   # "" for a whole row; "sold" / "held" for the two parts of a row partly sold
    ticker: str
    company: str
    market: str
    buy_date: str
    qty: float
    cost: float
    closed: bool
    sell_date: str = ""
    sell_amount: float = 0.0
    weeks: list[Week] = field(default_factory=list)
    note: str = ""              # why there are no weeks (no close yet, no price)


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def split_lots(trades: list[dict]) -> list[Lot]:
    """The trades as lots in buy order (buy date, then id), numbered from 1. A row with 0 < sell_qty < qty
    becomes two lots of the same number: the sold part (closed, its share of the cost) and the rest."""
    rows = sorted(trades, key=lambda t: (str(t.get("buy_date") or ""), int(t.get("id") or 0)))
    lots: list[Lot] = []
    for seq, t in enumerate(rows, start=1):
        qty, cost = _num(t.get("qty")), _num(t.get("buy_amount"))
        if cost <= 0:
            cost = qty * _num(t.get("buy_price"))
        sold_qty = _num(t.get("sell_qty"))
        sell_date = str(t.get("sell_date") or "")
        base = dict(seq=seq, trade_id=int(t.get("id") or 0), ticker=str(t.get("ticker") or ""),
                    company=str(t.get("company") or ""), market=str(t.get("market") or ""),
                    buy_date=str(t.get("buy_date") or ""))
        if not sell_date or qty <= 0:
            lots.append(Lot(part="", qty=qty, cost=cost, closed=False, **base))
        elif sold_qty <= 0 or sold_qty >= qty:
            lots.append(Lot(part="", qty=qty, cost=cost, closed=True, sell_date=sell_date,
                            sell_amount=_num(t.get("sell_amount")), **base))
        else:
            share = sold_qty / qty
            lots.append(Lot(part="sold", qty=sold_qty, cost=cost * share, closed=True, sell_date=sell_date,
                            sell_amount=_num(t.get("sell_amount")), **base))
            lots.append(Lot(part="held", qty=qty - sold_qty, cost=cost * (1 - share), closed=False, **base))
    return lots


def usd_rate(lot: Lot, buy_price: float, closes: dict[str, float]) -> float | None:
    """KRW per USD for a US lot, fixed for the holding: the buy price (KRW a share) over the buy day's own
    close in USD. None when the buy day has no close: a neighbouring day's close would make the same lot's
    return depend on which days the series happens to hold (code review/codex.md 2026-12-21 #5)."""
    usd = closes.get(lot.buy_date)
    return buy_price / usd if usd and usd > 0 and buy_price > 0 else None


# KRX's daily price limit is +-30 % of the previous close: a move past this band between two sessions is a
# split, a bonus issue or a reverse split (or a consolidation that has no step: unresolved).
_LIMIT_BAND = (0.69, 1.31)


class SplitUnresolved(ValueError):
    """A raw-close move past the daily limit that no split step explains."""


def share_factors(days: list[str], closes: dict[str, float], buy_price: float) -> dict[str, float]:
    """{day: shares per recorded share} over `days` (the lot's sessions, ascending) for KRX closes as traded
    (code review/codex.md 2026-12-21 #1). The record may be in the shares of its buy day or, rewritten by a
    KIS import, in today's: the buy price against the buy day's close says which (split_calc.split_factor).
    Every later move past the daily limit is a split by its nearest step. Raises SplitUnresolved for a move
    no step explains."""
    if not days:
        return {}
    factor = split_factor(buy_price, closes[days[0]]) if buy_price > 0 else 1.0
    out = {days[0]: factor}
    for prev, day in zip(days, days[1:]):
        move = closes[day] / closes[prev]
        if not _LIMIT_BAND[0] <= move <= _LIMIT_BAND[1]:
            step = split_factor(closes[prev], closes[day])
            if step == 1.0:
                raise SplitUnresolved(day)
            factor *= step
        out[day] = factor
    return out


def lot_weeks(lot: Lot, closes: dict[str, float], fx: float = 1.0, buy_price: float = 0.0,
              raw: bool = False) -> list[Week]:
    """The lot's weeks from its closes ({YYYY-MM-DD: close}, in the ticker's currency; `fx` turns them into
    KRW). `raw`: the closes are as traded (KRX), so the shares follow the splits in the holding
    (`share_factors`, from `buy_price`); a US ticker's listed closes are split-adjusted already. Empty when
    the lot has no close in its holding. Raises SplitUnresolved."""
    end = lot.sell_date if lot.closed else "9999-12-31"
    days = sorted(d for d in closes if lot.buy_date <= d <= end and closes[d] > 0)
    if not days:
        return []
    shares = share_factors(days, closes, buy_price) if raw else dict.fromkeys(days, 1.0)
    by_week: dict[tuple[int, int], list[str]] = {}
    for d in days:
        y, w, _ = _dt.date.fromisoformat(d).isocalendar()
        by_week.setdefault((y, w), []).append(d)
    if lot.closed:
        # The sell day ends the last week even without a close of its own that day.
        y, w, _ = _dt.date.fromisoformat(lot.sell_date).isocalendar()
        by_week.setdefault((y, w), [])
        by_week = {k: v for k, v in by_week.items() if k <= (y, w)}
    keys = sorted(by_week)
    weeks: list[Week] = []
    prev = lot.cost
    for i, key in enumerate(keys):
        last = i == len(keys) - 1
        if last and lot.closed:
            ref, value, kind = lot.sell_date, lot.sell_amount, "sell"
        else:
            ref = by_week[key][-1]
            value, kind = lot.qty * shares[ref] * closes[ref] * fx, ("open" if last else "week")
        friday = _dt.date.fromisocalendar(key[0], key[1], 5).isoformat()
        weeks.append(Week(n=i + 1, ref=ref, kind=kind,
                          wk=value / prev - 1 if prev else 0.0,
                          cum=(value - lot.cost) / lot.cost if lot.cost else 0.0,
                          pl=value - lot.cost,
                          friday_closed=kind == "week" and ref != friday))
        prev = value
    return weeks


def _is_us(lot: Lot) -> bool:
    return lot.market == "US"


def weekly_lots(trades: list[dict], closes_by_ticker: dict[str, dict[str, float]],
                errors: dict[str, str] | None = None,
                live: dict[str, tuple[float, str, str]] | None = None, settled: str = "") -> list[Lot]:
    """Every lot with its weeks. `closes_by_ticker` holds each ticker's closes; a ticker missing from it
    (its fetch failed: `errors` says why) leaves its lots without weeks and with a note.

    A lot with no close in its holding is waiting for its first one only when it is held and bought after
    the newest close of its market (KR / US); otherwise the closes are missing -- its weeks are not made
    from the sell amount alone -- and its ticker is added to `errors` (codex.md 2026-12-21 #4).

    `live`: {ticker: (price in its own currency, the session day it was traded, when it was read)}, for the
    held lots (see the module's rules).

    `settled`: the newest settled KRX weekday. The closes of a stock sold out end at its sell day (docs/ui.md
    8.240), so they no longer say how new the KR market's closes are."""
    live = live or {}
    errors = errors if errors is not None else {}
    buy_price = {int(t.get("id") or 0): _num(t.get("buy_price")) for t in trades}
    lots = split_lots(trades)
    newest = {us: max((max(c) for t, c in closes_by_ticker.items() if c and
                       any(lot.ticker == t and _is_us(lot) == us for lot in lots)), default="")
              for us in (False, True)}
    newest[False] = max(newest[False], settled)
    for lot in lots:
        closes = closes_by_ticker.get(lot.ticker)
        if closes is None:
            lot.note = tr("가격 없음", "no prices") + (f" ({errors[lot.ticker]})" if errors.get(lot.ticker) else "")
            continue
        us = _is_us(lot)
        price = buy_price.get(lot.trade_id, 0.0)
        fx = 1.0
        if us:
            rate = usd_rate(lot, price, closes)
            if rate is None:
                if not lot.closed and lot.buy_date > newest[True]:
                    lot.note = tr("첫 종가 전", "before its first close")
                else:
                    lot.note = tr("매수일 달러 종가 없음", "no USD close on the buy day")
                continue
            fx = rate
        quote = live.get(lot.ticker) if not lot.closed else None
        if quote is not None and quote[0] > 0 and quote[1] > max(closes, default=""):
            try:
                lot.weeks = lot_weeks(lot, {**closes, quote[1]: quote[0]}, fx, buy_price=price, raw=not us)
            except SplitUnresolved:
                pass                              # the closes alone, below
            if lot.weeks:
                lot.weeks[-1].live = quote[2]
                continue
        try:
            lot.weeks = lot_weeks(lot, closes, fx, buy_price=price, raw=not us)
        except SplitUnresolved as e:
            lot.note = tr(f"분할 비율 확인 불가 ({e})", f"split ratio unknown ({e})")
            continue
        if not lot.weeks:
            if not lot.closed and lot.buy_date > newest[us]:
                lot.note = tr("첫 종가 전", "before its first close")
            else:
                lot.note = tr("가격 없음", "no prices")
                errors.setdefault(lot.ticker, tr("종가 없음", "no closes"))
    return lots


def to_view(lots: list[Lot], as_of: str = "") -> dict:
    """The JSON the page reads (GET /api/history/weekly): the held lots and the closed ones, each the newest
    buy first (user direction 2026-12-21; `seq` keeps the buy-order number), and the most weeks any lot has
    (the table's columns)."""
    def one(lot: Lot) -> dict:
        return {"seq": lot.seq, "id": lot.trade_id, "part": lot.part, "ticker": lot.ticker, "company": lot.company,
                "market": lot.market, "buy_date": lot.buy_date, "qty": lot.qty, "cost": lot.cost,
                "closed": lot.closed, "sell_date": lot.sell_date, "note": lot.note,
                "weeks": [{"n": w.n, "ref": w.ref, "label": w.label, "kind": w.kind, "wk": w.wk, "cum": w.cum,
                           "pl": w.pl, "live": w.live} for w in lot.weeks]}
    newest = sorted(lots, key=lambda lot: lot.seq, reverse=True)
    return {"held": [one(lot) for lot in newest if not lot.closed],
            "closed": [one(lot) for lot in newest if lot.closed],
            "max_weeks": max((len(lot.weeks) for lot in lots), default=0),
            "as_of": as_of,
            "live_at": max((lot.weeks[-1].live for lot in lots if lot.weeks), default="")}
