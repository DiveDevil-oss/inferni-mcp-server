"""The MCP server: the tools an AI assistant can call."""
from __future__ import annotations

import time
from typing import Annotated, Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import __version__, actions, ports
from .apps import App, AppManagerSource, ConfigSource
from .config import Config
from .health import pc_health as _pc_health
from .launch import LaunchError
from .logs import (
    between,
    filter_lines,
    last_error,
    parse_when,
    read_env_values,
    redact,
    tail_lines,
    tail_with_rotated,
)
from .remote import RemoteAppManagerSource

PROBLEM_KINDS = {"crashed", "gave_up", "stuck", "killed", "error"}
MAX_HEALTH_CHARS = 1500
MAX_PORTS = 60
CRASHES_WITH_LOG = 5         # crash_report shows the log before this many of the newest problems
CRASH_LOG_LINES = 10
CRASH_LOG_WINDOW_S = 600     # older lines than this have little to do with the crash

INSTRUCTIONS = """\
Inferni MCP shows the apps, bots and scripts running on this computer and the computer's health.
Apps with "computer" run on another one: their logs can be read, but they can't be started or stopped from here.
Start with list_apps to see app names. Use read_logs with level="errors" to find out why an app failed,
and crash_report for what went wrong recently. pc_health shows CPU, memory, disks and busy processes.
list_ports shows which app uses which network port. action_history shows what was started or stopped from here.
{control}"""
CONTROL_ON = ("start_app, stop_app and restart_app change what's running. Only use them when the user "
              "asks, and say which app you're about to change.")
CONTROL_OFF = ("This server is read-only: it can't start or stop apps. If the user wants that, tell them "
               "to turn on allow_control in the Inferni MCP config.")

Source = AppManagerSource | ConfigSource


class Registry:
    """All app sources, and finding an app by name."""

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.sources: list[Source] = []
        self.notes: list[str] = []
        if cfg.app_manager is not None:
            am = AppManagerSource(cfg.app_manager)
            if am.available():
                self.sources.append(am)
            else:
                self.notes.append(f"Inferni App Manager not found at {cfg.app_manager} (no bots.json there)")
        if cfg.apps:
            self.sources.append(ConfigSource(cfg.apps))
        self.sources += [RemoteAppManagerSource(r) for r in cfg.remotes.values()]
        if not self.sources:
            self.notes.append("No apps are set up yet. Add an [apps] section or app_manager to the Inferni MCP "
                              "config file to manage apps. PC health works without it.")

    def all(self) -> list[tuple[Source, App]]:
        return [(src, app) for src in self.sources for app in src.list()]

    def find(self, name: str) -> tuple[Source, App]:
        everything = self.all()
        matches = [(s, a) for s, a in everything if a.name == name]
        if not matches:
            matches = [(s, a) for s, a in everything if a.name.lower() == name.strip().lower()]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise ToolError(f"More than one app is called {name!r} (in Inferni App Manager and in the config). "
                            "Rename one of them.")
        names = ", ".join(sorted(a.name for _, a in everything)) or "none"
        raise ToolError(" ".join([f"No app called {name!r}. Apps: {names}", *self.problems()]))

    def problems(self) -> list[str]:
        """Other computers that didn't answer the last time."""
        return [s.problem for s in self.sources if isinstance(s, RemoteAppManagerSource) and s.problem]


def _app_events(src: Source, app: App | None = None, since: float = 0.0) -> list[dict]:
    if not isinstance(src, AppManagerSource):
        return []
    out = []
    for e in src.events():
        if app is not None and e.get("bot") != app.name:
            continue
        if float(e.get("ts") or 0) < since:
            continue
        out.append({"ts": float(e["ts"]), "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(e["ts"]))),
                    "app": e.get("bot"), "what": e.get("kind"), "message": e.get("message")})
    return out


def _log_before(app: App, ts: float) -> list[str]:
    """The last log lines from just before a moment, secrets blanked out."""
    picked, _ = between(tail_with_rotated(app.log_path), ts - CRASH_LOG_WINDOW_S, ts)
    return filter_lines(picked, limit=CRASH_LOG_LINES, secrets=_secrets(app))


def _app_pids(reg: Registry) -> dict[int, str]:
    return {a.pid: a.name for src in reg.sources if not isinstance(src, RemoteAppManagerSource)
            for a in src.list() if a.pid and a.state != "stopped"}


