"""python -m server (from src/) — start the web server (roadmap 4-1).

Listens on 127.0.0.1:8765 by default (NEXUS_WEB_HOST / NEXUS_WEB_PORT); on the
Mac mini `tailscale serve` puts HTTPS in front of it, and nothing else reaches it.
Reads .env like the desktop app (API keys, NEXUS_WEB_PASSWORD), makes the data
folders, creates / migrates portfolio.db as the desktop did before its first tab
(prepare_data), logs to paths.SERVER_LOG_FILE and serves web/dist when it has been built.
"""
import logging
import logging.handlers
import os

from dotenv import load_dotenv

import paths


def _setup_logging() -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)-8s %(name)s: %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    file_handler = logging.handlers.RotatingFileHandler(paths.SERVER_LOG_FILE, maxBytes=5_000_000, backupCount=5,
                                                        encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(logging.WARNING)
    stream_handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, stream_handler], force=True)


def prepare_data() -> None:
    """The data folders and portfolio.db's tables and migrations (trade_db.init_db, as
    MainWindow does): in a new data folder the first chart's held-buys read used to
    create an empty portfolio.db and fail on its missing `trades` table, at every chart
    (code review 2026-12-17)."""
    import trade_db
    paths.ensure_runtime_dirs()
    trade_db.init_db()


def main() -> None:
    load_dotenv(paths.ENV_FILE)
    paths.ensure_runtime_dirs()
    _setup_logging()
    from server import output_logs
    output_logs.trim()          # before anything that can fail: a server that dies at every start fills them too
    prepare_data()
    import uvicorn
    from server.app import create_app
    app = create_app(static_dir=os.path.join(paths.BASE_DIR, "web", "dist"))
    uvicorn.run(app, host=os.environ.get("NEXUS_WEB_HOST", "127.0.0.1"),
                port=int(os.environ.get("NEXUS_WEB_PORT", "8765")), log_config=None)


if __name__ == "__main__":
    main()
