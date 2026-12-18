# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

A single-user PyQt6 desktop app for tracking a Korean/US equity portfolio, with five
top-level tabs: "Dashboard" (first, the tab the app opens on; read-only: the Universe's KOSPI/KOSDAQ/S&P500/Nasdaq
index rows (two market strips since 8.108, with the KOSPI/KOSDAQ breadth and foreign flows, SOX, USD/KRW; DXY, KR 3Y and the PBR / S&P 500 equal-weight tooltips since 8.110; one strip a country since 8.116 -- Korea (KOSPI, KOSDAQ | VKOSPI, USD/KRW, KR 3Y | breadth and the foreign / institutional / KOSPI 200 futures / program flows), the US (S&P500, NASDAQ, DOW | VIX, DXY, US 10Y | SOX, WTI), the same kind of figure in the same column since 8.140) and Total Asset's result, with an invested-money donut, the weekly wealth (securities + withdrawn) and a TWR vs KOSPI chart; docs/ui.md 8.76, 8.88), "Trading Universe" (KOSPI/KOSDAQ watchlist with live prices and indicators;
NASDAQ and S&P500 can be switched on in its market toggles, off by default; docs/ui.md 2.1. The NASDAQ toggle
("NASDAQ 100", stored key `NASDAQ 100`; `NASDAQ 150` from 2026-11-26 to 2026-12-10, migrated on load) is the Nasdaq-100's constituents from Nasdaq's site (`data.listing.get_nasdaq100`; docs/ui.md 8.133), "Trading History"
(manually-entered trade log backed by SQLite), "Total Asset" ("Total Assets" until 2026-12-04, docs/ui.md 8.65; older notes keep the old name) (total assets rebuilt day by day from the
cash-flow ledger, the trades and daily closes, weekly vs. KOSPI in KRW or USD; docs/ui.md 8.44) and "Strategy" (research backtests; one sub-tab per strategy package, currently
only Trend Following). Nothing places orders. Since 2026-12-04 (docs/ui.md 8.66) Trading History is the stock
account's tab (주식 계좌 = 평가액 + 예수금, 예수금, 매입 원가, 평가액, 평가 손익) and Total Asset holds the one total,
the CMA and the cash-flow ledger (`cash_flows`, 8.39): its 입출금 장부 button (and the Dashboard's 원금 / 출금 cells) open the
ledger window; its KPI strip moved to the Dashboard on 2026-12-04 (`ui/asset_kpis.py`, docs/ui.md 8.77),
and History's KIS 조회 hands the balances over (`cash_check_requested`) so Total Asset checks them against the
ledger, records interest unattended and offers the rest on its 입출금 button (8.43; History did this from 2026-12-02,
and it was a "Cash Flow" tab for a day). Total Assets takes a TWR on the securities accounts (and a USD TWR) and splits the total
P/L into realized, unrealized and income by month and by stock (8.40, 8.41, 8.44); it was the "Asset Trend" tab until it
replaced the typed weekly records on 2026-12-02 (8.44).

**Strategy layer: reset on 2026-09-28 and rebuilt from
`src/strategy/trend_following/trend_following.md`; the spec is now at v07 (2026-11-18: the C-series trend line
`score_ma_long` is 60, a user decision in spec 10-13). v07 is the first validation target and the basis for all
further development; v06 was an intermediate step. The v07 development-window baseline (all ten rows, one run) is
spec 10-14; no row is an adoption candidate (H not met).** The old
packages (rebalance, ma_cross, the first trend_following, shared base/metrics/costs, dialogs, five
`QThread`s, `tools/kr_trend_backtest.py`) were deleted (git `070f639` and earlier) and nothing of
them was reused. The `strategy.trend_following` package implements spec sections 2-4 and 6: cost
model 4-1, signals L1-L4 + exits, a t+1-open portfolio engine with annual reset, BM1-BM4 on the
same engine, 6-4 metrics, the 6-1 event study, the A0-A5/B matrix and its markdown report, the
2-5 "trend + pullback" scoring mode (v04; R10 dropped from the timing score in v06) with its
C1-C3 backtest policies (9-16), the 6-1-2 factor IC / quintile analysis (9-13), and the
robustness runner with the checklist-form report (6-4/6-5, 9-17). Section 9 of the spec maps
modules to spec sections and records every implementation decision that deviates from the text
(current-constituent universe, year-end trim at the close, no weekly re-weighting, no sector
cap, KODEX 200TR as BM1 data, CD91 from ECOS/CSV/constant). **Real-data results are recorded in
spec 9-19** (development window 2021-2024): the J1 verdict is that no variant is adoptable, all
ten were discarded, and the 2025 hold-out had not been opened as of that record. Since
2026-11-13 the Strategy tab's end date defaults to today and a run past `DEV_END` passes
`allow_holdout=True` and is labelled as including the hold-out (spec 9-23); running one
counts as opening it. The scoring mode also feeds the
Trading Universe tab's "전략 신호" button (was "Trend Score", C1 only; since 2026-11-16 a menu -- since 2026-12-06 the radios of its panel, which also holds the range conditions -- picks any
variant A0-C3 and `signal_provider.pick_signals` lists its buy candidates / exit signals with the backtest's own
signal code, spec 9-29; both it and the MA chart's "전략 점검" check-box menu (`ui/strategy_check_section.py`,
`signal_provider.check_stock` per stock, `StrategyCheckThread`) go through `src/strategy/signal_api.py`), which pins the Top 10 / Bottom 10 to the top
of its table (`SignalPicksThread`; Top rows, then Bottom rows, then the rest in the default
order, with a `Top n (score)` / `Bottom n (score)` tag in the identity cell; the panel's
"선택 안 함" unpins; decisions in spec 9-4). Validation reruns use saved dataset
snapshots and the headless runner (`python -m strategy.trend_following.run`), not the UI.

The repo is a git repository (branch `master`). Commit or branch as usual; the old
`archive/backup_<timestamp>/` copy-before-editing convention is no longer needed.
`AutoBackupThread` still writes `archive/auto_<timestamp>/` snapshots of `portfolio.db` (via
the SQLite online backup API), `custom_settings.json` and `app_settings.json` on every start (last 7 kept);
since 2026-12-17 its body is `services/backup.py` `run_backup` (made in `.tmp_auto_<timestamp>/`, then renamed;
only `auto_*` folders are pruned), which the web server runs once a day at 04:30 (`DailyBackup`, user decision
2026-12-17: at a start only when the newest backup is older than 24 hours or there is none; last 7; `dart.db` is
not in it; since 2026-12-18 the server keeps it apart once a week, `archive/dart_<timestamp>.db.gz`, gzip ~21 MB,
last 4 -- `run_dart_backup`, asked by `DailyBackup.run`). `archive/` is gitignored.

## Running

All source lives under `src/`. Runtime files (`.env`, `portfolio.db`, the cache/state JSON
files, `app.log`, `archive/`) live at the repo root and are resolved through `src/paths.py`
(absolute paths derived from the module location), so the app behaves the same from any
working directory. Since 2026-12-17 `NEXUS_DATA_DIR` / `NEXUS_CACHE_DIR` / `NEXUS_LOG_DIR` / `NEXUS_HOLDOUT_DIR`
(environment or `.env`; see `.env.example`) can move them out of the checkout, e.g. on the Mac mini server;
unset, everything stays at the repo root (the test isolation moves those folders too). One of the four may name
another (`${NEXUS_DATA_DIR}/ledger`: the value in effect, environment before `.env`), a variable that is not set
stops the start-up with a `ValueError`, and a test run never opens `.env` (`NEXUS_SKIP_ENV_FILE=1`, set by conftest
and the child-process isolation). Outside Windows `ensure_runtime_dirs()` makes the folders 0700 and the KIS token
file is written 0600 (`save_json_cache(private=True)`); Windows is unchanged (code review/codex.md 2026-12-17). Run:

```powershell
.\.venv\Scripts\python.exe src\main.py
```

### Verification

**Test commands, the verification standard and the domain invariants are in the root `TESTING.md`; follow it**
(shared with the Gemini and Codex reviewers, `GEMINI.md` / `AGENTS.md`).

Desktop tests live in `src/tests/desktop/` (2026-12-18, desktop removal stage A; deleted with the desktop in stage
B); the rest of `src/tests/` runs without PyQt6 (CI job `test-without-qt`). Commit mechanics (Claude-specific): a git pre-commit hook (`.githooks/pre-commit` ->
`.claude/hooks/precommit_check.py --git`) runs the `TESTING.md` commands before every commit, Claude's or the
user's, and aborts it on failure (skipped when nothing staged is under `src/` or `requirements*`; the web's
`npm run typecheck` / `npm test` when something staged is under `web/`; it tests the
working tree, not only the staged content). Install it once per clone with `git config core.hooksPath .githooks`.
The project PreToolUse hook (`.claude/settings.json` -> the same script, no argument) is the fallback for a clone
without it: it runs the checks before Claude's `git commit` and does nothing when the git hook is installed, so
they run once. The judgement items are the `/precommit-check` skill (`.claude/skills/precommit-check/SKILL.md`).

## Architecture

- **`src/strategy/`**: `registry.py` (the one strategy list), `signal_api.py` (current-signal seam:
  provider protocol, result types, `SignalCache`), `common/` (strategy-agnostic `PriceBook` and the
  daily-price / flow loader) and one sub-package per strategy.
- **`src/strategy/trend_following/`** (spec `trend_following.md` v07 in the same folder,
  facade `strategy.trend_following`): `config.py` (`SPEC_VERSION`, `StrategyParams`, `VARIANTS`
  A0-A5/B and C1-C3, `V06_C_VARIANTS` C1S-C3S (the v06 intermediate 50-day line, spec 10-13; headless runner only, never in
  the UI lists; `get_variant` looks them up with the matrix rows; the 10-11 ids C1L-C3L were removed in 10-14), `COST_MULTIPLIERS`, `PERIODS`, `E2_NEIGHBORS`, benchmark ETF codes), `costs.py` (`CostModel`/`TradeCost`,
  year-keyed tax table, 2023-01-25 tick-ladder reform, `scaled()`/`for_etf()`), `signals.py`
  (date x ticker arrays for L1-L4 and the exits; `regime_state` is the weekly-held L1 state),
  `dataset.py` (`PriceBook`/`Dataset`; `build_dataset` is pure and what tests feed,
  `load_dataset` fetches through `data.*`; `markets=` other than KOSPI alone goes through
  `_load_multi_market`: KRW-ranked union of KOSPI/KOSDAQ/NASDAQ/NYSE, US prices in KRW,
  per-market index in `Dataset.index_by_market`, spec 9-25), `backtest.py` (`Engine` + `Policy`, t+1-open fills
  with sells first, cash interest, annual reset at the year's last close, per-year cost
  ledger; `TrendFollowingPolicy`), `benchmarks.py` (BM1-BM4 as policies on the same engine),
  `metrics.py` (6-4 scorecard incl. the BM1/BM3-relative block), `event_study.py` (6-1),
  `research.py` (`ResearchRequest` -> `run_research` -> `ResearchResult.to_markdown()`),
  `scoring.py` (2-5: `compute_scores` -> `ScoreBook`, `weekly_recommendation` ->
  `Recommendation`, `load_score_inputs` / `run_universe_scoring` for the Universe button; the
  loader uses `data.cache.start_date()` so a fresh Universe refresh means no network calls),
  `scoring_policy.py` (`ScoringPolicy`: the C1-C3 orders from `compute_scores`' ranks, 9-16),
  `runner.py` (`run_backtest`: one matrix row on the engine with its variant's policy; out of `backtest.py` since
  2026-12-04 so `backtest` <-> `scoring_policy` is no cycle),
  `factor_ic.py` (6-1-2: `run_factor_ic` -> `FactorICResult`, `render_markdown`; 9-13),
  `robustness.py` (`RobustnessRequest` -> `run_robustness` -> `render_robustness_markdown`:
  E1 weekdays, E2 pre-registered neighbours, E4 top-trade share, E5 trial counter; 9-17),
  `schedule.py` (`weekly_check_dates`: the weekly check days ahead of time from the KRX calendar,
  no engine/UI caller yet; 9-20), `snapshot.py` (`save_snapshot`/`load_snapshot` of a `Dataset` under `cache/snapshots/` with a
  SHA-256 manifest, for byte-identical reruns), `run.py` (headless CLI: `--build-snapshot`,
  `--snapshot`, `--factor-ic`, `--robustness`, `--variants`, ...), `signal_provider.py` (its `PROVIDER`: `pick_signals` / `check_stock`, spec 9-29), `raw_check.py` (A5 sample check
  of split-adjusted vs unadjusted prices), `variant_info.py` (`describe_variant`: each matrix
  row's rules in Korean, built from the `Variant` flags and `StrategyParams`). The
  Strategy tab runs the research matrix; its variants are picked in `TrendConditionsDialog` (a `VariantPickerDialog` plus the run conditions)
  (list + description of the highlighted row; every row tickable, flows are loaded when A3-A5 are chosen; no flows or event-study switches since 2026-11-15);
  factor IC and robustness reports come from `run.py` only.
  Strategy code imports `data.*` directly (never `data_fetcher`); `data/` never imports it.
  Tests live in `src/tests/strategy/trend_following/` on synthetic price paths
  (`helpers.synthetic_dataset`).
- **`src/main.py`** (~580 lines): `MainWindow` builds the five tabs, wires cross-tab
  signals, owns the 60-second `global_auto_timer` (the only auto-refresh timer; on the minute, at xx:00, since 2026-12-16 -- single-shot, re-armed by `ui.common.ms_to_next_minute`, docs/ui.md 8.178; always on since
  2026-12-14 -- the "Auto Update" check box that stopped it was removed, docs/ui.md 8.162), the app stylesheet, and
  logging setup (root INFO; `app.log` gets INFO and above, the console WARNING and above).
- **`src/ui/`**: `universe_tab.py` (`UniverseTab`), `history_tab.py` (`TradingHistoryTab`),
  `dashboard_tab.py` (`DashboardTab`, docs/ui.md 8.76: no fetch, timer or DB read of its own -- `MainWindow._wire_dashboard` feeds it
  `UniverseTab.index_rows_changed` and `TradingRecordTab.result_ready`/`result_failed`, and its `assets_needed` calls
  `TradingRecordTab.ensure_loaded`; Qt-free picks in `portfolio/dashboard_calc.py`, charts in `dashboard_charts.py`),
  `asset_kpis.py` (the 15 asset KPIs -- cells and `fill_asset_kpis` from a Total Asset result -- shown on the
  Dashboard; Total Asset's own strip until 8.77), `assets_tab.py` (`TradingRecordTab`; its maths in `portfolio/assets_calc.py`, the ledger's in
  `portfolio/cash_flow_calc.py`, whose windows are
  `dialogs/cash_ledger.py` `CashLedgerDialog`, `dialogs/cash_check.py` `CashCheckDialog`, `dialogs/cash_flow.py`
  `CashFlowDialog` -- the last also holds the ledger kinds' `KIND_LABELS`), `strategy_tab.py` (`StrategyTab`: a `QStackedWidget` of the
  `STRATEGY_TABS` pages (built from `strategy.registry.STRATEGIES`) switched by each page's strategy selector; merges their `collect_threads_to_stop()`), `trend_following_tab.py`
  (`TrendFollowingTab`: run toolbar (전략 selector | 시장 toggles KOSPI·KOSDAQ·NASDAQ·NYSE | 기간 | 매매전략... | 중지 백테스트, one line or two fixed lines by width; buttons at the shared toolbar width) + status line, rules and run conditions in `ui/dialogs/trend_conditions.py` `TrendConditionsDialog` (`TrendConditions`); docs/ui.md 8.19 -> result head (basis, "다음 실행에 적용", Reset (`clear_result`), Save) ->
  `TrendFollowingResearchThread` -> variant/cost segments, KPI cards, NAV + drawdown chart,
  target-check card, result tabs (comparison, all metrics, monthly, trades,
  warnings), "Save Report" to `reports/`; docs/ui.md 8.10), `strategy_widgets.py` (that
  screen's widgets: `KpiRow`, `TargetCheckCard`, `SharpeBarDelegate`, `SegmentRow`, table
  fillers, `DEFAULT_TARGET_SHARPE` (1.0; the run's target comes from the form)/`TARGET_MDD`; the trade list shared by the tab and its popup is
  `dialogs/strategy_trades.py` `StrategyTradesView`), `strategy_check_section.py` (`StrategyCheckSection`: the
  MA chart dialog's "전략 점검" block -- a check-box menu of the variants that apply to the stock's market and the
  generic `signal_api.StockCheck` drawn as verdict, score line, metric cards and condition badges; the
  Universe tab passes a `SignalContext` (its rows, its `SignalCache`, the pinned variant) through
  `StockMaDialog(signal_ctx=...)`),
  `table_items.py` `ColSpec`/`NumericItem`,
  `universe_columns.py` the Universe `COLUMNS`/`COL_*`, `index_valuation.py` (a re-export since 2026-12-17: the code is `services/index_valuation.py`, which the web server uses too -- pure: the index rows' tPER/fPER (docs/ui.md 8.130) and tPBR/fPBR as
  their market's Universe rows' total cap / total book, docs/ui.md 8.36), `universe_table.py` `StockTable`,
  `filter_popups.py` `SignalPanel` (the 전략 신호 panel since 2026-12-06, docs/ui.md 8.95: strategy radios that pin a variant's lists + the range conditions that filter; it replaced the 신호 포착 button's `SignalScanPopup` and the 전략 신호 `QMenu`; the unused column `FilterPopup` was removed on 2026-12-03), `table_headers.py` `GroupedHeaderView`,
  `heat_legend.py` `HeatLegend` (the old `widgets.py` re-export of these was removed on 2026-11-26), `delegates.py`
  (every custom-painted table cell: `CellDelegate` base + the Universe/History delegates),
  `ma_chart.py` (`StockMaLauncherMixin`, the MA-chart dialog launcher; `UniverseTab` is its
  only user now),
  `universe_views.py` (Trading Universe filter state and the 전략 신호 panel's range conditions (the saved views
  and quick picks were removed on 2026-11-19; signals are saved in `custom_settings.json` `signals`), pure: `matches()` drives both the
  table's row hiding and the per-signal counts; docs/ui.md 8.9),
  `colors.py` / `theme.py` (the dark "Soft Slate" theme since 2026-11-14, docs/ui.md 8.16:
  `app_palette()` and `apply_matplotlib_theme()` are installed by `main.py` next to the QSS, so
  no widget or chart falls back to default black text; PROFIT/LOSS color rule, design tokens and the global QSS —
  buttons get their look from the `#primary`/`#danger` objectName roles, secondary labels
  from `#muted`/`#faint`; never a hardcoded hex for something `theme.py` has a rule for; the
  `QCalendarWidget` rules have no current caller and are kept for the next `QDateEdit`),
  `dialogs/` (one module per
  dialog group: `stock_ma`, `trade_edit`, `trade_history`,
  `stock_report`, `variant_picker`, `trend_conditions`, `strategy_trades`, `add_ticker`, `signal_conditions` (신호 추가), `cash_flow`, `cash_check`, `cash_ledger`, `atr_chart` (the Universe ATR% cell's one-year chart, docs/ui.md 8.177; the column's period, 14 or 20 sessions, is the toolbar's drop-down, `custom_settings.json` `atr_period`, 8.181) (the Total Assets chart window `assets_chart` was removed on 2026-12-06: its chart is the Dashboard's `AssetChart`, docs/ui.md 8.88); import from `ui.dialogs`;
  `StockMaDialog` is split into mixins over shared dialog state since 2026-11-15: `stock_ma_plot`
  (panels, slots, margins, end labels, toggles), `stock_ma_hover` (crosshair/hover), `stock_ma_view`
  (pan/zoom/period/autofit), plus `stock_ma_axis` (the monthly "yy.mm" date axis, docs/ui.md 8.120, 8.121), `stock_ma_side` (right panel), `stock_ma_consts`, `stock_ma_helpers`;
  for a KOSPI/KOSDAQ stock the dialog has `차트 | 기업 정보` tabs -- `stock_financials.py` `StockFinancialsTab`,
  DART results and segments, numbers from the Qt-free `ui/dart_financials_model.py`; docs/ui.md 8.34),
  `history_table.py` (cell factories, `fill_table_rows`, `SectionTable` + the column
  `SECTIONS` for the history grid; its P/L maths in `portfolio/history_calc.py`), `common.py`
  (`create_font` + the `FONT_*` point-size scale, `FONT_FAMILIES` / `FONT_FAMILY_CSS`,
  `apply_matplotlib_font`, status color constants,
  input validators, `make_button`/`BTN_H` (every push button), `register_toolbar_labels`/`toolbar_button_width`/`fix_toolbar_widths` (the one toolbar button width shared by Universe, History, Total Assets and Strategy; each tab module registers its labels), `setup_table`/`TABLE_ROW_H` (every data
  table), `make_footer_label`/`FooterBar`/`TAB_MARGINS`/`TAB_SPACING` (the tab skeleton; `FooterBar` is each tab's one status row, which also shows the short-lived `status_message` text -- there is no window status bar since 2026-12-03, docs/ui.md 8.47), `install_table_keys`
  (Ctrl+C/Enter on a table), `KpiStrip` (History's KPI row), `KpiCard` / `make_badge` (Strategy
  cards and status badges; all docs/ui.md 8), `atomic_save_json` /
  `safe_load_json`, `retire_thread`, `ThreadOwnerMixin` -- since 2026-11-30 the input validators live in `ui/field_inputs.py`, the thread helpers in `ui/thread_owner.py` and the JSON helpers in `ui/json_store.py`; `ui.common` re-exports them, so callers still import from `ui.common`). Tabs never
  reference each other
  directly; `MainWindow` connects their signals (`status_message`, `refresh_started`,
  `auto_lightweight_tick`, `cash_check_requested`).
- **`src/portfolio/`** (since 2026-12-04, code review/gemini.md P0 and 3A; all six were in `ui/` before): Qt-free
  portfolio maths shared by `ui/` and `threads/`, so a worker never imports `ui/`. `split_calc.py` (stock splits
  between the read-only trade records and the split-adjusted prices, shared by Trading History and Total Assets;
  the KIS balance settles a factor into `trade_splits`, else the fill price over that day's close; docs/ui.md 8.57,
  8.58), `assets_calc.py` (Total Asset's maths: daily values, the KRW/USD TWR (a net deposit counts from the day's start, a net withdrawal at its close, docs/ui.md 8.142), the MWR (XIRR; the note docs/mwr.md was deleted on 2026-12-08, `git show a76134d^:docs/mwr.md`), weekly
  rows, summary, P/L breakdown, the closed-week snapshots' rules; docs/ui.md 8.40, 8.41, 8.44, 8.59, 8.62),
  `cash_flow_calc.py` (the `cash_flows` ledger's re-deposit rule, the KIS check's gaps, dividend estimates and
  `split_auto`; docs/ui.md 8.39, 8.42, 8.43), `history_calc.py` (Trading History's P/L: `compute_pl_fields`,
  `build_monthly_rows`, `summarize_positions`), `kis_sync.py` (plans History's KIS import), `dashboard_calc.py`
  (the Dashboard's picks, docs/ui.md 8.76), `chart_buys.py` (the MA chart's stars: the buys still held, in the chart's
  units, docs/ui.md 8.137; read by `chart_threads.held_buys`). They import `data_fetcher`, `i18n` and each other, nothing from
  `ui`/`threads`/Qt/matplotlib; the language switch does not reload them, so `tr()` is called inside functions only
  and labels that are `tr()` constants stay with their screen (`tests/test_review_2026_12_04_gemini.py` checks
  all three rules). `ui/dart_financials_model.py` and `ui/index_valuation.py` (in `services/` since 2026-12-17) are Qt-free too but no portfolio maths,
  and no worker uses them: they stay in `ui/`.
- **`src/services/`** (since 2026-12-17, web migration step 1, roadmap 4-1): the app's work without Qt, shared by
  the desktop threads and the coming FastAPI server (the desktop app is to be removed once every screen is on the
  web). `universe.py` holds what `threads/universe_threads.py` did (`load_universe`, `index_members`,
  `refresh_quotes`, `fetch_single`, `atr_chart`, `validate_ticker`), `chart.py` what `StockMaThread` did
  (`load_stock_chart` -> `StockChart`), `index_valuation.py` the index rows' PER / PBR sums (from `ui/` on 2026-12-17;
  `ui/index_valuation.py` re-exports it), `dart_financials.py` the 기업 정보 tab's maths (was `ui/dart_financials_model.py`,
  now an alias of it) and `company_info.py` the web tab built from it (`GET /api/company-info`), `backup.py` what `AutoBackupThread` did (`run_backup`, and `DailyBackup`, the
  server's 04:30 schedule); `dart_sync.py` what `ui/dart_sync_thread.py` `DartSyncThread` / `DartAutoSync` decide
  (`run_once`, `next_run`, the status line `running_view` / `done_view`; 2026-12-18, desktop removal stage A) and
  `strategy_check.py` the MA chart's 전략 점검 (`check_view`: the variants for the stock's market, `signal_api.run_check`,
  or a C row's rank from today's 전략 신호 run); `strategy.py` what `TrendFollowingResearchThread` did and the Trend Following
  screen's non-drawing rules (`TrendConditions` -- `ui/dialogs/trend_conditions.py` re-exports it --, `build_request`,
  `run_research_job`, `result_view` / `run_detail` / `report_markdown`, the run / exit-reason labels and the H targets
  `ui/strategy_widgets.py` imports; labels are functions, the language switch does not reload `services`); progress goes through plain callbacks, and the thread only calls the function
  and emits its result. Like the thread modules it imports data access from
  `data_fetcher` only, and nothing from PyQt, matplotlib, `ui` or `threads` (`tests/test_services_qt_free.py`). Move a
  thread's `run()` body here when its screen goes to the web; patch targets in tests follow the code.
- **`src/server/`** (since 2026-12-17, roadmap 4-1): the FastAPI web server, `python -m server` from `src/`
  (127.0.0.1:8765; `NEXUS_WEB_*` in `.env.example`). `state.py` `UniverseState` is the one copy of the Universe rows
  (full load at start, `refresh_quotes` at every minute's :00 whether or not a browser is connected; a tick still
  running is skipped; the full load again after one that missed a part or gave nothing -- 30 s, doubling to 5 minutes,
  for as long as it takes (`RETRY_FIRST_S` / `RETRY_MAX_S`; the loop wakes between the minutes for it, `retry()`) --
  and at the first tick of a new day; the start waits for DNS first, at most 180 s (`services/network.py`
  `wait_for_dns`: a LaunchDaemon starts before the Mac's network), and a retry after a load that failed without the
  network first forgets the data layer's remembered failures (`data/recovery.py` `forget_network_failures`);
  "without the network" is asked before the load and after it, each DNS check waiting `DNS_CHECK_S` (10 s) at most in a
  daemon thread, and `UniverseState.stop()` ends the start's wait at shutdown; index rows a load did not bring keep their
  previous row, and those with no row at all are asked again alone on the same schedule (`services/universe.py`
  `missing_indices` / `load_indices`, `retry.missing_indices`; code review/codex.md, gemini.md 2026-12-17);
  `retry_status()` is in `/api/health`, `/api/universe` and the notice's `status`, shown in the page's footer; the index rows' PER / PBR summed after every load and
  tick, a switched-off market's from `refresh_index_members`, hourly; `_lock` over a load or tick, `_state_lock` over
  the fields `snapshot()` reads), `app.py` `create_app()` the routes (`/api/health`, `/api/login`, `/api/logout`,
  `/api/session`, `/api/universe`, `/api/chart` -- identical chart requests under way share one load, `/api/highlights` and
  `/api/highlights/cycle` -- the rows' status button, `services/highlights.py` on custom_settings.json `highlights`; `/api/universe/markets` -- the market toggles, custom_settings.json `markets` as the desktop saves it, `UniverseState.set_markets` / `apply_markets`: a market switched off leaves the rows, one switched on is loaded alone after the load or tick under way), the `/ws`
  notice (`{"type": "universe", "version", "error"}`, sent when either changes, so failures and recoveries reach the
  page; a refused session is accepted then closed with 4401; a socket that does not take a notice in 5 s is dropped)
  and the minute loop (every loop waits with `sleep_to_next_minute`, which sleeps on until the wall clock's :00 -- asyncio woke 3 ms early once and the step ran twice, 2026-12-18), beside which a second task asks `services.backup.DailyBackup` at every minute's :00 and runs
  the daily backup (04:30) in a worker thread; both are cancelled and awaited when the app stops (SIGTERM through
  uvicorn), `auth.py` the one password (`NEXUS_WEB_PASSWORD`) and an HMAC-signed session cookie whose key
  is derived from `NEXUS_WEB_SECRET` and the password (changing or removing the password ends every session),
  `jsonable.py` NaN-free JSON, `__main__.py` `prepare_data()` (`trade_db.init_db()` before serving). It imports no Qt
  (`tests/test_server.py`; the 2026-12-17 review fixes in `tests/test_review_2026_12_17_web.py` and, the second round, `tests/test_review_2026_12_17_web2.py`: a write answers once saved and the book read again, the prices and Total Asset follow in the background (`HistoryState.after_write`); a book that could not be read again after a write (`_stale`) plans nothing; 거래 추가 is saved once per `request_id` (`trade_db.add_trade_once`, table `trade_requests`); ledger edits / deletes carry the row as read (`read`, `trade_db.CashFlowConflict` -> 409); the cash-check list and 마감 갱신 are named by tokens (`token`, `diffs_token`); one WebSocket send at a time per socket, `Hub.lock`); logs to
  `paths.SERVER_LOG_FILE`; serves `web/dist` once a frontend is built. `routes_universe.py` (2026-12-18): 종목 추가 / 제거 (custom_settings.json `added` / `deleted`; `UniverseState.add_ticker` / `remove_ticker`, and the full load drops `deleted` and fetches `added`), `/api/universe/prefs` (ATR 기간, 전략 신호 conditions), `/api/universe/signals` (`signals_state.py` `SignalsState`: one `signal_api.run_picks` at a time, today's runs and their `SignalPicks` (`picks_for`), the "signals" notice), `/api/universe/check` (the MA chart's 전략 점검 tab, `web/src/chart/StrategyCheck.tsx`; its 계산 starts the universe run), `/api/atr-chart`, `/api/stock-report`. `dart_state.py` `DartState` (2026-12-18, desktop removal stage A): DART auto collection on the server, **off unless
  `NEXUS_DART_SYNC=1`** (the switchover is `deploy/macos/README.md` 8: the desktop's `dart_auto_sync` off, dart.db
  copied, then on); `app.py`'s `dart_loop` starts 10 s after the first Universe load, runs `services/dart_sync.run_once`
  in a worker thread (the Universe rows' KOSPI/KOSDAQ codes as `run_sync(universe_codes=)`), waits per `next_run` and
  is cancelled at shutdown (`stop`, `wait_idle`); its line is the "dart" notice, shown left of 최근 갱신
  (`web/src/ui/dart.ts`). `strategy_state.py` `StrategyState` + `routes_strategy.py`
  (`/api/strategy*`): the Strategy tab's one research run at a time in a worker thread (progress in the "strategy"
  notice, cancel, the last result kept in memory for every browser, the report as a download; the hold-out ledger
  line is written by the load layer with source `web_strategy_tab`). It may create and migrate `portfolio.db` at
  start (user decision 2026-12-17).
- **`deploy/macos/`** (repo root, since 2026-12-17; `README.md` there, Korean, is the user's operations guide): the
  Mac mini's background service. `com.nexus-trading.server.plist.template` is a LaunchDaemon (starts at boot with
  nobody logged in, `UserName` the user's own account, `WorkingDirectory` `src`, `.venv/bin/python -m server`,
  `KeepAlive`, no secret in it -- the server reads `.env` itself); `install.sh` (`install` / `uninstall` / `status` /
  `restart` / `render`) fills its `@NAME@` placeholders and runs `launchctl bootstrap system`, `deploy.sh` updates
  (`git pull --ff-only`, pip, `npm ci && npm run build`, `launchctl kickstart -k`). A new placeholder goes into
  `install.sh`'s `sed` too (`tests/test_deploy_macos.py` renders the template and checks both). launchd cannot be run
  on the Windows PC: a change here is verified on the Mac mini.
- **`web/`** (repo root, since 2026-12-17): the browser frontend, React + TypeScript + Vite with AG Grid (tables) and
  ECharts (charts), versions pinned in `package-lock.json`. `npm run dev` (5173, `/api` and `/ws` proxied to 8765) or
  `npm run build` -> `web/dist`. `src/theme.ts` copies `ui/theme.py` / `ui/colors.py` value for value and
  `src/universe/format.ts` / `cells.tsx` port the Universe cell rules; when a desktop rule changes before its screen
  is retired, change the port with it. The font (2026-12-18, user decision) is Malgun Gothic on Windows and Pretendard elsewhere (macOS): `styles.css` `"Nexus UI"` is the installed Malgun Gothic through `local()` only -- Regular up to weight 549, the real Bold above, never served (Windows' font) -- then the installed `"Malgun Gothic"` (drawn while the local faces are looked up) and `"Segoe UI"` (U+2212, the one character Malgun lacks), then Pretendard (SIL OFL 1.1, `web/public/fonts/` with its license, a declared `unicode-range` without Chinese characters, so Windows never downloads it -- ECharts measures "国"); `theme.ts` `FONT_FAMILY` is the same list. Hinted Malgun drew sharper edges on Windows than Pretendard; its Regular has fixed-width digits (`tabular-nums` on the whole page); the synthetic bold of Malgun Gothic Semilight, the first web font, smudged; the desktop keeps Semilight; table header labels are `theme.ts` `HEADER_TEXT`, 11 px weight 500 (`HEADER_FONT_PX` / `HEADER_FONT_WEIGHT`, CSS `--header-font-*`; Malgun Regular on Windows); canvas charts wait for the font (`web/src/ui/fonts.ts` `fontGate`: Windows' faces, else Pretendard; at most 3 s; a late font redraws them under `chartFont`, since zrender caches text widths per font name); sizes the desktop sets in pt are pt here too
  (2026-12-17). `npm run typecheck` and `npm test` must pass (vitest since 2026-12-17, pinned;
  `*.test.ts` beside the code: pure functions only -- `chart/period.ts` the period start, `requests.ts` which answers
  of the repeated rows request are taken (none across a logout, none older than one already shown), `api.ts`
  `watchUniverse`, `universe/format.ts`; there is no component test yet).
- **`src/threads/`**: every network call the UI triggers runs in a `QThread` subclass here
  (`AllDataFetchThread`, `IndexMembersThread` (a switched-off market's members for the index PER / PBR, docs/ui.md 8.131), `UniverseLightweightFetchThread`, `PositionPriceFetchThread`,
  `RealtimePriceThread`, `KisCashThread` (Total Asset's cash check after History's KIS 조회 (8.66): deposit + CMA balance, the account's rights and
  the held stocks' dividend schedule, docs/ui.md 8.42, 8.43), `AssetTrendThread` (Total Assets' ledger, trades and daily closes), `StockMaThread`, `SingleStockFetchThread`,
  `TickerValidateThread`, `KisAccountThread` (Trading History's KIS 조회: deposit, holdings, executed orders),
  `GeminiStockReportThread`, `AutoBackupThread`; since 2026-12-03 (code review gemini.md #1) by screen:
  `chart_threads.py` (the MA chart threads and their overlay helpers; the index-window regime helpers went with `IndexMaDialog` on 2026-12-12, docs/ui.md 8.146), `universe_threads.py` (Universe),
  `account_threads.py` (Trading History and Total Assets; the pure position price / P/L parts in `position_calc.py`)
  and `fetch_threads.py` (the start-up backup and the Gemini report); `strategy_threads.py` holds
  `TrendFollowingResearchThread`, which loads the dataset and runs the research matrix, and
  `SignalPicksThread` / `StrategyCheckThread`, the `signal_api` universe run and one-stock check;
  `dart_threads.py` `FinancialsLoadThread` reads one stock's DART data for the 기업 정보 tab).
  Never call `data_fetcher` functions from a
  slot on the UI thread; add a thread class instead. Connect `finished` signals to bound
  methods, not closures, so Qt queues them onto the UI thread; when a slot needs per-request
  context (which ticker, which market, which change mode), have the thread echo it back
  in the signal (`SingleStockFetchThread.finished(result, error, ticker)`,
  `StockMaThread.finished(..., market, change_mode)`) instead of capturing it in a lambda.
- **`src/data/`**: all external data access, layered bottom-up with no import cycles
  (module-level or lazy): `cache.py` (HTTP sessions, all mounted with `SharedTlsAdapter` — one SSLContext
  with the CA bundle loaded once per process instead of once per connection, which cost ~0.1 s per new
  connection under the GIL; a new `requests.Session` in `data/` should mount it too; `LazyModule` /
  `fdr`, the FinanceDataReader import deferred to first use; `_HIST_CACHE` LRU with
  `_HIST_CACHE_STATS` and the per-key `_HIST_CACHE_FETCHED_AT` stamps that
  `_hist_df_is_stale(df, fetched_at)` checks against `_HIST_CACHE_STALE_TTL` (30 min) so a
  frame without today's bar is not re-fetched on every weekday lookup, `_YF_BULK_CACHE`,
  `start_date()`, `is_kr_code()`, `is_us_market()`, `safe_float`, `kr_index_name()` (the one KOSPI/KOSDAQ alias map), `fdr_call` (every
  FinanceDataReader call, given up after `FDR_TIMEOUT_S`), and `load_json_cache` / `save_json_cache`, the one reader and writer of every JSON file cache -- a new one uses them, 2026-12-03) ->
  `frames.py` (`_to_polars`) -> `collectors/naver.py` (its daily-bar feed behind a `FeedBreaker` since 2026-12-12), `kis.py`, `krx.py` -> `flows.py`
  (`get_investor_flows`: per-stock daily foreigner/institution/retail net shares from the
  Naver frgn page, cached per ticker under `cache/investor_flows/`), `rates.py`
  (`get_cd91_series`: ECOS with `ECOS_API_KEY`, else `cd91.csv`, else empty), `krx_calendar.py`
  (`get_krx_sessions`: open days from the KIS holiday API, cached in `cache/krx_calendar.json`; `is_krx_session_open`: `kis.is_krx_market_open` plus the holidays, docs/ui.md 8.97),
  `raw_prices.py` (KIS daily bars, raw or adjusted, never past the development window; `get_kis_daily_history`, up to today, is `history.kr_daily_history`'s fallback inside `kis_history_fallback()` -- the MA chart and Total Asset only, docs/ui.md 8.104 -- with market "UN", and the KRX-only ("J") closes of `get_valuation_history(krx=True)`, 8.156) and
  `price_crosscheck.py` (report-only KIS vs Naver comparison, `python -m data.price_crosscheck`), `provider_check.py`
  (`python -m data.provider_check [CODE ...]`: one live call per provider of each feed, side by side, exit 1 when a Naver feed fails; docs/ui.md 8.105)
  -> `market_pulse.py` (docs/ui.md 8.108: the Dashboard's KOSPI/KOSDAQ breadth and foreign net buying from Naver's index
  `integration` page and the US HY OAS from FRED's CSV, written onto the Universe index rows by `attach_market_pulse`)
  -> `quotes.py` (since 2026-12-08, docs/ui.md 8.102: the one entry point for live KR quotes --
  `get_kr_quotes` / `get_kr_prices` / `get_kr_index_prices` through a provider chain, Naver then KIS's
  multi-stock / index quotes, a provider put aside after three failures in a row for ten minutes;
  `provider_status()` feeds the header dot. Callers never name a collector for "the price now"; KIS's
  WebSocket tick feed was removed the same day) -> `listing.py`
  (`get_stock_listing`, day-scoped single-flight cache; `kr_markets_of`, a KR code's market from the listings then the Universe's saved list, docs/ui.md 8.55), `history.py` (`get_historical_data`
  routing KR codes to Naver, bonds to cached series, else yfinance/yahooquery/FDR; `get_valuation_history`, the closes
  Total Assets and the split test value holdings with (and Trading Universe's US stock rows read, 8.154) -- a Yahoo ticker's split-adjusted but not dividend-adjusted Close,
  KR codes unchanged, docs/ui.md 8.60; with `krx=True` -- Total Asset's KR holdings -- the closes from `COMBINED_BARS_FROM`
  (2026-09-14, where Naver's bars turn KRX + NXT) are KIS's KRX-only bars, and Total Asset / Trading History's live prices are
  KRX's (`nxt=False`), 8.156; `krx_fallback_codes()` names those valued at the combined closes when KIS failed, and Total Asset freezes no week on them, 8.157), `fx.py`
  (`get_usd_krw_rate`; `get_usd_krw_base_history`, the daily 매매기준율 from Naver cached in
  `cache/usd_krw_base.json`, which Total Assets converts with), `dividend_schedule.py` (`get_dividend_schedule`: KIS dividend schedules cached in `cache/ksd_dividends.json` for the 입출금 장부 memo, docs/ui.md 8.50) -> `indicators.py` (`_compute_indicators`, `fetch_historical_changes`)
  -> `collectors/yahoo.py` (`yf_quote_batch` is the one Yahoo quote entry point, US bulk
  universe) -> `market.py` (per-market universe builds, single-stock lookup, index/MA
  series; it re-exports nothing since 2026-11-30). Keep new code in the lowest
  layer that has what it needs, never add a `from data.market import` below market.py, and
  never import a strategy package from here. Uses polars internally and converts to pandas
  only at library boundaries; reuse the module-level caches rather than adding parallel ones.
- **`src/data/dart/`** (since 2026-11-26, `docs/dart_db_plan_2026-11-26.md` stages 1-3): OpenDART
  periodic reports and quarterly revenue / operating income / net income in `dart.db` (SQLite, WAL,
  repo root). `client.py` (key from `DART_API_KEY`, daily call counter `api_usage` stopping at 19,000,
  back-off, <= 5 calls/s, raw replies cached under `cache/dart/`), `corp.py`, `filings.py` (list.json ->
  `filing`, fiscal year/quarter from the report name by the fiscal year it falls in -- `FiscalCalendar`, a changed fiscal
  month keeps each report in its own year, `fiscal_period` places such a company's quarters; companies with annual
  reports more than once a year (REITs) are `company.unsupported` and not collected, docs/ui.md 8.90 --, corrections linked), `financials.py` (API replies ->
  fin_std (the raw-reply table `fin_raw` was dropped in schema 22 on 2026-12-12, docs/ui.md 8.146; replies stay in `cache/dart/`): CFS before OFS, IS before CIS, Q4 = annual - Q3 cumulative; financial-sector filers get no
  revenue, by user decision), `documents.py` (the income statement read from a report's document.xml for
  periods the API answers 013 -- financial filers before 2023 H2), `store.py` (schema incl. `fin_issue`,
  views `v_fin_latest`/`v_fin_growth` with the calendar quarter, `SCHEMA_VERSION`, state helpers; imports no
  module of the package), `migrations.py` (`connect()`, the collector's read-write connection, runs the schema
  script and the data-fix migrations only when the stored version is older, in one `BEGIN IMMEDIATE` transaction,
  and raises `SchemaTooNew` without a write for a newer file; it uses `filings`/`financials`/`segments`, so it
  sits above them), `readonly.py` (`open_readonly()`, what every reader uses -- never open dart.db read-write just
  to query it; since 2026-12-12 (docs/ui.md 8.144) it never migrates and reads an older file as it is: the app's
  `DartSyncThread` calls `sync.ensure_schema()` first; it imports no module of the package, which keeps `query` --
  imported at start-up -- from loading the segment readers). Split out of `store.py` on 2026-12-04 (code review/gemini.md P0:
  the package had one import cycle; `tests/test_review_2026_12_04_gemini.py` checks there is none), `query.py` (`get_financials(code,
  as_of=)`: only filings received by then -- the one read entry point for screens and strategies; also
  the growth table and issue reports), `lock.py` (`cache/dart/sync.lock` in dart.db's own folder, `lock_path_for(db_path)` -- by the database, not `NEXUS_CACHE_DIR`, so every collector of one dart.db meets at one lock, 2026-12-17), `sync.py` (`run_sync(mode,
  trigger, ...)`: the only collection logic, no Qt; records `sync_run`; `last_run` is the evening auto run's only; auto and backfill end with
  `fill_originals`, the first receipt's document for quarters corrected before they were collected, docs/ui.md 8.146; `vacuum()`). `tools/dart_sync.py`
  (`--init/--daily/--backfill [--tickers]/--auto/--segments/--vacuum`, read-only `--show CODE`/`--issues`/
  `--segment-report`) only calls `run_sync` or `query`; `tools/dart_verify.py` checks the collected
  dart.db against the 2025 verification figures (read-only; was a skip-if-no-key test until 2026-12-01). `segments/` (a package since 2026-11-30, imported as `data.dart.segments`: `base` name patterns, `candidates` `Candidate` and the check, `xbrl`, `tables` the note tables, `business` the business section, `tags`, `slices`, `fetch`, `storage`, `decide` (which reading is stored at the segment and the product level -- pure, called by `sync`), and `versions` -- the parser / slice versions, read as `segments.versions.NAME`; stage 4: revenue by business
  segment from the XBRL package, else the business section's segment table, else the report's segment
  note / product table, chosen by the plan 5-3 check against fin_std revenue; since 2026-11-27 also the
  business section's ("II. 사업의 내용") product table, stored beside it as `segment_rev.level='product'`,
  and the document's XBRL-tagged value cells (`ACODE`/`ACONTEXT`, `tag_candidates`: segments right after the XBRL
  package, regions after the note tables, products after the business section's table; names from the table's labels)
  -- the 기업 정보 tab shows products by default; a table is first told apart by its caption, header path and
  item names (order books, cost tables and customer lists are not revenue breakdowns even when they add up) and a
  candidate is checked against its own period only (`Candidate.when/span/months`), plan 5 note "코드 리뷰 5차";
  since the review_agy pass of 2026-11-27: `fetch_document` saves the slice of a document the readers use
  (`slice_document` -> `cache/dart/seg_doc/{year}/{rcept_no}.xml.gz`) and a later `DOC_PARSER_VERSION` reads it
  instead of the API -- bump `SLICE_VERSION` only when the *places* read change; `choose` takes the net reading
  when gross and net both reconcile, `enrich_ops` fills operating income from another reading of the period;
  since the second review_agy pass (same day): what a breakdown lists is `segment_rev.axis` (`Candidate.axis`:
  segment / product / region / sales_type / unknown), apart from `source` -- kinds of sale and regions under a
  product caption are never stored as operating segments (`is_segment_reading`; the note's own region table is,
  with axis region -- 기아), `Candidate.check` leaves the basis None (stored NULL, status ok) when a table names no
  period and fits both the quarter and the cumulative revenue, `fill_ops` completes operating income segment by
  segment (`segment_rev.op_source`); `segment_view` joins periods only on the same axis and ends the CAGR at the
  newest full year;
  `segment_map` drafts; targets = Universe + `segment_targets.json`;
  `auto` reads new reports only, the backlog is `--segments`). Not in
  the `data_fetcher` facade. The app runs it in the background (stage 3A, docs/ui.md 8.33):
  `src/ui/dart_sync_thread.py` (`DartSyncThread` -- the plan names this path, so this QThread lives in
  `ui/`, not `threads/` -- and `DartAutoSync`, the start rule, the header label, continuous collection while the
  app is open and the status-bar `limit_label` with the after-midnight resume when the daily limit is spent; the
  auto backfill goes stock by stock in the Universe table's order, financials then segments, docs/ui.md 8.33) armed by
  `MainWindow._arm_dart_sync`; tests never reach the real dart.db or key (conftest).
- **`src/data_fetcher.py`**: the single re-export facade over `data/` (data access only, no
  strategy symbols) so UI and thread code import from one place; `data/__init__.py` itself
  re-exports nothing. Nothing in `data/` imports the facade back; keep it that way. It
  lists only the names callers outside `data/` use (52 as of 2026-12-12; trimmed from 79 on
  2026-09-19), so add a name there when a new UI/thread caller needs it rather than
  importing `data.*` directly.
- **`src/app_settings.py`** + **`src/qsettings_migration.py`** (since 2026-12-17, roadmap 4-1): the UI language
  (`ui/language`) and Trading History's 예수금 (`trading_history/deposit`) live in `app_settings.json` in the data
  folder (`paths.APP_SETTINGS_FILE`), not in QSettings, so the web server can read them. `app_settings` uses the
  standard library and `paths` only (no Qt, `ui` or `data`: `i18n` reads it before any `ui` import), writes through a
  temporary file and puts an unreadable file aside as `.corrupt-<time>` instead of writing over it.
  `qsettings_migration.migrate()` copies the old QSettings values in once on the desktop (the pre-6-2f scope's 예수금
  included; QSettings left as it is; recorded in the file under `_migrated/qsettings`, so it never runs again or
  replaces a newer file value) -- `main.py` calls it before `i18n.load_language()`, `TradingHistoryTab` before it
  reads 예수금. A new setting the web needs goes into this file, not QSettings.
- **Desktop read-only (since 2026-12-17, user decision, roadmap 4-1)**: records go to the Mac mini's `portfolio.db` only
  and only the Mac mini server uses the KIS token. `main.make_desktop_read_only()` (desktop start only; never the
  server or the tests) calls `trade_db.set_read_only` -- every write function (`@_writes`) raises `ReadOnlyDatabase`
  (a `sqlite3.OperationalError`); `init_db` and `backup_to` stay allowed -- and `data.collectors.kis.disable_kis` --
  no key file, no token, every KIS call raises `KisDisabled` (a `RuntimeError`, so in `KIS_ERRORS`); `data.quotes`
  leaves KIS out of its chain. The tabs lock the buttons that write or call KIS (`ui.common.lock_if_read_only`) and
  skip their automatic writes (`desktop_read_only()`): History's KIS 조회 / auto sync / 거래 추가, Total Asset's
  closed-week snapshots, 마감 갱신, cash check and 입출금 rows, the ledger's add / edit / delete. Settings files
  (`custom_settings.json`, `app_settings.json`'s language) are not records and stay writable.
- **`src/trade_db.py`**: SQLite persistence (`portfolio.db`, WAL mode): the `trades` table, `cash_flows` (the Cash
  Flow ledger since 2026-12-02: `load/add/update/delete_cash_flow(s)`, `ext_key` keeps an import idempotent) and,
  since 2026-12-04, `weekly_snapshots` (Total Assets' closed weeks, `load/save_weekly_snapshots()`, docs/ui.md 8.59; its `accrued` column (8.142) keeps the deposit interest accrued in the total, so a later interest payment is no difference) and
  `trade_splits` (a lot's split factor as the KIS balance settled it, docs/ui.md 8.58;
  `apply_kis_import()` drops it when it rewrites that lot in current shares), since 2026-11-18, `kis_imports` (KIS orders already imported by Trading History's KIS 조회 —
  `apply_kis_import()` saves trades and these marks in one transaction; `portfolio/kis_sync.py` plans the import),
  since 2026-09-19, `asset_records` (the weekly totals typed into Total Assets until 2026-12-02 —
  `load_asset_records()` / `save_asset_records()`, a full replace per save; kept, no screen reads it since). Prefer
  `upsert_trades()` for trade batches; trades are never edited or deleted from the UI (docs/ui.md 8.54), so there is no delete function. Do not generate `orig_key` values in callers:
  `upsert_trade()` without a key claims a collision-free one inside the INSERT and writes it
  back into the record. `init_db()` runs before any tab is built (`MainWindow`) because
  `TradingHistoryTab` reads the DB in its constructor. `backup_to()` is the online-backup
  entry point `AutoBackupThread` uses.
- **`src/data/kiwoom_statement.py`** + **`tools/import_kiwoom_statements.py`**: the one-time import of the old Kiwoom
  account's statement PDFs (password asked for; pdfplumber is a dev dependency) into `cash_flows`; every entry is
  checked against the statement's balance chain before anything is written.
- **`tools/register_secret.py`**: standalone CLI for pushing secrets to Google Cloud Secret
  Manager; unrelated to the app runtime. Finished documents are deleted rather than archived (user direction, 2026-11-26):
  `docs/history/` (old roadmap sections and rows, superseded ui.md sections, the 2026-08 changelog and
  test plan, the MA chart UX review), the 2026-11 mockups and screenshots (`docs/ui_mockups/2026-11/`) and the
  finished implementation briefs (`docs/ui_redesign_2026-11.md`,
  `ui_design_proposal_2026-11-14.md`, `ui_strategy_settings_2026-11-14.md`, `yearly_flows_report_2026-11-15.md`,
  `ma60_unification_2026-11-18.md`, `ma60_default_2026-11-18.md`). Comments and docs still cite their section
  numbers ("roadmap 2-4", "6-1a", ...) -- read them with `git show cc28828:docs/<path>`.
- **`src/gemini_helper.py`**: Gemini calls for the per-stock AI report feature
  (`GOOGLE_API_KEY` in `.env`); the AI filter (2026-09-19) and portfolio diagnosis
  (2026-09-19) features were removed. Prompts were rewritten from
  Korean to English in the 2026-09-18 source-code-wide English-only pass; the stock-report
  prompt explicitly asks for a Korean-language reply (the app's end user is Korean-speaking),
  so keep that line if the prompt is edited.

### External dependencies / credentials

- `.env` (repo root, loaded via `paths.ENV_FILE`): `KRX_AUTH_KEY`, `GOOGLE_API_KEY`, and
  optionally `GEMINI_MODEL` and `ECOS_API_KEY` (Bank of Korea ECOS, for the CD 91-day rate
  the Trend Following backtest uses as BM4; without it a `cd91.csv` at the root or a 3%
  constant is used).
- KIS (한국투자증권) Open API keys are **not** in this repo: `data/collectors/kis.py` reads
  `kis_appkey.txt`, `kis_secretkey.txt` and `kis_account.txt` (10 digits: 8-digit CANO plus
  2-digit product code) from `KIS_KEY_PATH` (default `paths.KIS_KEY_DIR_DEFAULT`: `D:\Source Code\Trading MCP` on
  Windows, `~/.config/nexus-trading/kis` elsewhere). KIS calls
  fail without that folder. The issued access token is cached in plain text in
  `kis_token_cache.json` (gitignored).
- VKOSPI comes from the KRX Open API's derivative-index daily service
  (`data-dbg.krx.co.kr/svc/apis/idx/drvprod_dd_trd`, `KRX_AUTH_KEY`), cached per day in `vkospi_cache.json`; a
  session is published the next morning, so the Dashboard card names its date (docs/ui.md 8.122). From 2026-08-28 to
  2026-12-09 it was switched off: the code asked the portal page, whose 403 was taken for a block on the key.
  Since 2026-12-12 (8.141) KIS fills the days KRX has not published or failed on (index code `0503`,
  `kis.fetch_kis_index_daily`; KRX's row replaces a `_src: "kis"` one; an empty KRX reply is a closed day only when KIS
  has no bar either, 8.153) and gives the live figure from 09:00 on a KRX day with KIS's own 1d change
  (`market._vkospi_live` -> `kis.fetch_kis_index_quote`, 8.153; called directly -- never through `data.quotes`' Naver -> KIS chain, Naver has no VKOSPI; after 15:45 the day's figure is asked once, `market._VKOSPI_FINAL`, 8.157).

### Local state / cache files (gitignored)

`portfolio.db` (source of truth for trades and asset snapshots), `custom_settings.json`, `app_settings.json`
(the UI language and Trading History's 예수금, QSettings until 2026-12-17),
`universe_cache.json`, `vkospi_cache.json`, `kis_token_cache.json`, `app.log`, `archive/`,
`holdout_ledger.jsonl` (one line per dataset load past `DEV_END` -- Strategy tab, `load_dataset` or `load_snapshot`,
written by the load layer since 2026-11-20: the hold-out opening record,
trend_following.md 10-7 -- not a cache, never delete it),
plus the legacy `trading_record.json` (read once by
`_migrate_asset_records_json`, which skips it when absent; the file was deleted on 2026-11-26 — the import records completion in
`portfolio.db`'s `migrations` table so deleted rows are never re-imported), and
the rebuildable caches under `cache/` (`investor_flows/<ticker>.json`, `cd91.json`,
`krx_calendar.json`, `nasdaq100.json` (the Nasdaq-100 constituents, served when the request fails), `us_yield_curve.json` (the US
Treasury par yield curve, this year and last, for the Dashboard's curve chart, docs/ui.md 8.171), and
`jp10y.json`, the last MOF JP 10Y series, served when the download fails), and `dart.db`
(DART filings and financials collected over days within the API's daily limit -- rebuildable only
slowly, so treat it as data, not a cache) with its raw replies under `cache/dart/` and its lock at `cache/dart/sync.lock` beside the DB.
All of these paths come from `src/paths.py`. They are runtime data,
not fixtures. `QSettings` (scope "PortfolioManagement"/"PortfolioManagement") now holds only the splitter sizes
(`ui/splitter/*`, `ui.common.remember_splitter`: one machine's window layout, kept there by decision 2026-12-17)
and the old values nothing reads any more (Trading History's principal / withdrawal / cma, and the language and
예수금 that `qsettings_migration` copied into `app_settings.json`).

## Conventions

- All comments, docstrings, log/exception messages, and test code are written in English
  (user direction, 2026-08-29 for new/edited code; extended 2026-09-18 to a one-time sweep
  converting the remaining Korean comments/strings across `src/` to English). The exceptions
  are literal values that must match real external data verbatim, which would silently break
  if translated: Naver/KRX API field names and Korean-formatted numbers
  (`data/collectors/naver.py`, `data/collectors/krx.py`), and the `'맑은 고딕 Semilight'`
  font-family fallback name (`ui/common.py`). `gemini_helper.py`'s prompts were included in
  the sweep — see the note on that file above for the response-language consequence.
  A second exception (user direction, 2026-11-13): the strategy-variant descriptions the
  Strategy tab's picker shows (`strategy/trend_following/variant_info.py` strings, the
  `ui/dialogs/variant_picker.py` list labels) are Korean, and the tests assert those
  literals; their identifiers, comments and docstrings stay English. The same applies to
  the one-line explanations under the Strategy KPI cards and the Universe score cards
  (`ui/strategy_widgets.py` `KPI_CARDS`, the C-row metric captions in `signal_provider.py`) and the E2/A5 tooltip,
  worded as in `docs/ui_redesign_2026-11.md` (2026-11-13).
  Third and broadest (user direction, 2026-11-13): **visible UI labels are Korean** for
  buttons, toolbar labels and placeholders, context menus, dialog buttons/titles/field labels
  and message-box texts (docs/ui.md 8.11). Kept English: the five top-level tab names,
  message-box titles (they are the tab names, 8.5), metric abbreviations (CAGR, MDD, Sharpe,
  tPER, MA20 Div, RSI ...), the narrow numeric column headers, IDs (A0-C3, BM1-BM4) and
  market names. The MA chart dialog (`StockMaDialog` incl. its Trend Score section; `IndexMaDialog` until
  its removal on 2026-12-12) followed on 2026-11-15, and on the same day table/group headers, KPI strip labels,
  status/footer/progress messages (worker threads and the strategy package's progress lines
  included), empty-table hints and chart labels. Still English by design: the research
  warnings/markdown reports and CSV/Excel export headers. Qt's own dialogs get Korean from the bundled `qtbase_ko`
  translator `main.py` installs (Korean mode only).
- **UI language (user direction, 2026-11-15; docs/ui.md 8.20):** Korean (default) or English,
  picked with the header's flag buttons (`ui/language_switch.py`, saved in `app_settings.json`
  `ui/language` -- `QSettings` until 2026-12-17; a switch rebuilds the main window in place without restarting:
  `main.switch_language` re-imports the `ui`/`threads` packages and carries each tab's
  `export_state()`/`import_state()` over — a new tab state that matters belongs there). Every visible string that has a Korean form is
  written `tr("한국어", "English")` (`src/i18n.py`, no Qt-widget/ui/data imports, so
  `variant_info.py` uses it too); new Korean labels must come with their English partner.
  `main.py` calls `i18n.load_language()` before importing any `ui` module, so module-level
  `tr()` constants are fine (the run-time switch re-imports those modules); tests never load the saved setting and run in Korean. Never
  translate persisted values (saved view names, status codes, DB fields) — only their display.
- UI 변경은 `docs/ui.md` 의 전역 규칙을 따른다.
- One font family app-wide, Malgun Gothic Semilight (user direction, 2026-09-19): every
  widget goes through `create_font()` (sizes from the `FONT_*` scale in `ui/common.py`),
  numeric cells included — there is no separate monospace/tabular face — and matplotlib
  charts get the same family from `apply_matplotlib_font()` at startup. Inline stylesheets
  splice `FONT_FAMILY_CSS` instead of repeating the family list, and size in `pt`, not `px`.
  The family itself is chosen in `src/fonts.py` (Qt-free, 2026-12-17) by operating system --
  Malgun Gothic Semilight on Windows (unchanged), Apple SD Gothic Neo on macOS, Noto Sans CJK KR
  on Linux; `PREFERRED_FAMILIES` there puts one family (e.g. a web font) first everywhere.
- Exceptions (code review 2026-11-15 #6): an inner `try` around one fetch/parse catches what
  that body can raise from outside — `data.cache.PAYLOAD_ERRORS` (requests errors, ValueError,
  KeyError, IndexError, TypeError/AttributeError from a reply of the wrong shape),
  `collectors.kis.KIS_ERRORS`, `OSError` for files — not `Exception`, so a bug in our own code is
  not reported as "no data". `except Exception` stays only at boundaries (a QThread `run()`, a
  per-item loop, a function whose contract is "empty on any failure", a third-party call that
  raises arbitrary types), marked `# boundary:` / `# kept broad:` and logged with a traceback.
- Bulk table repaints are wrapped in `setUpdatesEnabled(False)` / `finally:
  setUpdatesEnabled(True)`.
- Every tab mixes in `ui.common.ThreadOwnerMixin` and registers each worker it starts with
  `self._track_thread(thread, "<attr>")` (the optional attr retires the previous thread
  stored there via `retire_thread` and stores the new one); the mixin's
  `collect_threads_to_stop()` is what `MainWindow.closeEvent` calls, so a thread that is
  not tracked will not be stopped at shutdown.
- KR-vs-US position labels go through `is_us_market()` (one set, shared by the price
  thread and the Trading History summary).
- KR-vs-US ticker routing uses `is_kr_code()`; the daily-history lookback start is
  `start_date()` (a function, not an import-time constant).
- **Strategy rule (user direction, 2026-09-17; kept for the future re-introduction):** every
  strategy is its own sub-package `src/strategy/<name>/` and its design/spec document is
  saved as `<name>.md` inside that same folder. A sub-package has a `config.py`
  (parameters), `signals.py`, `backtest.py` and an `__init__.py` facade; tests go in
  `tests/strategy/<name>/`; docstrings and commit messages cite the md section numbers, and
  the md is updated in the same commit as the code. Strategy code imports from `data.*`;
  callers import strategy symbols from `strategy.<name>` directly, never via
  `data_fetcher`, and `data/` never imports `strategy`. Every strategy UI runs its work in
  a `QThread` under `src/threads/` and is signal generation / research only. There are no
  strategy docs at the repo root. Since 2026-11-16 a strategy is listed once, in
  `src/strategy/registry.py` (`STRATEGIES`: its Strategy tab page and its signal module); the
  signal module exposes a `PROVIDER` implementing `strategy.signal_api.SignalProvider` (variants,
  title, markets, needs_universe, labels, load, pick, check, templates), which puts it in the Universe
  "전략 신호" panel and the MA chart "전략 점검" menu. Screens never import a strategy package for
  current signals; shared price structures and loaders live in `src/strategy/common/`
  (`prices.py` `PriceBook`, `inputs.py` `load_daily_inputs`), which imports no strategy package.
- `roadmap.md` is the running log of what was done and why (current-state summary, open long-term
  items, a priority matrix, and a dated change history). Add a row there for non-trivial changes.
  Finished sections (2, 3, 6, 7 — the "roadmap 2-4" / "6-1a" / "7-2c" that code comments cite) and the
  2026-08~10 rows were in `docs/history/roadmap_2026-08_10.md` and superseded `docs/ui.md` sections (5,
  6.1-6.2, 7) in `docs/history/ui_archive_2026-09_10.md`; both deleted, see `git show cc28828:...`.
