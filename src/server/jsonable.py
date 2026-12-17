"""server/jsonable.py — plain JSON for what services/ return.

Browsers reject NaN / Infinity in JSON, and rows carry dates and numpy / polars
scalars; to_jsonable() turns all of it into null, ISO strings and Python numbers.
frame_columns() gives a polars (or pandas) frame as {column: [values]}, the shape
the chart library reads.
"""
import dataclasses
import datetime as _dt
import math
from collections.abc import Mapping


def to_jsonable(value):
    """`value` with every float NaN / ±inf as None, every date as ISO text, numpy
    scalars as Python numbers, dataclasses as dicts and tuples / sets as lists
    (recursively)."""
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (_dt.datetime, _dt.date, _dt.time)):
        return value.isoformat()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return to_jsonable({f.name: getattr(value, f.name) for f in dataclasses.fields(value)})
    if isinstance(value, tuple) and hasattr(value, "_asdict"):       # NamedTuple
        return to_jsonable(value._asdict())
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    item = getattr(value, "item", None)          # numpy / polars scalars
    if callable(item):
        try:
            return to_jsonable(item())
        except (TypeError, ValueError):
            pass
    isoformat = getattr(value, "isoformat", None)  # pandas Timestamp
    if callable(isoformat):
        return isoformat()
    return str(value)


def frame_columns(df) -> dict | None:
    """{column: [values]} of a polars or pandas frame (None for None)."""
    if df is None:
        return None
    if hasattr(df, "to_dict") and hasattr(df, "get_column"):    # polars
        data = df.to_dict(as_series=False)
    else:                                                       # pandas
        frame = df.reset_index() if getattr(df.index, "name", None) else df
        data = {str(c): frame[c].tolist() for c in frame.columns}
    return to_jsonable(data)
