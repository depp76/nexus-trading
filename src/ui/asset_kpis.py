"""The asset KPIs (docs/ui.md 8.70-8.71, on the Dashboard since 8.77).

They were Total Asset's KPI strip until 2026-12-04; the Dashboard shows them
now and Total Asset keeps its tables. This module holds the cells (key,
label, width sample); the texts, colors and tooltips are filled from a Total
Asset build() result by services/asset_kpis.py (Qt-free since 2026-12-17, the
web Dashboard reads the same), so the strip and its tooltips read exactly as
they did.
"""
from __future__ import annotations

from services import asset_kpis as _svc
from services.asset_kpis import ALL_KEYS, LEDGER_KEYS, fmt_amount, fmt_pct  # noqa: F401 - re-exported
from ui.colors import LOSS, PROFIT
from ui.common import KPI_AMOUNT, KPI_PCT, KPI_SIGNED, KPI_SIGNED_SMALL

_SAMPLES = {"total": KPI_AMOUNT, "total_pl": KPI_SIGNED, "week_pl": KPI_SIGNED_SMALL, "withdrawal": KPI_AMOUNT,
            "principal": KPI_AMOUNT, "stock_account": KPI_AMOUNT, "stock_pl": KPI_SIGNED_SMALL, "cma": KPI_AMOUNT,
            "cma_interest": KPI_SIGNED_SMALL}


def _with_samples(groups) -> tuple:
    return tuple(tuple((key, label, _SAMPLES.get(key, KPI_PCT)) for key, label in group) for group in groups)


# (key, label, width sample) per group. Built at import: the language switch
# re-imports this module, so the labels follow it.
# The whole wealth first (8.71) | each account (8.70) | each account's CMA.
WEALTH_GROUPS = _with_samples(_svc.wealth_groups())
# The rates: TWR | MWR | KOSPI over the same span.
PERF_GROUPS = _with_samples(_svc.perf_groups())
LEDGER_TIP = _svc.ledger_tip()


def fill_asset_kpis(set_value, result: dict | None, today: str) -> None:
    """Fill every ALL_KEYS cell through `set_value(key, text, color=None,
    tooltip=None)` from a Total Asset result, in the desktop's colors."""
    _svc.fill_asset_kpis(set_value, result, today, PROFIT, LOSS)
