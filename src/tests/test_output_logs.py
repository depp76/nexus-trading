"""The size limit of launchd's output files (server/output_logs.py, docs/ui.md 8.229)."""
import os
from unittest.mock import patch

import pytest

import paths
from server import output_logs

NAME = "server.stderr.log"


@pytest.fixture
def out():
    """The file as launchd opens it: this process's descriptor, to append."""
    os.makedirs(paths.LOG_DIR, exist_ok=True)
    path = os.path.join(paths.LOG_DIR, NAME)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    yield fd, path
    os.close(fd)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def test_the_newest_part_is_kept_and_writing_goes_on(out):
    fd, path = out
    os.write(fd, b"".join(b"line %04d\n" % i for i in range(100)))          # 1,000 bytes
    assert output_logs.trim([(fd, NAME)], max_bytes=1000) == []            # not over the limit
    os.write(fd, b"the last\n")
    assert output_logs.trim([(fd, NAME)], max_bytes=95) == [NAME]
    kept = read(path + ".1")
    assert kept.startswith(b"line 00") and kept.endswith(b"line 0099\nthe last\n") and len(kept) <= 95
    assert read(path) == b""
    os.write(fd, b"after\n")
    assert read(path) == b"after\n"                                       # no hole before it
    os.write(fd, b"x" * 200 + b"\nnewer\n")
    assert output_logs.trim([(fd, NAME)], max_bytes=95) == [NAME]
    assert read(path + ".1") == b"newer\n" and sorted(os.listdir(paths.LOG_DIR)) == [NAME, NAME + ".1"]


def test_another_process_s_file_is_left_alone(out, tmp_path):
    fd, path = out
    os.write(fd, b"x" * 200)
    with open(tmp_path / "terminal", "wb") as other:
        assert output_logs.trim([(other.fileno(), NAME)], max_bytes=95) == []
    assert len(read(path)) == 200
    assert output_logs.trim([(fd, "server.stdout.log")], max_bytes=95) == []        # no such file


def test_nothing_is_emptied_when_the_tail_cannot_be_kept(out):
    fd, path = out
    os.write(fd, b"x\n" * 100)
    with patch.object(output_logs.os, "replace", side_effect=OSError("disk full")):
        assert output_logs.trim([(fd, NAME)], max_bytes=95) == []
    assert len(read(path)) == 200


def test_the_server_asks_every_minute():
    import asyncio
    import threading

    from server import app as server_app
    from server.auth import Auth
    from server.dart_state import DartState
    from server.state import UniverseState
    asked = threading.Event()
    app = server_app.create_app(UniverseState(("KOSPI",)), Auth(password="pw", secret="s"), dart=DartState(enabled=False))

    async def soon(clock, now=None):
        await asyncio.sleep(0.02)

    async def serve():
        async with app.router.lifespan_context(app):
            assert await asyncio.to_thread(asked.wait, 10)
    with patch("services.universe.load_universe", return_value=([{"ticker": "053800", "market": "KOSPI"}], [])), \
            patch("services.universe.refresh_quotes", return_value=""), \
            patch("services.universe.index_members", return_value={}), \
            patch.object(output_logs, "trim", side_effect=lambda: asked.set()), \
            patch.object(server_app, "sleep_to_next_minute", soon):
        asyncio.run(serve())
