"""ui/universe_columns.py — the Trading Universe table's column spec and cell
formatting helpers: COLUMNS, the COL_* indices, the group dividers, the
range-filter / momentum column maps and the change-cell formatters.

Moved out of ui/widgets.py (2026-11-15, code review #5) so StockTable
(ui/universe_table.py), its header (ui/table_headers.py) and HeatLegend
(ui/heat_legend.py) share it without importing each other.
"""
from i18n import tr
from ui.colors import heatmap_bg
from ui.table_items import ColSpec
from ui.universe_views import RANGE_FIELDS

# ---------------------------------------------------------------------------
# StockTable column spec (docs/ui.md 2.2's merged-column redesign, sourced
# from the "Trading Universe Redesign" mockup's own `cols`/`headers`
# tables) -- the one place label, min-width, flex weight, toggle group and
# heatmap scale live for every column.
#
# This replaces the prior 22-column layout (separate Name/Market/Ticker/Pf/
# MA/Del columns, Div(20)+Div(50), 52W High/High Diff/Low/Low Diff as four
# columns, 3D/5D/10D/20D/60D/120D) with the mockup's layout (14 columns): Name+Ticker merged
# into one identity cell (with an inline status badge, replacing the Pf
# button column), a single 52W range bar (replacing 4 columns), Div(20) and
# Div(50) merged into one "MA20 Div" (Div(50) dropped -- the mockup doesn't
# carry it; MA50 Div re-added as its own column on 2026-09-22 by user (MA60 Div since 2026-11-18, spec v07)
# direction, so the table is 15 columns again), momentum as 3D/10D/20D/60D/120D
# (5D dropped; 10D re-added on 2026-09-19 by user direction), a new
# "Chg" day-over-day column (data/cache.py's _CHANGE_KEYS has a "1d"
# entry for this), and a "Trend" mini chart. The MA-chart and Delete action
# buttons are gone too -- see StockTable's docstring for what replaced them.
#
# group ("price"/"value"/"momentum", None for the identity column) is kept
# as the column's semantic bucket; the toolbar toggle that used to hide
# groups was removed on 2026-09-19 (user direction), so it is documentation
# only now (history_table.py derives its header sections from the same
# field on its own ColSpecs).
# scale is the docs/ui.md 1.2 heatmap alpha scale, or None for non-heatmap
# columns. "trend" isn't a text cell (see TrendDelegate) so it has no scale.
# "chg" (day-over-day) uses a tighter scale than the 3D-120D columns since a
# single day's move is rarely more than a few percent for most stocks.
# (ColSpec itself is defined in ui/table_items.py.)
# ---------------------------------------------------------------------------

# User direction 2026-09-19: Price and Cap are a fixed 80 px (a seven-digit
# won price or market cap is not wall-to-wall); Chg, MA20 Div and every
# momentum column share the 3D column's width; 10D is back next to 3D.
# User direction 2026-10-02: column order is Cap, tPER, fPER, 52W Range,
# MA20 Div, MA60 Div, Price, Chg, 3D ... (Price/Chg moved next to the
# momentum block; the PER pair sits right of Cap). User direction
# 2026-10-20: Price and Chg moved again, to the left of 52W Range. _populate_row still builds cells in its own order and
# addresses them by the COL_* constants, so only this list and the
# constants below changed.
_NARROW_W, _NARROW_WEIGHT = 58, 0.62
# MA20 Div / MA60 Div: their header (53 px of bold text + the section's 8 px
# padding each side) did not fit the narrow 58 px floor, so below a ~1,750 px
# viewport it read "MA2..." (docs/ui.md 8.169). 76 px floor (room for the sort arrow too), a larger share above it.
_DIV_W, _DIV_WEIGHT = 76, 0.75

