"""The apps Inferni MCP knows about, from two places:

- Inferni App Manager: read from its folder. Starting and stopping is done by the App
  Manager panel itself (through request files), so the two never fight over a process.
  If the panel isn't open, it's opened minimised first.
- [apps] in the config file: started and stopped by Inferni MCP directly. Their PIDs are
  remembered in a small state file, because the MCP server only lives as long as the
  AI app's session.
"""
from __future__ import annotations

import builtins
import json
import os
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import psutil

from .config import AppConfig, state_dir
from .health import human_duration
from .launch import LaunchError, process_matches, spawn_detached

AM_REGISTRY = "bots.json"
AM_STATE = ".panel_state.json"
AM_RUNTIME = ".runtime.json"
AM_REQUESTS = ".requests"
AM_RESPONSES = ".responses"
AM_LOG = "bot.log"
AM_HEALTH = "status.json"
PANEL_STALE_S = 15.0
PANEL_START_TIMEOUT_S = 40.0
REQUEST_TIMEOUT_S = 20.0
SETTLE_TIMEOUT_S = 25.0   # how long to wait for the panel to report the result
STOP_TIMEOUT_S = 10.0


@dataclass
class App:
    name: str
    source: str                       # "app-manager" or "config"
    state: str                        # running, stopped, crashed, restarting, stopping, unknown
    folder: Path
    log_path: Path
    pid: int | None = None
    started: float | None = None
    cpu_percent: float | None = None
    memory_bytes: int | None = None
    restarts: int | None = None
    restart_limit: int | None = None
    last_exit_code: int | None = None
    note: str = ""
    computer: str = ""                # set for apps on another computer
    extra: dict[str, object] = field(default_factory=dict)

    @property
    def env_file(self) -> Path:
        return self.folder / ".env"

    def summary(self) -> dict[str, object]:
        out: dict[str, object] = {"name": self.name, "state": self.state, "managed_by": self.source}
        if self.computer:
            out["computer"] = self.computer
        if self.pid:
            out["pid"] = self.pid
        if self.started and self.state in ("running", "stopping"):
            out["uptime"] = human_duration(time.time() - self.started)
        if self.cpu_percent is not None:
            out["cpu_percent"] = self.cpu_percent
        if self.memory_bytes is not None:
            out["memory_mb"] = round(self.memory_bytes / 1024 / 1024, 1)
        if self.restarts is not None:
            out["restarts"] = f"{self.restarts}/{self.restart_limit}" if self.restart_limit else self.restarts
        if self.last_exit_code not in (None, 0) and self.state != "running":
            out["last_exit_code"] = self.last_exit_code
        if self.note:
            out["note"] = self.note
        return out


def _usage(pid: int) -> tuple[float | None, int | None]:
    """(cpu %, memory bytes) for a process and its children, sampled briefly."""
    try:
        root = psutil.Process(pid)
        procs = [root] + root.children(recursive=True)
        for p in procs:
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        time.sleep(0.3)
        cpu = rss = 0.0
        for p in procs:
            try:
                cpu += p.cpu_percent(None)
                rss += p.memory_info().rss
            except psutil.Error:
                pass
        return round(cpu / (psutil.cpu_count() or 1), 1), int(rss)
    except psutil.Error:
        return None, None


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


