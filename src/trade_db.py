"""
trade_db.py – SQLite-backed trading history database.

Replaces the fragmented JSON approach (custom_history.json + trade_overrides.json)
with a single, ACID-compliant SQLite database (portfolio.db).

Schema
------
trades
  id           INTEGER  PRIMARY KEY AUTOINCREMENT
  orig_key     TEXT     UNIQUE  – "Company_BuyDate_Qty" natural key (backwards-compat)
  company      TEXT     NOT NULL
  market       TEXT
  ticker       TEXT
  buy_date     TEXT     NOT NULL  – YYYY-MM-DD
  buy_price    REAL
  qty          REAL
  buy_amount   REAL
  sell_date    TEXT               – YYYY-MM-DD or ''
  sell_price   REAL
  sell_qty     REAL
  sell_amount  REAL
  is_custom    INTEGER  DEFAULT 1 – 1 = manually entered, 0 = imported from XLS
  created_at   TEXT               – ISO-8601 timestamp
  updated_at   TEXT               – ISO-8601 timestamp

asset_records  (the weekly totals typed into Total Assets until 2026-12-02; kept as
                data, no code reads or writes it since 2026-12-18 -- the one-time
                import from trading_record.json, done and recorded in `migrations`,
                went with it)
  date         TEXT     PRIMARY KEY – YYYY-MM-DD (a Friday)
  total        REAL     NOT NULL    – total assets in KRW
  manual       INTEGER  DEFAULT 1   – 1 = typed by the user, 0 = auto-filled from the live total
  created_at / updated_at TEXT

kis_imports  (KIS executed orders already in trades, portfolio/kis_sync.py; 2026-11-18)
  order_key    TEXT     PRIMARY KEY – "YYYY-MM-DD:<KIS order no>"
  qty / amount REAL               – the order's cumulative fill already imported
  imported_at  TEXT

kis_pending  (KIS sells a KIS 조회 skipped for lack of open quantity; 2026-11-20)
  order_key    TEXT     PRIMARY KEY – as in kis_imports
  order_date   TEXT               – YYYY-MM-DD, keeps the next query from starting later
  noted_at     TEXT

cash_flows  (the 입출금 장부 ledger, docs/ui.md 8.39; 2026-12-02)
  id           INTEGER  PRIMARY KEY AUTOINCREMENT
  date         TEXT     NOT NULL  – YYYY-MM-DD
  kind         TEXT     NOT NULL  – one of CASH_FLOW_KINDS
  amount       REAL     NOT NULL  – KRW; > 0 for the money movements (the kind is
                                    the direction), signed for income (a tax < 0)
  name         TEXT               – the stock a dividend came from
  memo         TEXT
  source       TEXT               – "kiwoom" (statement import), "kis_check", "manual"
  ext_key      TEXT     UNIQUE    – an imported row's key, so a re-import adds nothing
  created_at   TEXT

trade_splits  (a lot's split factor as the KIS balance settled it, docs/ui.md 8.58)
  orig_key     TEXT     PRIMARY KEY – the lot (trades.orig_key)
  factor       REAL     NOT NULL    – recorded shares x factor = current shares
  source       TEXT               – "kis"
  checked_at   TEXT

weekly_snapshots  (Total Asset's closed weeks, docs/ui.md 8.59; 2026-12-04)
  week         TEXT     PRIMARY KEY – "2026-W49"
  date, total, principal, withdrawal, securities, stocks, cash, cma, cum_pl, twr
                                   – the weekly row as it was when the week ended
  saved_at     TEXT     NOT NULL
  accrued      REAL               – the deposit interest accrued in the total (NULL before 2026-12-12)

trade_requests  (the web's 거래 추가 requests already saved; 2026-12-17)
  request_id   TEXT     PRIMARY KEY
  orig_key     TEXT     NOT NULL  – the trade that request saved
  created_at   TEXT
  content      TEXT               – what was asked for, as JSON (NULL before 2026-12-22)

ledger_requests  (the web's 입출금 추가 requests already saved; 2026-12-18)
  request_id   TEXT     PRIMARY KEY
  cash_flow_id INTEGER  NOT NULL  – the cash_flows row that request saved (or found by its ext_key)
  content      TEXT     NOT NULL  – the checked row as JSON, to tell a repeat from a different row
  created_at   TEXT

migrations  (one row per completed one-time import)
  name         TEXT     PRIMARY KEY – "asset_records_json" (trading_record.json, 2026-09-19)
  done_at      TEXT

Every function opens its own connection (`_open`) and closes it, so no connection is
shared between threads; the web server calls these from worker threads.
"""

