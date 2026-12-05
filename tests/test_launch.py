"""Apps started through Inferni MCP must outlive the AI app, which runs MCP servers in a Windows
job that kills everything inside it when the AI app closes."""
import ctypes
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from inferni_mcp.launch import process_matches, spawn_detached

WORKER = """
import sys, time, pathlib
time.sleep(1.5)  # the test puts this process in the job meanwhile
from inferni_mcp.launch import spawn_detached
d = pathlib.Path(sys.argv[1])
pid = spawn_detached([sys.executable, "-c", "import time; time.sleep(60)"], d, work_dir=d / "work")
(d / "pid.tmp").write_text(str(pid)); (d / "pid.tmp").replace(d / "pid")
time.sleep(60)
"""


def test_spawned_process_survives_parent_exit(tmp_path):
    pid = spawn_detached([sys.executable, "-c", "import time; time.sleep(30)"], tmp_path, log=tmp_path / "x.log")
    try:
        assert process_matches(pid, psutil.Process(pid).create_time())
    finally:
        psutil.Process(pid).kill()


@pytest.mark.skipif(os.name != "nt", reason="Windows jobs only")
@pytest.mark.parametrize("allow_breakaway", [True, False], ids=["job-allows-breakaway", "locked-job"])
def test_started_app_survives_the_ai_app_closing(tmp_path, allow_breakaway):
    from ctypes import wintypes as w

    class Basic(ctypes.Structure):
        _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", w.DWORD), ("c", ctypes.c_size_t),
                    ("d", ctypes.c_size_t), ("e", w.DWORD), ("f", ctypes.c_size_t), ("g", w.DWORD), ("h", w.DWORD)]

    class Extended(ctypes.Structure):
        _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("p", ctypes.c_size_t), ("q", ctypes.c_size_t),
                    ("r", ctypes.c_size_t), ("s", ctypes.c_size_t)]

    k32 = ctypes.windll.kernel32
    k32.CreateJobObjectW.restype = w.HANDLE
    k32.OpenProcess.restype = w.HANDLE
    job = k32.CreateJobObjectW(None, None)
    info = Extended()
    info.Basic.LimitFlags = 0x2000 | (0x800 if allow_breakaway else 0)  # KILL_ON_JOB_CLOSE, BREAKAWAY_OK
    assert k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))

    script = tmp_path / "worker.py"
    script.write_text(WORKER, encoding="utf-8")
    worker = subprocess.Popen([sys.executable, str(script), str(tmp_path)])
    handle = k32.OpenProcess(0x1F0FFF, False, worker.pid)
    assert k32.AssignProcessToJobObject(job, handle)
    k32.CloseHandle(handle)
    pid_file = Path(tmp_path / "pid")
    deadline = time.time() + 45
    while not pid_file.exists() and time.time() < deadline and worker.poll() is None:
        time.sleep(0.25)
    assert pid_file.exists(), "the worker never started the app"
    pid = int(pid_file.read_text())

    k32.CloseHandle(job)  # the AI app closes: everything still in the job is killed
    worker.wait(timeout=10)
    time.sleep(0.5)
    try:
        assert psutil.pid_exists(pid), "the started app was killed along with the AI app"
    finally:
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass
