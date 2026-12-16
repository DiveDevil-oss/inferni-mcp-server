"""The tools as an AI app sees them, through a real MCP client (in memory)."""
import time

import anyio
from conftest import write_panel_state
from mcp.client import Client

from inferni_mcp.config import Config
from inferni_mcp.server import build_server


def call(cfg, tool, args=None):
    async def run():
        async with Client(build_server(cfg)) as c:
            return await c.call_tool(tool, args or {})
    return anyio.run(run)


def tool_names(cfg):
    async def run():
        async with Client(build_server(cfg)) as c:
            return {t.name: t for t in (await c.list_tools()).tools}
    return anyio.run(run)


def data(result):
    assert not result.is_error, result.content[0].text
    sc = result.structured_content
    return sc["result"] if set(sc) == {"result"} else sc


def test_read_only_by_default_and_control_tools_only_when_allowed(app_manager):
    ro = tool_names(Config(app_manager=app_manager))
    assert set(ro) == {"list_apps", "app_status", "read_logs", "crash_report", "pc_health",
                       "list_ports", "action_history"}
    assert all(t.annotations.read_only_hint for t in ro.values())
    rw = tool_names(Config(app_manager=app_manager, allow_control=True))
    assert {"start_app", "stop_app", "restart_app"} <= set(rw)
    assert rw["stop_app"].annotations.destructive_hint is True


def test_list_apps_and_helpful_notes(app_manager, tmp_path):
    out = data(call(Config(app_manager=app_manager), "list_apps"))
    assert [a["name"] for a in out["apps"]] == ["alpha", "beta"] and out["can_control"] is False
    empty = data(call(Config(), "list_apps"))
    assert empty["apps"] == [] and "No apps are set up" in empty["notes"][0]
    missing = data(call(Config(app_manager=tmp_path / "nope"), "list_apps"))
    assert "not found" in missing["notes"][0]


def test_read_logs_filters_and_hides_secrets(app_manager):
    cfg = Config(app_manager=app_manager)
    out = data(call(cfg, "read_logs", {"app": "ALPHA", "level": "errors"}))
    text = "\n".join(out["lines"])
    assert "RuntimeError: boom" in text and "INFO" not in text
    assert "SuperSecretValue123" not in text and "[redacted]" in text
    assert data(call(cfg, "read_logs", {"app": "beta"}))["note"] == "The log is empty or missing"


def test_app_status_has_health_last_error_and_events(app_manager):
    write_panel_state(app_manager, {"alpha": {"state": "crashed", "last_exit_code": 1, "restarts": 5,
                                              "restart_limit": 5}},
                      events=[{"ts": time.time() - 60, "bot": "alpha", "kind": "gave_up",
                               "message": "alpha crashed (exit 1) — restart limit (5) reached, giving up"}])
    out = data(call(Config(app_manager=app_manager), "app_status", {"app": "alpha"}))
    assert out["state"] == "crashed" and out["last_exit_code"] == 1
    assert out["health_report"] == {"bot": "running", "ticks": 7}
    assert out["last_error_in_log"] == "RuntimeError: boom"
    assert out["recent_events"][0]["what"] == "gave_up"


def test_crash_report_window(app_manager):
    old, new = time.time() - 48 * 3600, time.time() - 600
    write_panel_state(app_manager, {"alpha": {"state": "running"}, "beta": {"state": "stopped"}}, events=[
        {"ts": old, "bot": "alpha", "kind": "crashed", "message": "old crash"},
        {"ts": new, "bot": "beta", "kind": "crashed", "message": "beta crashed (exit 1)"},
        {"ts": new, "bot": "beta", "kind": "started", "message": "fine"},
    ])
    out = data(call(Config(app_manager=app_manager), "crash_report", {"hours": 24}))
    assert [p["message"] for p in out["problems"]] == ["beta crashed (exit 1)"]
    quiet = data(call(Config(app_manager=app_manager), "crash_report", {"hours": 0.01}))
    assert "No crashes" in quiet["summary"]


def test_unknown_app_lists_the_real_names(app_manager):
    r = call(Config(app_manager=app_manager), "read_logs", {"app": "gamma"})
    assert r.is_error and "alpha, beta" in r.content[0].text


def test_bad_arguments_are_rejected(app_manager):
    r = call(Config(app_manager=app_manager), "read_logs", {"app": "alpha", "lines": 5000})
    assert r.is_error


def test_pc_health_reports_the_basics():
    out = data(call(Config(), "pc_health", {"top_processes": 3}))
    assert {"cpu_percent", "memory_used_percent", "disks", "uptime", "warnings"} <= out.keys()
    assert 1 <= len(out["top_processes"]) <= 6
