import json
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest
from conftest import create_time, write_panel_state

from inferni_mcp.apps import AppManagerSource, ConfigSource
from inferni_mcp.config import AppConfig
from inferni_mcp.launch import LaunchError, process_matches


# ---------------------------------------------------------------- App Manager
def test_panel_state_is_used_when_the_panel_is_running(app_manager):
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": 123, "started": time.time() - 90,
                                              "cpu_percent": 1.5, "memory_bytes": 50 * 1024 * 1024,
                                              "restarts": 1, "restart_limit": 5}})
    src = AppManagerSource(app_manager)
    apps = {a.name: a for a in src.list()}
    assert apps["alpha"].state == "running" and apps["alpha"].cpu_percent == 1.5
    s = apps["alpha"].summary()
    assert s["restarts"] == "1/5" and s["memory_mb"] == 50.0 and s["uptime"].startswith("1m")
    assert apps["beta"].state == "stopped"
    assert src.health(apps["alpha"]) == {"bot": "running", "ticks": 7}


@pytest.mark.parametrize("kwargs", [{"closed": True}, {"updated": 0}, {"pid": 999_999_999}])
def test_closed_stale_or_dead_panels_are_ignored(app_manager, kwargs):
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": 1}}, **kwargs)
    src = AppManagerSource(app_manager)
    assert src.panel_state() is None
    alpha = next(a for a in src.list() if a.name == "alpha")
    assert alpha.state == "stopped" and "closed" in alpha.note


def test_apps_left_running_by_a_closed_panel_are_still_seen(app_manager, sleeper):
    (app_manager / ".runtime.json").write_text(json.dumps({"alpha": {
        "pid": sleeper.pid, "create_time": create_time(sleeper.pid), "started": time.time(),
        "working_dir": "bots/alpha"}}), encoding="utf-8")
    alpha = next(a for a in AppManagerSource(app_manager).list() if a.name == "alpha")
    assert alpha.state == "running" and alpha.pid == sleeper.pid
    assert "nothing is supervising" in alpha.note


def _fake_panel(root, message="OK", after=None, seen=None, delay=0.3):
    """Answers the first request like the real panel's bridge, then (after a delay) reports new app states."""
    def run():
        req_dir = root / ".requests"
        for _ in range(200):
            files = list(req_dir.glob("*.json")) if req_dir.exists() else []
            if files:
                if seen is not None:
                    seen.update(json.loads(files[0].read_text(encoding="utf-8")))
                (root / ".responses").mkdir(exist_ok=True)
                (root / ".responses" / files[0].name).write_text(
                    json.dumps({"ok": True, "message": message}), encoding="utf-8")
                files[0].unlink()
                if after is not None:
                    time.sleep(delay)
                    write_panel_state(root, after)
                return
            time.sleep(0.05)
    t = threading.Thread(target=run)
    t.start()
    return t


def test_control_goes_through_the_panel_and_waits_for_the_result(app_manager):
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": 111}})
    src = AppManagerSource(app_manager)
    seen = {}
    t = _fake_panel(app_manager, "Restarting…", after={"alpha": {"state": "running", "pid": 222}}, seen=seen)
    alpha = next(a for a in src.list() if a.name == "alpha")
    assert src.control(alpha, "restart") == "Restarted, running as PID 222"
    t.join()
    assert seen["action"] == "restart" and seen["bot"] == "alpha" and seen["from"] == "inferni-mcp"
    assert not list((app_manager / ".responses").glob("*.json"))


def test_stop_waits_until_the_app_has_stopped(app_manager):
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": 111}})
    src = AppManagerSource(app_manager)
    t = _fake_panel(app_manager, "Stopping…", after={"alpha": {"state": "stopped", "last_exit_code": 0}}, delay=1.0)
    alpha = next(a for a in src.list() if a.name == "alpha")
    started = time.time()
    assert src.control(alpha, "stop") == "Stopped"
    assert time.time() - started >= 0.9  # it waited for the panel instead of returning "Stopping…"
    t.join()


