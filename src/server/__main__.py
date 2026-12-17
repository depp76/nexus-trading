"""python -m server (from src/) — start the web server (roadmap 4-1).

Listens on 127.0.0.1:8765 by default (NEXUS_WEB_HOST / NEXUS_WEB_PORT); on the
Mac mini `tailscale serve` puts HTTPS in front of it, and nothing else reaches it.
Reads .env like the desktop app (API keys, NEXUS_WEB_PASSWORD), makes the data
folders, logs to paths.SERVER_LOG_FILE and serves web/dist when it has been built.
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


def main() -> None:
    load_dotenv(paths.ENV_FILE)
    paths.ensure_runtime_dirs()
    _setup_logging()
    import uvicorn
    from server.app import create_app
    app = create_app(static_dir=os.path.join(paths.BASE_DIR, "web", "dist"))
    uvicorn.run(app, host=os.environ.get("NEXUS_WEB_HOST", "127.0.0.1"),
                port=int(os.environ.get("NEXUS_WEB_PORT", "8765")), log_config=None)


if __name__ == "__main__":
    main()
