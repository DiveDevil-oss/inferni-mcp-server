# Inferni MCP

MCP server that lets AI assistants see, start and stop apps on this PC and check its health. Public repo.

- Install: `.venv\Scripts\pip install -e .`. Check: `.venv\Scripts\inferni-mcp --check`. Tests: `.venv\Scripts\pytest`. Lint: `.venv\Scripts\ruff check src tests`.
- Inspector: `npx @modelcontextprotocol/inspector .venv\Scripts\inferni-mcp.exe`.
- Config: `%APPDATA%\inferni-mcp\config.toml` (apps, `allow_control`, `app_manager`). Control tools don't exist unless `allow_control = true`.
- Each app's `.env` is only used to blank secrets out of logs; never shown to the AI.
- Only tracks apps it started or that App Manager runs.
- Release: bump version + CHANGELOG, commit, push.
