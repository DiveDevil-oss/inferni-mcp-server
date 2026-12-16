"""Reading log files: the last lines, only problems, or a search, with secrets blanked out."""
from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path

MAX_LINES = 200
MAX_LINE_CHARS = 400
TAIL_BYTES = 2 * 1024 * 1024      # never read more than the last 2 MB of a log
REDACTED = "[redacted]"

_ERROR_RE = re.compile(r"\b(ERROR|CRITICAL|FATAL|Traceback|Exception)\b|^\s*\w+(Error|Exception):", re.I)
_WARN_RE = re.compile(r"\b(WARN|WARNING)\b", re.I)
# Values that look like credentials even if they're not in a .env file.
_SECRET_PATTERNS = [
    # The keyword may be part of a longer name (DISCORD_TOKEN, BOT_PASSWORD) but not of a longer word ("tokens").
    re.compile(r"(?i)((?<![a-z])(?:token|secret|password|passwd|api[_-]?key|authorization)(?![a-z])[\w-]*)"
               r"(\s*[:=]\s*|\s+)(['\"]?)[^\s'\",;]{6,}"),
    re.compile(r"\b[MNO][A-Za-z\d_-]{23,25}\.[A-Za-z\d_-]{6}\.[A-Za-z\d_-]{27,38}\b"),  # Discord bot token
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),                                      # GitHub token
    re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"),                                            # common API key style
    re.compile(r"https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/\d+/[\w-]+"),       # Discord webhook
]

# A date and time at the start of a line, maybe after a bracket, a level ("INFO 2026-...") or a JSON key.
_STAMP_RE = re.compile(r"""^\s*(?:\{\s*"\w+"\s*:\s*")?[\[(<]*(?:[A-Za-z]{4,8}[\]:]?\s+[\[(]?)?"""
                       r"""(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d(?::\d\d)?)(?:[.,](\d{1,6})\d*)?(Z|[+-]\d\d:?\d\d)?""")
_AGO_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(m|min|mins|minutes?|h|hours?|d|days?)(?:\s+ago)?", re.I)


def is_error(line: str) -> bool:
    return bool(_ERROR_RE.search(line))


def is_warning(line: str) -> bool:
    return bool(_WARN_RE.search(line))


def read_env_values(env_file: Path) -> list[str]:
    """Secret values from a .env file (KEY=value), longest first, ignoring short ones."""
    values = []
    try:
        text = env_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        value = line.split("=", 1)[1].strip()
        if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
            value = value[1:value.find(value[0], 1)]  # quoted: up to the closing quote
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()   # unquoted: drop a trailing comment
        if len(value) >= 6:
            values.append(value)
    return sorted(set(values), key=len, reverse=True)


def redact(line: str, secrets: Sequence[str] = ()) -> str:
    for s in secrets:
        if s in line:
            line = line.replace(s, REDACTED)
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 3:
            line = pat.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{REDACTED}", line)
        else:
            line = pat.sub(REDACTED, line)
    return line


def tail_lines(path: Path, max_bytes: int = TAIL_BYTES) -> list[str]:
    """Lines from the end of a file (whole lines only). Missing file -> []."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            start = max(0, size - max_bytes)
            f.seek(start)
            data = f.read()
    except OSError:
        return []
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if start > 0 and lines:
        lines = lines[1:]  # first line is probably cut in half
    return lines


def tail_with_rotated(path: Path) -> list[str]:
    """Like tail_lines, with the previous rotated log (bot.log.1) in front, for looking back in time."""
    return tail_lines(path.with_name(path.name + ".1")) + tail_lines(path)


def line_time(line: str) -> float | None:
    """When a line was logged, if it starts with a date and time (local time unless it names a zone)."""
    m = _STAMP_RE.match(line)
    if not m:
        return None
    day, clock, fraction, zone = m.groups()
    part = f".{fraction:0<6}" if fraction and clock.count(":") == 2 else ""
    try:
        return datetime.fromisoformat(f"{day}T{clock}{part}{zone or ''}").timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def parse_when(text: str, now: float, after: float | None = None) -> float:
    """"30m", "2h", "1d", "14:00" or "2026-12-16 14:00" as a timestamp.

    A bare clock time is the last time it was that time, or with ``after`` the first one after it
    (so since 22:00 until 01:00 works across midnight).
    """
    text = text.strip()
    if m := _AGO_RE.fullmatch(text):
        return now - float(m.group(1)) * {"m": 60, "h": 3600, "d": 86400}[m.group(2)[0].lower()]
    try:
        if re.fullmatch(r"\d{1,2}:\d\d(:\d\d)?", text):
            base = datetime.fromtimestamp(now if after is None else after)
            parts = [int(p) for p in text.split(":")]
            when = base.replace(hour=parts[0], minute=parts[1], second=parts[2] if len(parts) > 2 else 0, microsecond=0)
            if after is None and when > base:
                when -= timedelta(days=1)
            elif after is not None and when < base:
                when += timedelta(days=1)
            return when.timestamp()
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        raise ValueError(f"Can't read the time {text!r}. Use 30m, 2h, 1d, 14:00 or 2026-12-16 14:00") from None


def between(lines: Sequence[str], since: float | None, until: float | None) -> tuple[list[str], float | None]:
    """Lines logged in a time window, and the oldest time in the log (None: the log has no times).

    Lines without a time of their own (tracebacks) go with the line above them.
    """
    out: list[str] = []
    oldest = current = None
    for line in lines:
        stamp = line_time(line)
        if stamp is not None:
            current = stamp
            oldest = stamp if oldest is None else min(oldest, stamp)
        if current is not None and (since is None or current >= since) and (until is None or current <= until):
            out.append(line)
    return out, oldest


def _with_tracebacks(lines: list[str], keep: list[bool]) -> list[bool]:
    """When an error line is kept, also keep the indented traceback lines right after it."""
    out = keep[:]
    in_tb = False
    for i, line in enumerate(lines):
        if keep[i]:
            in_tb = True
        elif in_tb and (line.startswith((" ", "\t")) or _ERROR_RE.search(line)):
            out[i] = True
        else:
            in_tb = False
    return out


def filter_lines(lines: Sequence[str], level: str = "all", search: str | None = None,
                 limit: int = 50, secrets: Sequence[str] = ()) -> list[str]:
    """The last ``limit`` lines matching ``level`` ("all", "warnings", "errors") and ``search``."""
    limit = max(1, min(int(limit), MAX_LINES))
    lines = list(lines)
    if level == "errors":
        keep = _with_tracebacks(lines, [is_error(l) for l in lines])
    elif level == "warnings":
        keep = _with_tracebacks(lines, [is_error(l) or is_warning(l) for l in lines])
    elif level == "all":
        keep = [True] * len(lines)
    else:
        raise ValueError("level must be 'all', 'warnings' or 'errors'")
    if search:
        needle = search.lower()
        keep = [k and needle in l.lower() for k, l in zip(keep, lines, strict=True)]
    picked = [l for k, l in zip(keep, lines, strict=True) if k][-limit:]
    out = []
    for line in picked:
        line = redact(line, secrets)
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + " …"
        out.append(line)
    return out


def last_error(lines: Iterable[str], secrets: Sequence[str] = ()) -> str | None:
    """The most recent error line, if any (redacted, trimmed)."""
    found = None
    for line in lines:
        if is_error(line) and not line.strip().startswith("Traceback"):
            found = line
    if found is None:
        return None
    found = redact(found.strip(), secrets)
    return found[:MAX_LINE_CHARS]
