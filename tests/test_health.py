"""The container's healthcheck: heartbeats from the loops, and the command that reads them."""

import sys

import pytest

from emgs_watch import bot, cli, client, health, watcher
from emgs_watch.applications import Application
from emgs_watch.config import ConfigError

APP = Application("A1234567", "IN")


class Done(BaseException):
    """Ends a loop that never exits on its own."""


@pytest.fixture
def clock(monkeypatch):
    """The time health.py sees; set clock[0] to move it."""
    now = [1_000_000.0]
    monkeypatch.setattr(health, "now", lambda: now[0])
    return now


@pytest.fixture
def beats(monkeypatch, tmp_path, clock):
    monkeypatch.setattr(health, "_folder", None)  # restored afterwards
    monkeypatch.setenv("EMGS_HEARTBEAT_DIR", str(tmp_path / "beats"))


def healthcheck(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py", "--healthcheck"])
    return cli.main()


def test_healthy_once_started(monkeypatch, beats, capsys):
    health.start("watcher", "bot")
    assert healthcheck(monkeypatch) == 0
    assert capsys.readouterr().out == "Healthy: bot, watcher\n"


def test_unhealthy_when_one_part_is_overdue(monkeypatch, beats, clock, capsys):
    health.start("watcher", "bot")
    clock[0] += health.STEP + 1
    health.beat("watcher")
    assert healthcheck(monkeypatch) == 1
    out = capsys.readouterr().out
    assert "bot" in out and "watcher" not in out


def test_unhealthy_before_anything_has_started(monkeypatch, beats, capsys):
    assert healthcheck(monkeypatch) == 1
    assert "no heartbeat" in capsys.readouterr().out


def test_unhealthy_without_the_setting(monkeypatch, capsys):
    assert healthcheck(monkeypatch) == 1
    assert "EMGS_HEARTBEAT_DIR" in capsys.readouterr().out


def test_a_restart_forgets_parts_that_no_longer_run(monkeypatch, beats, clock):
    health.start("watcher", "bot")
    clock[0] += health.STEP + 1
    health.start("watcher")
    assert healthcheck(monkeypatch) == 0


def test_a_one_off_command_leaves_the_running_watchers_heartbeat_alone(monkeypatch, beats, site, tmp_path):
    """A check run by hand in the container's Terminal must not vouch for the main process."""
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN")
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py"])
    assert cli.main() == 0
    assert not (tmp_path / "beats").exists()


def test_a_heartbeat_that_cant_be_written_never_stops_the_watcher(monkeypatch, beats, tmp_path):
    (tmp_path / "beats").write_text("a file where the folder should be")
    health.start("watcher")
    health.beat("watcher")
    assert healthcheck(monkeypatch) == 1


def test_the_long_wait_between_rounds_is_healthy_but_not_longer(monkeypatch, beats, clock, tmp_path):
    waits = []

    def sleep(seconds):
        waits.append(seconds)
        clock[0] += seconds
        assert healthcheck(monkeypatch) == 0  # still fine at the very end of the wait
        clock[0] += health.STEP + 1
        assert healthcheck(monkeypatch) == 1  # it should have started a round by now
        raise Done

    monkeypatch.setattr(watcher, "run_round", lambda *args: True)
    monkeypatch.setattr(watcher.time, "sleep", sleep)
    health.start("watcher")
    with pytest.raises(Done):
        watcher.watch_forever([APP], str(tmp_path / "emgs.db"), 3600)
    assert waits[0] > 3500


def test_a_round_that_hangs_is_noticed_without_waiting_for_the_interval(monkeypatch, beats, clock, tmp_path):
    def sleep(seconds):
        clock[0] += seconds

    rounds = []

    def run_round(*args):
        rounds.append(1)
        if len(rounds) == 2:  # hangs
            assert healthcheck(monkeypatch) == 0
            clock[0] += health.STEP + 1
            assert healthcheck(monkeypatch) == 1
            raise Done

    monkeypatch.setattr(watcher, "run_round", run_round)
    monkeypatch.setattr(watcher.time, "sleep", sleep)
    health.start("watcher")
    with pytest.raises(Done):
        watcher.watch_forever([APP], str(tmp_path / "emgs.db"), 3600)


def test_a_long_round_stays_healthy_while_it_moves_along(monkeypatch, beats, clock, tmp_path):
    apps = [Application(f"A123456{i}", "IN") for i in range(4)]
    seen = []

    def slow(app):
        clock[0] += health.STEP - 1
        seen.append(healthcheck(monkeypatch))
        raise RuntimeError("the site is down")  # which isn't the watcher's health

    monkeypatch.setattr(client, "check_status", slow)
    health.start("watcher")
    watcher.run_round(apps, str(tmp_path / "emgs.db"))
    assert seen == [0, 0, 0, 0]


def test_a_settings_error_that_stops_checks_is_unhealthy(monkeypatch, beats, tmp_path):
    def run_round(*args):
        raise ConfigError("bad nationality")

    def sleep(seconds):
        raise Done

    monkeypatch.setattr(watcher, "run_round", run_round)
    monkeypatch.setattr(watcher.time, "sleep", sleep)
    health.start("watcher")
    with pytest.raises(Done):
        watcher.watch_forever([APP], str(tmp_path / "emgs.db"), 3600)
    assert healthcheck(monkeypatch) == 1


def test_the_bot_beats_at_every_poll_and_every_message(monkeypatch, beats, clock):
    polls, seen = [], []

    def slow_step():
        seen.append(healthcheck(monkeypatch))
        clock[0] += health.STEP - 1

    def api(method, params, timeout=30):
        if method == "getUpdates":
            polls.append(1)
            if len(polls) == 3:
                raise Done
            slow_step()
        return [{"update_id": 1, "message": {}}, {"update_id": 2, "message": {}}]

    monkeypatch.setattr(bot.telegram, "telegram_call", api)
    monkeypatch.setattr(bot.Bot, "handle", lambda self, msg: slow_step())
    monkeypatch.setattr(bot, "BOT_STALE", float("inf"))
    health.start("bot")
    with pytest.raises(Done):
        bot.run_bot()
    assert seen == [0] * 6  # 2 polls, 2 messages each


@pytest.mark.parametrize(
    "settings, parts",
    [
        ({"EMGS_APPLICATIONS": "A1234567:IN"}, "watcher"),
        ({"EMGS_APPLICATIONS": "A1234567:IN", "EMGS_BOT": "true"}, "bot, watcher"),
        ({"EMGS_BOT": "true"}, "bot"),
    ],
)
def test_loop_expects_a_heartbeat_from_each_part_it_runs(monkeypatch, beats, capsys, settings, parts):
    monkeypatch.setattr(watcher, "watch_forever", lambda *args: 0)
    monkeypatch.setattr(bot, "run_bot_forever", lambda *args: 0)
    monkeypatch.setattr(bot, "start_bot_thread", lambda *args: None)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py", "--loop"])
    assert cli.main() == 0
    capsys.readouterr()
    assert healthcheck(monkeypatch) == 0
    assert capsys.readouterr().out == f"Healthy: {parts}\n"


# ---------------------------------------------------------------- alerts


@pytest.fixture
def chat(tg, monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("TELEGRAM_TOPIC_ID", "42")
    return tg


def go_unhealthy(monkeypatch, clock):
    clock[0] += health.STEP + 1
    for _ in range(health.FAILURES_BEFORE_ALERT):
        assert healthcheck(monkeypatch) == 1
        clock[0] += 60


def test_one_alert_when_it_goes_unhealthy(monkeypatch, beats, clock, chat):
    health.start("watcher")
    healthcheck(monkeypatch)
    clock[0] += health.STEP + 1
    for _ in range(health.FAILURES_BEFORE_ALERT - 1):
        healthcheck(monkeypatch)
    assert chat.texts() == []  # Docker doesn't call it unhealthy yet either
    for _ in range(10):
        healthcheck(monkeypatch)
    [sent] = chat.sent()
    assert sent["text"].startswith("🔴 EMGS watcher: unhealthy") and sent["message_thread_id"] == 42


def test_one_alert_when_it_recovers(monkeypatch, beats, clock, chat):
    health.start("watcher")
    go_unhealthy(monkeypatch, clock)
    health.beat("watcher")
    for _ in range(3):
        assert healthcheck(monkeypatch) == 0
    assert len(chat.texts()) == 2
    assert chat.texts()[1].startswith("🟢 EMGS watcher: healthy again")
    assert "3 minutes" in chat.texts()[1]


def test_a_brief_failure_sends_nothing(monkeypatch, beats, clock, chat):
    health.start("watcher")
    for _ in range(4):  # failures count only in a row
        clock[0] += health.STEP + 1
        healthcheck(monkeypatch)
        health.beat("watcher")
        healthcheck(monkeypatch)
    assert chat.texts() == []


def test_a_redeploy_that_fixes_it_still_sends_the_recovery(monkeypatch, beats, clock, chat, tmp_path):
    health.start("watcher")
    go_unhealthy(monkeypatch, clock)
    monkeypatch.setenv("EMGS_HEARTBEAT_DIR", str(tmp_path / "new-container"))  # only /data is kept
    health.start("watcher")
    healthcheck(monkeypatch)
    assert [t[0] for t in chat.texts()] == ["🔴", "🟢"]


def test_an_alert_that_fails_to_send_is_retried(monkeypatch, beats, clock, chat):
    def down(method, params, timeout=30):
        raise RuntimeError("couldn't reach Telegram")

    health.start("watcher")
    with monkeypatch.context() as m:
        m.setattr(bot.telegram, "telegram_call", down)
        go_unhealthy(monkeypatch, clock)
    healthcheck(monkeypatch)
    healthcheck(monkeypatch)
    assert [t[0] for t in chat.texts()] == ["🔴"]
    health.beat("watcher")
    with monkeypatch.context() as m:
        m.setattr(bot.telegram, "telegram_call", down)
        assert healthcheck(monkeypatch) == 0
    healthcheck(monkeypatch)
    healthcheck(monkeypatch)
    assert [t[0] for t in chat.texts()] == ["🔴", "🟢"]


def test_no_alert_every_minute_when_the_data_folder_isnt_writable(monkeypatch, beats, clock, chat, tmp_path):
    monkeypatch.setenv("EMGS_DB_FILE", str(tmp_path / "missing" / "emgs.db"))
    health.start("watcher")
    go_unhealthy(monkeypatch, clock)
    go_unhealthy(monkeypatch, clock)
    assert chat.texts() == []


def test_a_damaged_alert_file_starts_over(monkeypatch, beats, clock, chat, tmp_path):
    (tmp_path / "default.db.health").write_text("{")
    health.start("watcher")
    go_unhealthy(monkeypatch, clock)
    assert len(chat.texts()) == 1