def _secrets(app: App) -> list[str]:
    return read_env_values(app.env_file)


def build_server(cfg: Config) -> MCPServer:
    reg = Registry(cfg)
    mcp = MCPServer(
        name="inferni-mcp",
        title="Inferni MCP",
        version=__version__,
        website_url="https://github.com/DiveDevil-oss/inferni-mcp-server",
        instructions=INSTRUCTIONS.format(control=CONTROL_ON if cfg.allow_control else CONTROL_OFF),
    )
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @mcp.tool(annotations=read_only)
    def list_apps() -> dict[str, object]:
        """List every app, bot and script Inferni MCP knows about, with state, uptime, CPU and memory."""
        apps = [app.summary() for _src, app in reg.all()]
        out: dict[str, object] = {"apps": apps, "can_control": cfg.allow_control}
        notes = reg.notes + reg.problems()
        if notes:
            out["notes"] = notes
        return out

    @mcp.tool(annotations=read_only)
    def app_status(app: Annotated[str, Field(description="App name from list_apps")]) -> dict[str, object]:
        """Full details for one app: state, resources, health report, last error and recent events."""
        src, a = reg.find(app)
        out = a.summary()
        out["folder"] = str(a.extra.get("folder") or a.folder)
        if not a.computer:
            out["log_file"] = str(a.log_path)
        health = src.health(a)
        if health:
            text = str(health)
            out["health_report"] = health if len(text) <= MAX_HEALTH_CHARS else text[:MAX_HEALTH_CHARS] + " …"
        err = last_error(tail_lines(a.log_path, 256 * 1024), _secrets(a))
        if err:
            out["last_error_in_log"] = err
        if a.pid and a.state != "stopped" and not a.computer:
            try:
                open_ports = [p for p in ports.listening({a.pid: a.name}) if p.get("app") == a.name]
            except ports.PortsError:
                open_ports = []
            if open_ports:
                out["listening_ports"] = [{"port": p["port"], "open_to": p["open_to"]} for p in open_ports]
        events = _app_events(src, a)[-5:]
        if events:
            out["recent_events"] = [{k: v for k, v in e.items() if k != "ts"} for e in events]
        return out

    @mcp.tool(annotations=read_only)
    def read_logs(
        app: Annotated[str, Field(description="App name from list_apps")],
        lines: Annotated[int, Field(ge=1, le=200, description="How many lines to return (max 200)")] = 50,
        level: Annotated[Literal["all", "warnings", "errors"],
                         Field(description="'errors': errors and tracebacks only; 'warnings' adds warnings")] = "all",
        search: Annotated[str | None, Field(description="Only lines containing this text")] = None,
        since: Annotated[str | None, Field(description="Only lines from this time on: '30m', '2h' or '1d' ago, "
                                                       "'14:00', or '2026-12-16 14:00' (local time)")] = None,
        until: Annotated[str | None, Field(description="Only lines up to this time, same formats as since")] = None,
    ) -> dict[str, object]:
        """Read the end of an app's log. Secrets from the app's .env file are blanked out."""
        _src, a = reg.find(app)
        timed = bool(since or until)
        now = time.time()
        try:
            start = parse_when(since, now) if since else None
            end = parse_when(until, now, after=start) if until else None
        except ValueError as e:
            raise ToolError(str(e)) from e
        if start is not None and end is not None and end < start:
            raise ToolError("until is earlier than since")
        raw = tail_with_rotated(a.log_path) if timed else tail_lines(a.log_path)
        if not raw:
            return {"app": a.name, "log_file": str(a.log_path), "lines": [], "note": "The log is empty or missing"}
        oldest = None
        if timed:
            raw, oldest = between(raw, start, end)
            if oldest is None:
                return {"app": a.name, "log_file": str(a.log_path), "lines": [],
                        "note": "This log has no dates and times, so it can't be filtered by time. "
                                "Try again without since and until"}
        picked = filter_lines(raw, level=level, search=search, limit=lines, secrets=_secrets(a))
        out: dict[str, object] = {"app": a.name, "log_file": str(a.log_path), "lines": picked}
        if not picked:
            out["note"] = "No matching lines"
        if oldest is not None and (start is None or oldest > start):
            out["log_goes_back_to"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(oldest))
        return out

    @mcp.tool(annotations=read_only)
    def crash_report(
        hours: Annotated[float, Field(gt=0, le=24 * 30, description="How far back to look, in hours")] = 24,
    ) -> dict[str, object]:
        """What went wrong recently: crashes, failed restarts, stuck apps, the error that caused them and
        the log lines from just before."""
        since = time.time() - hours * 3600
        problems = []
        seen_sources = set()
        for src in reg.sources:
            if id(src) in seen_sources:
                continue
            seen_sources.add(id(src))
            found = [e for e in _app_events(src, since=since) if e["what"] in PROBLEM_KINDS]
            by_name = {a.name: a for a in src.list()} if found else {}
            for e in found[-CRASHES_WITH_LOG:]:
                a = by_name.get(str(e["app"]))
                before = _log_before(a, e["ts"]) if a else []
                if before:
                    e["log_before"] = before
            problems += [{k: v for k, v in e.items() if k != "ts"} for e in found]
        apps_down = []
        for _src, a in reg.all():
            if a.state in ("crashed", "restarting") or (a.state == "stopped" and a.last_exit_code not in (None, 0)):
                entry = a.summary()
                err = last_error(tail_lines(a.log_path, 256 * 1024), _secrets(a))
                if err:
                    entry["last_error_in_log"] = err
                apps_down.append(entry)
        out: dict[str, object] = {"hours": hours, "problems": problems[-50:],
                                  "apps_not_running_after_failure": apps_down}
        if not problems and not apps_down:
            out["summary"] = f"No crashes or failures in the last {hours:g} hours"
        if any(isinstance(s, ConfigSource) for s in reg.sources):
            out["note"] = ("Apps from the Inferni MCP config aren't watched while no AI app is open, so their "
                           "crashes only show up as stopped apps and errors in their logs")
        return out

    @mcp.tool(annotations=read_only)
    def pc_health(
        top_processes: Annotated[int, Field(ge=0, le=15, description="How many busy processes to list")] = 5,
    ) -> dict[str, object]:
        """This computer's health: CPU, memory, disk space, uptime, warnings and the busiest processes."""
        return _pc_health(top_processes)

    @mcp.tool(annotations=read_only)
    def list_ports(
        port: Annotated[int | None, Field(ge=1, le=65535, description="Only this port, to see what uses it")] = None,
    ) -> dict[str, object]:
        """Which app or program is listening on which TCP port, and whether other computers could reach it."""
        try:
            rows = ports.listening(_app_pids(reg), port)
        except ports.PortsError as e:
            raise ToolError(str(e)) from e
        out: dict[str, object] = {"ports": rows[:MAX_PORTS]}
        if len(rows) > MAX_PORTS:
            out["note"] = f"{len(rows) - MAX_PORTS} more not shown. Ask for one port to check it"
        elif not rows:
            out["note"] = f"Nothing is listening on port {port}" if port else "Nothing is listening"
        return out

    @mcp.tool(annotations=read_only)
    def action_history(
        limit: Annotated[int, Field(ge=1, le=100, description="How many actions to return")] = 20,
        app: Annotated[str | None, Field(description="Only this app")] = None,
    ) -> dict[str, object]:
        """What AI apps started, stopped or restarted through Inferni MCP, newest first, and whether it worked."""
        found = actions.recent(limit, app)
        return {"actions": found} if found else {"actions": [], "note": "Nothing recorded yet"}

    if cfg.allow_control:
        change = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=False)

        def _control(app: str, action: str) -> dict[str, object]:
            src, a = reg.find(app)
            try:
                message = src.control(a, action)
            except LaunchError as e:
                actions.record(action, a.name, False, redact(str(e), _secrets(a)))
                raise ToolError(f"Couldn't {action} {a.name}: {e}") from e
            actions.record(action, a.name, True, redact(message, _secrets(a)))
            return {"app": a.name, "action": action, "result": message}

        @mcp.tool(annotations=change)
        def start_app(app: Annotated[str, Field(description="App name from list_apps")]) -> dict[str, object]:
            """Start an app that isn't running."""
            return _control(app, "start")

        @mcp.tool(annotations=change)
        def stop_app(app: Annotated[str, Field(description="App name from list_apps")]) -> dict[str, object]:
            """Stop a running app."""
            return _control(app, "stop")

        @mcp.tool(annotations=change)
        def restart_app(app: Annotated[str, Field(description="App name from list_apps")]) -> dict[str, object]:
            """Restart an app (stop it if running, then start it). Also resets its crash counter in App Manager."""
            return _control(app, "restart")

    return mcp
