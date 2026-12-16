import pytest

from emgs_watch import config
from emgs_watch.config import ConfigError


def test_env_trims_and_drops_quotes(monkeypatch):
    monkeypatch.setenv("EMGS_X", "  'Alice=A1234567:IN#42'  ")
    assert config.env("EMGS_X") == "Alice=A1234567:IN#42"
    monkeypatch.setenv("EMGS_X", '""')
    assert config.env("EMGS_X", "default") == "default"
    assert config.env("EMGS_MISSING", "d") == "d"


def test_load_env_file(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text(
        "# comment\n"
        "\n"
        "export EMGS_APPLICATIONS='Bob=B7654321:IN#42'  # trailing\n"
        "EMGS_CHECK_INTERVAL=30m  # every half hour\n"
        'TELEGRAM_CHAT_ID="-100123"\n'
        "EMGS_BOT=true\n"
    )
    monkeypatch.setenv("EMGS_BOT", "false")  # already set: the environment wins
    config.load_env_file(str(f))
    assert config.env("EMGS_APPLICATIONS") == "Bob=B7654321:IN#42"
    assert config.env("EMGS_CHECK_INTERVAL") == "30m"
    assert config.env("TELEGRAM_CHAT_ID") == "-100123"
    assert config.env("EMGS_BOT") == "false"


def test_load_env_file_errors(tmp_path):
    with pytest.raises(ConfigError, match="Couldn't read"):
        config.load_env_file(str(tmp_path / "missing.env"))
    bad = tmp_path / "bad.env"
    bad.write_text("not a setting\n")
    with pytest.raises(ConfigError, match="line 1"):
        config.load_env_file(str(bad))


@pytest.mark.parametrize(
    "value, seconds",
    [("30m", 1800), ("1.5h", 5400), ("1d", 86400), ("45", 2700), (" 10 S ", 10)],
)
def test_parse_duration(value, seconds):
    assert config.parse_duration(value, "X") == seconds


def test_parse_duration_rejects_nonsense():
    with pytest.raises(ConfigError, match="isn't a duration"):
        config.parse_duration("soon", "EMGS_CHECK_INTERVAL")


@pytest.mark.parametrize(
    "seconds, text",
    [(3600, "1 hour"), (7200, "2 hours"), (86400, "1 day"), (600, "10 minutes"), (90, "1.5 minutes")],
)
def test_describe(seconds, text):
    assert config.describe(seconds) == text


def test_check_interval(monkeypatch):
    assert config.check_interval() == 3600
    monkeypatch.setenv("EMGS_CHECK_INTERVAL", "15m")
    assert config.check_interval() == 900
    monkeypatch.setenv("EMGS_CHECK_INTERVAL", "5m")
    with pytest.raises(ConfigError, match="at least 10 minutes"):
        config.check_interval()


def test_fail_alert_after(monkeypatch):
    assert config.fail_alert_after() == 6 * 3600
    monkeypatch.setenv("EMGS_FAIL_ALERT_AFTER", "0")
    assert config.fail_alert_after() == 0


@pytest.mark.parametrize("name, default", [("EMGS_BOT", False), ("EMGS_STARTUP_MESSAGE", True)])
def test_true_false_settings(monkeypatch, name, default):
    read = config.bot_enabled if name == "EMGS_BOT" else config.startup_message_enabled
    assert read() is default
    monkeypatch.setenv(name, "TRUE")
    assert read() is True
    monkeypatch.setenv(name, "false")
    assert read() is False
    monkeypatch.setenv(name, "yes")
    with pytest.raises(ConfigError, match="true or false"):
        read()


def test_bot_allowed_chats(monkeypatch):
    assert config.bot_allowed_chats() == set()
    monkeypatch.setenv("EMGS_BOT_CHATS", "-1001, 42 7")
    assert config.bot_allowed_chats() == {-1001, 42, 7}
    monkeypatch.setenv("EMGS_BOT_CHATS", "my group")
    with pytest.raises(ConfigError, match="chat IDs"):
        config.bot_allowed_chats()