import sqlite3
import json
import math
import logging
import datetime as _dt
from contextlib import contextmanager

from paths import DB_FILE

logger = logging.getLogger(__name__)

# A module-level alias kept as a plain name so tests (TempDBMixin) can swap it
# for a temp file without touching paths.py.
_DB_FILE        = DB_FILE

# Seconds a connection waits for another writer's lock before "database is locked".
_BUSY_TIMEOUT_S = 15


# ── Connection helper ──────────────────────────────────────────────────────────

def _connect() -> sqlite3.Connection:
    """Return a connection with row_factory set. WAL mode is a persistent
    property of the database file, set once by init_db() (review_agy M2).
    A connection lives for one call (`_open`) in the thread that made it, so
    sqlite3's same-thread check stays on."""
    conn = sqlite3.connect(_DB_FILE, timeout=_BUSY_TIMEOUT_S)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def _open():
    """A _connect() connection that is closed when the block ends, error or not
    (code review gemini.md #9: replaces the try/finally close in every function).
    Transactions stay explicit: `with conn:` inside, or conn.commit()."""
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def _immediate(conn: sqlite3.Connection):
    """One write transaction that takes the database's write lock at its start
    (BEGIN IMMEDIATE), so a read-then-write inside it cannot interleave with
    another connection's; committed at the end, rolled back on an error."""
    conn.isolation_level = None          # the BEGIN below is ours, not the module's implicit one
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        # SQLite may already have rolled back (a disk-full or I/O error, for
        # example); a ROLLBACK then would raise and mask the original error.
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# ── Schema initialisation ──────────────────────────────────────────────────────

