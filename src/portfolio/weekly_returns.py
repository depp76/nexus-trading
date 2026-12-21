"""portfolio/weekly_returns.py — Trading History's 주간 수익률 (docs/ui.md 8.221): every lot's weekly and
cumulative return, week by week, at the Friday close (the week's last session when Friday is closed).

Pure: the trades and their closes in, the lots out. The server (server/weekly_state.py) reads the trades,
fetches the closes (KRX regular-session closes as traded, data.raw_prices.get_krx_raw_closes; a US ticker's
listed close, data.history.get_valuation_history) and calls `weekly_lots`; nothing here touches a database,
a file or the network.

Rules (the user's brief of 2026-12-21):
- Lots in buy order: buy date, then the trade id. That position is the screen's `#`. A row partly sold is
  two lots, the part sold (closed) and the rest (held), the cost split by quantity, the same `#`.
- A lot's value on a session d is qty x close(d) (x the buy day's KRW/USD rate for a US ticker, fixed for
  the whole holding: buy price in KRW / that day's close in USD). Its cost C is buy_amount (the buy fee in).
- Weeks are ISO weeks (Mon-Fri). A week's reference day is the lot's last session in it; a week whose
  reference is not a Friday (Friday a holiday) says so ("금 휴장 → 목").
- wk_n = V(ref_n) / V(ref_{n-1}) - 1 with V(ref_0) = C. A closed lot's last week ends at sell_amount (the
  sell fee and tax in, "매도"); a held lot's last week ends at the newest close ("평가(미확정)", no sell fee).
- cum_n = (V(ref_n) - C) / C, so a closed lot's last cum is its realized return exactly; the P/L is
  V(ref_n) - C in KRW.
"""
from __future__ import annotations

import bisect
import datetime as _dt
from dataclasses import dataclass, field

from i18n import tr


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

    @property
    def label(self) -> str:
        """The reference day as the tooltip words it: "2025-06-05 (금 휴장 → 목)", "2025-05-12 매도"."""
        day = _dt.date.fromisoformat(self.ref)
        if self.kind == "sell":
            return f"{self.ref} " + tr("매도", "sold")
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


def _close_on_or_before(days: list[str], closes: dict[str, float], day: str) -> float | None:
    i = bisect.bisect_right(days, day)
    return closes[days[i - 1]] if i else None


def usd_rate(lot: Lot, buy_price: float, closes: dict[str, float]) -> float | None:
    """KRW per USD for a US lot, fixed for the holding: the buy price (KRW a share) over the buy day's close
    in USD (the last close before it when the buy day has none, then the first after)."""
    days = sorted(closes)
    usd = _close_on_or_before(days, closes, lot.buy_date)
    if usd is None:
        later = [d for d in days if d >= lot.buy_date]
        usd = closes[later[0]] if later else None
    return buy_price / usd if usd and buy_price > 0 else None


def lot_weeks(lot: Lot, closes: dict[str, float], fx: float = 1.0) -> list[Week]:
    """The lot's weeks from its closes ({YYYY-MM-DD: close}, in the ticker's currency; `fx` turns them into
    KRW). Empty when the lot has no session yet (bought today, before the close is settled)."""
    end = lot.sell_date if lot.closed else "9999-12-31"
    days = sorted(d for d in closes if lot.buy_date <= d <= end and closes[d] > 0)
    by_week: dict[tuple[int, int], list[str]] = {}
    for d in days:
        y, w, _ = _dt.date.fromisoformat(d).isocalendar()
        by_week.setdefault((y, w), []).append(d)
    if lot.closed:
        # The sell day ends the last week even without a close of its own that day.
        y, w, _ = _dt.date.fromisoformat(lot.sell_date).isocalendar()
        by_week.setdefault((y, w), [])
        by_week = {k: v for k, v in by_week.items() if k <= (y, w)}
    if not by_week or (not lot.closed and not days):
        return []
    keys = sorted(by_week)
    weeks: list[Week] = []
    prev = lot.cost
    for i, key in enumerate(keys):
        last = i == len(keys) - 1
        if last and lot.closed:
            ref, value, kind = lot.sell_date, lot.sell_amount, "sell"
        else:
            ref = by_week[key][-1]
            value, kind = lot.qty * closes[ref] * fx, ("open" if last else "week")
        friday = _dt.date.fromisocalendar(key[0], key[1], 5).isoformat()
        weeks.append(Week(n=i + 1, ref=ref, kind=kind,
                          wk=value / prev - 1 if prev else 0.0,
                          cum=(value - lot.cost) / lot.cost if lot.cost else 0.0,
                          pl=value - lot.cost,
                          friday_closed=kind == "week" and ref != friday))
        prev = value
    return weeks


def weekly_lots(trades: list[dict], closes_by_ticker: dict[str, dict[str, float]],
                is_us=lambda lot: lot.market == "US", errors: dict[str, str] | None = None) -> list[Lot]:
    """Every lot with its weeks. `closes_by_ticker` holds each ticker's closes; a ticker missing from it
    (its fetch failed: `errors` says why) leaves its lots without weeks and with a note."""
    errors = errors or {}
    buy_price = {int(t.get("id") or 0): _num(t.get("buy_price")) for t in trades}
    lots = split_lots(trades)
    for lot in lots:
        closes = closes_by_ticker.get(lot.ticker)
        if closes is None:
            lot.note = tr("가격 없음", "no prices") + (f" ({errors[lot.ticker]})" if errors.get(lot.ticker) else "")
            continue
        fx = 1.0
        if is_us(lot):
            rate = usd_rate(lot, buy_price.get(lot.trade_id, 0.0), closes)
            if rate is None:
                lot.note = tr("매수일 달러 종가 없음", "no USD close on the buy day")
                continue
            fx = rate
        lot.weeks = lot_weeks(lot, closes, fx)
        if not lot.weeks:
            lot.note = tr("첫 종가 전", "before its first close")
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
                           "pl": w.pl} for w in lot.weeks]}
    newest = sorted(lots, key=lambda lot: lot.seq, reverse=True)
    return {"held": [one(lot) for lot in newest if not lot.closed],
            "closed": [one(lot) for lot in newest if lot.closed],
            "max_weeks": max((len(lot.weeks) for lot in lots), default=0),
            "as_of": as_of}
