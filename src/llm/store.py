"""llm.db: every reading of the local LLM (docs/dart_llm_plan.md 4).

One row per (task, task_version, model, input_hash): the same input to the same task version and model
is never asked again -- `extract` returns the stored answer. A row whose call failed (`outcome` 'error':
no answer, a timeout, an input that did not fit) is asked again the next time; an answer that was not
valid JSON is kept ('invalid'), since the same input gives the same answer at temperature 0. 'rejected'
is set by the caller when the code's check refused an answer (`set_outcome`).

A database of its own, apart from dart.db, so an LLM run never contends for the collector's lock.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import sqlite3
from dataclasses import dataclass

import paths

from llm.client import LlmContextExceeded, LlmError, LlmInvalid

OUTCOMES = ("ok", "rejected", "invalid", "error")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_extract (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task TEXT NOT NULL,
  task_version INTEGER NOT NULL,
  model TEXT NOT NULL,
  input_hash TEXT NOT NULL,
  rcept_no TEXT,
  corp_code TEXT,
  fiscal_year INTEGER,
  fiscal_q INTEGER,
  request_tokens INTEGER,
  response_tokens INTEGER,
  seconds REAL,
  output_json TEXT,
  outcome TEXT NOT NULL CHECK (outcome IN ('ok', 'rejected', 'invalid', 'error')),
  created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_llm_extract_key ON llm_extract(task, task_version, model, input_hash);
CREATE INDEX IF NOT EXISTS ix_llm_extract_rcept ON llm_extract(rcept_no);
"""


def input_hash(payload) -> str:
    """SHA-256 of `payload` as canonical JSON (sorted keys, no spaces): the messages and the schema."""
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class Extract:
    id: int
    outcome: str                   # ok / rejected / invalid / error
    data: dict | None              # the answer (None unless it was valid JSON fitting the schema)
    request_tokens: int | None
    response_tokens: int | None
    seconds: float | None
    cached: bool                   # read from llm.db, no call made
    error: str = ""


class LlmStore:
    def __init__(self, path: str):
        folder = os.path.dirname(os.path.abspath(path))
        if paths.POSIX_PRIVATE:
            os.makedirs(folder, mode=paths.PRIVATE_DIR_MODE, exist_ok=True)     # the data folder's 0700 rule
        else:
            os.makedirs(folder, exist_ok=True)
        self.conn = sqlite3.connect(path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    def get(self, task: str, version: int, model: str, key: str):
        """The stored row of that key, None when there is none or its call failed ('error')."""
        row = self.conn.execute("SELECT * FROM llm_extract WHERE task = ? AND task_version = ? AND model = ? "
                                "AND input_hash = ?", (task, version, model, key)).fetchone()
        return None if row is None or row["outcome"] == "error" else row

    def put(self, task: str, version: int, model: str, key: str, outcome: str, output: dict | None = None,
            meta: dict | None = None, request_tokens=None, response_tokens=None, seconds=None) -> int:
        """Stores a reading (replacing a failed one of the same key); its id."""
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        meta = meta or {}
        now = _dt.datetime.now().isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute(
                "INSERT INTO llm_extract(task, task_version, model, input_hash, rcept_no, corp_code, fiscal_year, "
                "fiscal_q, request_tokens, response_tokens, seconds, output_json, outcome, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(task, task_version, model, input_hash) DO UPDATE SET request_tokens = excluded.request_tokens, "
                "response_tokens = excluded.response_tokens, seconds = excluded.seconds, "
                "output_json = excluded.output_json, outcome = excluded.outcome, created_at = excluded.created_at, "
                "rcept_no = excluded.rcept_no, corp_code = excluded.corp_code, fiscal_year = excluded.fiscal_year, "
                "fiscal_q = excluded.fiscal_q",
                (task, version, model, key, meta.get("rcept_no"), meta.get("corp_code"), meta.get("fiscal_year"),
                 meta.get("fiscal_q"), request_tokens, response_tokens, seconds,
                 None if output is None else json.dumps(output, ensure_ascii=False), outcome, now))
        return self.conn.execute("SELECT id FROM llm_extract WHERE task = ? AND task_version = ? AND model = ? "
                                 "AND input_hash = ?", (task, version, model, key)).fetchone()[0]

    def set_outcome(self, row_id: int, outcome: str) -> None:
        """The code's verdict on a stored answer: 'rejected' when its check refused it, 'ok' when not."""
        if outcome not in ("ok", "rejected"):
            raise ValueError(f"only ok / rejected are set after the call, not {outcome!r}")
        with self.conn:
            self.conn.execute("UPDATE llm_extract SET outcome = ? WHERE id = ? AND outcome IN ('ok', 'rejected')",
                              (outcome, row_id))


def _extract_of(row, cached: bool) -> Extract:
    data = json.loads(row["output_json"]) if row["output_json"] and row["outcome"] in ("ok", "rejected") else None
    return Extract(row["id"], row["outcome"], data, row["request_tokens"], row["response_tokens"], row["seconds"],
                   cached)


def extract(store: LlmStore, client, task, messages: list[dict], meta: dict | None = None) -> Extract:
    """`task`'s answer to `messages` (`task`: a module or object with TASK, TASK_VERSION and SCHEMA):
    the stored one when this input was answered before by this task version and model, else a call.
    Never raises for the model's failures: they come back as outcome 'invalid' / 'error'."""
    request = {"messages": messages, "schema": task.SCHEMA}
    think = getattr(getattr(client, "settings", None), "think", None)
    if think is not None:
        request["think"] = think          # another way of answering: not the same input
    key = input_hash(request)
    row = store.get(task.TASK, task.TASK_VERSION, client.model, key)
    if row is not None:
        return _extract_of(row, cached=True)
    try:
        reply = client.chat(messages, task.SCHEMA)
    except LlmInvalid as e:
        rid = store.put(task.TASK, task.TASK_VERSION, client.model, key, "invalid", {"raw": e.raw or ""}, meta,
                        e.prompt_tokens, e.response_tokens, e.seconds)
        return Extract(rid, "invalid", None, e.prompt_tokens, e.response_tokens, e.seconds, False, str(e))
    except LlmError as e:
        kind = "context" if isinstance(e, LlmContextExceeded) else "unavailable"
        rid = store.put(task.TASK, task.TASK_VERSION, client.model, key, "error", {"error": kind, "message": str(e)},
                        meta, e.prompt_tokens, e.response_tokens, e.seconds)
        return Extract(rid, "error", None, e.prompt_tokens, e.response_tokens, e.seconds, False, str(e))
    rid = store.put(task.TASK, task.TASK_VERSION, client.model, key, "ok", reply.data, meta,
                    reply.prompt_tokens, reply.response_tokens, reply.seconds)
    return Extract(rid, "ok", reply.data, reply.prompt_tokens, reply.response_tokens, reply.seconds, False)