def test_an_app_that_crashes_on_start_is_an_error(app_manager):
    write_panel_state(app_manager, {"alpha": {"state": "stopped"}})
    src = AppManagerSource(app_manager)
    t = _fake_panel(app_manager, "Starting…", after={"alpha": {"state": "crashed", "last_exit_code": 1}})
    with pytest.raises(LaunchError, match="exit code 1"):
        src.control(next(a for a in src.list() if a.name == "alpha"), "start")
    t.join()


def test_a_slow_app_gets_a_clear_note_instead_of_hanging(app_manager, monkeypatch):
    monkeypatch.setattr("inferni_mcp.apps.SETTLE_TIMEOUT_S", 1.0)
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": 111}})
    src = AppManagerSource(app_manager)
    t = _fake_panel(app_manager, "Stopping…", after={"alpha": {"state": "stopping", "pid": 111}})
    result = src.control(next(a for a in src.list() if a.name == "alpha"), "stop")
    assert "still shows as stopping" in result
    t.join()


def test_a_refused_request_becomes_an_error(app_manager, monkeypatch):
    write_panel_state(app_manager, {})
    src = AppManagerSource(app_manager)

    def answer():
        for _ in range(100):
            files = list((app_manager / ".requests").glob("*.json"))
            if files:
                (app_manager / ".responses").mkdir(exist_ok=True)
                (app_manager / ".responses" / files[0].name).write_text(
                    json.dumps({"ok": False, "message": "Entry not found: main.py"}), encoding="utf-8")
                return
            time.sleep(0.05)

    threading.Thread(target=answer).start()
    with pytest.raises(LaunchError, match="Entry not found"):
        src.control(next(iter(src.list())), "start")


def test_closed_panel_is_opened_before_a_request(app_manager, monkeypatch):
    src = AppManagerSource(app_manager)
    opened = []
    monkeypatch.setattr(src, "_launch_panel", lambda: (opened.append(True), write_panel_state(app_manager, {})))
    monkeypatch.setattr("inferni_mcp.apps.REQUEST_TIMEOUT_S", 0.3)
    with pytest.raises(LaunchError, match="didn't answer"):
        src.control(next(iter(src.list())), "start")
    assert opened == [True]
    assert not list((app_manager / ".requests").glob("*.json"))  # unanswered request is withdrawn


# ---------------------------------------------------------------- config apps
def _cfg_app(tmp_path: Path, name="worker", code="import time\nprint('hello', flush=True)\ntime.sleep(60)\n"):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "main.py").write_text(code, encoding="utf-8")
    return AppConfig(name=name, command=[sys.executable, "main.py"], cwd=folder, log=folder / "app.log")


def test_config_app_start_status_and_stop(tmp_path):
    cfg = _cfg_app(tmp_path)
    src = ConfigSource({"worker": cfg}, state_file=tmp_path / "state.json")
    app = src.list()[0]
    assert app.state == "stopped"
    assert src.control(app, "start").startswith("Started PID")
    app = src.list()[0]
    assert app.state == "running" and app.memory_bytes
    pid = app.pid
    assert "Already running" in src.control(app, "start")
    for _ in range(20):
        if "hello" in cfg.log.read_text(encoding="utf-8"):
            break
        time.sleep(0.1)
    assert "hello" in cfg.log.read_text(encoding="utf-8")
    assert src.control(app, "stop").startswith("Stopped")
    assert not psutil.pid_exists(pid) or psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    assert src.list()[0].state == "stopped"


def test_config_app_restart_gets_a_new_pid(tmp_path):
    src = ConfigSource({"worker": _cfg_app(tmp_path)}, state_file=tmp_path / "state.json")
    src.control(src.list()[0], "start")
    first = src.list()[0].pid
    assert "started pid" in src.control(src.list()[0], "restart")
    second = src.list()[0].pid
    assert second and second != first
    src.control(src.list()[0], "stop")


def test_an_app_that_dies_at_once_is_reported(tmp_path):
    src = ConfigSource({"bad": _cfg_app(tmp_path, "bad", "raise SystemExit(3)\n")}, state_file=tmp_path / "s.json")
    with pytest.raises(LaunchError, match="exited"):
        src.control(src.list()[0], "start")


def test_recycled_pids_are_not_mistaken_for_the_app(sleeper):
    assert process_matches(sleeper.pid, create_time(sleeper.pid))
    assert not process_matches(sleeper.pid, create_time(sleeper.pid) - 100)
