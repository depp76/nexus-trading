"""dart.db read-only access (docs/dart_db_plan_2026-11-26.md 3; review_agy H1).

``open_readonly`` is what every reader uses: a query, a status display, the
screens. Nothing is written -- except that a file left at an older schema is
migrated first through a short read-write ``migrations.connect``. That import
is made only then: ``migrations`` loads the segment readers (~0.4 s), and the
app imports ``query`` -- and so this module -- at start-up. It is no cycle:
``migrations`` never imports this module (code review/gemini.md 2026-12-04).
"""
from __future__ import annotations

import os
import pathlib
import sqlite3

from data.dart.store import SCHEMA_VERSION, _stored_version


def open_readonly(path: str, migrate: bool = True) -> sqlite3.Connection | None:
    """A read-only connection for queries and status displays, or None when
    there is no dart.db yet. Nothing is written: no schema script, no state
    update, no write lock. A DB left at an older schema is migrated first
    through a short read-write connection (skipped when that is not possible,
    e.g. a read-only folder; the caller then reads what is there).
    `migrate=False` never touches the file whatever its version -- for a caller
    that only inspects someone's data (the verification test; check
    ``schema_is_current`` and say so instead)."""
    if not os.path.exists(path):
        return None
    uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    if migrate and _stored_version(conn) != SCHEMA_VERSION:
        conn.close()
        try:
            from data.dart.migrations import connect   # only for an old file, see the module docstring
            connect(path).close()
        except sqlite3.Error:
            pass
        conn = sqlite3.connect(uri, uri=True, timeout=30)
        conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    return conn
