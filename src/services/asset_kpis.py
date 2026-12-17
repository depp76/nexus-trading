"""services/asset_kpis.py — the asset KPIs' texts, colors and tooltips from a Total
Asset result (docs/ui.md 8.70-8.71, 8.77), Qt-free: the Dashboard's strips on the
desktop (ui/asset_kpis.py adds the cells' width samples) and on the web
(services/dashboard.py). Moved out of ui/asset_kpis.py on 2026-12-17 (web migration
step 3, roadmap 4-1); the figures and wording are unchanged.

The language switch does not reload this module: tr() is called inside functions only.
"""
from __future__ import annotations

from i18n import tr
from portfolio.assets_calc import week_pl

PROFIT, LOSS = "profit", "loss"       # the color names the web page maps to its theme
# 원금 · 출금 come from the cash-flow ledger: a click opens it (8.66, 8.77).
LEDGER_KEYS = ("principal", "withdrawal")


def ledger_tip() -> str:
    return tr("입출금 장부에서 계산 (누르면 장부가 열립니다)", "From the cash-flow ledger (click to open it)")


def wealth_groups() -> tuple:
    """((key, label), ...) per group: the whole wealth first (8.71) | each account (8.70) | the CMA."""
    return ((("total", tr("총자산", "Total")), ("total_pl", tr("총 손익", "Total P/L")),
             ("week_pl", tr("이번 주 손익", "This Week P/L")), ("withdrawal", tr("출금", "Withdrawn")),
             ("principal", tr("원금", "Principal"))),
            (("stock_account", tr("주식 계좌", "Stock Account")), ("stock_pl", tr("주식 손익", "Stock P/L"))),
            (("cma", "CMA"), ("cma_interest", tr("CMA 이자", "CMA Interest"))))


def perf_groups() -> tuple:
    """The rates: TWR | MWR | KOSPI over the same span."""
    return ((("twr", tr("TWR (누적)", "TWR (cum.)")), ("twr_annual", tr("TWR (연환산)", "TWR (ann.)")),
             ("twr_ytd", tr("TWR (올해)", "TWR (YTD)"))),
            (("mwr_cum", tr("MWR (누적)", "MWR (cum.)")), ("mwr_annual", tr("MWR (연환산)", "MWR (ann.)")),
             ("mwr_ytd", tr("MWR (올해)", "MWR (YTD)"))),
            (("kospi_ytd", tr("KOSPI (올해)", "KOSPI (YTD)")),))


ALL_KEYS = ("total", "total_pl", "week_pl", "withdrawal", "principal", "stock_account", "stock_pl", "cma",
            "cma_interest", "twr", "twr_annual", "twr_ytd", "mwr_cum", "mwr_annual", "mwr_ytd", "kospi_ytd")


def fmt_pct(v) -> str:
    return "-" if v is None else f"{v * 100:+.1f}%"


def fmt_amount(v: float | None, signed: bool = False, usd: bool = False) -> str:
    """An amount in won or, when `usd`, in dollars ($12,345). Shared with
    Total Asset's tables (it lived in the removed chart window's module until
    2026-12-06, docs/ui.md 8.88)."""
    if v is None:
        return "-"
    if usd:
        whole = round(v)                       # a few hundred won short is $0, not -$0
        sign = ("+" if whole > 0 else "-" if whole < 0 else "") if signed else ("-" if whole < 0 else "")
        return f"{sign}${abs(whole):,.0f}"
    return f"{v:+,.0f}" if signed else f"{v:,.0f}"


_fmt, _pct = fmt_amount, fmt_pct


