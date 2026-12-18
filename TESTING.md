# TESTING.md

The verification standard and the domain invariants of this repository. Every tool that writes or
reviews code here (Claude Code, Gemini CLI, Codex CLI, a person) reads this file and judges a change
against it first. Architecture and coding conventions are in `CLAUDE.md`; where the two overlap,
the invariants below win.

## 1. Commands and environment

Windows, Python 3.11, the repo's `.venv`. Run from the repo root:

```powershell
.\.venv\Scripts\python.exe -m pytest src\tests -q      # ~2,640 tests, no network, ~110 s
.\.venv\Scripts\ruff.exe check src                      # pyflakes rules only (ruff.toml)
```

- pytest also runs from `src/` (`tests/conftest.py` puts `src/` on `sys.path`; the `tests/` folder is a package).
- Dev tooling is in `requirements-dev.txt` (`-r requirements.txt` + pytest + ruff); runtime pins are in `requirements.txt`.
- The same two commands run as the git pre-commit hook and in GitHub Actions CI (`.github/workflows/`, Windows runner)
  on every pull request and every push to `master`.
- **Desktop tests are a folder of their own** (desktop removal stage A, 2026-12-18): every test that imports
  `ui`, `threads`, `main`, `qsettings_migration` or `fonts`, or builds a Qt object, is in `src/tests/desktop/`
  (same file names as the kept tests they came from, split where a file had both); everything under `src/tests/`
  outside it imports none of them. Its conftest (`tests/desktop/conftest.py`) does the Qt isolation (QSettings in a
  temporary file, the start-up threads stubbed, leftover windows closed); `tests/conftest.py` loads it first when
  PyQt6 is installed and skips the folder (`collect_ignore`) when it is not, so the kept tests also run in an
  environment without PyQt6 -- CI's `test-without-qt` job checks that, and stage B deletes the folder with the
  desktop. A desktop-only line of kept code (services, portfolio, server) gets a kept test of its own, not only a
  desktop one. A rule *about* kept code that merely names Qt -- "services / portfolio / i18n import no
  `PyQt6`" -- is a kept test (`test_services_qt_free.py`, `test_review_2026_12_04_gemini.py`, `test_app_settings.py`;
  three were misfiled under desktop until gemini.md 2026-12-18 P1). Stage B also removes `tests/conftest.py`'s
  `import tests.desktop.conftest`.
- **The web** (`web/`): `npm run typecheck` and `npm test` (vitest), from `web/`. The pre-commit hook runs both when
  something staged is under `web/` (not `web/dist`, `web/node_modules`), and CI's `web` job runs them plus
  `npm run build` on every push.
- **Qt runs headless**: `tests/conftest.py` (since 2026-11-30) sets `QT_QPA_PLATFORM=offscreen` by default, so widgets
  can be built and driven without a display (the tests construct tabs and dialogs that way) -- but nothing can be looked at.
  On Windows the offscreen platform registers **no font at all** (`QFontDatabase.families()` is empty), so a layout
  test there measures text in a built-in stand-in, not Malgun Gothic; on macOS offscreen uses the same CoreText fonts
  as the screen. A geometry bug that depends on the face can therefore show only on the Mac; to measure with Windows'
  real fonts run the test with `QT_QPA_PLATFORM=windows` (2026-12-17, the KPI badge height).
- **The `ui` marker** (since 2026-12-17, registered in `tests/conftest.py`): a test that builds Qt widgets -- a tab,
  a dialog, a table, a `FigureCanvasQTAgg` chart, any `QWidget` -- carries `@pytest.mark.ui` (on the test, on its class,
  or `pytestmark = pytest.mark.ui` for a module where every test does). A test that only uses QtCore (`QThread`,
  `QTimer`, signals) or draws matplotlib off-screen without Qt is not `ui`. Mark the class, not the method, when the
  widgets are shared (`setUpClass`, a class- or module-scoped fixture), since the later tests use them too.
  ```powershell
  .\.venv\Scripts\python.exe -m pytest src\tests -q -m "not ui"   # Qt-widget tests left out (~1,990 tests)
  .\.venv\Scripts\python.exe -m pytest src\tests -q -m ui         # only those (~650 tests)
  ```
  ```sh
  .venv/bin/python -m pytest src/tests -q -m "not ui"            # macOS (the Mac mini server's deployment check)
  ```
  `-m "not ui"` is the server's deployment check, where offscreen widget geometry can differ from Windows (it did in
  `test_strategy_tab.py::TestNothingMovesAfterARun` on macOS until the KPI badge fix of 2026-12-17). It is **not** a way to get a change in: on Windows the
  full suite, `ui` tests included, is still what section 2 means by "verified", and section 3 still holds -- a `ui`
  test is never deleted, skipped or loosened. The markers were set on 2026-12-17 by recording, test by test, which
  ones construct a `QWidget`; a `-m "not ui"` run built none.

