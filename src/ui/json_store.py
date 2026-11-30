"""ui/json_store.py — Atomic JSON save and tolerant JSON load for the app's state files.
Re-exported by ui.common, where they used to live."""
import os
import json
import tempfile
import logging
from typing import Any



logger = logging.getLogger(__name__)


def atomic_save_json(file_path: str, data: Any, indent: int = 2) -> None:
    """Atomically save data to a JSON file using a temporary file and atomic replace.
    Prevents corrupting or zeroing out the destination file on sudden exit.
    """
    abs_path = os.path.abspath(file_path)
    dir_name = os.path.dirname(abs_path)
    os.makedirs(dir_name, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=dir_name, prefix=".tmp_", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=indent)
        os.replace(temp_path, abs_path)
    except Exception as e:  # kept broad: remove the temp file whatever failed, then re-raise
        if os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                logger.debug("Could not remove temp file %s after a failed save", temp_path, exc_info=True)
        logger.error("Failed to atomically save JSON to %s: %s", file_path, e, exc_info=True)
        raise


def safe_load_json(file_path: str, default: Any = None) -> Any:
    """Safely load JSON data from file_path, returning default on error or missing file."""
    if not os.path.exists(file_path):
        return default if default is not None else {}
    try:
        with open(file_path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        logger.warning("Failed to load JSON from %s: %s", file_path, e, exc_info=True)
        return default if default is not None else {}