def init_db() -> None:
    """Create the trades table if it doesn't exist, then run all migrations."""
    with _open() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                orig_key     TEXT    UNIQUE,
                company      TEXT    NOT NULL,
                market       TEXT    DEFAULT '',
                ticker       TEXT    DEFAULT '',
                buy_date     TEXT    NOT NULL,
                buy_price    REAL    DEFAULT 0.0,
                qty          REAL    DEFAULT 0.0,
                buy_amount   REAL    DEFAULT 0.0,
                sell_date    TEXT    DEFAULT '',
                sell_price   REAL    DEFAULT 0.0,
                sell_qty     REAL    DEFAULT 0.0,
                sell_amount  REAL    DEFAULT 0.0,
                is_custom    INTEGER DEFAULT 1,
                created_at   TEXT    DEFAULT (datetime('now','localtime')),
                updated_at   TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_buy_date ON trades(buy_date)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_trades_sell_date ON trades(sell_date)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS asset_records (
                date        TEXT    PRIMARY KEY,
                total       REAL    NOT NULL,
                manual      INTEGER DEFAULT 1,
                created_at  TEXT    DEFAULT (datetime('now','localtime')),
                updated_at  TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        # Completed one-time imports. Without it the JSON migration below
        # could only tell "not migrated yet" from "data in the table", so
        # rows the user deleted came back from the legacy file on the next
        # start (review_codex.md #2).
        conn.execute("""
            CREATE TABLE IF NOT EXISTS migrations (
                name    TEXT PRIMARY KEY,
                done_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        # KIS executed orders already imported (the history tab's KIS 조회,
        # docs/ui.md 8.28): how much of each order is in `trades`, so a re-run
        # only adds what filled since.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS kis_imports (
                order_key   TEXT PRIMARY KEY,
                qty         REAL NOT NULL,
                amount      REAL NOT NULL,
                imported_at TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        # KIS sells an import skipped (not enough open quantity): they stay
        # out of kis_imports, and this keeps the next query from starting
        # after their day (review_codex.md 2026-11-20 #1). A row is removed
        # when its order is imported.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS kis_pending (
                order_key   TEXT PRIMARY KEY,
                order_date  TEXT NOT NULL,
                noted_at    TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        # The cash-flow ledger (docs/ui.md 8.39): money in and out of the
        # securities accounts and the income they earned.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS cash_flows (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                date        TEXT    NOT NULL,
                kind        TEXT    NOT NULL,
                amount      REAL    NOT NULL,
                name        TEXT    DEFAULT '',
                memo        TEXT    DEFAULT '',
                source      TEXT    DEFAULT 'manual',
                ext_key     TEXT    UNIQUE,
                created_at  TEXT    DEFAULT (datetime('now','localtime'))
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_cash_flows_date ON cash_flows(date)")
        # A lot's split factor as the KIS balance settled it (docs/ui.md 8.58,
        # portfolio/split_calc.py): recorded shares x factor = current shares. The
        # trade row itself stays as recorded (8.54); the row is removed when a
        # KIS import rewrites that lot in current shares.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_splits (
                orig_key    TEXT PRIMARY KEY,
                factor      REAL NOT NULL,
                source      TEXT NOT NULL DEFAULT 'kis',
                checked_at  TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        # Total Assets' closed weeks (docs/ui.md 8.59): the weekly row as it
        # was when its week ended, so a later change to the records shows up
        # as a difference instead of rewriting the past silently.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_snapshots (
                week        TEXT PRIMARY KEY,
                date        TEXT NOT NULL,
                total       REAL NOT NULL,
                principal   REAL NOT NULL,
                withdrawal  REAL NOT NULL,
                securities  REAL NOT NULL,
                stocks      REAL NOT NULL,
                cash        REAL NOT NULL,
                cma         REAL NOT NULL,
                cum_pl      REAL NOT NULL,
                twr         REAL NOT NULL,
                saved_at    TEXT NOT NULL,
                accrued     REAL
            )
        """)
        # The web's 거래 추가 requests already saved (code review/codex.md 2026-12-17 P0):
        # a confirmed buy sent again after a lost answer finds its trade here instead
        # of saving a second one. Written with the trade in one transaction.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trade_requests (
                request_id  TEXT PRIMARY KEY,
                orig_key    TEXT NOT NULL,
                created_at  TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        _add_column(conn, "trade_requests", "content", "TEXT")
        # The web's 입출금 추가 requests already saved (2026-12-18, the ledger's
        # counterpart of trade_requests): a row sent again after a lost answer finds
        # its ledger row here. Written with the row in one transaction.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ledger_requests (
                request_id    TEXT PRIMARY KEY,
                cash_flow_id  INTEGER NOT NULL,
                content       TEXT NOT NULL,
                created_at    TEXT DEFAULT (datetime('now','localtime'))
            )
        """)
        # accrued (code review 2026-12-12): the deposit interest in the row's
        # total. NULL in a snapshot saved before the column existed
        # (assets_calc.snapshot_differs handles both).
        _add_column(conn, "weekly_snapshots", "accrued", "REAL")
        conn.commit()


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Add `column` to a table created before it existed; nothing when it is there."""
    if column not in {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


# ── Cash-flow ledger (cash_flows; docs/ui.md 8.39) ───────────────────────────

# Money movements (amount > 0, the kind is the direction) and income (signed).
CASH_FLOW_MOVES = ("deposit", "withdrawal", "to_cma", "from_cma")
CASH_FLOW_INCOME = ("dividend", "interest", "cma_interest", "other")
CASH_FLOW_KINDS = CASH_FLOW_MOVES + CASH_FLOW_INCOME
_CASH_FLOW_FIELDS = ("date", "kind", "amount", "name", "memo", "source", "ext_key")


def _check_cash_flow(row: dict) -> tuple:
    """The row as an INSERT tuple; ValueError for a row the ledger cannot hold."""
    try:
        # Stored as YYYY-MM-DD whatever ISO form came in ("20260105" parses too):
        # the ledger orders and compares dates as text (review 2026-12-02).
        date = _dt.date.fromisoformat(str(row.get("date", ""))).isoformat()
    except ValueError:
        raise ValueError(f"cash flow date must be YYYY-MM-DD: {row.get('date')!r}") from None
    if row.get("kind") not in CASH_FLOW_KINDS:
        raise ValueError(f"unknown cash flow kind: {row.get('kind')!r}")
    try:
        amount = float(row.get("amount", float("nan")))
    except (TypeError, ValueError):
        amount = float("nan")
    if not math.isfinite(amount) or amount == 0:
        raise ValueError(f"cash flow amount must be a non-zero number: {row.get('amount')!r}")
    if row["kind"] in CASH_FLOW_MOVES and amount < 0:
        raise ValueError(f"a {row['kind']} amount is positive (the kind is the direction): {amount}")
    return (date, row["kind"], amount, row.get("name") or "", row.get("memo") or "",
            row.get("source") or "manual", row.get("ext_key") or None)


def load_cash_flows() -> list[dict]:
    """Every ledger row in entry order (date, then id)."""
    with _open() as conn:
        rows = conn.execute(f"SELECT id, {', '.join(_CASH_FLOW_FIELDS)} FROM cash_flows ORDER BY date, id").fetchall()
        return [dict(r) for r in rows]


def add_cash_flows(rows: list[dict]) -> int:
    """Insert `rows` in one transaction; a row whose ext_key is already there
    is skipped. Every row is checked before anything is written. Returns how
    many rows were added."""
    values = [_check_cash_flow(r) for r in rows]
    with _open() as conn:
        with conn:
            before = conn.total_changes
            conn.executemany(
                f"INSERT OR IGNORE INTO cash_flows ({', '.join(_CASH_FLOW_FIELDS)}) VALUES (?, ?, ?, ?, ?, ?, ?)",
                values)
            return conn.total_changes - before


class CashFlowConflict(LookupError):
    """A ledger row is gone or no longer holds what the editor read (another window
    changed it first), or a request id already saved a different row; nothing was
    written."""


def add_cash_flow_once(row: dict, request_id: str) -> tuple[int, bool]:
    """Save one ledger row for the web's 입출금 추가 request `request_id` and remember
    the request, in one transaction (the ledger's add_trade_once: a row sent again
    after a lost answer was saved twice). Returns (cash_flows id, saved now).

    The same request_id with the same row saves nothing and returns the row it
    saved; with a different row it raises CashFlowConflict. Different request ids
    may save equal rows (two real deposits of one amount on one day). A row whose
    ext_key is already in the ledger is not added again: that row's id is returned
    with False. The row is checked like add_cash_flows' (ValueError)."""
    if not request_id:
        raise ValueError("request_id is required")
    values = _check_cash_flow(row)
    content = json.dumps(values, ensure_ascii=False)
    with _open() as conn, _immediate(conn):
        got = conn.execute("SELECT cash_flow_id, content FROM ledger_requests WHERE request_id = ?",
                           (request_id,)).fetchone()
        if got is not None:
            if got["content"] != content:
                raise CashFlowConflict(f"request {request_id!r} already saved a different ledger row")
            return int(got["cash_flow_id"]), False
        cur = conn.execute(
            f"INSERT OR IGNORE INTO cash_flows ({', '.join(_CASH_FLOW_FIELDS)}) VALUES (?, ?, ?, ?, ?, ?, ?)",
            values)
        if cur.rowcount == 1:
            row_id, created = int(cur.lastrowid), True
        else:                                   # its ext_key is in the ledger already
            row_id = int(conn.execute("SELECT id FROM cash_flows WHERE ext_key = ?", (values[-1],)).fetchone()[0])
            created = False
        conn.execute("INSERT INTO ledger_requests (request_id, cash_flow_id, content) VALUES (?, ?, ?)",
                     (request_id, row_id, content))
    return row_id, created


# A row as an editor read it: the editable fields compared, NULL name / memo as "".
_CASH_FLOW_MATCH = ("id = ? AND date = ? AND kind = ? AND amount = ? AND IFNULL(name, '') = ? "
                    "AND IFNULL(memo, '') = ?")


def _expected_values(row_id: int, expected: dict) -> tuple:
    try:
        amount = float(expected.get("amount"))
    except (TypeError, ValueError):
        raise CashFlowConflict(f"cash flow {row_id}: no amount to compare") from None
    return (int(row_id), str(expected.get("date", "")), str(expected.get("kind", "")), amount,
            expected.get("name") or "", expected.get("memo") or "")


def update_cash_flow(row_id: int, row: dict, expected: dict | None = None) -> None:
    """Replace the editable fields of ledger row `row_id` (source and ext_key stay).
    With `expected` (the row as the editor read it: date, kind, amount, name, memo)
    the row is changed only while it still holds those (code review/codex.md
    2026-12-17 P0: two windows on one row put an old amount back). Raises
    CashFlowConflict when the row is gone or was changed meanwhile."""
    date, kind, amount, name, memo, _source, _key = _check_cash_flow(row)
    sql = "UPDATE cash_flows SET date = ?, kind = ?, amount = ?, name = ?, memo = ? WHERE "
    if expected is None:
        sql, args = sql + "id = ?", (int(row_id),)
    else:
        sql, args = sql + _CASH_FLOW_MATCH, _expected_values(row_id, expected)
    with _open() as conn:
        with conn:
            if conn.execute(sql, (date, kind, amount, name, memo, *args)).rowcount != 1:
                raise CashFlowConflict(f"cash flow {row_id} is gone or was changed")


def delete_cash_flows(row_ids, expected: list[dict] | None = None) -> int:
    """Delete ledger rows `row_ids` in one transaction (all or none); returns
    how many were deleted (code review 2026-12-12 P2: one transaction per row
    left part of a selection deleted after a failure). With `expected` (one row
    as the editor read it per id, in the same order) every row must still hold
    what was read, else CashFlowConflict and nothing is deleted (code review/codex.md
    2026-12-17 P0)."""
    ids = [int(i) for i in row_ids]
    if expected is not None and len(expected) != len(ids):
        raise ValueError("one expected row per id")
    with _open() as conn:
        with conn:
            if expected is None:
                before = conn.total_changes
                conn.executemany("DELETE FROM cash_flows WHERE id = ?", [(i,) for i in ids])
                return conn.total_changes - before
            for i, row in zip(ids, expected):
                if conn.execute(f"DELETE FROM cash_flows WHERE {_CASH_FLOW_MATCH}",
                                _expected_values(i, row)).rowcount != 1:
                    raise CashFlowConflict(f"cash flow {i} is gone or was changed")     # rolls the others back
            return len(ids)


# ── CRUD helpers ───────────────────────────────────────────────────────────────

def _row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a sqlite3.Row to a plain dict matching the in-memory record format."""
    d = dict(row)
    # Derived / runtime fields (computed elsewhere, not stored)
    d.setdefault("pl", 0.0)
    d.setdefault("pl_pct", 0.0)
    d.setdefault("days_held", 0)
    d.setdefault("curr_days", 0)
    d.setdefault("curr_price", 0.0)
    d.setdefault("curr_pl", 0.0)
    d.setdefault("curr_pl_pct", 0.0)
    d.setdefault("curr_pct_pl", 0.0)
    d.setdefault("position_w", 0.0)
    d.setdefault("wk1", 0.0)
    d.setdefault("wk2", 0.0)
    d.setdefault("mth1", 0.0)
    return d


def load_all_trades() -> list[dict]:
    """Return all trades sorted by buy_date ascending."""
    with _open() as conn:
        rows = conn.execute(
            "SELECT * FROM trades ORDER BY buy_date ASC, id ASC"
        ).fetchall()
        return [_row_to_dict(r) for r in rows]


_UPSERT_SQL = """
    INSERT INTO trades
        (orig_key, company, market, ticker,
         buy_date, buy_price, qty, buy_amount,
         sell_date, sell_price, sell_qty, sell_amount,
         is_custom, created_at, updated_at)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)
    ON CONFLICT(orig_key) DO UPDATE SET
        company     = excluded.company,
        market      = excluded.market,
        ticker      = excluded.ticker,
        buy_date    = excluded.buy_date,
        buy_price   = excluded.buy_price,
        qty         = excluded.qty,
        buy_amount  = excluded.buy_amount,
        sell_date   = excluded.sell_date,
        sell_price  = excluded.sell_price,
        sell_qty    = excluded.sell_qty,
        sell_amount = excluded.sell_amount,
        updated_at  = excluded.updated_at
