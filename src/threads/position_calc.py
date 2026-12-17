"""threads/position_calc.py — moved to services/position_calc.py on 2026-12-17 (web
migration step 3, roadmap 4-1: the web server prices the positions too); re-exported
for the callers and tests that import it from here."""
from services.position_calc import empty_row, match_code, match_listing, position_row, us_quote_targets  # noqa: F401
