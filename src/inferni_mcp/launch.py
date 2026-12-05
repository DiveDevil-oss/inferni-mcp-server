"""Start a program so it keeps running after Inferni MCP (and the AI app) closes.

AI apps run MCP servers inside a Windows "job" that kills every child process when the
AI app closes. A program the AI starts on purpose must survive that, so on Windows:

1. Ask Windows to start it outside the job (CREATE_BREAKAWAY_FROM_JOB). That only works
   if the job allows it.
2. Otherwise hand the launch to Task Scheduler: a one-off task, under the signed-in user,
   runs ``python -m inferni_mcp.launch <request.json>``. That helper is outside the job,
   starts the program and writes its PID back. The task is deleted straight after.

On Linux/macOS a new session (setsid) is enough.
"""
from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import psutil

CREATE_NEW_PROCESS_GROUP = 0x00000200
DETACHED_PROCESS = 0x00000008
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
TASK_FOLDER = "\\Inferni MCP\\"
HELPER_TIMEOUT_S = 25.0
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000


class LaunchError(RuntimeError):
    pass


def in_job(pid: int | None = None) -> bool:
    """True if this process (or ``pid``) is inside a Windows job."""
    if os.name != "nt":
        return False
    result = ctypes.c_int(0)
    k32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    k32.GetCurrentProcess.restype = ctypes.c_void_p
    k32.OpenProcess.restype = ctypes.c_void_p
    if pid is None:
        handle, close = k32.GetCurrentProcess(), False
    else:
        handle, close = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid), True
        if not handle:
            return False
    try:
        ok = k32.IsProcessInJob(ctypes.c_void_p(handle), None, ctypes.byref(result))
    finally:
        if close:
            k32.CloseHandle(ctypes.c_void_p(handle))
    return bool(ok and result.value)


def _popen(cmd: list[str], cwd: Path, log: Path | None, gui: bool, breakaway: bool) -> int:
    kwargs: dict = {"cwd": str(cwd), "stdin": subprocess.DEVNULL, "close_fds": True}
    handle = None
    if log is not None:
        log.parent.mkdir(parents=True, exist_ok=True)
        handle = open(log, "ab", buffering=0)
        kwargs["stdout"] = handle
        kwargs["stderr"] = subprocess.STDOUT
    else:
        kwargs["stdout"] = kwargs["stderr"] = subprocess.DEVNULL
    if os.name == "nt":
        flags = CREATE_NEW_PROCESS_GROUP | (0 if gui else CREATE_NO_WINDOW)
        if breakaway:
            flags |= CREATE_BREAKAWAY_FROM_JOB
        kwargs["creationflags"] = flags
        env = dict(os.environ)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env["PYTHONUNBUFFERED"] = "1"
        kwargs["env"] = env
    else:
        kwargs["start_new_session"] = True
    try:
        proc = subprocess.Popen(cmd, **kwargs)
    finally:
        if handle is not None:
            handle.close()
    return proc.pid


def _helper_python() -> str:
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    return str(pythonw if pythonw.exists() else exe)


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def _via_task_scheduler(cmd: list[str], cwd: Path, log: Path | None, gui: bool, work_dir: Path) -> int:
    work_dir.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:12]
    req = work_dir / f"launch-{job_id}.json"
    res = work_dir / f"launch-{job_id}.result.json"
    req.write_text(json.dumps({"cmd": cmd, "cwd": str(cwd), "log": str(log) if log else None,
                               "gui": gui, "result": str(res)}), encoding="utf-8")
    task = f"launch-{job_id}"
    helper_args = f'-m inferni_mcp.launch "{req}"'
    script = (
        "$ErrorActionPreference='Stop';"
        f"$a=New-ScheduledTaskAction -Execute {_ps_quote(_helper_python())} -Argument {_ps_quote(helper_args)};"
        "$p=New-ScheduledTaskPrincipal -UserId ([Security.Principal.WindowsIdentity]::GetCurrent().Name) "
        "-LogonType Interactive -RunLevel Limited;"
        "$s=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
        "-ExecutionTimeLimit ([TimeSpan]::Zero);"
        f"Register-ScheduledTask -TaskPath {_ps_quote(TASK_FOLDER)} -TaskName {_ps_quote(task)} "
        "-Action $a -Principal $p -Settings $s -Force | Out-Null;"
        f"Start-ScheduledTask -TaskPath {_ps_quote(TASK_FOLDER)} -TaskName {_ps_quote(task)}"
    )
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                           capture_output=True, text=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        if r.returncode != 0:
            raise LaunchError(f"Task Scheduler refused the launch: {(r.stderr or r.stdout).strip()[:300]}")
        deadline = time.time() + HELPER_TIMEOUT_S
        while time.time() < deadline:
            if res.exists():
                try:
                    data = json.loads(res.read_text(encoding="utf-8"))
                except ValueError:
                    time.sleep(0.2)
                    continue
                if data.get("error"):
                    raise LaunchError(data["error"])
                return int(data["pid"])
            time.sleep(0.2)
        raise LaunchError("The launch helper didn't report back in time")
    finally:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        f"Unregister-ScheduledTask -TaskPath {_ps_quote(TASK_FOLDER)} -TaskName {_ps_quote(task)} "
                        "-Confirm:$false -ErrorAction SilentlyContinue"],
                       capture_output=True, timeout=30, creationflags=CREATE_NO_WINDOW)
        for p in (req, res):
            try:
                p.unlink()
            except OSError:
                pass


def spawn_detached(cmd: list[str], cwd: Path, log: Path | None = None, gui: bool = False,
                   work_dir: Path | None = None) -> int:
    """Start ``cmd`` so it outlives this process. Returns its PID. Output goes to ``log``."""
    if not cwd.is_dir():
        raise LaunchError(f"Folder not found: {cwd}")
    if os.name != "nt" or not in_job():
        return _popen(cmd, cwd, log, gui, breakaway=False)
    try:
        pid = _popen(cmd, cwd, log, gui, breakaway=True)
    except OSError:
        pid = None  # the job doesn't allow breaking away
    if pid is not None:
        if not in_job(pid):
            return pid
        # Some jobs accept the breakaway flag but keep the process anyway. Undo and use the scheduler.
        try:
            psutil.Process(pid).kill()
        except psutil.Error:
            pass
    from .config import state_dir
    return _via_task_scheduler(cmd, cwd, log, gui, work_dir or state_dir() / "launch")


def process_matches(pid: int, create_time: float) -> bool:
    """True if ``pid`` is still the same process (not a recycled PID)."""
    try:
        proc = psutil.Process(pid)
        if abs(proc.create_time() - create_time) >= 1.0:
            return False
        # On Linux/macOS a program that has exited stays a "zombie" until its parent collects it.
        return proc.status() != psutil.STATUS_ZOMBIE
    except (psutil.Error, ValueError, TypeError):
        return False


def _helper_main(request_path: str) -> int:
    """Run by the scheduled task, outside the AI app's job."""
    req = json.loads(Path(request_path).read_text(encoding="utf-8"))
    result = Path(req["result"])
    try:
        pid = _popen(req["cmd"], Path(req["cwd"]), Path(req["log"]) if req.get("log") else None,
                     bool(req.get("gui")), breakaway=False)
        out = {"pid": pid}
    except OSError as e:
        out = {"error": f"Couldn't start {req['cmd'][0]}: {e}"}
    tmp = result.with_suffix(".tmp")
    tmp.write_text(json.dumps(out), encoding="utf-8")
    tmp.replace(result)
    return 0


if __name__ == "__main__":
    sys.exit(_helper_main(sys.argv[1]))
