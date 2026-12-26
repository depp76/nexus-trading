# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

A single-user web app for tracking a Korean/US equity portfolio -- a FastAPI server (`src/server`, run on the
user's Mac mini) and a React browser frontend (`web/`). It replaced a PyQt6 desktop app, deleted on 2026-12-18
(desktop removal stage B; the code is at `git show 511da1f:src/ui/...`, `src/threads/`, `src/main.py`). Names of
that desktop's widgets and threads (`StockMaDialog`, `UniverseTab`, `...Thread`) still appear in docs/ui.md,
roadmap.md, spec notes and comments as history; the web screens port their rules. Five top-level tabs: "Dashboard" (first, the tab the app opens on; read-only: the Universe's KOSPI/KOSDAQ/S&P500/Nasdaq
index rows (two market strips since 8.108, with the KOSPI/KOSDAQ breadth and foreign flows, SOX, USD/KRW; DXY, KR 3Y and the PBR / S&P 500 equal-weight tooltips since 8.110; one strip a country since 8.116 -- Korea (KOSPI, KOSDAQ | VKOSPI, USD/KRW, KR 3Y | breadth and the foreign / institutional / KOSPI 200 futures / program flows), the US (S&P500, NASDAQ, DOW | VIX, DXY, US 10Y | SOX, WTI), the same kind of figure in the same column since 8.140) and Total Asset's result, with an invested-money donut, the weekly wealth (securities + withdrawn) and a TWR vs KOSPI chart; docs/ui.md 8.76, 8.88), "Trading Universe" (KOSPI/KOSDAQ watchlist with live prices and indicators;
the US too, all three markets on by default since 2026-12-26 (a saved choice wins); docs/ui.md 2.1. Since 2026-12-26 the US is one market
(`미국`, stored key `US`; the saved `NASDAQ 100` / `S&P500` are migrated on load): the constituents of the S&P 500 and the Nasdaq-100 (`data.listing.get_nasdaq100`), each once, a row's `indices` naming the ones it is in; the 미국 menu switches it off or narrows the table to one index; docs/ui.md 8.242, 8.244), "Trading History"
(manually-entered trade log backed by SQLite), "Total Asset" ("Total Assets" until 2026-12-04, docs/ui.md 8.65; older notes keep the old name) (total assets rebuilt day by day from the
cash-flow ledger, the trades and daily closes, weekly vs. KOSPI in KRW or USD; docs/ui.md 8.44) and "Strategy" (research backtests; one sub-tab per strategy package, currently
only Trend Following). Nothing places orders. Since 2026-12-04 (docs/ui.md 8.66) Trading History is the stock
account's tab (주식 계좌 = 평가액 + 예수금, 예수금, 매입 원가, 평가액, 평가 손익) and Total Asset holds the one total,
the CMA and the cash-flow ledger (`cash_flows`, 8.39): its 입출금 장부 button (and the Dashboard's 원금 / 출금 cells) open the
ledger window; its KPI strip moved to the Dashboard on 2026-12-04 (docs/ui.md 8.77),
and History's KIS 조회 hands the balances over so Total Asset checks them against the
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
signal code, spec 9-29; both it and the MA chart's "전략 점검" tab (`services/strategy_check.py`,
`signal_provider.check_stock` per stock) go through `src/strategy/signal_api.py`), which pins the Top 10 / Bottom 10 to the top
of its table (`server/signals_state.py`; Top rows, then Bottom rows, then the rest in the default
order, with a `Top n (score)` / `Bottom n (score)` tag in the identity cell; the panel's
"선택 안 함" unpins; decisions in spec 9-4). Validation reruns use saved dataset
snapshots and the headless runner (`python -m strategy.trend_following.run`), not the UI.

The repo is a git repository (branch `master`). Commit or branch as usual; the old
`archive/backup_<timestamp>/` copy-before-editing convention is no longer needed.
`services/backup.py` `run_backup` writes `archive/auto_<timestamp>/` snapshots of `portfolio.db` (via
the SQLite online backup API), `custom_settings.json` and `app_settings.json` (last 7 kept; the desktop's
`AutoBackupThread` did it at every start until 2026-12-17; made in `.tmp_auto_<timestamp>/`, then renamed;
only `auto_*` folders are pruned); the web server runs it once a day at 04:30 (`DailyBackup`, user decision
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
cd src; ..\.venv\Scripts\python.exe -m server      # 127.0.0.1:8765, serves web/dist
cd web; npm run dev                                  # or: the frontend with hot reload on 5173
```

Only the Mac mini runs the real server (`deploy/macos/`): it alone holds the records and the KIS token (user
decision 2026-12-17). On this PC look at a screen through a stand-in server with KIS off (`kis.disable_kis`), DART
collection off (`NEXUS_DART_SYNC=0`) and a temporary data folder, never the real server with the KIS key folder.

### Verification

**Test commands, the verification standard and the domain invariants are in the root `TESTING.md`; follow it**
(shared with the Gemini and Codex reviewers, `GEMINI.md` / `AGENTS.md`).

Commit mechanics (Claude-specific): a git pre-commit hook (`.githooks/pre-commit` ->
`.claude/hooks/precommit_check.py --git`) runs the `TESTING.md` commands before every commit, Claude's or the
user's, and aborts it on failure (skipped when nothing staged is under `src/` or `requirements*`; the web's
`npm run typecheck` / `npm test` when something staged is under `web/`; it tests the
working tree, not only the staged content). Install it once per clone with `git config core.hooksPath .githooks`.
The project PreToolUse hook (`.claude/settings.json` -> the same script, no argument) is the fallback for a clone
without it: it runs the checks before Claude's `git commit` and does nothing when the git hook is installed, so
they run once. The judgement items are the `/precommit-check` skill (`.claude/skills/precommit-check/SKILL.md`).

## Architecture

- **`src/strategy/`**: `registry.py` (the one strategy list), `signal_api.py` (current-signal seam:
  provider protocol, result types), `common/` (strategy-agnostic `PriceBook` and the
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
  Strategy tab runs the research matrix; its variants are picked in its conditions dialog
  (`web/src/strategy/ConditionsDialog.tsx`; every row tickable, flows are loaded when A3-A5 are chosen);
  factor IC and robustness reports come from `run.py` only.
  Strategy code imports `data.*` directly (never `data_fetcher`); `data/` never imports it.
  Tests live in `src/tests/strategy/trend_following/` on synthetic price paths
  (`helpers.synthetic_dataset`).
- **`src/portfolio/`** (since 2026-12-04, code review/gemini.md P0 and 3A; all six were in `ui/` before): Qt-free
  portfolio maths the services and the server use (the desktop's tabs and threads did until 2026-12-18). `split_calc.py` (stock splits
  between the read-only trade records and the split-adjusted prices, shared by Trading History and Total Assets;
  the KIS balance settles a factor into `trade_splits`, else the fill price over that day's close; docs/ui.md 8.57,
  8.58), `assets_calc.py` (Total Asset's maths: daily values, the KRW/USD TWR (a net deposit counts from the day's start, a net withdrawal at its close, docs/ui.md 8.142), the MWR (XIRR; the note docs/mwr.md was deleted on 2026-12-08, `git show a76134d^:docs/mwr.md`), weekly
  rows, summary, P/L breakdown, the closed-week snapshots' rules; docs/ui.md 8.40, 8.41, 8.44, 8.59, 8.62),
  `cash_flow_calc.py` (the `cash_flows` ledger's re-deposit rule, the KIS check's gaps, dividend estimates and
  `split_auto`; docs/ui.md 8.39, 8.42, 8.43; the memos it writes are fixed Korean, `memo_display` words them for the
  screen, 2026-12-18), `history_calc.py` (Trading History's P/L: `compute_pl_fields`,
  `summarize_positions`), `kis_sync.py` (plans History's KIS import), `dashboard_calc.py`
  (the Dashboard's picks, docs/ui.md 8.76), `chart_buys.py` (the MA chart's stars: the buys still held, in the chart's
  units, docs/ui.md 8.137; read by `services/chart.py`). They import `data_fetcher`, `i18n` and each other, nothing from
  `ui`/`threads`/Qt/matplotlib; `tr()` is called inside functions only
  and labels that are `tr()` constants stay with their screen (`tests/test_review_2026_12_04_gemini.py` checks
  all three rules).
- **`src/services/`** (since 2026-12-17, web migration step 1, roadmap 4-1): the app's work, called by the FastAPI
  server (and by the desktop's threads until the desktop's removal on 2026-12-18). `universe.py` holds what `threads/universe_threads.py` did (`load_universe`, `index_members`,
  `refresh_quotes`, `fetch_single`, `atr_chart`, `validate_ticker`), `chart.py` what `StockMaThread` did
  (`load_stock_chart` -> `StockChart`), `index_valuation.py` the index rows' PER / PBR (from `ui/` on 2026-12-17; Korea summed from the Naver figures of the rows, the US from Yahoo alone -- an ETF's holdings and next-year consensus, docs/ui.md 8.245;
  `dart_financials.py` the 기업 정보 tab's maths (was `ui/dart_financials_model.py`) and `company_info.py` the web tab built from it (`GET /api/company-info`), `backup.py` what `AutoBackupThread` did (`run_backup`, and `DailyBackup`, the
  server's 04:30 schedule); `dart_sync.py` what `ui/dart_sync_thread.py` `DartSyncThread` / `DartAutoSync` decide
  (`run_once`, `next_run`, the status line `running_view` / `done_view`; 2026-12-18, desktop removal stage A) and
  `strategy_check.py` the MA chart's 전략 점검 (`check_view`: the variants for the stock's market, `signal_api.run_check`,
  or a C row's rank from today's 전략 신호 run); `strategy.py` what `TrendFollowingResearchThread` did and the Trend Following
  screen's non-drawing rules (`TrendConditions`, `build_request`, `run_research_job`, `result_view` / `run_detail` /
  `report_markdown`, the run / exit-reason labels and the H targets; labels are functions); progress goes through
  plain callbacks. It imports data access from `data_fetcher` only, and nothing from PyQt or matplotlib
  (`tests/test_services_qt_free.py`); patch targets in tests follow the code.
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
  previous row (a full load also writes the members to `universe_cache.json`, which `listing.kr_markets_of` and the
  DART priority read, 2026-12-18), and those with no row at all are asked again alone on the same schedule (`services/universe.py`
  `missing_indices` / `load_indices`, `retry.missing_indices`; code review/codex.md, gemini.md 2026-12-17);
  `retry_status()` is in `/api/health`, `/api/universe` and the notice's `status`, shown in the page's footer; the index rows' PER / PBR summed after every load and
  tick, a switched-off market's from `refresh_index_members`, hourly; `_lock` over a load or tick, `_state_lock` over
  the fields `snapshot()` reads), `app.py` `create_app()` the routes (`/api/health`, `/api/login`, `/api/logout`,
  `/api/session`, `/api/universe`, `/api/chart` -- identical chart requests under way share one load, `/api/highlights` and
  `/api/highlights/cycle` -- the rows' status button, `services/highlights.py` on custom_settings.json `highlights`; `/api/universe/markets` -- the market toggles, custom_settings.json `markets` as the desktop saved it, `UniverseState.set_markets` / `apply_markets`: a market switched off leaves the rows, one switched on is loaded alone after the load or tick under way), the `/ws`
  notice (`{"type": "universe", "version", "error"}`, sent when either changes, so failures and recoveries reach the
  page; a refused session is accepted then closed with 4401, and so is an open socket when its session ends (2026-12-18); notices go out one announce at a time; a socket that does not take a notice in 5 s is dropped)
  and the minute loop (every loop waits with `sleep_to_next_minute`, which sleeps on until the wall clock's :00 -- asyncio woke 3 ms early once and the step ran twice, 2026-12-18), beside which a second task asks `services.backup.DailyBackup` at every minute's :00 and runs
  the daily backup (04:30) in a worker thread, and `connections_loop` closes, at every :00, the pooled HTTPS connections the far end has closed (`data.cache.prune_dropped_connections`; left there they were open files, and at launchd's limit of 256 -- now 4096 in the plist -- no database could be opened, docs/ui.md 8.202; `/api/health` `open_files`); `output_logs_loop` keeps launchd's `server.stderr.log` / `server.stdout.log` and the LLM job's `llm.log` under 5 MB, the last 5 MB as `.1` (`output_logs.trim`, also at the start; docs/ui.md 8.229); every loop runs under `supervised` (a loop that dies of an error is started again after 5 s, counted in `/api/health` `loop_restarts`, 2026-12-18); all are cancelled and awaited when the app stops (SIGTERM through
  uvicorn), `auth.py` the one password (`NEXUS_WEB_PASSWORD`; five wrong ones in 15 minutes lock the login for 15, 429, 2026-12-18) and an HMAC-signed session cookie whose key
  is derived from `NEXUS_WEB_SECRET` and the password (changing or removing the password ends every session),
  `jsonable.py` NaN-free JSON, `__main__.py` `prepare_data()` (`trade_db.init_db()` before serving). It imports no Qt
  (`tests/test_server.py`; the 2026-12-17 review fixes in `tests/test_review_2026_12_17_web.py` and, the second round, `tests/test_review_2026_12_17_web2.py`: a write answers once saved and the book read again, the prices and Total Asset follow in the background (`HistoryState.after_write`); a book that could not be read again after a write (`_stale`) plans nothing; 거래 추가 is saved once per `request_id` (`trade_db.add_trade_once`, table `trade_requests`); ledger edits / deletes carry the row as read (`read`, `trade_db.CashFlowConflict` -> 409); the cash-check list and 마감 갱신 are named by tokens (`token`, `diffs_token`); one WebSocket send at a time per socket, `Hub.lock`); logs to
  `paths.SERVER_LOG_FILE`; serves `web/dist` once a frontend is built. `routes_universe.py` (2026-12-18): 종목 추가 / 제거 (custom_settings.json `added` / `deleted`; `UniverseState.add_ticker` / `remove_ticker`, and the full load drops `deleted` and fetches `added`), `/api/universe/prefs` (ATR 기간, 전략 신호 conditions), `/api/universe/signals` (`signals_state.py` `SignalsState`: one `signal_api.run_picks` at a time, today's runs and their `SignalPicks` (`picks_for`), the "signals" notice), `/api/universe/check` (the MA chart's 전략 점검 tab, `web/src/chart/StrategyCheck.tsx`; its 계산 starts the universe run), `/api/atr-chart`, `/api/universe/weekly-movers` and `/api/universe/weekly-strength` (the 종목 menu's computed 주간 강세, `services/weekly_movers.py`, docs/ui.md 8.225; never a saved status), `/api/stock-report`. `dart_state.py` `DartState` (2026-12-18, desktop removal stage A): DART auto collection on the server, **on by default
  since 2026-12-18 (user decision); `NEXUS_DART_SYNC=0` (false / off / no) turns it off** -- a stand-in server on the
  PC sets it, since the PC's `.env` holds the same `DART_API_KEY` (two collectors share one daily limit;
  `deploy/macos/README.md` 8); a failed forced run is tried again after `CHECK_INTERVAL_S`, and a start with a backlog
  (`periods_pending`, the list not done) runs without waiting for the evening; `app.py`'s `dart_loop` starts 10 s after the first Universe load, runs `services/dart_sync.run_once`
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
  (`git pull --ff-only`, pip, `npm ci && npm run build`, `install.sh restart`; a failed step puts the source, the
  requirements and the page back and, after the restart, starts the old version again, 2026-12-22). A new placeholder goes into
  `install.sh`'s `sed` too (`tests/test_deploy_macos.py` renders the template and checks both). launchd cannot be run
  on the Windows PC: a change here is verified on the Mac mini.
- **`web/`** (repo root, since 2026-12-17): the browser frontend, React + TypeScript + Vite with AG Grid (tables) and
  ECharts (charts), versions pinned in `package-lock.json`. `npm run dev` (5173, `/api` and `/ws` proxied to 8765) or
  `npm run build` -> `web/dist`. `src/theme.ts` (copied from the desktop's `ui/theme.py` / `ui/colors.py`) and
  `src/universe/format.ts` / `cells.tsx` (the Universe cell rules) are now the rules themselves. The font (2026-12-18, user decision) is Malgun Gothic on Windows and Pretendard elsewhere (macOS): `styles.css` `"Nexus UI"` is the installed Malgun Gothic through `local()` only -- Regular up to weight 549, the real Bold above, never served (Windows' font) -- then the installed `"Malgun Gothic"` (drawn while the local faces are looked up) and `"Segoe UI"` (U+2212, the one character Malgun lacks), then Pretendard (SIL OFL 1.1, `web/public/fonts/` with its license, a declared `unicode-range` without Chinese characters, so Windows never downloads it -- ECharts measures "国"); `theme.ts` `FONT_FAMILY` is the same list. Hinted Malgun drew sharper edges on Windows than Pretendard; its Regular has fixed-width digits (`tabular-nums` on the whole page); the synthetic bold of Malgun Gothic Semilight, the first web font (and the desktop's), smudged; table header labels are `theme.ts` `HEADER_TEXT`, 11 px weight 500 (`HEADER_FONT_PX` / `HEADER_FONT_WEIGHT`, CSS `--header-font-*`; Malgun Regular on Windows); canvas charts wait for the font (`web/src/ui/fonts.ts` `fontGate`: Windows' faces, else Pretendard; at most 3 s; a late font redraws them under `chartFont`, since zrender caches text widths per font name); sizes the desktop set in pt are pt here too
  (2026-12-17). `npm run typecheck` and `npm test` must pass (vitest since 2026-12-17, pinned;
  `*.test.ts` beside the code: pure functions only -- `chart/period.ts` the period start, `requests.ts` which answers
  of the repeated rows request are taken (none across a logout, none older than one already shown), `api.ts`
  `watchUniverse`, `universe/format.ts`; there is no component test yet).
- **`src/data/`**: all external data access, layered bottom-up with no import cycles
  (module-level or lazy): `cache.py` (HTTP sessions, all mounted with `SharedTlsAdapter` — one SSLContext
  with the CA bundle loaded once per process instead of once per connection, which cost ~0.1 s per new
  connection under the GIL; a new `requests.Session` in `data/` should mount it too; `LazyModule` /
  `fdr`, the FinanceDataReader import deferred to first use; `_HIST_CACHE` LRU with
  `_HIST_CACHE_STATS` and the per-key `_HIST_CACHE_FETCHED_AT` stamps that
  `_hist_df_is_stale(df, fetched_at)` checks against `_HIST_CACHE_STALE_TTL` (30 min) so a
  frame without today's bar is not re-fetched on every weekday lookup, `_YF_BULK_CACHE`,
  `start_date()`, `is_kr_code()`, `is_us_market()`, `safe_float`, `kr_index_name()` (the one KOSPI/KOSDAQ alias map), `fdr_call` (every
  FinanceDataReader call, given up after `FDR_TIMEOUT_S`; at most `FDR_MAX_THREADS` (16) calls alive, 2026-12-18),
  `FeedBreaker` (a feed put aside after failures in a row: Naver's daily bars since 2026-12-12, Yahoo's quotes since
  2026-12-18), `_HTTP_SESSION` (the shared plain session: listing, rates), `now_kst()` (Korea's wall clock whatever
  the machine's zone, 2026-12-18), and `load_json_cache` / `save_json_cache`, the one reader and writer of every JSON file cache -- a new one uses them, 2026-12-03) ->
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
  the `data_fetcher` facade. The server runs it in the background (`server/dart_state.py` over
  `services/dart_sync.py`, on unless `NEXUS_DART_SYNC=0`; the desktop's `DartSyncThread` / `DartAutoSync` did until
  2026-12-18, docs/ui.md 8.33): continuous collection, the after-midnight resume when the daily limit is spent, the
  auto backfill stock by stock in the Universe's order, financials then segments; tests never reach the real dart.db
  or key (conftest).
- **`src/llm/`** (since 2026-12-19, `docs/dart_llm_plan.md` stage 1): the Mac mini's local LLM (Ollama, `qwen4:35b-a3b`) for refining DART segment data. `client.py` (`OllamaClient.chat`: `/api/chat` with `num_ctx`, temperature 0 and a JSON schema as `format`; 300 s timeout, one retry on a connection error or timeout; refuses an input past 90 % of `num_ctx`; Ollama's `think` off by default (`NEXUS_LLM_THINK`); loopback URLs only; `NEXUS_LLM_*` in `.env.example`), `store.py` (`llm.db`, `paths.LLM_DB_FILE`, apart from dart.db: `llm_extract`, one answer per task / version / model / input hash), `tasks/segment_locate.py` (the model places the segment table -- no amount reaches it; the note parser reads the amounts there -- or, when its readings lack the named lines, code reads the named row x column cells, never under a prior-period label -- and `Candidate.check` decides: only the named lines' own sum within 1 % (no residual), each line met once in its role, at the named amount line, the table's caption period, a reading `is_segment_reading` allows; the net line of the same segments over a gross one, and for a gross line named without its eliminations; an elimination named by its column heading takes the columns under it; client ignores proxy settings and refuses redirects), `pilot.py`. Numbers are always read by code; nothing here writes `fin_std` or `segment_rev` yet, and no frontier-model API is called. `data/dart/gaps.py` counts why the 기업 정보 tab lacks data (E1-E3, S1-S7). Tools: `tools/llm_check.py`, `tools/dart_gaps.py`, `tools/llm_pilot_segments.py` (reports in `report/`). The daemon is `deploy/macos/com.nexus-trading.llm.plist.template` (`install.sh llm-install`).
- **News titles** (since 2026-12-22, `docs/news_llm_plan.md` steps 1-3 and the MA chart's 뉴스 tab, titles only: `GET /api/news` in `server/routes_news.py`, `services/news_view.py`, docs/ui.md 8.230): `src/data/news/` (`kis_titles.py` KIS domestic news titles walked back in time; KIS's terms were confirmed by the user on 2026-12-22; `pilot_store.py` the pilot's temporary DB), `src/services/news.py` (pure rules: which titles are dropped, grouped and kept), `src/llm/tasks/news_events.py` (the events and their check), `src/llm/news_pilot.py` + `tools/llm_pilot_news.py` (`collect` / `sheet` / `run`, all in `cache/news_pilot/`). The nightly collection (step 3; **on by default, turned on and off in the page's `계정 ▾` menu** -- app_settings.json `news/collect`, `POST /api/news/collect`, the "news" notice, docs/ui.md 8.228; user decision 2026-12-22, no `.env` setting): `data/news/store.py` (`news.db`, `paths.NEWS_DB_FILE`: titles by KIS's receipt time, a stock's collection as spans), `data/news/sync.py` (`run_sync`, one night), `services/news_sync.py` (01:00-06:00 KST, once; which stocks), `server/news_state.py` + `app.py` `news_loop` (`/api/health` `news`); six months kept, `archive/news_<timestamp>.db.gz` weekly, last 4; `tools/news_import.py` takes the pilot's titles in. After the night's collection the local LLM labels the titles the rules leave open (`llm/tasks/news_label.py`, `llm/news_labels.py`, `news.db` `title_label`; plan 10.8): a label only folds a group in the 뉴스 tab, and not before the user has checked a sample (`tools/news_labels.py`, `news_view.FOLD_BY_LABEL`). Then it joins the groups of a stock's week that tell one event (`llm/tasks/news_story.py`, `llm/news_stories.py`, `news.db` `week_story`, `tools/news_stories.py`; plan 10.11), what `news.may_join` refuses staying apart; on the page since 2026-12-24 (`news_view.JOIN_BY_STORY`, user decision).
- **Broker opinions** (since 2026-12-24, docs/ui.md 8.238): the MA chart's 리포트 tab, `GET /api/opinions` (`server/routes_opinions.py`, `services/opinion_view.py`) over `data/opinions.py` (`get_broker_opinions`: KIS 종목투자의견 of the last year, asked when the tab opens, in memory for an hour, never written to disk), with Naver's consensus of revenue and profit beside them (`services/estimate_view.py` over `naver.fetch_naver_finance`, 8.239). Not a strategy input; report PDFs are not collected.
- **`src/data_fetcher.py`**: the single re-export facade over `data/` (data access only, no
  strategy symbols) so services and server code import from one place; `data/__init__.py` itself
  re-exports nothing. Nothing in `data/` imports the facade back; keep it that way. It
  lists only the names callers outside `data/` use (74 as of 2026-12-25; trimmed from 79 on
  2026-09-19), so add a name there when a new caller needs it rather than
  importing `data.*` directly.
- **`src/app_settings.py`** (since 2026-12-17, roadmap 4-1): the UI language (`ui/language`) and Trading History's
  예수금 (`trading_history/deposit`) in `app_settings.json` in the data folder (`paths.APP_SETTINGS_FILE`; QSettings
  before, copied in once by the desktop's `qsettings_migration`, deleted with it). Standard library and `paths` only;
  writes through a temporary file and puts an unreadable file aside as `.corrupt-<time>` instead of writing over it.
  A new setting goes into this file.
- **KIS only on the Mac mini (user decision 2026-12-17)**: `data.collectors.kis.disable_kis(reason)` turns KIS off
  in a process -- no key file, no token, every KIS call raises `KisDisabled` (a `RuntimeError`, so in `KIS_ERRORS`),
  and `data.quotes` leaves KIS out of its chain. A stand-in server on the PC calls it. (The desktop also made
  `trade_db` read-only, `set_read_only`; both went with it on 2026-12-18.)
- **`src/trade_db.py`**: SQLite persistence (`portfolio.db`, WAL mode): the `trades` table, `cash_flows` (the Cash
  Flow ledger since 2026-12-02: `load_cash_flows` / `add_cash_flows` / `update_cash_flow` / `delete_cash_flows`, `ext_key` keeps an import idempotent) and,
  since 2026-12-04, `weekly_snapshots` (Total Assets' closed weeks, `load/save_weekly_snapshots()`, docs/ui.md 8.59; its `accrued` column (8.142) keeps the deposit interest accrued in the total, so a later interest payment is no difference) and
  `trade_splits` (a lot's split factor as the KIS balance settled it, docs/ui.md 8.58;
  `apply_kis_import()` drops it when it rewrites that lot in current shares), since 2026-11-18, `kis_imports` (KIS orders already imported by Trading History's KIS 조회 —
  `apply_kis_import()` saves trades and these marks in one transaction; `portfolio/kis_sync.py` plans the import),
  since 2026-09-19, `asset_records` (the weekly totals typed into Total Assets until 2026-12-02; the table is kept,
  its functions and the one-time `trading_record.json` import went on 2026-12-18). 입출금 추가 is saved once per
  `request_id` (`add_cash_flow_once`, table `ledger_requests`, 2026-12-18); trade dates are stored as YYYY-MM-DD. Prefer
  `upsert_trades()` for trade batches; trades are never edited or deleted from the UI (docs/ui.md 8.54), so there is no delete function. Do not generate `orig_key` values in callers:
  `upsert_trade()` without a key claims a collision-free one inside the INSERT and writes it
  back into the record. `init_db()` runs before the server serves (`server/__main__.py`
  `prepare_data`). `backup_to()` is the online-backup entry point `services/backup.py` uses.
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
  `docs/Nexus_Trading_Tab_UX_Review.md` (all built, ui.md 8.185-8.195) went on 2026-12-22: `git show d210291:docs/<path>`.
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
and the rebuildable caches under `cache/` (`investor_flows/<ticker>.json`, `raw_closes/` and `listed_closes/` (주간 수익률's KR / US closes; `server/app.py` `weekly_loop` computes it ahead of the page, docs/ui.md 8.240), `cd91.json`,
`krx_calendar.json`, `nasdaq100.json` (the Nasdaq-100 constituents, served when the request fails), `us_index_valuation.json` (the US indices' PER / PBR, likewise), `us_yield_curve.json` (the US
Treasury par yield curve, this year and last, for the Dashboard's curve chart, docs/ui.md 8.171), and
`jp10y.json`, the last MOF JP 10Y series, served when the download fails), and `dart.db`
(DART filings and financials collected over days within the API's daily limit -- rebuildable only
slowly, so treat it as data, not a cache), `news.db` (news titles, likewise data) with its raw replies under `cache/dart/` and its lock at `cache/dart/sync.lock` beside the DB.
All of these paths come from `src/paths.py`. They are runtime data,
not fixtures. (The desktop's `QSettings` -- the Windows registry -- is no longer read by anything.)

## Conventions

- All comments, docstrings, log/exception messages, and test code are written in English
  (user direction, 2026-08-29 for new/edited code; extended 2026-09-18 to a one-time sweep
  converting the remaining Korean comments/strings across `src/` to English). The exceptions
  are literal values that must match real external data verbatim, which would silently break
  if translated: Naver/KRX API field names and Korean-formatted numbers
  (`data/collectors/naver.py`, `data/collectors/krx.py`). `gemini_helper.py`'s prompts were included in
  the sweep — see the note on that file above for the response-language consequence.
  A second exception (user direction, 2026-11-13): the strategy-variant descriptions the
  Strategy tab's picker shows (`strategy/trend_following/variant_info.py` strings) are Korean, and the tests assert those
  literals; their identifiers, comments and docstrings stay English. The same applies to
  the one-line explanations under the Strategy KPI cards and the Universe score cards
  (`web/src/strategy/StrategyPage.tsx`, the C-row metric captions in `signal_provider.py`) and the E2/A5 tooltip,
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
  warnings/markdown reports and CSV/Excel export headers.
- **UI language:** the web is Korean only for now, and **English is to come later** (user decision 2026-12-18):
  keep every `tr("한국어", "English")` (`src/i18n.py`, `tr()` called inside functions in `services` / `portfolio`)
  and write new Python labels the same way; new web labels are Korean for now. The desktop had the Korean /
  English switch (docs/ui.md 8.20); tests run in Korean. Never
  translate persisted values (saved view names, status codes, DB fields) -- only their display.
  **Storage rule (user decision 2026-12-18): what is saved is in one language or is a code value; translation is
  done only when it is shown, and a new on/off setting defaults to on.** A text the app writes into a record (the
  cash-flow ledger's automatic memos, for example) is fixed Korean, never `tr()` at the time of writing; the page's
  wording comes from a display function at read time.
- UI 변경은 `docs/ui.md` 의 전역 규칙을 따른다.
- Fonts: the web's rule is in the `web/` entry above (Malgun Gothic on Windows, Pretendard elsewhere).
- Exceptions (code review 2026-11-15 #6): an inner `try` around one fetch/parse catches what
  that body can raise from outside — `data.cache.PAYLOAD_ERRORS` (requests errors, ValueError,
  KeyError, IndexError, TypeError/AttributeError from a reply of the wrong shape),
  `collectors.kis.KIS_ERRORS`, `OSError` for files — not `Exception`, so a bug in our own code is
  not reported as "no data". `except Exception` stays only at boundaries (a worker thread's body, a
  per-item loop, a function whose contract is "empty on any failure", a third-party call that
  raises arbitrary types, a server worker), marked `# boundary:` / `# kept broad:` and logged with a traceback.
- Not ported to the web, by user decision (2026-12-18): Ctrl+C copy of the Universe table, the per-stock trade
  history window. Do not add them back unasked.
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
  `data_fetcher`, and `data/` never imports `strategy`. Every strategy screen runs its work in
  a server worker thread (`server/strategy_state.py`, `signals_state.py`) and is signal generation / research only. There are no
  strategy docs at the repo root. Since 2026-11-16 a strategy is listed once, in
  `src/strategy/registry.py` (`STRATEGIES`: its Strategy tab page and its signal module); the
  signal module exposes a `PROVIDER` implementing `strategy.signal_api.SignalProvider` (variants,
  title, markets, needs_universe, labels, load, pick, check, templates), which puts it in the Universe
  "전략 신호" panel and the MA chart "전략 점검" tab. Screens never import a strategy package for
  current signals; shared price structures and loaders live in `src/strategy/common/`
  (`prices.py` `PriceBook`, `inputs.py` `load_daily_inputs`), which imports no strategy package.
- `roadmap.md` is the running log of what was done and why (current-state summary, open long-term
  items, a priority matrix, and a dated change history). Add a row there for non-trivial changes.
  Finished sections (2, 3, 6, 7 — the "roadmap 2-4" / "6-1a" / "7-2c" that code comments cite) and the
  2026-08~10 rows were in `docs/history/roadmap_2026-08_10.md` and superseded `docs/ui.md` sections (5,
  6.1-6.2, 7) in `docs/history/ui_archive_2026-09_10.md`; both deleted, see `git show cc28828:...`.
