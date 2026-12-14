"""Entrypoint for AIHUB server."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

# Support running either `python -m server.main` or `python server/main.py`
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server.config import HubConfig
    from server.db import HubDB
    from server.http_server import HubHTTPServer
    from server.hub_service import HubService
    from server.mcp_handler import MCPHandler
else:
    from .config import HubConfig
    from .db import HubDB
    from .http_server import HubHTTPServer
    from .hub_service import HubService
    from .mcp_handler import MCPHandler


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="AIHUB Server")
    p.add_argument("--config", default=None, help="Optional JSON config file path")
    p.add_argument("--host", default=None, help="Bind host (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=None, help="Bind port (default 8780)")
    p.add_argument("--db", default=None, help="SQLite database path")
    p.add_argument("--uploads", default=None, help="Uploads directory path")
    p.add_argument("--static", default=None, help="Static UI directory path")
    p.add_argument("--token", default=None, help="Optional shared token")
    return p.parse_args()


async def run_server(cfg: HubConfig) -> None:
    db = HubDB(cfg.db_path, config=cfg)
    hub = HubService(cfg, db)
    mcp = MCPHandler(hub)
    http = HubHTTPServer(cfg, hub, mcp)
    await http.start()

    logging.info(
        "AIHUB listening on http://%s:%d (DB=%s, Uploads=%s, Config=%s)",
        cfg.host,
        cfg.port,
        cfg.db_path,
        cfg.uploads_dir,
        cfg.config_file or "defaults",
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        logging.info("Shutting down AIHUB...")
        await http.stop()
        db.close()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    args = parse_args()
    cfg = HubConfig.from_env(Path(args.config).expanduser().resolve() if args.config else None)
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.db:
        cfg.db_path = Path(args.db)
    if args.uploads:
        cfg.uploads_dir = Path(args.uploads)
    if args.static:
        cfg.static_dir = Path(args.static)
    if args.token is not None:
        cfg.api_token = args.token.strip()

    try:
        asyncio.run(run_server(cfg))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