"""

# Plain INSERT (no ON CONFLICT) used only for the auto-generated-key path: letting the
# UNIQUE constraint itself reject a collision — instead of pre-checking with a separate
# SELECT — closes the TOCTOU window where two concurrent callers could both see the same
# base_key as free and one silently overwrite the other's row via ON CONFLICT DO UPDATE.
_INSERT_ONLY_SQL = """
    INSERT INTO trades
        (orig_key, company, market, ticker,
         buy_date, buy_price, qty, buy_amount,
         sell_date, sell_price, sell_qty, sell_amount,
         is_custom, created_at, updated_at)
    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)
"""


_MAX_KEY_SUFFIX = 1000


def _insert_with_generated_key(conn, base_key: str, values_tail: tuple) -> str:
    """Atomically claims a free orig_key derived from base_key by retrying the INSERT
    on a UNIQUE-constraint collision, rather than pre-checking with a SELECT.

    Only an orig_key collision is retried: any other IntegrityError (NOT NULL,
    a future CHECK) fails the same way whatever the key, and used to loop here
    forever (review_codex.md #7)."""
    candidate = base_key
    for suffix in range(2, _MAX_KEY_SUFFIX + 2):
        try:
            conn.execute(_INSERT_ONLY_SQL, (candidate, *values_tail))
            return candidate
        except sqlite3.IntegrityError as e:
            if "trades.orig_key" not in str(e):
                raise
            candidate = f"{base_key}_{suffix}"
    raise sqlite3.IntegrityError(f"no free orig_key for {base_key!r} after {_MAX_KEY_SUFFIX} tries")


def _trade_date(record: dict, field: str, required: bool) -> str:
    """`record[field]` as YYYY-MM-DD ("" for an empty optional one); ValueError
    otherwise. The trades are ordered and compared by these as text, like the
    ledger's dates (_check_cash_flow); "2026.01.05" and "2026/01/05" are read too."""
    raw = record.get(field)
    text = "" if raw is None else str(raw).strip()
    if not text:
        if required:
            raise ValueError(f"trade without {field}: {record.get('orig_key')!r}")
        return ""
    try:
        return _dt.date.fromisoformat(text.replace(".", "-").replace("/", "-")).isoformat()
    except ValueError:
        raise ValueError(f"trade {field} must be YYYY-MM-DD: {raw!r}") from None


def _values_tail(record: dict, now: str) -> tuple:
    """The trade columns after orig_key, validated: company and buy_date are
    required (NOT NULL, not empty), the dates are stored as YYYY-MM-DD, and every
    number must be finite -- inf/NaN would poison every P/L sum, and SQLite
    stores NaN as NULL (review_codex.md #6/#7). Raises ValueError."""
    co = record.get("company")
    if co is None or not str(co).strip():
        raise ValueError(f"trade without company: {record.get('orig_key')!r}")
    buy_date = _trade_date(record, "buy_date", required=True)
    sell_date = _trade_date(record, "sell_date", required=False)

    def num(field):
        v = float(record.get(field, 0) or 0)
        if not math.isfinite(v):
            raise ValueError(f"{field} must be a finite number, got {v!r}")
        return v

    return (
        co, record.get("market", ""), record.get("ticker", ""),
        buy_date, num("buy_price"),
        num("qty"), num("buy_amount"),
        sell_date, num("sell_price"),
        num("sell_qty"), num("sell_amount"),
        now, now,
    )


def upsert_trade(record: dict) -> str:
    """Insert or update a trade. Returns the orig_key of the saved record."""
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    values_tail = _values_tail(record, now)
    co, buy_date, qty = values_tail[0], values_tail[3], values_tail[5]

    with _open() as conn:
        key = record.get("orig_key")
        if key:
            # Caller already knows which record it's updating — upsert is correct here,
            # there's no key to generate and thus no collision to race against.
            conn.execute(_UPSERT_SQL, (key, *values_tail))
        else:
            key = _insert_with_generated_key(conn, f"{co}_{buy_date}_{qty}", values_tail)
        conn.commit()
        # Only after the commit: a key left on the record by a failed save is not
        # reserved, so retrying that record could overwrite another trade.
        record["orig_key"] = key
        return key


class TradeRequestConflict(LookupError):
    """A request id already saved a different trade; nothing was written."""


def add_trade_once(record: dict, request_id: str) -> tuple[str, bool]:
    """Save a new trade for the web's 거래 추가 request `request_id` and remember the
    request, in one transaction; a request already saved saves nothing and returns
    its trade's key (code review/codex.md 2026-12-17 P0: a confirmed buy sent again
    after a lost answer was saved twice). Returns (orig_key, saved now).

    The same id with another market, ticker, day, price, quantity or amount raises
    TradeRequestConflict (code review/codex.md 2026-12-22 R05: it was answered as saved). It is
    compared with what was first asked for, not with the trade, which a sale may have changed
    since; the company's name is left out, as it is looked up again each time. A request saved
    before 2026-12-22 kept no content and is answered as before."""
    if not request_id:
        raise ValueError("request_id is required")
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    values_tail = _values_tail(record, now)
    co, buy_date, qty = values_tail[0], values_tail[3], values_tail[5]
    content = json.dumps(values_tail[1:7], ensure_ascii=False)
    # BEGIN IMMEDIATE: the lookup and the INSERTs hold the write lock together, so a
    # second connection with the same request_id waits and then finds this one's row
    # (code review 2026-12-18: a deferred transaction let both pass the SELECT).
    with _open() as conn, _immediate(conn):
        got = conn.execute("SELECT orig_key, content FROM trade_requests WHERE request_id = ?", (request_id,)).fetchone()
        if got is not None:
            if got["content"] is not None and got["content"] != content:
                raise TradeRequestConflict(f"request {request_id!r} already saved a different trade")
            return got["orig_key"], False
        key = _insert_with_generated_key(conn, f"{co}_{buy_date}_{qty}", values_tail)
        conn.execute("INSERT INTO trade_requests (request_id, orig_key, content) VALUES (?, ?, ?)",
                     (request_id, key, content))
    record["orig_key"] = key
    return key, True


def _kis_import_rows(kis_imports: list, now: str) -> list:
    """(order_key, qty, amount, now) rows, every number finite (review_agy M2);
    raises ValueError like _values_tail."""
    rows = []
    for k, q, a in kis_imports:
        q, a = float(q), float(a)
        if not (math.isfinite(q) and math.isfinite(a)):
            raise ValueError(f"kis_imports {k!r}: qty/amount must be finite numbers, got {q!r}/{a!r}")
        rows.append((k, q, a, now))
    return rows


def upsert_trades(records: list[dict], kis_imports: list | None = None,
                  kis_skipped: list | None = None, splits_done: list | None = None) -> list[str]:
    """Insert or update many trades in a single connection/transaction.
    Returns the list of orig_keys that were saved, in input order.
    `kis_imports` ((order_key, qty, amount) rows) are recorded in the same
    transaction (apply_kis_import), and clear those orders' kis_pending rows;
    `kis_skipped` ((order_key, order date) rows) are added to kis_pending;
    `splits_done` (orig_keys of lots now written in current shares) lose
    their trade_splits row in the same transaction (docs/ui.md 8.58).

    Rows with an explicit orig_key are batched through one executemany upsert (no
    collision possible — the caller already identified the row). Rows needing a
    generated key are inserted individually via _insert_with_generated_key so a
    collision retries against the DB itself instead of an in-memory snapshot that
    could go stale against a concurrent writer (see upsert_trade's TOCTOU note).
    """
    if not records and not kis_imports and not kis_skipped and not splits_done:
        return []

    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    import_rows = _kis_import_rows(kis_imports or [], now)
    keys: list[str] = [None] * len(records)
    keyed_rows = []
    unkeyed_indices = []

    for i, record in enumerate(records):
        values_tail = _values_tail(record, now)
        co, buy_date, qty = values_tail[0], values_tail[3], values_tail[5]
        key = record.get("orig_key")
        if key:
            keys[i] = key
            keyed_rows.append((key, *values_tail))
        else:
            unkeyed_indices.append((i, record, co, buy_date, qty, values_tail))

    with _open() as conn:
        # One transaction for the whole batch (the partial-sell split saves its
        # closed sub-lot and the remainder together, review_codex.md #1); the
        # generated keys reach the callers' records only after the commit.
        with conn:
            if keyed_rows:
                conn.executemany(_UPSERT_SQL, keyed_rows)
            for i, _record, co, buy_date, qty, values_tail in unkeyed_indices:
                keys[i] = _insert_with_generated_key(conn, f"{co}_{buy_date}_{qty}", values_tail)
            if import_rows:
                conn.executemany(
                    "INSERT INTO kis_imports (order_key, qty, amount, imported_at) VALUES (?,?,?,?) "
                    "ON CONFLICT(order_key) DO UPDATE SET qty = excluded.qty, amount = excluded.amount, "
                    "imported_at = excluded.imported_at",
                    import_rows)
                conn.executemany("DELETE FROM kis_pending WHERE order_key = ?", [(r[0],) for r in import_rows])
            if kis_skipped:
                conn.executemany(
                    "INSERT OR IGNORE INTO kis_pending (order_key, order_date, noted_at) VALUES (?,?,?)",
                    [(k, d, now) for k, d in kis_skipped])
            if splits_done:
                conn.executemany("DELETE FROM trade_splits WHERE orig_key = ?", [(k,) for k in splits_done])
        for i, record, *_ in unkeyed_indices:
            record["orig_key"] = keys[i]
        return keys


def apply_kis_import(records: list[dict], kis_imports: list, skipped: list | None = None) -> list[str]:
    """Save an import plan (portfolio/kis_sync.py): the trades, the imported-order
    marks and the skipped sells (ImportPlan.skipped) together, so a failure
    leaves none of them. The plan works in current shares (docs/ui.md 8.58):
    a lot that carried a split factor is written in them, so its factor goes.
    A factor of 1 stays: the lot's shares are the recorded ones either way,
    and the row is the KIS balance's word that there was no split, which
    keeps the price test from guessing one later (code review 2026-12-12 P2)."""
    done = [r["orig_key"] for r in records
            if r.get("orig_key") and "split" in r and float(r["split"] or 1.0) != 1.0]
    return upsert_trades(records, kis_imports, skipped, done)


_SNAPSHOT_FIELDS = ("week", "date", "total", "principal", "withdrawal", "securities", "stocks", "cash", "cma",
                    "cum_pl", "twr", "accrued")


def load_weekly_snapshots() -> dict[str, dict]:
    """week ("2026-W49") -> the saved snapshot of that closed week (docs/ui.md 8.59);
    "accrued" is None in one saved before that column existed."""
    with _open() as conn:
        return {r["week"]: dict(r) for r in conn.execute(
            f"SELECT {', '.join(_SNAPSHOT_FIELDS)}, saved_at FROM weekly_snapshots")}


def save_weekly_snapshots(rows: list[dict]) -> str:
    """Save (insert or replace) snapshots in one transaction; returns their saved_at.
    A row without "accrued" is saved with NULL there."""
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if not rows:
        return now
    cols = (*_SNAPSHOT_FIELDS, "saved_at")
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
    with _open() as conn:
        with conn:
            conn.executemany(
                f"INSERT INTO weekly_snapshots ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
                f"ON CONFLICT(week) DO UPDATE SET {updates}",
                [tuple(r.get(c) if c == "accrued" else r[c] for c in _SNAPSHOT_FIELDS) + (now,) for r in rows])
    return now


def fill_snapshot_accrued(accrued: dict[str, float]) -> None:
    """Give the snapshots saved before the `accrued` column their figure
    (week -> accrued); one that has a figure keeps it, and saved_at stays."""
    if not accrued:
        return
    with _open() as conn:
        with conn:
            conn.executemany("UPDATE weekly_snapshots SET accrued = ? WHERE week = ? AND accrued IS NULL",
                             [(float(v), week) for week, v in accrued.items()])


def load_split_factors() -> dict[str, float]:
    """orig_key -> split factor the KIS balance settled (docs/ui.md 8.58)."""
    with _open() as conn:
        return {r["orig_key"]: float(r["factor"]) for r in conn.execute("SELECT orig_key, factor FROM trade_splits")}


def save_split_factors(factors: dict[str, float], source: str = "kis") -> None:
    """Save (insert or replace) the split factor of each orig_key."""
    if not factors:
        return
    now = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _open() as conn:
        with conn:
            conn.executemany(
                "INSERT INTO trade_splits (orig_key, factor, source, checked_at) VALUES (?,?,?,?) "
                "ON CONFLICT(orig_key) DO UPDATE SET factor = excluded.factor, source = excluded.source, "
                "checked_at = excluded.checked_at",
                [(k, float(f), source, now) for k, f in factors.items()])


def load_kis_imports() -> dict:
    """order_key -> (qty, amount) of every KIS order already imported."""
    with _open() as conn:
        return {r["order_key"]: (r["qty"], r["amount"])
                for r in conn.execute("SELECT order_key, qty, amount FROM kis_imports")}


def last_kis_import_date() -> str | None:
    """The latest order date (YYYY-MM-DD) among the imported KIS orders, or None."""
    with _open() as conn:
        row = conn.execute("SELECT MAX(substr(order_key, 1, 10)) AS d FROM kis_imports").fetchone()
        return row["d"] if row and row["d"] else None


def earliest_kis_pending_date() -> str | None:
    """The earliest order date (YYYY-MM-DD) of a skipped KIS sell still waiting
    to be imported (kis_pending), or None."""
    with _open() as conn:
        row = conn.execute("SELECT MIN(order_date) AS d FROM kis_pending").fetchone()
        return row["d"] if row and row["d"] else None


def backup_to(dest_path: str) -> None:
    """Write a consistent copy of portfolio.db to dest_path with SQLite's
    online backup API. Unlike a file copy after checkpoint_wal(), this
    includes every committed WAL frame and takes the locks itself, so it is
    safe while the server is running (services/backup.py run_backup, the
    server's daily backup).

    Copies in 100-page chunks with a short sleep between them (rather than
    the whole DB in one shot) so a concurrent write from a server worker
    thread gets a chance to run between chunks instead of hitting "database is
    locked" (review_agy.md #6)."""
    src = _connect()
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst, pages=100, sleep=0.01)
        finally:
            dst.close()
    finally:
        src.close()


def db_path() -> str:
    """Return the absolute path to the database file."""
    return _DB_FILE
