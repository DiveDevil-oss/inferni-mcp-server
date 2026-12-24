"""Inferni App Manager on another computer, with a made-up snapshot command."""
import json
import sys

import pytest
from test_server import call, data

from inferni_mcp.config import Config, ConfigError, RemoteConfig, load_config

SNAP = {"bots": {"far bot": {"working_dir": "D:/far", "restart_limit": 9}, "off": {"working_dir": "D:/off"}},
        "state": {"updated": 1, "pid": 999999, "closed": False,
                  "apps": {"far bot": {"state": "running", "pid": 4, "started": 1}, "off": {"state": "stopped"}},
                  "events": []},
        "age": 0.5,
        "apps": {"far bot": {"log": "2026-12-05 10:00:00 INFO ok\n2026-12-05 10:00:02 ERROR it broke\n",
                             "health": {"ticks": 3}}}}


def remote(tmp_path, code):
    script = tmp_path / "snap.py"
    script.write_text(code, encoding="utf-8")
    return Config(allow_control=True, remotes={"FAR": RemoteConfig("FAR", [sys.executable, str(script)])})


def test_remote_apps_are_listed_and_their_logs_read(tmp_path):
    cfg = remote(tmp_path, f"print({json.dumps(json.dumps(SNAP))})")
    apps = {a["name"]: a for a in data(call(cfg, "list_apps"))["apps"]}
    assert apps["far bot"]["state"] == "running" and apps["far bot"]["computer"] == "FAR"
    assert apps["off"]["state"] == "stopped"
    status = data(call(cfg, "app_status", {"app": "far bot"}))
    assert status["folder"] == "D:/far" and status["health_report"] == {"ticks": 3}
    assert "it broke" in status["last_error_in_log"] and "listening_ports" not in status
    assert "it broke" in str(data(call(cfg, "read_logs", {"app": "far bot", "level": "errors"})))


def test_remote_apps_cannot_be_controlled(tmp_path):
    cfg = remote(tmp_path, f"print({json.dumps(json.dumps(SNAP))})")
    result = call(cfg, "stop_app", {"app": "far bot"})
    assert result.is_error and "only look" in str(result.content)


def test_a_computer_that_does_not_answer_is_a_note(tmp_path):
    cfg = remote(tmp_path, "import sys; sys.exit('no route')")
    out = data(call(cfg, "list_apps"))
    assert out["apps"] == [] and "no route" in str(out["notes"])


def test_a_closed_panel_is_not_shown_as_running(tmp_path):
    cfg = remote(tmp_path, f"print({json.dumps(json.dumps(dict(SNAP, age=500)))})")
    assert {a["state"] for a in data(call(cfg, "list_apps"))["apps"]} == {"stopped"}


def test_remote_config(tmp_path):
    f = tmp_path / "c.toml"
    f.write_text('[remotes.FAR]\ncommand = ["x", "y"]\n', encoding="utf-8")
    assert load_config(f).remotes["FAR"].command == ["x", "y"]
    f.write_text('[remotes.FAR]\ncommand = "x"\n', encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(f)


def test_another_manager_is_named(tmp_path):
    state = {"apps": {"far bot": {"state": "running", "pid": 4, "started": 1}, "off": {"state": "stopped"}}}
    cfg = remote(tmp_path, f"print({json.dumps(json.dumps(dict(SNAP, manager='AMP', state=state)))})")
    assert {a["managed_by"] for a in data(call(cfg, "list_apps"))["apps"]} == {"AMP on FAR"}
    assert data(call(cfg, "crash_report"))["problems"] == []
