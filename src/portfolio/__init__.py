"""Qt-free portfolio calculations behind the web server's Trading History, Total
Asset and Dashboard screens (services/ and server/ call them): split_calc,
assets_calc, cash_flow_calc, history_calc, kis_sync, dashboard_calc, chart_buys.
They were in ui/ until 2026-12-04 (code review/gemini.md P0, group 1 and 3A) and
the desktop app that also used them was deleted on 2026-12-18.

Visible text goes through tr() inside functions, never at import
(tests/test_review_2026_12_04_gemini.py checks it), and a value that is stored
(a ledger memo, a status code) is one fixed form, translated only for display
(user decision 2026-12-18; cash_flow_calc.memo_display). Modules import their
names directly; this package re-exports nothing."""
