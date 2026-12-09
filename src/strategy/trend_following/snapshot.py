"""strategy/trend_following/snapshot.py — Save / restore a loaded Dataset so
Validation can rerun the backtest on byte-identical data (NEX-12; checklist
A-C, G).

A snapshot is a folder under ``cache/snapshots/`` (gitignored):
  manifest.json       tickers, period, rows per source, SHA-256, universe method
  series.parquet      Date, index_close, rf_annual, rf_period
  <array>.parquet     one date x ticker float64 table per price / flow array

The SHA-256 in the manifest is computed from the *array contents* (a canonical
header plus little-endian float64 bytes), not from the parquet files, so it is
independent of the parquet encoder and any changed cell changes it.
``load_snapshot`` recomputes it and refuses to return a mismatching Dataset.

A published snapshot is immutable (review_codex.md 2026-11-18 #1): the name
identifies a research input, so ``save_snapshot`` writes into a temporary
sibling folder, reads it back and checks the hash, and only then renames it to
the target -- and refuses a target that already exists
(SnapshotExistsError). Saving over an old snapshot used to overwrite its
arrays one by one, so a failure part way left the old manifest next to new
arrays with the old data gone.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from datetime import date, datetime
from pathlib import Path

import numpy as np
import polars as pl

from paths import CACHE_DIR
from strategy.common.prices import fix_halt_bars
from strategy.trend_following.config import DEV_END, SPEC_VERSION, US_MARKETS
from strategy.trend_following.dataset import Dataset, PriceBook, check_dev_window, record_holdout_open

SNAPSHOT_FORMAT = 1
SNAPSHOT_ROOT = Path(CACHE_DIR) / "snapshots"
_PRICE_FIELDS = ("open", "high", "low", "close", "volume")


class SnapshotIntegrityError(RuntimeError):
    """The arrays read back from a snapshot do not match the manifest hash."""


class SnapshotExistsError(FileExistsError):
    """A snapshot (or something else) already sits at the target path; snapshots
    are never overwritten -- pick another name or delete the old one."""


def check_snapshot_target_free(path) -> None:
    """Raise SnapshotExistsError when `path` exists (call it before fetching data)."""
    if os.path.lexists(path):
        raise SnapshotExistsError(f"snapshot already exists: {path} (snapshots are not overwritten; "
                                  "choose another name or delete it first)")


def _arrays(ds: Dataset) -> dict[str, np.ndarray]:
    """Every 2-D array of the dataset in a fixed order, keyed by file stem."""
    out: dict[str, np.ndarray] = {f"stocks_{f}": getattr(ds.stocks, f) for f in _PRICE_FIELDS}
    if ds.flow_fi is not None:
        out["flow_fi"] = ds.flow_fi
        out["flow_retail"] = ds.flow_retail
    if ds.bm is not None:
        for f in _PRICE_FIELDS:
            out[f"bm_{f}"] = getattr(ds.bm, f)
    return out


def _header(ds: Dataset) -> dict:
    return {
        "format": SNAPSHOT_FORMAT,
        "dates": [d.isoformat() for d in ds.dates],
        "tickers": list(ds.stocks.tickers),
        "markets": {t: ds.stocks.markets.get(t, "") for t in ds.stocks.tickers},
        "names": {t: ds.stocks.names.get(t, "") for t in ds.stocks.tickers},
        "start_idx": int(ds.start_idx),
        "bm_ticker": ds.bm.tickers[0] if ds.bm is not None else "",
        "bm_is_total_return": bool(ds.bm_is_total_return),
        "rf_source": ds.rf_source,
        "has_flows": ds.flow_fi is not None,
        "universe": str(ds.info.get("universe", "")),
    }


def _canonical(a: np.ndarray) -> bytes:
    arr = np.ascontiguousarray(np.asarray(a, dtype="<f8"))
    return np.where(np.isnan(arr), np.nan, arr).tobytes()      # one NaN bit pattern


def dataset_sha256(ds: Dataset) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(_header(ds), sort_keys=True, ensure_ascii=False).encode("utf-8"))
    for name, a in _arrays(ds).items():
        h.update(name.encode("utf-8"))
        h.update(str(np.shape(a)).encode("ascii"))
        h.update(_canonical(a))
    for name, a in (("index_close", ds.index_close), ("rf_annual", ds.rf_annual), ("rf_period", ds.rf_period)):
        h.update(name.encode("utf-8"))
        h.update(_canonical(a))
    return h.hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _rows_per_source(ds: Dataset) -> dict:
    rows = {
        "calendar_days": int(ds.stocks.T),
        "index_closes": int(np.isfinite(ds.index_close).sum()),
        "stock_close_bars": int(np.isfinite(ds.stocks.close).sum()),
        "stock_tickers": int(ds.stocks.N),
        "rf_rows": int(np.isfinite(ds.rf_annual).sum()),
        "flow_cells": int(np.isfinite(ds.flow_fi).sum()) if ds.flow_fi is not None else 0,
        "bm_close_bars": int(np.isfinite(ds.bm.close).sum()) if ds.bm is not None else 0,
    }
    return rows


def default_snapshot_dir(name: str) -> Path:
    return SNAPSHOT_ROOT / name


class UnsupportedSnapshotError(ValueError):
    """The dataset holds something the snapshot format (v1) does not store."""


def check_snapshot_supported(ds: Dataset) -> None:
    """Raise UnsupportedSnapshotError for a dataset format v1 cannot round-trip
    (spec 9-25: snapshots are single-market KOSPI). The format stores one index
    series and one benchmark ticker and restores every benchmark as a Korean ETF,
    so a several-market dataset used to save, hash and load "successfully" with
    its per-market indices and benchmark mix gone (review_codex.md C5). A dataset with no
    sessions, or with one flow array but not the other, is refused too (review 2026-11-20 M10)."""
    problems = []
    if not ds.dates:
        problems.append("no sessions")          # the manifest's period needs a first and last date
    if (ds.flow_fi is None) != (ds.flow_retail is None):
        # Both flow arrays are stored or neither (review 2026-11-20 M10: a dataset with only
        # flow_fi used to fail part way with an IndexError on the missing retail array).
        problems.append("only one of the two flow arrays (flow_fi, flow_retail)")
    if getattr(ds, "index_by_market", None):
        problems.append("per-market indices (several markets)")
    us = sorted({m for m in ds.stocks.markets.values() if m in US_MARKETS})
    if us:
        problems.append(f"US-listed names ({', '.join(us)})")
    if ds.bm is not None:
        if ds.bm.N != 1:
            problems.append(f"{ds.bm.N} benchmark ETFs (one is stored)")
        bm_us = sorted({m for m in ds.bm.markets.values() if m in US_MARKETS})
        if bm_us:
            problems.append(f"a US benchmark ETF ({', '.join(bm_us)})")
    if problems:
        raise UnsupportedSnapshotError(
            "snapshot format v1 stores a single-market Korean dataset; this one has " + "; ".join(problems))


def save_snapshot(ds: Dataset, path, allow_holdout: bool = False) -> dict:
    """Write `ds` as a new snapshot folder `path` and return the manifest. A
    dataset with dates after DEV_END is refused unless `allow_holdout`; an
    existing `path` raises SnapshotExistsError. The folder appears only once
    complete and verified: everything is written to a temporary sibling,
    loaded back with the hash check, then renamed into place; any failure
    removes the temporary folder and leaves `path` as it was."""
    check_snapshot_supported(ds)        # before anything is written (also refuses an empty dataset)
    check_dev_window(ds.dates[-1], allow_holdout, "dataset last date")
    target = Path(path)
    check_snapshot_target_free(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f".{target.name}.tmp-{uuid.uuid4().hex[:8]}"
    staging.mkdir()
    try:
        manifest = _write_snapshot_files(ds, staging)
        # Read back: the hash must match. Not a new opening of the hold-out (the data was
        # loaded, and recorded, by load_dataset), so no ledger line.
        load_snapshot(staging, allow_holdout=allow_holdout, _record_holdout=False)
        # A target created meanwhile is not overwritten: on Windows the rename
        # fails on any existing target, elsewhere on a non-empty folder.
        check_snapshot_target_free(target)
        os.rename(staging, target)
    except BaseException:       # kept broad: cleanup and re-raise (code review/gemini.md 2026-12-04 P2-5)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return manifest


def _write_snapshot_files(ds: Dataset, folder: Path) -> dict:
    """The arrays, the series and the manifest of `ds` into `folder` (which exists)."""
    files: dict[str, str] = {}
    for name, a in _arrays(ds).items():
        cols = ds.bm.tickers if name.startswith("bm_") else ds.stocks.tickers
        f = folder / f"{name}.parquet"
        pl.DataFrame({c: np.asarray(a, dtype=float)[:, j] for j, c in enumerate(cols)}).write_parquet(f)
        files[f.name] = _file_sha256(f)
    series = folder / "series.parquet"
    pl.DataFrame({
        "Date": ds.dates, "index_close": np.asarray(ds.index_close, dtype=float),
        "rf_annual": np.asarray(ds.rf_annual, dtype=float), "rf_period": np.asarray(ds.rf_period, dtype=float),
    }).write_parquet(series)
    files[series.name] = _file_sha256(series)

    head = _header(ds)
    manifest = {
        **{k: head[k] for k in ("format", "tickers", "markets", "names", "start_idx", "bm_ticker",
                                "bm_is_total_return", "rf_source", "has_flows", "universe")},
        "spec_version": SPEC_VERSION,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "period": {
            "calendar_start": ds.dates[0].isoformat(), "eval_start": ds.dates[ds.start_idx].isoformat(),
            "last_date": ds.dates[-1].isoformat(), "dev_end_guard": DEV_END.isoformat(),
        },
        "rows": _rows_per_source(ds),
        "sha256": dataset_sha256(ds),
        "files": files,
        "info": ds.info,
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return manifest


def read_manifest(path) -> dict:
    return json.loads((Path(path) / "manifest.json").read_text(encoding="utf-8"))


def _read_array(folder: Path, name: str) -> np.ndarray:
    return pl.read_parquet(folder / f"{name}.parquet").to_numpy().astype(float, copy=False)


def load_snapshot(path, allow_holdout: bool = False, verify: bool = True,
                  _record_holdout: bool = True) -> Dataset:
    """Rebuild the Dataset saved by `save_snapshot`; the content hash must match
    the manifest (SnapshotIntegrityError otherwise). A snapshot reaching past
    DEV_END loads only with `allow_holdout`, and that load is recorded in the
    hold-out ledger (``dataset.record_holdout_open``, spec 10-7 / 10-15)."""
    folder = Path(path)
    man = read_manifest(folder)
    series = pl.read_parquet(folder / "series.parquet")
    dates = [d if isinstance(d, date) else d.date() for d in series.get_column("Date").to_list()]
    if dates:
        check_dev_window(dates[-1], allow_holdout, "snapshot last date")
        if _record_holdout:
            start_idx = min(max(int(man.get("start_idx", 0)), 0), len(dates) - 1)
            record_holdout_open(dates[start_idx], dates[-1], "load_snapshot", {"snapshot": str(folder)})
    tickers = list(man["tickers"])

    def book(prefix: str, cols: list[str], markets: dict, names: dict) -> PriceBook:
        arrs = {f: _read_array(folder, f"{prefix}_{f}") for f in _PRICE_FIELDS}
        return PriceBook(dates=dates, tickers=cols, open=arrs["open"], high=arrs["high"], low=arrs["low"],
                         close=arrs["close"], volume=arrs["volume"], markets=markets, names=names)

    stocks = book("stocks", tickers, dict(man["markets"]), dict(man["names"]))
    for label, arr, n in (("stocks", stocks.close, len(tickers)),) + (
            (("bm", _read_array(folder, "bm_close"), 1),) if man["bm_ticker"] else ()):
        if arr.ndim != 2 or arr.shape[1] != n:
            raise SnapshotIntegrityError(
                f"snapshot {folder}: {label} arrays have {arr.shape[1] if arr.ndim == 2 else '?'} columns "
                f"for {n} ticker(s) in the manifest")
    bm = book("bm", [man["bm_ticker"]], {man["bm_ticker"]: "ETF"}, {man["bm_ticker"]: man["bm_ticker"]}) \
        if man["bm_ticker"] else None
    flow_fi = flow_retail = None
    if man["has_flows"]:
        flow_fi, flow_retail = _read_array(folder, "flow_fi"), _read_array(folder, "flow_retail")
    ds = Dataset(
        stocks=stocks, index_close=series.get_column("index_close").to_numpy().astype(float),
        bm=bm, bm_is_total_return=bool(man["bm_is_total_return"]),
        rf_annual=series.get_column("rf_annual").to_numpy().astype(float),
        rf_period=series.get_column("rf_period").to_numpy().astype(float), rf_source=man["rf_source"],
        flow_fi=flow_fi, flow_retail=flow_retail, start_idx=int(man["start_idx"]), info=dict(man.get("info", {})),
    )
    if verify:
        got = dataset_sha256(ds)
        if got != man["sha256"]:
            raise SnapshotIntegrityError(f"snapshot hash mismatch in {folder}: manifest {man['sha256']}, data {got}")
    # Halt bars (O/H/L = 0) are fixed after the hash check (spec 9-31): the manifest
    # hashes the arrays as saved, so snapshots built before the fix stay valid and
    # load with the same bars a fresh load_dataset would build.
    fix_halt_bars(ds.stocks)
    if ds.bm is not None:
        fix_halt_bars(ds.bm)
    return ds