## 2. What "verified" means

A change is verified when **all** of these hold:

1. The full pytest suite passes and ruff reports 0 findings. Not a subset, not "the failures were there before".
2. UI refactors (layout, widget structure, chart drawing) come with a throwaway characterisation script that dumps
   widget / matplotlib-axes state before and after and diffs the two (done for `StockMaDialog` and
   `TradingHistoryTab._build_ui` on 2026-09-19).
3. Non-trivial changes to fetch logic come with a throwaway script comparing old vs. new behaviour on random inputs
   (`git show cc28828:docs/history/changelog_optimization_2026-08-11.md` shows the pattern).

## 3. Tests are never weakened

- Never delete a test, loosen its assertion, add `skip`/`xfail`, or widen a tolerance to make a change pass.
  A failing test means the change or the test's premise is wrong; fix the code, or change the test only when the
  specified behaviour itself changed (by user decision) and say so in the commit message.
- Never bypass the checks (`git commit --no-verify`, disabling the hook, deselecting tests with `-k`/`--deselect`
  in the hook or CI) to get a change in.
- A flaky test is a defect to fix, not to retry or skip.

## 4. How tests are written

- No network, no real credentials, no real runtime data. Every KIS, Naver, Yahoo, KRX, ECOS, DART and Gemini call is
  patched; tests never reach the real `dart.db`, `portfolio.db`, the KIS key folder or the DART key.
  **Enforced since 2026-12-18** (code review/codex.md P0): `tests/conftest.py` `_no_network` refuses every host name
  lookup outside the machine -- `socket.getaddrinfo` and curl_cffi's `Session.request` (yfinance resolves in C) --
  and fails the test at its teardown with the hosts and the calling lines (`... from data/history.py:219 <- ...`).
  The code under test still sees an offline machine's error, so a test that passed only because the request failed
  is caught; patch the source the message names. Eighteen tests did reach Naver, Yahoo and GitHub until then (a
  beta step and `get_valuation_history` left unpatched, the KRX market-cap file behind DART's priority order); the
  suite also ran ~90 s faster without their timeouts.
- Tests patch the implementation modules (`data.cache`, `data.history`, `data.fx`, `data.collectors.yahoo`, ...),
  never names on the `data_fetcher` facade -- **except** a name a `services` / `threads` module imports from
  `data_fetcher` inside a function (`from data_fetcher import get_kr_prices` at call time): the facade bound that
  name when it was imported, so a patch of the module beneath it is never seen, and `data_fetcher.<name>` is the one
  place the code reads. A name a service imports at its module top is patched on the service (`services.universe.X`).
- `tests/conftest.py` gives every test temporary runtime files: it patches the names the code actually reads
  (`trade_db._DB_FILE` / `_ASSET_JSON`, `ui.universe_tab.CUSTOM_SETTINGS_FILE`, the `services.backup` backup
  paths -- most modules copy a path with `from paths import X`, so setting `paths.X` in a test does nothing for them)
  and replaces `QSettings` so `QSettings(org, app)` is a per-test INI file, not the registry
  (`tests/test_isolation.py` checks all of it). The UI language and Trading History's 예수금 are in
  `paths.APP_SETTINGS_FILE` since 2026-12-17 (`app_settings.py` reads the path at call time, so the `paths.*` move
  below covers it); only the splitter sizes and the one-time `qsettings_migration` still touch `QSettings`. **A module that gets a new runtime file adds its name there.**
  Since 2026-12-01 it also moves every `paths.*` runtime path (`.env` included) and every loaded app module's copy of one
  (an upper-case str / Path constant under the repo root outside `src/`, `_module_runtime_paths`) to the test's temporary folder, drops
  the secret environment variables and points `KIS_KEY_PATH` at an empty folder. Since 2026-12-17 it also sets
  `NEXUS_SKIP_ENV_FILE=1` before its first app import, so `paths.py` does not open the real `.env` to look for the
  `NEXUS_*_DIR` lines (`child_env` / `isolate` do the same for a child process); a test of those settings writes its
  own `.env` beside a copy of `paths.py` (`tests/test_review_2026_12_17_codex.py`).
- A test that runs the app in a child process (`import main`) is outside conftest: the parent starts it with
  `tests.subprocess_isolation.child_env(tmp)`, the child script calls `isolate(tmp)` before any app import and prints
  `isolation_flag(tmp)`, which the parent asserts as `ISOLATED True`.
- Checks against the user's own collected data are tools, not tests: `tools/dart_verify.py` compares `dart.db` with
  the 2025 verification figures (read-only, run on request).
- Tests never load the saved UI-language setting and run in Korean; tests that assert the Korean UI strings or the
  Korean variant descriptions (`variant_info.py`, `variant_picker.py`) assert those literals as written.
- Test code, like all code, is written in English (identifiers, comments, docstrings, messages); the Korean literals
  above are the exception.
- Strategy tests live in `src/tests/strategy/<name>/` and run on synthetic price paths
  (`tests/strategy/trend_following/helpers.synthetic_dataset`), never on downloaded data.

## 5. Domain invariants

A change that breaks one of these is a defect even when every test passes.

**Money and records**
- Nothing in the app places orders. Broker (KIS) calls are read-only queries: balances, executions, prices.
- `portfolio.db` is the source of truth for trades and the weekly asset snapshots. Callers never generate `orig_key`
  values (`trade_db.upsert_trade` claims one inside the INSERT); trade batches go through `upsert_trades()`;
  a KIS import saves its trades and its `kis_imports` marks in one transaction (`apply_kis_import`).
- Total Assets = valuation + deposit + CMA + cumulative net withdrawals (docs/ui.md 8.16, 8.37). A transfer between
  the stock account and the CMA, and money put back after a withdrawal, never changes it on the day it happens;
  only performance moves it. Total P/L = Total Assets − principal and includes the CMA interest
  (= CMA balance − CMA money-in).
- A figure KIS did not report (an unreadable deposit or CMA balance) is never stored as 0; the field keeps its value.
- Persisted values (saved names, status codes, DB fields, settings keys) are never translated; only their display is.

**Research integrity (strategy)**
- `holdout_ledger.jsonl` is never deleted or edited. Loading a dataset past `DEV_END` (Strategy tab, `load_dataset`,
  `load_snapshot`) is recorded there and counts as opening the hold-out (trend_following.md 9-23, 10-7).
- No look-ahead: orders fill at the t+1 open; `data.dart.query.get_financials(code, as_of=)` returns only filings
  received by `as_of`. Known exceptions (e.g. the current-constituent universe) are the ones recorded in the
  spec's section 9, nothing else.
- Every deviation of the code from the strategy spec is recorded in the spec's section 9, and the spec
  (`src/strategy/<name>/<name>.md`) is updated in the same commit as the code.
- Validation reruns use saved dataset snapshots (`snapshot.py`, SHA-256 manifest) for byte-identical results.

**Data and layering**
- `dart.db` is data collected over days within the API's daily limit (the client stops at 19,000 calls), not a cache:
  readers open it with `readonly.open_readonly()` (`store.open_readonly()` until 2026-12-04), never read-write just to query.
- `data/` never imports `data_fetcher` or a `strategy` package; nothing below `data/market.py` imports
  `from data.market`; strategy code imports `data.*` directly; screens get current signals only through
  `strategy.signal_api` (the registry's providers), never by importing a strategy package.
- Every network call the UI triggers runs in a `QThread` (`src/threads/`), never in a slot on the UI thread; a tab
  registers each worker with `_track_thread` so shutdown stops it; `finished` signals connect to bound methods and
  echo per-request context instead of capturing it in a lambda.
- An inner `try` around one fetch/parse catches what that body can raise from outside (`data.cache.PAYLOAD_ERRORS`,
  `collectors.kis.KIS_ERRORS`, `OSError`), not `Exception`; `except Exception` only at boundaries, marked
  `# boundary:` / `# kept broad:` and logged with a traceback.
