from inferni_mcp.logs import (
    MAX_LINE_CHARS,
    REDACTED,
    filter_lines,
    last_error,
    read_env_values,
    redact,
    tail_lines,
)

LOG = [
    "10:00 INFO start",
    "10:01 WARNING slow",
    "10:02 ERROR failed",
    "Traceback (most recent call last):",
    '  File "x.py", line 1',
    "ValueError: bad",
    "10:03 INFO fine again",
]


def test_levels_keep_tracebacks_with_their_error():
    assert filter_lines(LOG, "errors") == LOG[2:6]
    assert filter_lines(LOG, "warnings") == LOG[1:6]
    assert filter_lines(LOG, "all", limit=2) == LOG[-2:]


def test_search_is_case_insensitive_and_limit_is_capped():
    assert filter_lines(LOG, search="FINE") == ["10:03 INFO fine again"]
    assert len(filter_lines(["x"] * 1000, limit=10_000)) == 200


def test_secrets_from_env_and_common_token_shapes_are_blanked(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# comment\nAPI_TOKEN='my-long-secret' # note\nTINY=abc\nURL=https://x.y\n", encoding="utf-8")
    secrets = read_env_values(env)
    assert "my-long-secret" in secrets and "abc" not in secrets
    assert redact("using my-long-secret now", secrets) == f"using {REDACTED} now"
    assert redact("password=hunter2hunter2") == f"password={REDACTED}"
    assert REDACTED in redact("hook https://discord.com/api/webhooks/123/abcDEF-ghi")
    assert REDACTED in redact("ghp_" + "a" * 36)
    assert redact("nothing to hide here") == "nothing to hide here"


def test_long_lines_are_trimmed():
    out = filter_lines(["x" * 5000])
    assert len(out[0]) <= MAX_LINE_CHARS + 2


def test_tail_reads_only_the_end_and_drops_the_cut_line(tmp_path):
    p = tmp_path / "big.log"
    p.write_text("".join(f"line {i:05d}\n" for i in range(20000)), encoding="utf-8")
    lines = tail_lines(p, max_bytes=1000)
    assert lines[-1] == "line 19999"
    assert all(l.startswith("line ") and len(l) == 10 for l in lines)
    assert tail_lines(tmp_path / "missing.log") == []


def test_last_error_skips_the_traceback_header():
    assert last_error(LOG) == "ValueError: bad"
    assert last_error(["all good"]) is None


def test_secret_names_inside_longer_names_are_caught_but_not_ordinary_words():
    from inferni_mcp.logs import REDACTED, redact
    assert REDACTED in redact("loaded DISCORD_TOKEN=abcdefghijk123")
    assert redact("Co-Authored-By: Claude Opus") == "Co-Authored-By: Claude Opus"
    assert redact("used 1234567 tokens today") == "used 1234567 tokens today"
