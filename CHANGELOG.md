# Changelog

## 0.3.1 (2026-12-24)

- A `[remotes.NAME]` snapshot may say what runs the apps there with `"manager": "AMP"`; `managed_by` then shows that
  instead of App Manager.

## 0.3.0 (2026-12-23)

- Inferni App Manager on another computer, look only: `[remotes.NAME]` with a command that prints a snapshot.
  Its apps show up in `list_apps`, `app_status`, `read_logs` and `crash_report`, marked with the computer's name.

## 0.2.0 (2026-12-16)

- `read_logs` can filter by time with `since` and `until` ("30m", "2h", "14:00", "2026-12-16 14:00"). It also
  looks in the previous rotated log (`bot.log.1`), and says so when a log has no dates and times.
- `crash_report` shows up to 10 log lines from just before each of the newest crashes (Inferni App Manager
  apps whose logs have dates and times).
- New `list_ports`: which app or program listens on which TCP port, and whether other computers could reach
  it. `app_status` shows the app's own ports.
- New `action_history`: what was started, stopped or restarted through Inferni MCP, and whether it worked.
  Kept only on this computer, next to the saved PIDs, with secrets blanked out.

## 0.1.1 (2026-12-05)

- Secret blanking now catches values after names like `DISCORD_TOKEN=` or `BOT_PASSWORD:` even when they
  aren't in the app's `.env`, without hiding ordinary words such as "tokens" or "Co-Authored-By".
- `start_app`, `stop_app` and `restart_app` on Inferni App Manager apps now wait for the panel to report
  the result ("Stopped", "Restarted, running as PID 1234") instead of returning "Stopping…" straight
  away. An app that exits on start is reported as an error with its exit code; a slow one gets a clear
  note after 25 seconds instead of hanging.

## 0.1.0 (2026-12-05)

First release.

- Read-only tools: `list_apps`, `app_status`, `read_logs`, `crash_report`, `pc_health`.
- Optional control tools (`start_app`, `stop_app`, `restart_app`) when `allow_control` is on.
- Apps from a TOML config file, or from Inferni App Manager 1.2+ (control goes through its panel).
- Secrets from each app's `.env` and common token patterns are blanked out of everything the AI reads.
- Apps started by the AI keep running after the AI app closes (Windows job breakaway, with a Task
  Scheduler fallback).
- State kept in `%USERPROFILE%\.inferni-mcp` so Store-installed AI apps (whose AppData writes are
  redirected) and other AI apps see the same apps.
- Setup guides for Claude Desktop (free plan), VS Code + Copilot Free, Gemini CLI and LM Studio.
