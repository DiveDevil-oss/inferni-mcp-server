"""Settings, read once at start-up from a small TOML file. Everything is optional.

Example ``config.toml``::

    # Let the AI start, stop and restart apps. Off by default: the AI can only look.
    allow_control = false

    # Folder of Inferni App Manager (the one with bots.json). Optional.
    app_manager = "C:/Users/me/inferni-app-manager"

    # Apps managed directly by Inferni MCP (no App Manager needed).
    [apps.backup-script]
    command = ["python", "backup.py"]
    cwd = "C:/scripts/backup"
    log = "backup.log"            # optional, relative to cwd; default: inferni-mcp.log in cwd

    # Inferni App Manager on another computer, look only: a command that prints a snapshot (see remote.py).
    [remotes.my-server]
    command = ["python", "C:/scripts/snapshot.py"]
"""
from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$")
ENV_CONFIG = "INFERNI_MCP_CONFIG"
ENV_APP_MANAGER = "INFERNI_APP_MANAGER"
ENV_ALLOW_CONTROL = "INFERNI_MCP_ALLOW_CONTROL"
ENV_STATE_DIR = "INFERNI_MCP_STATE_DIR"


class ConfigError(ValueError):
    pass


@dataclass
class AppConfig:
    name: str
    command: list[str]
    cwd: Path
    log: Path


@dataclass
class RemoteConfig:
    name: str
    command: list[str]


@dataclass
class Config:
    allow_control: bool = False
    app_manager: Path | None = None
    apps: dict[str, AppConfig] = field(default_factory=dict)
    remotes: dict[str, RemoteConfig] = field(default_factory=dict)
    source: Path | None = None  # the file it came from, if any


def default_config_path() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "inferni-mcp" / "config.toml"


def state_dir() -> Path:
    r"""Where Inferni MCP remembers the apps it started (PIDs), per user.

    On Windows this is %USERPROFILE%\.inferni-mcp, not AppData: Store-installed AI apps (Claude
    Desktop among them) quietly redirect their children's AppData writes into a private copy,
    so other AI apps and the launch helper would never see them.
    """
    if os.environ.get(ENV_STATE_DIR):
        return Path(os.environ[ENV_STATE_DIR]).expanduser()
    if os.name == "nt":
        return Path.home() / ".inferni-mcp"
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "inferni-mcp"


def _truthy(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


def _parse_app(name: str, raw: object, base: Path) -> AppConfig:
    if not APP_NAME_RE.match(name):
        raise ConfigError(f"[apps.{name}]: names may use letters, digits, space, '.', '_' and '-' (max 64)")
    if not isinstance(raw, dict):
        raise ConfigError(f"[apps.{name}] must be a table")
    command = raw.get("command")
    if isinstance(command, str):
        command = [command]
    if not (isinstance(command, list) and command and all(isinstance(c, str) and c for c in command)):
        raise ConfigError(f"[apps.{name}]: 'command' must be a non-empty list of strings, "
                          f'for example command = ["python", "bot.py"]')
    cwd = Path(os.path.expandvars(str(raw.get("cwd") or base))).expanduser()
    if not cwd.is_absolute():
        cwd = (base / cwd).resolve()
    log = Path(os.path.expandvars(str(raw.get("log") or "inferni-mcp.log"))).expanduser()
    if not log.is_absolute():
        log = cwd / log
    unknown = set(raw) - {"command", "cwd", "log"}
    if unknown:
        raise ConfigError(f"[apps.{name}]: unknown setting(s): {', '.join(sorted(unknown))}")
    return AppConfig(name=name, command=list(command), cwd=cwd, log=log)


def _parse_remote(name: str, raw: object) -> RemoteConfig:
    if not APP_NAME_RE.match(name) or name.endswith((".", " ")):
        raise ConfigError(f"[remotes.{name}]: names may use letters, digits, space, '.', '_' and '-' (max 64)")
    command = raw.get("command") if isinstance(raw, dict) else None
    if not (isinstance(command, list) and command and all(isinstance(c, str) and c for c in command)):
        raise ConfigError(f"[remotes.{name}]: 'command' must be a non-empty list of strings")
    unknown = set(raw) - {"command"}
    if unknown:
        raise ConfigError(f"[remotes.{name}]: unknown setting(s): {', '.join(sorted(unknown))}")
    return RemoteConfig(name=name, command=[os.path.expandvars(c) for c in command])


def load_config(path: Path | None = None, *, allow_control: bool | None = None,
                app_manager: str | None = None) -> Config:
    """Read the config file (if any), then apply environment variables and CLI overrides."""
    explicit = path is not None or bool(os.environ.get(ENV_CONFIG))
    path = Path(path or os.environ.get(ENV_CONFIG) or default_config_path()).expanduser()
    data: dict = {}
    if path.is_file():
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as e:
            raise ConfigError(f"Can't read {path}: {e}") from e
    elif explicit:
        raise ConfigError(f"Config file not found: {path}")

    unknown = set(data) - {"allow_control", "app_manager", "apps", "remotes"}
    if unknown:
        raise ConfigError(f"{path}: unknown setting(s): {', '.join(sorted(unknown))}")

    cfg = Config(source=path if path.is_file() else None)
    raw_allow = data.get("allow_control", False)
    if not isinstance(raw_allow, bool):
        raise ConfigError("allow_control must be true or false")
    cfg.allow_control = raw_allow
    if os.environ.get(ENV_ALLOW_CONTROL):
        cfg.allow_control = _truthy(os.environ[ENV_ALLOW_CONTROL])
    if allow_control is not None:
        cfg.allow_control = allow_control

    base = path.parent
    am = app_manager or os.environ.get(ENV_APP_MANAGER) or data.get("app_manager")
    if am:
        am_path = Path(os.path.expandvars(str(am))).expanduser()
        cfg.app_manager = am_path if am_path.is_absolute() else (base / am_path).resolve()

    apps = data.get("apps", {})
    if not isinstance(apps, dict):
        raise ConfigError("[apps] must be a table of apps")
    for name, raw in apps.items():
        cfg.apps[name] = _parse_app(name, raw, base)
    remotes = data.get("remotes", {})
    if not isinstance(remotes, dict):
        raise ConfigError("[remotes] must be a table of computers")
    for name, raw in remotes.items():
        cfg.remotes[name] = _parse_remote(name, raw)
    return cfg


def log(message: str) -> None:
    """Diagnostics go to stderr: stdout belongs to the MCP protocol."""
    print(f"inferni-mcp: {message}", file=sys.stderr, flush=True)
