"""strategy/registry.py — the one list of strategy packages (2026-11-16).

Every place that offers "a strategy" reads this list:
  * strategy.signal_api loads the ``signals`` module's ``PROVIDER`` for the
    Trading Universe "전략 신호" menu and the MA chart's "전략 점검".

A new strategy package adds one ``StrategyEntry`` here (see CLAUDE.md
"Strategy rule"). The Strategy screen's page (the desktop named its QWidget here
in ``page`` until 2026-12-18) is the web's (``server/routes_strategy.py``).
"""
from __future__ import annotations

from dataclasses import dataclass

from i18n import tr


@dataclass(frozen=True)
class StrategyEntry:
    key: str                    # package name under src/strategy/
    title_ko: str
    title_en: str
    signals: str | None = None  # module exposing PROVIDER (strategy.signal_api.SignalProvider)

    def title(self) -> str:
        return tr(self.title_ko, self.title_en)    # evaluated per call: follows i18n.set_language


STRATEGIES: tuple[StrategyEntry, ...] = (
    StrategyEntry("trend_following", "추세추종", "Trend Following",
                  signals="strategy.trend_following.signal_provider"),
)
