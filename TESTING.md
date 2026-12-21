# TESTING.md

The verification standard and the domain invariants of this repository. Every tool that writes or
reviews code here (Claude Code, Gemini CLI, Codex CLI, a person) reads this file and judges a change
against it first. Architecture and coding conventions are in `CLAUDE.md`; where the two overlap,
the invariants below win.

## 1. Commands and environment

Windows, Python 3.11, the repo's `.venv`. Run from the repo root:

```powershell
.\.venv\Scripts\python.exe -m pytest src\tests -q      # ~2,100 tests, no network, ~70 s
.\.venv\Scripts\ruff.exe check src                      # pyflakes rules only (ruff.toml)
```

- pytest also runs from `src/` (`tests/conftest.py` puts `src/` on `sys.path`; the `tests/` folder is a package).
- Dev tooling is in `requirements-dev.txt` (`-r requirements.txt` + pytest + ruff); runtime pins are in `requirements.txt`.
- The same two commands run as the git pre-commit hook and in GitHub Actions CI (`.github/workflows/`, Windows runner)
  on every pull request and every push to `master`. On the Mac mini the same suite is `deploy/macos/deploy.sh --test`
  (`.venv/bin/python -m pytest src/tests -q`).
- **No desktop app** since 2026-12-18 (desktop removal stage B): PyQt6 and matplotlib are not dependencies, and
  no test imports `ui`, `threads`, `main`, `qsettings_migration` or `fonts` (all deleted; `git show 511da1f:src/...`
  has them). A rule *about* kept code that merely names Qt -- "services / portfolio / i18n import no `PyQt6`" --
  stays (`test_services_qt_free.py`, `test_review_2026_12_04_gemini.py`, `test_app_settings.py`), so nothing brings
  a GUI layer back unnoticed.
- **The web** (`web/`): `npm run typecheck` and `npm test` (vitest), from `web/`. The pre-commit hook runs both when
  something staged is under `web/` (not `web/dist`, `web/node_modules`), and CI's `web` job runs them plus
  `npm run build` on every push.

## 2. What "verified" means

A change is verified when **all** of these hold:

1. The full pytest suite passes and ruff reports 0 findings. Not a subset, not "the failures were there before".
2. A web screen change is looked at in a browser (a stand-in server with KIS off -- `kis.disable_kis` -- on this PC,
   never the real server with the KIS token), besides `npm run typecheck` / `npm test` / `npm run build`.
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
  never names on the `data_fetcher` facade -- **except** a name a `services` module imports from
  `data_fetcher` inside a function (`from data_fetcher import get_kr_prices` at call time): the facade bound that
  name when it was imported, so a patch of the module beneath it is never seen, and `data_fetcher.<name>` is the one
  place the code reads. A name a service imports at its module top is patched on the service (`services.universe.X`).
- `tests/conftest.py` gives every test temporary runtime files: it patches the names the code actually reads
  (`trade_db._DB_FILE`, the `services.backup` backup paths -- most modules copy a path with
  `from paths import X`, so setting `paths.X` in a test does nothing for them; `tests/test_isolation.py` checks it).
  The UI language and Trading History's 예수금 are in `paths.APP_SETTINGS_FILE` (`app_settings.py` reads the path at
  call time, so the `paths.*` move below covers it). **A module that gets a new runtime file adds its name there.**
  Since 2026-12-01 it also moves every `paths.*` runtime path (`.env` included) and every loaded app module's copy of one
  (an upper-case str / Path constant under the repo root outside `src/`, `_module_runtime_paths`) to the test's temporary folder, drops
  the secret environment variables and points `KIS_KEY_PATH` at an empty folder. Since 2026-12-17 it also sets
  `NEXUS_SKIP_ENV_FILE=1` before its first app import, so `paths.py` does not open the real `.env` to look for the
  `NEXUS_*_DIR` lines (`child_env` / `isolate` do the same for a child process); a test of those settings writes its
  own `.env` beside a copy of `paths.py` (`tests/test_review_2026_12_17_codex.py`).
- A test that runs app code in a child process is outside conftest: the parent starts it with
  `tests.subprocess_isolation.child_env(tmp)`, the child script calls `isolate(tmp)` before any app import and prints
  `isolation_flag(tmp)`, which the parent asserts as `ISOLATED True`.
- Checks against the user's own collected data are tools, not tests: `tools/dart_verify.py` compares `dart.db` with
  the 2025 verification figures, `tools/weekly_returns_verify.py` Trading History's 주간 수익률 with the 2026-12-20
  export's figures (both read-only, run on request).
- Tests never load the saved UI-language setting and run in Korean; tests that assert the Korean UI strings or the
  Korean variant descriptions (`variant_info.py`) assert those literals as written.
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
- The web server never blocks its event loop on a network call or a long computation: a route or a loop runs it
  with `asyncio.to_thread` / `Deps.background` / `run_and_announce`, and every loop is cancelled and awaited when the
  app stops (`server/app.py` lifespan). (The desktop's rule -- every network call in a `QThread` -- went with it.)
- An inner `try` around one fetch/parse catches what that body can raise from outside (`data.cache.PAYLOAD_ERRORS`,
  `collectors.kis.KIS_ERRORS`, `OSError`), not `Exception`; `except Exception` only at boundaries, marked
  `# boundary:` / `# kept broad:` and logged with a traceback.
