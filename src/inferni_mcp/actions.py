"""A short history of what the AI started, stopped and restarted, kept on this computer only."""
from __future__ import annotations

import json
import time
from pathlib import Path

from .config import log, state_dir

KEEP = 500                       # newest entries kept when the file is trimmed
TRIM_BYTES = 256 * 1024
MAX_RESULT_CHARS = 300


def history_file() -> Path:
    return state_dir() / "actions.jsonl"


def record(action: str, app: str, ok: bool, result: str, path: Path | None = None) -> None:
    """Add one entry. Never raises: a full disk must not make a working start or stop look failed."""
    path = path or history_file()
    entry = {"ts": round(time.time(), 1), "action": action, "app": app, "ok": ok, "result": result[:MAX_RESULT_CHARS]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if path.stat().st_size > TRIM_BYTES:
            newest = path.read_text(encoding="utf-8", errors="replace").splitlines()[-KEEP:]
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(newest) + "\n", encoding="utf-8")
            tmp.replace(path)
    except OSError as e:
        log(f"couldn't save the action history: {e}")


def recent(limit: int = 20, app: str | None = None, path: Path | None = None) -> list[dict[str, object]]:
    """The newest entries, newest first. Damaged lines are skipped."""
    try:
        lines = (path or history_file()).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, object]] = []
    for line in reversed(lines):
        try:
            e = json.loads(line)
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(e["ts"])))
            entry = {"time": when, "action": e["action"], "app": e["app"], "ok": e["ok"], "result": e["result"]}
        except (ValueError, KeyError, TypeError, OverflowError, OSError):
            continue
        if app and str(entry["app"]).lower() != app.strip().lower():
            continue
        out.append(entry)
        if len(out) >= limit:
            break
    return out