# ====================================================================== App Manager
class AppManagerSource:
    name = "app-manager"

    def __init__(self, root: Path) -> None:
        self.root = root

    def available(self) -> bool:
        return (self.root / AM_REGISTRY).is_file()

    def _specs(self) -> dict[str, dict]:
        data = _read_json(self.root / AM_REGISTRY) or {}
        return {k: v for k, v in data.items() if isinstance(v, dict)}

    def _folder(self, spec: dict) -> Path:
        wd = Path(str(spec.get("working_dir", ".")))
        return wd if wd.is_absolute() else (self.root / wd).resolve()

    def panel_state(self) -> dict | None:
        """The panel's state file, if the panel is running right now."""
        data = _read_json(self.root / AM_STATE)
        if not data or data.get("closed"):
            return None
        if time.time() - float(data.get("updated") or 0) > PANEL_STALE_S:
            return None
        try:
            if not psutil.pid_exists(int(data["pid"])):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return data

    def events(self) -> builtins.list[dict]:
        data = _read_json(self.root / AM_STATE) or {}
        return [e for e in data.get("events", []) if isinstance(e, dict)]

    def list(self) -> builtins.list[App]:
        specs = self._specs()
        panel = self.panel_state()
        runtime = _read_json(self.root / AM_RUNTIME) or {}
        apps = []
        for name, spec in specs.items():
            folder = self._folder(spec)
            app = App(name=name, source=self.name, state="stopped", folder=folder, log_path=folder / AM_LOG,
                      restart_limit=spec.get("restart_limit"))
            if panel and name in panel.get("apps", {}):
                s = panel["apps"][name]
                app.state = str(s.get("state") or "unknown")
                app.pid = s.get("pid")
                app.started = s.get("started")
                app.cpu_percent = s.get("cpu_percent")
                app.memory_bytes = s.get("memory_bytes")
                app.restarts = s.get("restarts")
                app.restart_limit = s.get("restart_limit") or app.restart_limit
                app.last_exit_code = s.get("last_exit_code")
            else:
                info = runtime.get(name) if isinstance(runtime.get(name), dict) else None
                if info and process_matches(int(info.get("pid", 0)), float(info.get("create_time", 0))):
                    app.state, app.pid, app.started = "running", int(info["pid"]), info.get("started")
                    app.cpu_percent, app.memory_bytes = _usage(app.pid)
                    app.note = "App Manager panel is closed; nothing is supervising this app"
                elif not panel:
                    app.note = "App Manager panel is closed"
            apps.append(app)
        return apps

    def health(self, app: App) -> dict | None:
        return _read_json(app.folder / AM_HEALTH)

    # ---- control, through the panel ----
    def _launch_panel(self) -> None:
        exe = self.root / "InferniAppManager.exe"
        if exe.is_file():
            cmd = [str(exe), "--minimized"]
        else:
            venv = self.root / ".venv" / ("Scripts/pythonw.exe" if os.name == "nt" else "bin/python")
            py = str(venv) if venv.is_file() else (sys.executable if os.name != "nt" else "pythonw.exe")
            cmd = [py, str(self.root / "run_ui.py"), "--minimized"]
        spawn_detached(cmd, self.root, log=None, gui=True)
        deadline = time.time() + PANEL_START_TIMEOUT_S
        while time.time() < deadline:
            if self.panel_state():
                return
            time.sleep(0.5)
        raise LaunchError("Opened Inferni App Manager but it didn't report in. Is it up to date "
                          "(version 1.2 or newer)?")

    def control(self, app: App, action: str) -> str:
        opened = ""
        if not self.panel_state():
            self._launch_panel()
            opened = "Opened Inferni App Manager in the tray. "
        req_dir, res_dir = self.root / AM_REQUESTS, self.root / AM_RESPONSES
        req_dir.mkdir(exist_ok=True)
        req_id = uuid.uuid4().hex
        tmp = req_dir / f"{req_id}.tmp"
        tmp.write_text(json.dumps({"action": action, "bot": app.name, "created": time.time(),
                                   "from": "inferni-mcp"}), encoding="utf-8")
        tmp.replace(req_dir / f"{req_id}.json")
        res = res_dir / f"{req_id}.json"
        deadline = time.time() + REQUEST_TIMEOUT_S
        while time.time() < deadline:
            data = _read_json(res)
            if data is not None:
                try:
                    answered = res.stat().st_mtime
                except OSError:
                    answered = time.time()
                try:
                    res.unlink()
                except OSError:
                    pass
                if not data.get("ok"):
                    raise LaunchError(str(data.get("message") or "The panel refused the request"))
                return opened + self._settle(app, action, answered)
            time.sleep(0.25)
        try:
            (req_dir / f"{req_id}.json").unlink()
        except OSError:
            pass
        raise LaunchError("Inferni App Manager didn't answer in time")

    def _settle(self, app: App, action: str, answered: float) -> str:
        """Wait until the panel reports what the request led to, so the AI gets the result, not "Stopping…"."""
        old_pid = app.pid if app.state == "running" else None
        deadline = time.time() + SETTLE_TIMEOUT_S
        state = "unknown"
        while time.time() < deadline:
            panel = self.panel_state()
            s = (panel or {}).get("apps", {}).get(app.name)
            if panel and isinstance(s, dict) and float(panel.get("updated") or 0) >= answered - 0.05:
                state, pid, code = str(s.get("state") or "unknown"), s.get("pid"), s.get("last_exit_code")
                if action == "stop" and state in ("stopped", "crashed", "gave_up"):
                    return "Stopped"
                if action in ("start", "restart"):
                    if state == "running" and pid and (action == "start" or pid != old_pid):
                        return f"{'Started' if action == 'start' else 'Restarted'}, running as PID {pid}"
                    if state in ("crashed", "gave_up") or (state == "stopped" and code not in (None, 0)):
                        raise LaunchError(f"it started but exited straight away (exit code {code}). "
                                          "Check its log with read_logs.")
            time.sleep(0.5)
        return (f"Asked the panel to {action} it, but after {SETTLE_TIMEOUT_S:g}s it still shows as {state}. "
                "Check again with app_status.")


