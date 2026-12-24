"""news.db: the titles collected every night (docs/news_llm_plan.md 4.2, 10 step 3).

A stock's collection is a row of *spans*: each night adds one from a day before the last one's end (the
first: from the window's start) to that night's mark, walked back by `kis_titles.collect`. A span not
finished keeps its cursor and is gone on with later, so new titles never wait for an old backlog and a
span is complete only when the walk reached its start.

A page's titles and its span's cursor are saved in one transaction; a title seen again is one row, and
one whose wording changed keeps the old wording in `title_version`. Data, not a cache; kept six months.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import paths
from data.news.kis_titles import KST, Progress, Title

OVERLAP = timedelta(days=1)
# partial: more to get; complete: reached its start; provider_end: KIS has nothing older.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS title (
  source TEXT NOT NULL, id TEXT NOT NULL, received_at TEXT NOT NULL, published_at TEXT NOT NULL,
  collected_at TEXT NOT NULL, outlet TEXT NOT NULL, title TEXT NOT NULL, codes TEXT NOT NULL,
  PRIMARY KEY (source, id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_title_received ON title(received_at);
CREATE TABLE IF NOT EXISTS title_version (
  source TEXT NOT NULL, id TEXT NOT NULL, title TEXT NOT NULL, published_at TEXT NOT NULL,
  replaced_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS stock_title (
  code TEXT NOT NULL, source TEXT NOT NULL, id TEXT NOT NULL, PRIMARY KEY (code, source, id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_stock_title_id ON stock_title(source, id);
CREATE TABLE IF NOT EXISTS title_label (
  code TEXT NOT NULL, source TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, model TEXT NOT NULL,
  label TEXT NOT NULL, PRIMARY KEY (code, source, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS week_story (
  code TEXT NOT NULL, week TEXT NOT NULL, version INTEGER NOT NULL, model TEXT NOT NULL,
  stories TEXT NOT NULL, PRIMARY KEY (code, week)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS span (
  code TEXT NOT NULL, end_at TEXT NOT NULL, start_at TEXT NOT NULL, cursor TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('partial', 'complete', 'provider_end')),
  calls INTEGER NOT NULL DEFAULT 0, dropped INTEGER NOT NULL DEFAULT 0, gaps TEXT NOT NULL DEFAULT '[]',
  error TEXT NOT NULL DEFAULT '', PRIMARY KEY (code, end_at)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS run (
  id INTEGER PRIMARY KEY AUTOINCREMENT, mark TEXT NOT NULL, started_at TEXT NOT NULL, ended_at TEXT,
  status TEXT NOT NULL, stocks INTEGER NOT NULL DEFAULT 0, calls INTEGER NOT NULL DEFAULT 0,
  new_titles INTEGER NOT NULL DEFAULT 0, waiting INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
"""


def utc(at: datetime) -> str:
    return at.astimezone(UTC).isoformat(timespec="seconds")


