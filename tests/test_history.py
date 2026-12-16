"""Log time filters, logs before a crash, ports and the action history."""
import os
import socket
import time
from datetime import datetime

import psutil
import pytest
from conftest import create_time, write_panel_state
from test_server import call, data

from inferni_mcp import actions, ports
from inferni_mcp.apps import AppManagerSource
from inferni_mcp.config import Config
from inferni_mcp.launch import LaunchError
from inferni_mcp.logs import between, line_time, parse_when


def at(text: str) -> float:
    return datetime.fromisoformat(text).timestamp()


def stamp(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


@pytest.mark.parametrize("line", [
    "2026-12-05 10:00:02 ERROR alpha: x", "[2026-12-05T10:00:02] x", "2026-12-05 10:00:02,000 x",
    "INFO 2026-12-05 10:00:02 x", "[INFO] 2026-12-05 10:00:02 x", '{"time": "2026-12-05T10:00:02", "msg": "x"}',
])
def test_line_time_reads_common_formats(line):
    assert line_time(line) == at("2026-12-05 10:00:02")


def test_line_time_knows_zones_and_ignores_other_lines():
    assert line_time("2026-12-05T10:00:02Z x") == at("2026-12-05T10:00:02+00:00")
    for line in ("Traceback (most recent call last):", "next run is on 2026-12-05 10:00:02",
                 "2026-99-99 10:00:00 x", ""):
        assert line_time(line) is None


def test_parse_when():
    now = at("2026-12-16 09:00:00")
    assert parse_when("30m", now) == now - 1800
    assert parse_when("2 hours ago", now) == now - 7200
    assert parse_when("1d", now) == now - 86400
    assert parse_when("08:00", now) == at("2026-12-16 08:00")
    assert parse_when("14:00", now) == at("2026-12-15 14:00")          # hasn't happened today yet
    assert parse_when("01:00", now, after=at("2026-12-15 22:00")) == at("2026-12-16 01:00")
    assert parse_when("2026-12-01 10:00", now) == at("2026-12-01 10:00")
    for bad in ("yesterday-ish", "25:00", ""):
        with pytest.raises(ValueError, match="Can't read the time"):
            parse_when(bad, now)


def test_between_keeps_tracebacks_with_their_line():
    lines = ["no time yet", "2026-12-05 10:00:00 a", "2026-12-05 10:00:02 ERROR b", "Traceback", "  File x",
             "2026-12-05 10:00:03 c"]
    picked, oldest = between(lines, at("2026-12-05 10:00:01"), at("2026-12-05 10:00:02"))
    assert picked == lines[2:5] and oldest == at("2026-12-05 10:00:00")
    assert between(["x", "y"], 0, None) == ([], None)


def test_read_logs_by_time(app_manager):
    cfg = Config(app_manager=app_manager)
    out = data(call(cfg, "read_logs", {"app": "alpha", "since": "2026-12-05 10:00:02", "until": "2026-12-05 10:00:02"}))
    assert len(out["lines"]) == 4 and "SuperSecret" not in str(out)
    out = data(call(cfg, "read_logs", {"app": "alpha", "since": "2026-12-01"}))
    assert out["log_goes_back_to"] == "2026-12-05 10:00:00"
    assert call(cfg, "read_logs", {"app": "alpha", "since": "soon"}).is_error
    assert call(cfg, "read_logs", {"app": "alpha", "since": "2026-12-05", "until": "2026-12-01"}).is_error


def test_read_logs_by_time_looks_in_the_rotated_log_and_explains_logs_without_times(app_manager):
    folder = app_manager / "bots" / "alpha"
    (folder / "bot.log.1").write_text("2026-12-04 09:00:00 INFO older\n", encoding="utf-8")
    cfg = Config(app_manager=app_manager)
    out = data(call(cfg, "read_logs", {"app": "alpha", "until": "2026-12-04 12:00"}))
    assert out["lines"] == ["2026-12-04 09:00:00 INFO older"]
    (app_manager / "bots" / "beta" / "bot.log").write_text("hello\n", encoding="utf-8")
    assert "no dates" in data(call(cfg, "read_logs", {"app": "beta", "since": "1h"}))["note"]


def test_crash_report_shows_the_log_from_just_before(app_manager):
    crash = time.time() - 600
    (app_manager / "bots" / "beta" / "bot.log").write_text(
        f"{stamp(crash - 7200)} INFO long ago\n{stamp(crash - 5)} INFO token=SuperSecretValue123\n"
        f"{stamp(crash - 2)} ERROR boom\nRuntimeError: boom\n{stamp(crash + 5)} INFO restarted\n", encoding="utf-8")
    write_panel_state(app_manager, {"beta": {"state": "running"}}, events=[
        {"ts": crash, "bot": "beta", "kind": "crashed", "message": "beta crashed"}])
    problem = data(call(Config(app_manager=app_manager), "crash_report"))["problems"][0]
    assert len(problem["log_before"]) == 3 and problem["log_before"][-1] == "RuntimeError: boom"
    assert "SuperSecret" not in str(problem) and "ts" not in problem


@pytest.fixture
def open_port():
    with socket.create_server(("127.0.0.1", 0)) as s:
        yield s.getsockname()[1]


def test_list_ports_names_the_app(app_manager, open_port):
    write_panel_state(app_manager, {"alpha": {"state": "running", "pid": os.getpid(),
                                              "started": create_time(os.getpid())}})
    cfg = Config(app_manager=app_manager)
    row = data(call(cfg, "list_ports", {"port": open_port}))["ports"][0]
    assert (row["app"], row["pid"], row["open_to"]) == ("alpha", os.getpid(), "this computer only")
    assert data(call(cfg, "list_ports"))["ports"][0]["app"] == "alpha"       # known apps first
    status = data(call(cfg, "app_status", {"app": "alpha"}))
    assert {"port": open_port, "open_to": "this computer only"} in status["listening_ports"]


def test_a_child_process_counts_as_its_app(open_port):
    parent = psutil.Process().ppid()
    assert ports.listening({parent: "launcher"}, open_port)[0]["app"] == "launcher"


def test_ports_refused_by_the_system_is_a_clear_error(monkeypatch):
    def refuse(kind):
        raise psutil.AccessDenied()
    monkeypatch.setattr(psutil, "net_connections", refuse)
    r = call(Config(), "list_ports")
    assert r.is_error and "didn't allow" in r.content[0].text


def test_control_is_recorded_whether_it_works_or_not(app_manager, monkeypatch):
    def control(self, app, action):
        if action == "stop":
            raise LaunchError("no, token=SuperSecretValue123")
        return "Started"
    monkeypatch.setattr(AppManagerSource, "control", control)
    cfg = Config(app_manager=app_manager, allow_control=True)
    assert "Nothing" in data(call(cfg, "action_history"))["note"]
    call(cfg, "start_app", {"app": "alpha"})
    assert call(cfg, "stop_app", {"app": "beta"}).is_error
    got = data(call(cfg, "action_history"))["actions"]
    assert [(a["action"], a["app"], a["ok"]) for a in got] == [("stop", "beta", False), ("start", "alpha", True)]
    assert "SuperSecret" not in actions.history_file().read_text(encoding="utf-8")
    assert len(data(call(cfg, "action_history", {"app": "ALPHA"}))["actions"]) == 1


def test_history_survives_damage_is_trimmed_and_never_raises(tmp_path, monkeypatch):
    path = tmp_path / "a.jsonl"
    path.write_text('not json\n{"ts": 1}\n', encoding="utf-8")
    monkeypatch.setattr(actions, "TRIM_BYTES", 1000)
    monkeypatch.setattr(actions, "KEEP", 5)
    for i in range(30):
        actions.record("start", f"app{i}", True, "ok", path)
    assert actions.recent(1, path=path)[0]["app"] == "app29"
    assert path.stat().st_size <= 1100
    actions.record("start", "x", True, "ok", tmp_path)      # a folder: can't be written
