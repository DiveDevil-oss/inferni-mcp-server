"""PC health: CPU, memory, disks, uptime and the busiest processes."""
from __future__ import annotations

import os
import platform
import time

import psutil

GB = 1024 ** 3


def _gb(n: float) -> float:
    return round(n / GB, 1)


def human_duration(seconds: float) -> str:
    seconds = int(max(0, seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"


def _os_name() -> str:
    """platform.release() says "10" on Windows 11; the build number tells them apart."""
    if platform.system() == "Windows":
        build = int((platform.version().split(".") + ["0", "0", "0"])[2] or 0)
        return f"Windows {'11' if build >= 22000 else platform.release()} (build {build})"
    return f"{platform.system()} {platform.release()}"


def disks() -> list[dict[str, object]]:
    out = []
    for part in psutil.disk_partitions(all=False):
        if os.name == "nt" and ("cdrom" in part.opts or not part.fstype):
            continue
        if part.fstype in ("squashfs", "tmpfs", "devtmpfs", "overlay"):
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        out.append({"drive": part.mountpoint, "used_percent": round(u.percent), "free_gb": _gb(u.free),
                    "total_gb": _gb(u.total)})
    return out


def top_processes(n: int = 5, sample_s: float = 0.5) -> list[dict[str, object]]:
    """The n processes using the most CPU (sampled over sample_s) and memory."""
    procs = []
    for p in psutil.process_iter(["pid", "name"]):
        try:
            p.cpu_percent(None)
            procs.append(p)
        except psutil.Error:
            pass
    time.sleep(sample_s)
    cores = psutil.cpu_count() or 1
    rows = []
    for p in procs:
        try:
            if p.pid == 0:
                continue
            cpu = p.cpu_percent(None) / cores
            mem = p.memory_info().rss
            rows.append({"name": p.info["name"], "pid": p.pid, "cpu_percent": round(cpu, 1),
                         "memory_mb": round(mem / 1024 / 1024)})
        except psutil.Error:
            pass
    by_cpu = sorted(rows, key=lambda r: r["cpu_percent"], reverse=True)[:n]
    by_mem = sorted(rows, key=lambda r: r["memory_mb"], reverse=True)[:n]
    seen, out = set(), []
    for r in by_cpu + by_mem:
        if r["pid"] not in seen:
            seen.add(r["pid"])
            out.append(r)
    return out


def pc_health(top_n: int = 5) -> dict[str, object]:
    top_n = max(0, min(int(top_n), 15))
    vm = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=0.5)
    boot = psutil.boot_time()
    data: dict[str, object] = {
        "computer": platform.node(),
        "os": _os_name(),
        "uptime": human_duration(time.time() - boot),
        "cpu_percent": round(cpu),
        "cpu_cores": psutil.cpu_count(),
        "memory_used_percent": round(vm.percent),
        "memory_used_gb": _gb(vm.total - vm.available),
        "memory_total_gb": _gb(vm.total),
        "disks": disks(),
    }
    warnings = []
    if cpu >= 90:
        warnings.append(f"CPU is very busy ({round(cpu)}%)")
    if vm.percent >= 90:
        warnings.append(f"memory is almost full ({round(vm.percent)}%)")
    for d in data["disks"]:  # type: ignore[union-attr]
        if d["used_percent"] >= 90:
            warnings.append(f"disk {d['drive']} is {d['used_percent']}% full")
    data["warnings"] = warnings
    if top_n:
        data["top_processes"] = top_processes(top_n)
    return data