# ====================================================================== config apps
class ConfigSource:
    name = "config"

    def __init__(self, apps: dict[str, AppConfig], state_file: Path | None = None) -> None:
        self.apps = apps
        self.state_file = state_file or state_dir() / "apps.json"

    def _state(self) -> dict[str, dict]:
        return _read_json(self.state_file) or {}

    def _save(self, state: dict[str, dict]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(self.state_file)

    def list(self) -> builtins.list[App]:
        state = self._state()
        out = []
        for name, cfg in self.apps.items():
            app = App(name=name, source=self.name, state="stopped", folder=cfg.cwd, log_path=cfg.log)
            info = state.get(name)
            if info and process_matches(int(info.get("pid", 0)), float(info.get("create_time", 0))):
                app.state, app.pid, app.started = "running", int(info["pid"]), float(info["create_time"])
                app.cpu_percent, app.memory_bytes = _usage(app.pid)
            elif info:
                app.note = "stopped since it was last started by Inferni MCP"
            out.append(app)
        return out

    def health(self, app: App) -> dict | None:
        return _read_json(app.folder / AM_HEALTH)

    def start(self, app: App) -> str:
        if app.state == "running":
            return f"Already running (PID {app.pid})"
        cfg = self.apps[app.name]
        with open(cfg.log, "ab") as f:
            f.write(f"\n----- started by Inferni MCP at {time.strftime('%Y-%m-%d %H:%M:%S')} -----\n".encode())
        pid = spawn_detached(cfg.command, cfg.cwd, log=cfg.log)
        try:
            create_time = psutil.Process(pid).create_time()
        except psutil.Error:
            raise LaunchError(f"{app.name} exited straight away. Check its log.") from None
        state = self._state()
        state[app.name] = {"pid": pid, "create_time": create_time}
        self._save(state)
        time.sleep(1.0)
        if not process_matches(pid, create_time):
            raise LaunchError(f"{app.name} started but exited within a second. Check its log.")
        return f"Started PID {pid}"

    def stop(self, app: App) -> str:
        if app.state != "running" or not app.pid:
            return "Not running"
        try:
            root = psutil.Process(app.pid)
            tree = root.children(recursive=True) + [root]
        except psutil.Error:
            return "Not running"
        for p in tree:
            try:
                p.terminate()
            except psutil.Error:
                pass
        _gone, alive = psutil.wait_procs(tree, timeout=STOP_TIMEOUT_S)
        for p in alive:
            try:
                p.kill()
            except psutil.Error:
                pass
        state = self._state()
        state.pop(app.name, None)
        self._save(state)
        return "Stopped" + (" (force-killed after 10s)" if alive else "")

    def control(self, app: App, action: str) -> str:
        if action == "start":
            return self.start(app)
        if action == "stop":
            return self.stop(app)
        stopped = self.stop(app)
        app.state = "stopped"
        return f"{stopped}, then {self.start(app).lower()}"
