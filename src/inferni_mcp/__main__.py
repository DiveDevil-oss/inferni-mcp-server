"""Command line: ``inferni-mcp`` runs the server; ``inferni-mcp --check`` shows what it found."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError, default_config_path, load_config, log

EXAMPLE_CONFIG = """\
# Inferni MCP settings. Everything is optional.

# Let the AI start, stop and restart apps. Off by default, so the AI can only look.
allow_control = false

# Folder of Inferni App Manager (the one with bots.json), if you use it.
# app_manager = "C:/Users/you/inferni-app-manager"

# Apps that Inferni MCP starts and stops itself (no App Manager needed).
# [apps.my-bot]
# command = ["python", "bot.py"]
# cwd = "C:/Users/you/my-bot"
# log = "bot.log"   # optional, relative to cwd
"""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="inferni-mcp", description="MCP server for the apps on your PC and its health.")
    ap.add_argument("--config", type=Path, help=f"config file (default: {default_config_path()})")
    ap.add_argument("--app-manager", help="folder of Inferni App Manager (overrides the config)")
    group = ap.add_mutually_exclusive_group()
    group.add_argument("--allow-control", action="store_true", default=None,
                       help="let the AI start, stop and restart apps (overrides the config)")
    group.add_argument("--read-only", dest="allow_control", action="store_false",
                       help="the AI can only look (overrides the config)")
    ap.add_argument("--check", action="store_true", help="print what Inferni MCP can see, then exit")
    ap.add_argument("--init", action="store_true", help="create an example config file, then exit")
    ap.add_argument("--version", action="version", version=f"inferni-mcp {__version__}")
    args = ap.parse_args(argv)

    if args.init:
        path = args.config or default_config_path()
        if path.exists():
            print(f"Config already exists: {path}")
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(EXAMPLE_CONFIG, encoding="utf-8")
        print(f"Created {path}")
        return 0

    try:
        cfg = load_config(args.config, allow_control=args.allow_control, app_manager=args.app_manager)
    except ConfigError as e:
        log(str(e))
        return 2

    from .server import Registry, build_server

    if args.check:
        reg = Registry(cfg)
        report = {
            "version": __version__,
            "config_file": str(cfg.source) if cfg.source else f"none (looked for {default_config_path()})",
            "allow_control": cfg.allow_control,
            "app_manager": str(cfg.app_manager) if cfg.app_manager else None,
            "apps": [a.summary() for _s, a in reg.all()],
            "notes": reg.notes,
        }
        print(json.dumps(report, indent=2))
        return 0

    log(f"{__version__} starting ({'control allowed' if cfg.allow_control else 'read-only'})")
    build_server(cfg).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
