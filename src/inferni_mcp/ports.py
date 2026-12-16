"""Which program, and which known app, is listening on which network port."""
from __future__ import annotations

import ipaddress
import socket
from collections.abc import Mapping

import psutil


class PortsError(RuntimeError):
    """The system wouldn't say which ports are in use."""


def _reach(ip: str) -> str:
    """Who can connect, as far as the address says (a firewall may still block it)."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return ip
    if addr.is_loopback:
        return "this computer only"
    return "all networks" if addr.is_unspecified else ip


def _owner(pid: int, app_pids: Mapping[int, str]) -> str | None:
    """The app a process belongs to: itself, or the nearest parent that is a known app."""
    if pid in app_pids:
        return app_pids[pid]
    try:
        for parent in psutil.Process(pid).parents():
            if parent.pid in app_pids:
                return app_pids[parent.pid]
    except (psutil.Error, OSError):
        pass
    return None


def listening(app_pids: Mapping[int, str] | None = None, port: int | None = None) -> list[dict[str, object]]:
    """Listening TCP ports, known apps first. ``app_pids`` maps a PID to its app name."""
    app_pids = app_pids or {}
    try:
        conns = psutil.net_connections(kind="tcp")
    except (psutil.Error, OSError) as e:
        raise PortsError(f"This computer didn't allow reading the open ports: {e}") from e
    found: dict[tuple[int, int | None], set[str]] = {}
    for c in conns:
        if c.status != psutil.CONN_LISTEN or not c.laddr or (port is not None and c.laddr.port != port):
            continue
        if c.family not in (socket.AF_INET, socket.AF_INET6):
            continue
        found.setdefault((c.laddr.port, c.pid), set()).add(_reach(c.laddr.ip))
    names: dict[int, tuple[str | None, str | None]] = {}
    rows = []
    for (number, pid), reach in found.items():
        row: dict[str, object] = {"port": number, "open_to": ", ".join(sorted(reach))}
        if pid is not None:
            if pid not in names:
                try:
                    process = psutil.Process(pid).name()
                except (psutil.Error, OSError):
                    process = None
                names[pid] = (process, _owner(pid, app_pids))
            process, app = names[pid]
            row["pid"] = pid
            if process:
                row["process"] = process
            if app:
                row["app"] = app
        rows.append(row)
    return sorted(rows, key=lambda r: ("app" not in r, r["port"]))
