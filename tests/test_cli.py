import os
import pathlib
import subprocess
import sys

import pytest

from emgs_watch import cli, storage

ROOT = pathlib.Path(__file__).parent.parent


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py", *args])
    return cli.main()


def test_show(monkeypatch, site, capsys):
    site.results["A1234567"] = "result_issue"
    monkeypatch.setenv("EMGS_APPLICATIONS", "Alice=A1234567:IN, B7654321:NG")
    assert run(monkeypatch, "--show") == 0
    out = capsys.readouterr().out
    assert out.startswith("--- Alice (…4567)\nStatus: Pending additional document from institution (20%)")
    assert "--- …4321 (NG)\nNo record found." in out


def test_show_history_and_raw(monkeypatch, site, capsys):
    site.results["A1234567"] = "result_issue"
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN")
    run(monkeypatch, "--show", "--history")
    assert "Progress history:" in capsys.readouterr().out
    run(monkeypatch, "--show", "--raw")
    assert "Travel Document Number :" in capsys.readouterr().out


def test_env_file(monkeypatch, site, tmp_path, capsys):
    site.results["A1234567"] = "result_issue"
    env = tmp_path / ".env"
    env.write_text("EMGS_APPLICATIONS='Alice=A1234567:IN'\n")
    assert run(monkeypatch, "--env-file", str(env), "--show") == 0
    assert "--- Alice (…4567)" in capsys.readouterr().out
    assert run(monkeypatch, "--env-file", str(tmp_path / "nope.env")) == 2


def test_list_nationalities(monkeypatch, site, capsys):
    assert run(monkeypatch, "--list-nationalities") == 0
    assert "IN  INDIA" in capsys.readouterr().out.splitlines()


@pytest.fixture
def no_running_forever(monkeypatch):
    """If a start-up check regressed, these would run forever: fail instead."""
    from emgs_watch import bot, watcher

    def forever(*args, **kwargs):
        raise AssertionError("started running instead of exiting")

    monkeypatch.setattr(watcher, "watch_forever", forever)
    monkeypatch.setattr(bot, "run_bot_forever", forever)


def test_settings_problems_exit_2(monkeypatch, capsys, no_running_forever):
    assert run(monkeypatch, "--show") == 2
    assert "Set EMGS_APPLICATIONS" in capsys.readouterr().err
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN")
    monkeypatch.setenv("EMGS_CHECK_INTERVAL", "1m")
    assert run(monkeypatch, "--loop") == 2


def test_bot_needs_a_token(monkeypatch, capsys, no_running_forever):
    assert run(monkeypatch, "--bot") == 2
    assert "needs TELEGRAM_BOT_TOKEN" in capsys.readouterr().err


def test_one_check_for_cron(monkeypatch, site, tmp_path, capsys):
    site.results["A1234567"] = "result_issue"
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN")
    monkeypatch.setenv("EMGS_DB_FILE", str(tmp_path / "emgs.db"))
    assert run(monkeypatch, "--env-file", os.devnull) == 0
    assert "=== EMGS current status: …4567 (IN)" in capsys.readouterr().out  # the first check is posted
    with storage.Store(str(tmp_path / "emgs.db")) as store:
        [entry] = store.applications().values()
    assert entry["status"].startswith("Status: Pending additional document from institution (20%)")


def test_upgrade_imports_the_json_state_without_a_false_alert(monkeypatch, site, tmp_path, capsys):
    """An upgrade on Coolify: the volume holds state.json from the JSON version."""
    import shutil

    for suffix in ("", ".key"):
        shutil.copy(
            pathlib.Path(__file__).parent / "state" / f"previous_version.json{suffix}", tmp_path / f"state.json{suffix}"
        )
    site.results["A1234567"] = "result_issue"
    monkeypatch.setenv("EMGS_APPLICATIONS", "Alice=A1234567:IN")
    monkeypatch.setenv("EMGS_STATE_FILE", str(tmp_path / "state.json"))
    monkeypatch.setenv("EMGS_DB_FILE", str(tmp_path / "emgs.db"))
    assert run(monkeypatch) == 0
    out = capsys.readouterr().out
    assert "Imported 1 saved status" in out and "Alice (…4567): no change" in out and "===" not in out
    assert (tmp_path / "state.json.imported").exists() and (tmp_path / "emgs.db.key").exists()


def test_test_notify_needs_a_channel(monkeypatch):
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN")
    assert run(monkeypatch, "--test-notify") == 2


def test_test_notify(monkeypatch, tg, capsys):
    monkeypatch.setenv("EMGS_APPLICATIONS", "Alice=A1234567:IN, B7654321:NG#42")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    assert run(monkeypatch, "--test-notify") == 0
    assert [p.get("message_thread_id") for p in tg.sent()] == [None, 42]


@pytest.mark.parametrize(
    "command",
    [
        [sys.executable, str(ROOT / "emgs_status_watch.py"), "--help"],
        [sys.executable, "-m", "emgs_watch", "--help"],
    ],
)
def test_entry_points(command):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMGS_", "TELEGRAM_", "NTFY_"))}
    env["PYTHONPATH"] = str(ROOT / "src")
    out = subprocess.run(command, capture_output=True, text=True, env=env, check=True).stdout
    for flag in ("--loop", "--show", "--history", "--bot", "--env-file", "--telegram-ids", "--test-notify"):
        assert flag in out


def test_sigterm_stops_cleanly():
    """Docker stops the container with SIGTERM: it must exit 0 at once, not be killed."""
    import signal
    import time

    code = (
        "import sys, time\n"
        "from emgs_watch import cli\n"
        "cli.main = lambda: (print('ready', flush=True), time.sleep(30))\n"
        "cli.run()\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EMGS_", "TELEGRAM_", "NTFY_"))}
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert proc.stdout.readline() == "ready\n"  # the child exits within 30 s whatever happens
        started = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=10) == 0
        assert time.monotonic() - started < 5
        assert proc.stdout.read() == "Stopping.\n"
    finally:
        proc.kill()
        proc.wait()


def test_exit_codes(monkeypatch):
    def fails(error):
        def main():
            raise error

        return main

    for error, code in ((RuntimeError("down"), 1), (OSError("disk"), 1), (KeyboardInterrupt(), 130)):
        monkeypatch.setattr(cli, "main", fails(error))
        with pytest.raises(SystemExit) as e:
            cli.run()
        assert e.value.code == code


def test_loop_with_the_bot_puts_buttons_under_alerts(monkeypatch, tmp_path):
    from emgs_watch import bot, storage, watcher

    started = {}
    monkeypatch.setattr(
        bot,
        "start_bot_thread",
        lambda watched, db_file=None, every=None: started.update(watched=watched, db_file=db_file),
    )
    monkeypatch.setattr(watcher, "watch_forever", lambda apps, db_file, interval, buttons, import_from: buttons)
    monkeypatch.setenv("EMGS_APPLICATIONS", "Alice=A1234567:IN")
    monkeypatch.setenv("EMGS_DB_FILE", str(tmp_path / "emgs.db"))
    monkeypatch.setenv("EMGS_STARTUP_MESSAGE", "true")
    assert run(monkeypatch, "--loop") is False and not started  # no bot: no buttons
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("EMGS_BOT", "true")
    assert run(monkeypatch, "--loop") is True
    [(key, app)] = started["watched"].items()
    assert app.label == "Alice" and key == app.key(storage.load_secret(str(tmp_path / "emgs.db.key")))
