"""Inferni App Manager on another computer, look only.

A command from the config fetches one snapshot (how it connects is its own business) and prints it as JSON:

    {"bots": {...bots.json...}, "state": {...panel_state.json...}, "age": 0.4,
     "apps": {"my-bot": {"log": "the end of bot.log", "health": {...status.json...}}}}

``manager`` is optional: what runs the apps there, when it isn't App Manager ("AMP").
``age`` is how old the state is in seconds, by the other computer's clock. The command must blank the values from
each app's .env itself, so they never leave that computer. The snapshot is kept as a small copy in the state
folder, and read like a local App Manager.
"""
from __future__ import annotations

import builtins
import json
import os
import re
import subprocess
import time
from pathlib import Path

from .apps import AM_HEALTH, AM_LOG, AM_REGISTRY, AM_STATE, PANEL_STALE_S, App, AppManagerSource, _read_json
from .config import RemoteConfig, state_dir
from .launch import LaunchError

FETCH_TIMEOUT_S = 45.0
FRESH_S = 5.0            # tools called right after each other share one snapshot


class RemoteAppManagerSource(AppManagerSource):
    def __init__(self, cfg: RemoteConfig) -> None:
        super().__init__(state_dir() / "remote" / cfg.name)
        self.cfg = cfg
        self.name = f"app-manager on {cfg.name}"
        self.problem = ""       # why the last fetch failed
        self._fetched = 0.0
        self._open = False      # was the panel there open at the last fetch?

    def available(self) -> bool:
        return True

    def _folder(self, spec: dict) -> Path:
        return Path(spec["working_dir"])

    def panel_state(self) -> dict | None:
        return _read_json(self.root / AM_STATE) if self._open else None

    def fetch(self) -> bool:
        """Get a new snapshot unless the last one is a few seconds old. False (and self.problem) if that fails."""
        if self._fetched and time.monotonic() - self._fetched < FRESH_S:
            return True
        self.problem = ""
        try:
            done = subprocess.run(self.cfg.command, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=FETCH_TIMEOUT_S,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if done.returncode:
                lines = done.stderr.decode("utf-8", "replace").strip().splitlines()
                raise ValueError(lines[-1][:300] if lines else f"exit code {done.returncode}")
            self._store(json.loads(done.stdout.decode("utf-8", "replace")))
        except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.TimeoutExpired) as e:
            self.problem = f"Can't reach the apps on {self.cfg.name}: {e}"
            return False
        self._fetched = time.monotonic()
        return True

    def _store(self, snap: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        bots = {}
        for i, (name, spec) in enumerate(snap["bots"].items()):
            if not isinstance(spec, dict):
                continue
            folder = self.root / f"{i}-{re.sub(r'[^A-Za-z0-9_-]', '_', name)[:60]}"
            folder.mkdir(exist_ok=True)
            app = snap["apps"].get(name) or {}
            (folder / AM_LOG).write_text(str(app.get("log") or ""), encoding="utf-8")
            (folder / AM_HEALTH).write_text(json.dumps(app.get("health")), encoding="utf-8")
            bots[name] = {"working_dir": str(folder), "restart_limit": spec.get("restart_limit"),
                          "there": str(spec.get("working_dir") or "")}
        manager = str(snap.get("manager") or "app-manager")[:40]
        self.name = f"{manager} on {self.cfg.name}"
        state = snap.get("state") or {}
        (self.root / AM_REGISTRY).write_text(json.dumps(bots), encoding="utf-8")
        (self.root / AM_STATE).write_text(json.dumps(state), encoding="utf-8")
        self._open = bool(state) and not state.get("closed") and float(snap.get("age") or 0) <= PANEL_STALE_S

    def list(self) -> builtins.list[App]:
        if not self.fetch():
            return []           # old states would look like live ones
        apps = super().list()
        for app in apps:
            app.computer = self.cfg.name
            app.extra["folder"] = self._specs()[app.name]["there"]
        return apps

    def control(self, app: App, action: str) -> str:
        raise LaunchError(f"{app.name} runs on {self.cfg.name}. Inferni MCP can only look at apps there, "
                          f"not {action} them")
