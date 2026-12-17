"""ui/index_valuation.py — moved to services/index_valuation.py on 2026-12-17 (the web
server values its index rows with it too, and server/ imports nothing from ui/); the names
stay importable from here."""
from services.index_valuation import (  # noqa: F401
    INDEX_MEMBERS,
    MIN_MEMBERS,
    apply_index_valuation,
    member_count,
    summed_ratio,
)
