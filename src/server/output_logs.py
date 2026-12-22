"""server/output_logs.py — the size limit of launchd's two output files (docs/ui.md 8.229).

launchd opens server.stdout.log and server.stderr.log (deploy/macos) and hands them over as the process's
stdout and stderr; nothing rotated them, and one incident's tracebacks made the second 104 MB (2026-12-19).
They cannot be renamed away as server.log is: the process would go on writing to the old file. So the newest
part is copied to `<name>.1` and the file is emptied in place. launchd opens them to append, so the next line
goes to the new start. A line written between the copy and the emptying is lost; a warning is in server.log too.
The local LLM's llm.log (its own launchd job, the same folder) is kept the same way: Ollama trims nothing.
"""
from __future__ import annotations

import logging
import os

import paths

logger = logging.getLogger(__name__)

MAX_BYTES = 5_000_000            # as server.log's
FILES = ((1, "server.stdout.log"), (2, "server.stderr.log"), (None, "llm.log"))     # None: another job's output


def trim(files=FILES, max_bytes: int = MAX_BYTES) -> list:
    """Empties each file over `max_bytes`, its last `max_bytes` kept as `<name>.1` (the one before is
    replaced); the names of those emptied. A file with a descriptor only when it is this process's own
    output: a server run by hand writes to a terminal, and launchd's files are then another process's. Never raises."""
    done = []
    for fd, name in files:
        path = os.path.join(paths.LOG_DIR, name)
        try:
            if not os.path.isfile(path):
                continue
            size = os.path.getsize(path)
            if size <= max_bytes or fd is not None and not os.path.samestat(os.fstat(fd), os.stat(path)):
                continue
            with open(path, "rb") as f:
                f.seek(size - max_bytes)
                tail = f.read()          # up to now: what came since `size` was read is kept too
            tail = tail[tail.find(b"\n") + 1:]          # from a whole line on
            with open(path + ".tmp", "wb") as f:
                f.write(tail)
            os.replace(path + ".tmp", path + ".1")
            os.truncate(path, 0)
        except OSError:
            # A full disk, say: the file is emptied only once its tail is kept.
            logger.warning("%s could not be trimmed", name, exc_info=True)
            continue
        logger.info("%s was %.1f MB: emptied, its last %.1f MB kept as %s.1", name, size / 1e6, len(tail) / 1e6, name)
        done.append(name)
    return done
