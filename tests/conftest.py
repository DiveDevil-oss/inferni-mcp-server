import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

SLEEPER = "import time\nprint('sleeper up', flush=True)\nwhile True: time.sleep(0.2)\n"


@pytest.fixture
def sleeper(tmp_path):
    """A real background process, killed after the test."""
    script = tmp_path / "sleeper.py"
    script.write_text(SLEEPER, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(0.3)
    yield proc
    try:
        proc.kill()
        proc.wait(5)
    except OSError:
        pass


@pytest.fixture(autouse=True)
def own_state_dir(tmp_path, monkeypatch):
    """Tests never touch the real saved state or action history."""
    monkeypatch.setenv("INFERNI_MCP_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def app_manager(tmp_path):
    """A fake Inferni App Manager folder with two bots and their logs."""
    root = tmp_path / "iam"
    for name in ("alpha", "beta"):
        (root / "bots" / name).mkdir(parents=True)
    (root / "bots.json").write_text(json.dumps({
        "alpha": {"working_dir": "bots/alpha", "entry": "main.py", "restart_limit": 5},
        "beta": {"working_dir": "bots/beta", "entry": "main.py"},
    }), encoding="utf-8")
    (root / "bots" / "alpha" / "bot.log").write_text(
        "2026-12-05 10:00:00 INFO    alpha: starting\n"
        "2026-12-05 10:00:01 WARNING alpha: slow reply\n"
        "2026-12-05 10:00:02 ERROR   alpha: login failed with token=SuperSecretValue123\n"
        "Traceback (most recent call last):\n"
        '  File "main.py", line 3, in <module>\n'
        "RuntimeError: boom\n"
        "2026-12-05 10:00:03 INFO    alpha: retrying\n", encoding="utf-8")
    (root / "bots" / "alpha" / ".env").write_text("DISCORD_TOKEN=abcdef123456ghij\nSHORT=x\n", encoding="utf-8")
    (root / "bots" / "alpha" / "status.json").write_text(json.dumps({"bot": "running", "ticks": 7}), encoding="utf-8")
    return root


def write_panel_state(root: Path, apps: dict, events=(), pid=None, updated=None, closed=False):
    (root / ".panel_state.json").write_text(json.dumps({
        "version": 1, "updated": updated if updated is not None else time.time(),
        "pid": pid if pid is not None else os.getpid(), "closed": closed,
        "apps": apps, "events": list(events)}), encoding="utf-8")


def create_time(pid: int) -> float:
    return psutil.Process(pid).create_time()
