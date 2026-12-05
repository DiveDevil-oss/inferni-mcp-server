# Contributing

Thanks for helping. Ideas and questions are welcome on the [Inferni Discord](https://discord.gg/WW8snzSW68).

1. Fork and clone, then `python -m venv .venv` and `.venv\Scripts\pip install -e ".[dev]"`.
2. Make your change with a test in `tests/`.
3. Run `pytest` and `ruff check src tests`; both must pass.
4. Open a pull request saying what changed and why.

Guidelines:

- New tools are read-only unless there's a strong reason; anything that changes the PC must sit behind
  `allow_control` and be annotated as destructive.
- Never let log text, file contents or secrets reach the AI without going through `logs.redact`.
- stdout belongs to the MCP protocol: diagnostics go to stderr via `config.log`.
