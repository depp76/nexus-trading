"""Qt-free portfolio calculations shared by the screens (ui/) and their workers
(threads/), so a worker never imports from ui/ (code review/gemini.md
2026-12-04 P0). Modules import their names directly; this package re-exports
nothing."""
