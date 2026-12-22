"""The pilot's temporary database of titles (docs/news_llm_plan.md 9, stage 0).

Not the app's `news.db` (stage 3): one file in the pilot's own folder, deleted with it. A stock's window
is fixed when it is first added, so every model and every evaluation reads the same titles.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime

import paths
from data.news.kis_titles import KST, Progress, Title

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stock (
  code TEXT PRIMARY KEY, name TEXT NOT NULL, longer_names TEXT NOT NULL,
  start_at TEXT NOT NULL, end_at TEXT NOT NULL, cursor TEXT NOT NULL, status TEXT NOT NULL,
  calls INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0,
  gaps TEXT NOT NULL DEFAULT '[]', error TEXT NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS title (
  source TEXT NOT NULL, id TEXT NOT NULL, published_at TEXT NOT NULL, collected_at TEXT NOT NULL,
  outlet TEXT NOT NULL, title TEXT NOT NULL, codes TEXT NOT NULL, PRIMARY KEY (source, id));
CREATE TABLE IF NOT EXISTS stock_title (
  code TEXT NOT NULL, source TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (code, source, id));
"""


def _utc(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def _kst(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(KST)


@dataclass
class StockRow:
    code: str
    name: str
    longer_names: list           # listed companies whose name contains this one's (LG -> LG전자)
    start: datetime
    end: datetime
    progress: Progress


class PilotStore:
    def __init__(self, path: str):
        folder = os.path.dirname(os.path.abspath(path))
        if paths.POSIX_PRIVATE:
            os.makedirs(folder, mode=paths.PRIVATE_DIR_MODE, exist_ok=True)
        else:
            os.makedirs(folder, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def add_stock(self, code: str, name: str, longer_names, start: datetime, end: datetime) -> None:
        """Adds `code` with its window; a stock already there keeps the window it has."""
        with self.conn:
            self.conn.execute("INSERT OR IGNORE INTO stock(code, name, longer_names, start_at, end_at, cursor, status) "
                              "VALUES (?, ?, ?, ?, ?, ?, 'partial')",
                              (code, name, json.dumps(list(longer_names), ensure_ascii=False),
                               _utc(start), _utc(end), _utc(end)))

    def stocks(self) -> list:
        out = []
        for r in self.conn.execute("SELECT * FROM stock ORDER BY rowid"):
            progress = Progress(_kst(r["cursor"]), r["status"], r["calls"], r["dropped"], json.loads(r["gaps"]),
                                r["error"])
            out.append(StockRow(r["code"], r["name"], json.loads(r["longer_names"]), _kst(r["start_at"]),
                                _kst(r["end_at"]), progress))
        return out

    def save_page(self, code: str, titles, progress: Progress) -> None:
        """The page's titles and the place to go on from, in one transaction."""
        now = _utc(datetime.now(UTC))
        with self.conn:
            self.conn.executemany("INSERT OR IGNORE INTO title VALUES (?, ?, ?, ?, ?, ?, ?)",
                                  [(t.source, t.id, _utc(t.at), now, t.outlet, t.title,
                                    json.dumps(list(t.codes))) for t in titles])
            self.conn.executemany("INSERT OR IGNORE INTO stock_title VALUES (?, ?, ?)",
                                  [(code, t.source, t.id) for t in titles])
            self.conn.execute("UPDATE stock SET cursor = ?, status = ?, calls = ?, dropped = ?, gaps = ?, error = ? "
                              "WHERE code = ?", (_utc(progress.cursor), progress.status, progress.calls,
                                                 progress.dropped, json.dumps(progress.gaps), progress.error, code))

    def titles(self, code: str) -> list:
        """The stock's titles, oldest first."""
        rows = self.conn.execute("SELECT t.* FROM title t JOIN stock_title s ON s.source = t.source AND s.id = t.id "
                                 "WHERE s.code = ? ORDER BY t.published_at, t.source, t.id", (code,))
        return [Title(r["source"], r["id"], _kst(r["published_at"]), r["outlet"], r["title"],
                      tuple(json.loads(r["codes"]))) for r in rows]
