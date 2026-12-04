"""Qt-free portfolio calculations shared by the screens (ui/) and their workers
(threads/), so a worker never imports from ui/ (code review/gemini.md
2026-12-04 P0, group 1 and 3A): split_calc, assets_calc, cash_flow_calc,
history_calc, kis_sync, dashboard_calc -- all in ui/ until 2026-12-04.

The language switch reloads ui/ and threads/ only, so a module here calls
tr() inside functions, never at import (tests/test_review_2026_12_04_gemini.py
checks it); labels that are tr() constants stay with their screen
(ui.dialogs.cash_flow.KIND_LABELS). Modules import their names directly; this
package re-exports nothing."""
