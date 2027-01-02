import argparse
import os
from pathlib import Path

import uvicorn

from .api import create_app
from .config import load


def main() -> None:
    parser = argparse.ArgumentParser(prog="gridwright-relay")
    parser.add_argument("command", choices=["serve", "check"])
    parser.add_argument("--port", type=int, default=8098)
    parser.add_argument("--config", type=Path, default=os.getenv("GRIDWRIGHT_RELAY_CONFIG", "relay.toml"))
    parser.add_argument("--db", type=Path, default="var/relay.sqlite")
    args = parser.parse_args()
    try:
        cfg = load(args.config)
        app = create_app(cfg, os.getenv("GRIDWRIGHT_RELAY_API_KEY", ""), args.db)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.command == "check":
        print(f"Valid configuration: {len(cfg.profiles)} profiles, {len(cfg.routes)} routes")
        return
    uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
