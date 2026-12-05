import pytest

from inferni_mcp.config import ConfigError, load_config


def _write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for var in ("INFERNI_MCP_CONFIG", "INFERNI_APP_MANAGER", "INFERNI_MCP_ALLOW_CONTROL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))


def test_no_config_file_means_safe_defaults():
    cfg = load_config()
    assert cfg.allow_control is False and cfg.app_manager is None and cfg.apps == {} and cfg.source is None


def test_reads_apps_and_resolves_relative_paths(tmp_path):
    cfg = load_config(_write(tmp_path, """
allow_control = true
app_manager = "iam"
[apps.backup]
command = "backup.exe"
cwd = "scripts"
[apps."my bot"]
command = ["python", "bot.py"]
log = "C:/logs/bot.log"
"""))
    assert cfg.allow_control is True
    assert cfg.app_manager == (tmp_path / "iam").resolve()
    assert cfg.apps["backup"].command == ["backup.exe"]
    assert cfg.apps["backup"].cwd == (tmp_path / "scripts").resolve()
    assert cfg.apps["backup"].log == (tmp_path / "scripts").resolve() / "inferni-mcp.log"
    assert cfg.apps["my bot"].cwd == tmp_path


def test_environment_and_command_line_override_the_file(tmp_path, monkeypatch):
    path = _write(tmp_path, "allow_control = true\n")
    monkeypatch.setenv("INFERNI_MCP_ALLOW_CONTROL", "no")
    assert load_config(path).allow_control is False
    assert load_config(path, allow_control=True).allow_control is True
    monkeypatch.setenv("INFERNI_APP_MANAGER", str(tmp_path / "x"))
    assert load_config(path).app_manager == tmp_path / "x"
    assert load_config(path, app_manager=str(tmp_path / "y")).app_manager == tmp_path / "y"


@pytest.mark.parametrize("text, message", [
    ("allow_control = 'yes'\n", "true or false"),
    ("typo_setting = 1\n", "unknown setting"),
    ("[apps.x]\ncommand = []\n", "non-empty list"),
    ("[apps.x]\ncommand = ['a']\nshell = true\n", "unknown setting"),
    ("[apps.'../evil']\ncommand = ['a']\n", "names may use"),
    ("this is not toml", "Can't read"),
])
def test_bad_config_is_explained(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_config(_write(tmp_path, text))


def test_a_named_config_file_must_exist(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "missing.toml")
