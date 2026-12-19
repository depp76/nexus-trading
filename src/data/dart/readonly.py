"""dart.db read-only access (docs/dart_db_plan_2026-11-26.md 3; review_agy H1).

``open_readonly`` is what every reader uses: a query, a status display, the
screens. Nothing is written, and a file at another schema version is read as
it is: migrating is the collector's (``migrations.connect``, reached through
``sync.run_sync`` / ``sync.ensure_schema``), never a reader thread's (review
fable 2026-12-12 #11, docs/ui.md 8.144). Until the server's collector has
brought an older file up to date a reader sees the rows and views it has;
``store.schema_is_current`` says which.
"""
from __future__ import annotations

import os
import pathlib
import sqlite3


def open_readonly(path: str) -> sqlite3.Connection | None:
    """A read-only connection for queries and status displays, or None when
    there is no dart.db yet. Nothing is written: no schema script, no
    migration, no state update, no write lock."""
    if not os.path.exists(path):
        return None
    uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
    except BaseException:
        conn.close()                    # not left open for the garbage collector (gemini.md 2026-12-19)
        raise
    return conn