def fill_asset_kpis(set_value, result: dict | None, today: str, profit=PROFIT, loss=LOSS) -> None:
    """Fill every ALL_KEYS cell through `set_value(key, text, color=None,
    tooltip=None)` from a Total Asset result; "-" everywhere when it has
    nothing to value (the old figures must not stay, review 2026-12-02).
    `profit` / `loss` are what a positive / negative figure's color is given as:
    the names by default (the web page's), the desktop passes its hex colors."""
    def _color(v):
        return (profit if v > 0 else loss) if v else None

    # docs/ui.md 8.73: the profit / loss color only when the value as shown is not
    # 0 -- an amount to the won, a rate to 0.1% -- so "+0" and "+0.0%" stay plain.
    def _amount_color(v):
        return _color(round(v)) if v is not None else None

    def _pct_color(v):
        return _color(round(v * 100, 1)) if v is not None else None
    ledger = ledger_tip()
    s = (result or {}).get("summary") or {}
    if not s:
        for key in ALL_KEYS:
            set_value(key, "-", tooltip="")
        return
    set_value("total", _fmt(s["total"]), tooltip=tr(
        f"{s['date']} 주식 계좌 {s['stock_account']:,.0f} + CMA {s['cma']:,.0f} + 출금 {s['withdrawal']:,.0f} "
        "(장부 · 거래 · 종가로 다시 계산, 오늘은 실시간 시세)",
        f"{s['date']} stock account {s['stock_account']:,.0f} + CMA {s['cma']:,.0f} + withdrawn "
        f"{s['withdrawal']:,.0f} (rebuilt from the ledger, the trades and the closes; today at live prices)"))
    # Per account (8.70): the P/L of each, unchanged by moves between them;
    # the net moves are a ledger fact on the tooltips.
    net_in = tr(f"\n순이체(투입금) {s['stock_in']:,.0f} = 원금 − CMA 순이체 -- 계좌 사이 이체마다 바뀌어 성과의 기준이 아님",
                f"\nNet money in {s['stock_in']:,.0f} = principal − CMA net moves -- changes with every move "
                "between the accounts, so no base for a return")
    set_value("stock_account", _fmt(s["stock_account"]), tooltip=tr(
        "예수금 + 주식 평가액", "Cash + stocks at their value") + net_in)
    # 8.71: the lots held now, at their value minus their cost.
    stock_pl, cost = s["stock_pl"], s["stock_cost"]
    pct = f" ({stock_pl / cost * 100:+.1f}%)" if cost > 0 else ""
    set_value("stock_pl", _fmt(stock_pl, signed=True), _amount_color(stock_pl), tooltip=tr(
        f"보유 종목 평가액 {s['stocks']:,.0f} − 매입 원가 {cost:,.0f}{pct}. 지금 주식 계좌 기준 "
        "(Trading History의 주식 손익과 같은 값), 판 종목의 손익은 총 손익에",
        f"Held lots at {s['stocks']:,.0f} − their cost {cost:,.0f}{pct}. The stock account as it "
        "stands (Trading History's stock P/L); what sold lots made is in the total P/L"))
    cma_in = tr(f"\nCMA 순이체(투입금) {s['cma_principal']:,.0f} = 옮긴 돈 − 뺀 돈",
                f"\nCMA net money in {s['cma_principal']:,.0f} = moved in − taken out")
    set_value("cma", _fmt(s["cma"]), tooltip=tr("장부의 CMA 잔고. KIS 잔고와의 차이는 KIS 조회의 대조가 알려 줍니다",
                                                "The ledger's CMA balance; KIS 조회's check reports a gap to "
                                                "the KIS balance") + cma_in)
    interest, rate = s["cma_interest"], s.get("cma_yield")
    set_value("cma_interest", _fmt(interest, signed=True), _amount_color(interest),
              tooltip=tr("CMA − 순이체: CMA의 성과", "CMA − net money in: what the CMA earned") + (tr(
                  f"\n연 수익률 약 {rate * 100:.2f}% (이자 ÷ 평균 잔고, 이체와 무관)",
                  f"\nAbout {rate * 100:.2f}% a year (interest ÷ average balance; moves do not change it)")
                  if rate is not None else ""))
    set_value("withdrawal", _fmt(s["withdrawal"]), tooltip=ledger + tr(
        "\n순출금: 뺀 돈 − 다시 넣은 돈. 주식 계좌와 CMA 사이의 이체는 출금이 아닙니다.",
        "\nNet withdrawal: money taken out − money put back. Moves between the stock account "
        "and the CMA are not withdrawals."))
    set_value("principal", _fmt(s["principal"]), tooltip=ledger + tr(
        "\n입금 − 그중 출금을 되돌려 넣은 몫 (출금 누계를 넘는 초과분만 원금)",
        "\nDeposits − the part that paid back withdrawals (only money beyond them is principal)"))
    pl = s["total_pl"]
    part = (result or {}).get("breakdown", {}).get("total") or {}
    detail = ""
    if part:
        detail = tr(f"\n= 실현 {part.get('realized', 0):+,.0f} + 평가 {part.get('unrealized', 0):+,.0f} "
                    f"+ 배당 {part.get('dividend', 0):+,.0f} + 예탁금 이자 {part.get('interest', 0):+,.0f} "
                    f"+ CMA 이자 {part.get('cma_interest', 0):+,.0f} + 기타 {part.get('other', 0):+,.0f}",
                    f"\n= realized {part.get('realized', 0):+,.0f} + unrealized {part.get('unrealized', 0):+,.0f} "
                    f"+ dividends {part.get('dividend', 0):+,.0f} + deposit interest {part.get('interest', 0):+,.0f} "
                    f"+ CMA interest {part.get('cma_interest', 0):+,.0f} + other {part.get('other', 0):+,.0f}")
    set_value("total_pl", _fmt(pl, signed=True), _amount_color(pl), tooltip=tr(
        "총자산 − 원금 (출금한 수익 포함, 누적)", "Total − principal (withdrawn gains included, since the start)") + detail)
    got = week_pl((result or {}).get("weekly") or [], pl, today)
    if got is None:
        set_value("week_pl", "-", tooltip=tr("비교할 지난주 기록 없음", "No earlier week to compare with"))
    else:
        wpl, base = got
        set_value("week_pl", _fmt(wpl, signed=True), _amount_color(wpl), tooltip=tr(
            f"{base} 종가 대비 총 손익의 변화 (입출금 제외)", f"Change of the total P/L since the {base} close (flows excluded)"))
    twr = s.get("twr")
    set_value("twr", _pct(twr), _pct_color(twr), tooltip=tr(
        f"{s['since']}부터, 전체 운용 자산(주식 계좌 + CMA) 기준 시간가중수익률. 외부 입출금만 반영, "
        f"계좌 사이 이체는 무관 (같은 기간 KOSPI {_pct(s.get('kospi'))})",
        f"Since {s['since']}, time-weighted return of all the invested money (stock account + CMA); "
        f"only money in and out of them counts, not moves between them (KOSPI over the same span "
        f"{_pct(s.get('kospi'))})"))
    year = today[:4]
    start = s["since"] if (s.get("since") or "") > f"{year}-01-01" else f"{year}-01-01"
    span = tr(f"{start}부터 {s['date']}까지", f"From {start} to {s['date']}")
    set_value("twr_annual", _pct(s.get("twr_annual")), _pct_color(s.get("twr_annual")),
              tooltip=tr(f"{s['since']}부터, 연환산", f"Since {s['since']}, annualised"))
    set_value("twr_ytd", _pct(s.get("twr_ytd")), _pct_color(s.get("twr_ytd")), tooltip=span)
    set_value("kospi_ytd", _pct(s.get("kospi_ytd")), _pct_color(s.get("kospi_ytd")),
              tooltip=tr(f"{span}, 계좌와 같은 시작 · 종료일의 KOSPI", f"{span}, KOSPI over the account's span"))
    # 8.62: the money-weighted return; "-" when the flows allow no single rate.
    mwr_tip = tr("금액가중수익률(XIRR): 전체 운용 자산(주식 계좌 + CMA)에 입금·출금한 날짜와 금액, 지금 평가액으로 계산. "
                 "돈이 많을 때의 수익률이 더 크게 반영된다. 해가 없거나 둘 이상이면 -",
                 "Money-weighted return (XIRR) of all the invested money (stock account + CMA) from the days "
                 "and amounts of each deposit and withdrawal and today's value; the return while more money was "
                 "in counts more. - when no single rate fits")
    v = s.get("mwr_cum")
    set_value("mwr_cum", _pct(v), _pct_color(v), tooltip=tr(
        f"{s['since']}부터 지금까지의 기간 수익률 (연환산 전). ", f"Since {s['since']}, the period return (not annualised). ")
        + mwr_tip)
    v = s.get("mwr_annual")
    set_value("mwr_annual", _pct(v), _pct_color(v), tooltip=tr(f"{s['since']}부터, 연환산. ", f"Since {s['since']}, annualised. ") + mwr_tip)
    v = s.get("mwr_ytd")
    set_value("mwr_ytd", _pct(v), _pct_color(v), tooltip=tr("작년 마지막 평가액부터 올해 기간 수익률. ",
                                                        "This year's period return from last year's last value. ") + mwr_tip)
