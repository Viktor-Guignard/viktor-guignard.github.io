"""Lance IRIS : `uv run python -m server` depuis le dossier iris/."""

from __future__ import annotations

import logging

import uvicorn

from .app import create_app
from .config import load_config


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(name)s  %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = load_config()
    print(f"\n  {cfg.name} est en ligne : http://localhost:{cfg.port}\n  Ctrl+C pour arrêter.\n")
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="warning")


if __name__ == "__main__":
    main()