def kst(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(KST)


@dataclass
class Span:
    code: str
    start: datetime
    end: datetime
    progress: Progress


def _span(row) -> Span:
    return Span(row["code"], kst(row["start_at"]), kst(row["end_at"]),
                Progress(kst(row["cursor"]), row["status"], row["calls"], row["dropped"], json.loads(row["gaps"]),
                         row["error"]))


def _titles(conn, code: str, start: datetime) -> list:
    rows = conn.execute("SELECT t.* FROM stock_title s JOIN title t ON t.source = s.source AND t.id = s.id "
                        "WHERE s.code = ? AND t.received_at >= ? ORDER BY t.received_at, t.source, t.id",
                        (code, utc(start)))
    return [Title(r["source"], r["id"], kst(r["published_at"]), r["outlet"], r["title"],
                  tuple(json.loads(r["codes"]))) for r in rows]


def read_stock(code: str, start: datetime) -> tuple:
    """(titles received from `start` on, spans ending after it) of one stock, for a screen: news.db is
    opened read-only and never made. Raises sqlite3.Error when it cannot be read."""
    if not os.path.exists(paths.NEWS_DB_FILE):
        return [], []
    conn = sqlite3.connect(Path(paths.NEWS_DB_FILE).as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("BEGIN")                     # both reads see one state: a collection may be under way
        spans = [_span(r) for r in conn.execute("SELECT * FROM span WHERE code = ? AND end_at >= ? ORDER BY end_at",
                                                (code, utc(start)))]
        return _titles(conn, code, start), spans
    finally:
        conn.close()


def read_labels(code: str, version: int, model: str) -> dict:
    """{title id: label} of one stock by the local LLM `model` (llm/news_labels.py), read-only; {} without
    any, and for a news.db from before the labels. Another model's labels, left while a new one is still
    reading the titles, are none (code review/codex.md 2026-12-22 R13)."""
    if not os.path.exists(paths.NEWS_DB_FILE):
        return {}
    conn = sqlite3.connect(Path(paths.NEWS_DB_FILE).as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'title_label'").fetchone():
            return {}
        return dict(conn.execute("SELECT id, label FROM title_label WHERE code = ? AND version = ? AND model = ?",
                                 (code, version, model)))
    finally:
        conn.close()


def read_stories(code: str, version: int, model: str) -> dict:
    """{title id: (the wording the model read, its story)} of one stock (llm/news_stories.py), read-only;
    {} without any, and for a news.db from before them."""
    if not os.path.exists(paths.NEWS_DB_FILE):
        return {}
    conn = sqlite3.connect(Path(paths.NEWS_DB_FILE).as_uri() + "?mode=ro", uri=True, timeout=5)
    try:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'week_story'").fetchone():
            return {}
        out = {}
        for week, text in conn.execute("SELECT week, stories FROM week_story WHERE code = ? AND version = ? AND model = ?",
                                       (code, version, model)):
            for n, story in enumerate(json.loads(text)):
                out.update({id_: (title, (week, n)) for group in story for id_, title in group})
        return out
    finally:
        conn.close()


class NewsStore:
    def __init__(self, path: str | None = None):
        path = path or paths.NEWS_DB_FILE
        folder = os.path.dirname(os.path.abspath(path))
        if paths.POSIX_PRIVATE:
            os.makedirs(folder, mode=paths.PRIVATE_DIR_MODE, exist_ok=True)
        else:
            os.makedirs(folder, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # ---- spans -------------------------------------------------------------------------------

    def open_span(self, code: str, window_start: datetime, mark: datetime) -> Span:
        """The span of `code` ending at `mark`: the one there is, else a new one from a day before the
        newest span's end, never before `window_start`."""
        row = self.conn.execute("SELECT * FROM span WHERE code = ? AND end_at = ?", (code, utc(mark))).fetchone()
        if row is None:
            last = self.conn.execute("SELECT MAX(end_at) FROM span WHERE code = ? AND end_at < ?",
                                     (code, utc(mark))).fetchone()[0]
            start = window_start if last is None else max(window_start, kst(last) - OVERLAP)
            with self.conn:
                self.conn.execute("INSERT INTO span(code, end_at, start_at, cursor, status) "
                                  "VALUES (?, ?, ?, ?, 'partial')", (code, utc(mark), utc(start), utc(mark)))
            row = self.conn.execute("SELECT * FROM span WHERE code = ? AND end_at = ?", (code, utc(mark))).fetchone()
        return _span(row)

    def clip(self, window_start: datetime) -> None:
        """Unfinished spans need nothing older than the window: their start moves up to it, and one
        already walked back past it is complete."""
        start = utc(window_start)
        with self.conn:
            self.conn.execute("UPDATE span SET start_at = ? WHERE status = 'partial' AND start_at < ?", (start, start))
            self.conn.execute("UPDATE span SET status = 'complete', error = '' WHERE status = 'partial' AND cursor < start_at")

    def unfinished(self) -> list:
        """The partial spans, the newest first."""
        return [_span(r) for r in self.conn.execute("SELECT * FROM span WHERE status = 'partial' "
                                                    "ORDER BY end_at DESC, code")]

    def spans(self, code: str) -> list:
        return [_span(r) for r in self.conn.execute("SELECT * FROM span WHERE code = ? ORDER BY end_at", (code,))]

    def save_page(self, span: Span, titles, progress: Progress) -> int:
        """The page's titles and the span's place, in one transaction; how many titles were new."""
        now, new = utc(datetime.now(UTC)), 0
        with self.conn:
            for t in titles:
                old = self.conn.execute("SELECT title, published_at FROM title WHERE source = ? AND id = ?",
                                        (t.source, t.id)).fetchone()
                if old is None:
                    new += 1
                    self.conn.execute("INSERT INTO title VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                      (t.source, t.id, utc(t.received), utc(t.at), now, t.outlet, t.title,
                                       json.dumps(list(t.codes))))
                elif old["title"] != t.title:
                    self.conn.execute("INSERT INTO title_version VALUES (?, ?, ?, ?, ?)",
                                      (t.source, t.id, old["title"], old["published_at"], now))
                    self.conn.execute("UPDATE title SET title = ?, published_at = ? WHERE source = ? AND id = ?",
                                      (t.title, utc(t.at), t.source, t.id))
                    self.conn.execute("DELETE FROM title_label WHERE source = ? AND id = ?", (t.source, t.id))
                self.conn.execute("INSERT OR IGNORE INTO stock_title VALUES (?, ?, ?)", (span.code, t.source, t.id))
            self._save_progress(span, progress)
        return new

    def save_progress(self, span: Span, progress: Progress) -> None:
        with self.conn:
            self._save_progress(span, progress)

    def _save_progress(self, span: Span, p: Progress) -> None:
        self.conn.execute("UPDATE span SET cursor = ?, status = ?, calls = ?, dropped = ?, gaps = ?, error = ? "
                          "WHERE code = ? AND end_at = ?",
                          (utc(p.cursor), p.status, p.calls, p.dropped, json.dumps(p.gaps), p.error, span.code,
                           utc(span.end)))

    # ---- reading, keeping --------------------------------------------------------------------

    def titles(self, code: str, start: datetime) -> list:
        """The stock's titles received from `start` on, oldest first."""
        return _titles(self.conn, code, start)

    def titles_by_id(self, code: str, ids) -> dict:
        """{id: Title} of those of the stock's titles still kept, however old."""
        ids = set(ids)
        return {t.id: t for t in _titles(self.conn, code, datetime.min.replace(tzinfo=UTC)) if t.id in ids}

    def codes(self) -> list:
        """The stocks with titles."""
        return [r[0] for r in self.conn.execute("SELECT DISTINCT code FROM stock_title ORDER BY code")]

    def labelled(self, code: str, version: int, model: str) -> set:
        """(source, id) of the stock's titles this version and model have labelled."""
        return {tuple(r) for r in self.conn.execute("SELECT source, id FROM title_label WHERE code = ? AND version = ? "
                                                    "AND model = ?", (code, version, model))}

    def save_labels(self, rows, version: int, model: str) -> set:
        """`rows`: (code, source, id, title, label), `title` being the wording that was labelled. A newer
        version or another model writes over the old one. The (code, source, id) saved: a title reworded or
        forgotten while the model was reading it is left out (code review/codex.md 2026-12-22 R12)."""
        saved = set()
        with self.conn:
            for code, source, id_, title, label in rows:
                if self.conn.execute("INSERT OR REPLACE INTO title_label(code, source, id, label, version, model) "
                                     "SELECT ?, source, id, ?, ?, ? FROM title WHERE source = ? AND id = ? AND title = ?",
                                     (code, label, version, model, source, id_, title)).rowcount:
                    saved.add((code, source, id_))
        return saved

    def stories(self, code: str, version: int, model: str) -> dict:
        """{week: its stories, each a list of groups of [title id, title], the title the model read
        first} by this version and model."""
        return {r[0]: json.loads(r[1]) for r in self.conn.execute(
            "SELECT week, stories FROM week_story WHERE code = ? AND version = ? AND model = ?", (code, version, model))}

    def save_stories(self, code: str, week: str, stories: list, version: int, model: str) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO week_story(code, week, version, model, stories) VALUES (?, ?, ?, ?, ?)",
                              (code, week, version, model, json.dumps(stories, ensure_ascii=False)))

    def purge(self, before: datetime) -> int:
        """Forgets everything received (spans: ended) before `before`; how many titles went."""
        cut = utc(before)
        with self.conn:
            n = self.conn.execute("DELETE FROM title WHERE received_at < ?", (cut,)).rowcount
            for table in ("stock_title", "title_version", "title_label"):
                self.conn.execute(f"DELETE FROM {table} WHERE NOT EXISTS (SELECT 1 FROM title t "
                                  f"WHERE t.source = {table}.source AND t.id = {table}.id)")
            # A week is forgotten with its last day: its rows hold titles too.
            self.conn.execute("DELETE FROM week_story WHERE week <= ?",
                              ((before.astimezone(KST).date() - timedelta(days=7)).isoformat(),))
            self.conn.execute("DELETE FROM span WHERE end_at < ?", (cut,))
            self.conn.execute("DELETE FROM run WHERE started_at < ?", (cut,))
        return n

    # ---- runs --------------------------------------------------------------------------------

    def start_run(self, mark: datetime) -> int:
        with self.conn:
            return self.conn.execute("INSERT INTO run(mark, started_at, status) VALUES (?, ?, 'running')",
                                     (utc(mark), utc(datetime.now(UTC)))).lastrowid

    def end_run(self, run_id: int, status: str, stocks: int, calls: int, new: int, waiting: int, error: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE run SET ended_at = ?, status = ?, stocks = ?, calls = ?, new_titles = ?, "
                              "waiting = ?, error = ? WHERE id = ?",
                              (utc(datetime.now(UTC)), status, stocks, calls, new, waiting, error, run_id))

    def last_run(self) -> dict | None:
        row = self.conn.execute("SELECT * FROM run ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else dict(row)

    # ---- the pilot's titles --------------------------------------------------------------------

    def import_pilot(self, path: str) -> tuple:
        """(stocks, titles) taken from the pilot's titles.db: its titles, and each stock's walk as a
        span to go on with. A stock that already has a span here is left as it is."""
        from data.news.pilot_store import PilotStore
        if not os.path.isfile(path):
            raise FileNotFoundError(path)
        pilot = PilotStore(path)
        stocks = titles = 0
        try:
            for s in pilot.stocks():
                if not s.progress.calls or self.spans(s.code):
                    continue
                span = self.open_span(s.code, s.start, s.end)
                titles += self.save_page(span, pilot.titles(s.code), s.progress)
                stocks += 1
        finally:
            pilot.close()
        return stocks, titles