COLUMNS = [
    ColSpec("identity",  tr("종목 / 코드", "Name / Ticker"), 150, 2.4,  None,       None),
    ColSpec("cap",       tr("시총", "Cap"),    80, None, "price",    None),
    ColSpec("tper",      "tPER",           54, 0.55, "value",    None),
    ColSpec("fper",      "fPER",           54, 0.55, "value",    None),
    # tPBR / fPBR next to the PER pair, in the same group (user direction 2026-11-30).
    ColSpec("tpbr",      "tPBR",           54, 0.55, "value",    None),
    ColSpec("fpbr",      "fPBR",           54, 0.55, "value",    None),
    # Beta to the market's index after the valuation pair (user direction 2026-12-15, docs/ui.md 8.166).
    ColSpec("beta",      "Beta",           54, 0.55, "value",    None),
    # The ATR% rank bar, then 52W Range moved next to it: the two range bars side by side
    # left of Price (user direction 2026-12-15, docs/ui.md 8.167). Header "ATR%(20)" (or (14), the toolbar's pick, 8.181) and
    # narrower (92 px: room for "10.5%  100%  25.3%") since 8.169; 52W Range keeps
    # 112 px for seven-digit won ends but a smaller share, both handing width to MA Div.
    ColSpec("atr",       "ATR%(20)",       92, 1.1,  "price",    None),
    ColSpec("range52w",  tr("52주 범위", "52W Range"), 112, 1.4,  "price",    None),
    # MA20 / MA60 Div right of 52W Range, left of Price (user direction 2026-12-15, docs/ui.md 8.172).
    ColSpec("ma20div",   "MA20 Div",       _DIV_W, _DIV_WEIGHT, "momentum", 20),
    ColSpec("ma60div",   "MA60 Div",       _DIV_W, _DIV_WEIGHT, "momentum", 20),   # MA50 Div until 2026-11-18
    ColSpec("price",     tr("가격", "Price"),  80, None, "price",    None),
    ColSpec("chg",       tr("등락", "Chg"),    _NARROW_W, _NARROW_WEIGHT, "price",    5),
    # Calendar periods since 2026-12-15 (docs/ui.md 8.170; 3D / 10D / 20D / 60D / 120D
    # sessions until then, keys d3 .. d120 -- LEGACY_RANGE_KEYS moves saved conditions).
    ColSpec("w1",        tr("1주", "1W"),    _NARROW_W, _NARROW_WEIGHT, "momentum", 10),
    ColSpec("w2",        tr("2주", "2W"),    _NARROW_W, _NARROW_WEIGHT, "momentum", 10),
    ColSpec("m1",        tr("1개월", "1M"),  _NARROW_W, _NARROW_WEIGHT, "momentum", 10),
    ColSpec("m3",        tr("3개월", "3M"),  _NARROW_W, _NARROW_WEIGHT, "momentum", 10),
    ColSpec("m6",        tr("6개월", "6M"),  _NARROW_W, _NARROW_WEIGHT, "momentum", 10),
    ColSpec("trend",     tr("추세", "Trend"),  80, 1.0,  "momentum", None),
]

# Column indices as constants -- COLUMNS' own order is the single source of
# truth, but spelling out "self.item(row, 1)" everywhere a specific column
# is meant makes future reordering a silent bug. Kept in sync with COLUMNS
# by the assertion below (fails loudly at import time if they drift).
COL_IDENTITY, COL_CAP, COL_TPER, COL_FPER, COL_TPBR, COL_FPBR, COL_BETA, COL_ATR, COL_RANGE52W, COL_MA20DIV, \
    COL_MA60DIV, COL_PRICE, COL_CHG, COL_W1, COL_W2, COL_M1, COL_M3, COL_M6, COL_TREND = range(len(COLUMNS))
assert [c.key for c in COLUMNS] == [
    "identity", "cap", "tper", "fper", "tpbr", "fpbr", "beta", "atr", "range52w", "ma20div", "ma60div", "price", "chg",
    "w1", "w2", "m1", "m3", "m6", "trend",
]

# Column groups (user direction 2026-10-02; the [Price, Chg] pair moved left
# of 52W Range on 2026-10-20; ATR% Rank and 52W Range left of Price on 2026-12-15,
# then MA20 / MA60 Div between them and Price the same day, 8.172):
# [Cap, tPER, fPER, tPBR, fPBR, Beta], [ATR%(20), 52W Range], [MA20 Div, MA60 Div],
# [Price, Chg], [1W..6M], [Trend]. A thin gray
# (GROUP_LINE_W px, LINE_GROUP = the table's outer-frame gray) vertical
# divider sits on the boundary on the left of each group's first column
# (the previous column's last pixel, where the grid line is): that also
# covers the left of Cap and the right of 6M (= the left of Trend).
GROUP_START_COLS = (COL_CAP, COL_ATR, COL_MA20DIV, COL_PRICE, COL_W1, COL_TREND)
GROUP_LINE_W = 1

# Columns that take a range filter (ui.universe_views.RANGE_FIELDS) -> column index.
# A pattern condition (`choices`, the Livermore reversal) has no column: StockTable.row_values
# reads it from the identity payload.
_RANGE_FILTER_COLS = {f.key: next(i for i, c in enumerate(COLUMNS) if c.key == f.key) for f in RANGE_FIELDS
                      if not f.choices}

# Momentum columns paired with the changes{} dict key each one reads.
_MOMENTUM_COLS = [(COL_W1, "1w"), (COL_W2, "2w"), (COL_M1, "1m"), (COL_M3, "3m"), (COL_M6, "6m")]

# Index, yield and commodity rows sit in the same table as equities (user
# direction 2026-09-19, superseding docs/ui.md 2.4's separate Market rail) so
# their price and change rates read alongside stocks. Their change_mode sets
# the unit: 'pct' (stocks, indices), 'bp' (yields), 'abs' (VIX/WTI levels).
_BP_HEAT_SCALE = 25.0   # 25 bp is "full" heat, in place of a pct column's scale


def _market_label(market: str) -> str:
    """A row's market as shown in its identity meta: the index rows'
    "Index" value in the UI language, market names as-is."""
    return tr("지수", "Index") if market == "Index" else market


def _fmt_change(v: float, mode: str) -> str:
    if mode == 'bp':
        return f"{v:+.0f}bp"
    if mode == 'abs':
        return f"{v:+.2f}"
    return f"{v:+.1f}%"


def _change_bg(v: float, pct_scale, mode: str):
    """Heatmap tint for a change cell; abs-mode levels have no comparable
    scale, so they only get the PROFIT/LOSS foreground."""
    if mode == 'abs' or pct_scale is None:
        return None
    return heatmap_bg(v, _BP_HEAT_SCALE if mode == 'bp' else pct_scale)
