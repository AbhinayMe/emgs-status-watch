import json
import pathlib
import shutil

import pytest

from emgs_watch import alerts, client, parser, storage, watcher
from emgs_watch.applications import Application
from emgs_watch.config import ConfigError

from conftest import page_text

STATE_DIR = pathlib.Path(__file__).parent / "state"
ALICE = Application("A1234567", "IN", "Alice")
BOB = Application("B7654321", "NG", topic="42")
ISSUE = parser.summarize(page_text("result_issue"))
APPROVED = parser.summarize(page_text("result_approved", "B7654321"))


class Sent(list):
    """(title, topic, html) per alert; the buttons under each are in .markups."""

    def __init__(self):
        super().__init__()
        self.markups = []


@pytest.fixture
def alerts_sent(monkeypatch):
    sent = Sent()

    def notify(title, message, topic="", html=None, markup=None):
        sent.append((title, topic, html))
        sent.markups.append(markup)

    monkeypatch.setattr(alerts, "notify", notify)
    return sent
    return sent


@pytest.fixture
def statuses(monkeypatch):
    """What each passport's next check returns: a summary, or an exception to raise."""
    now = {}

    def check(app, raw=False, full=False):
        value = now[app.passport]
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(client, "check_status", check)
    return now


@pytest.fixture
def state_file(tmp_path):
    return str(tmp_path / "state.json")


def saved(state_file, app):
    secret = storage.load_secret(state_file)
    return storage.load_state(state_file)["apps"][app.key(secret)]


def test_first_check_is_posted_then_only_changes(statuses, alerts_sent, state_file):
    statuses.update(A1234567=ISSUE, B7654321=APPROVED)
    assert watcher.run_round([ALICE, BOB], state_file, {ALICE, BOB}, 3600)
    assert [t for t, _, _ in alerts_sent] == ["EMGS current status: Alice (…4567)", "EMGS current status: …4321 (NG)"]
    assert alerts_sent[1][1] == "42"  # Bob's own topic
    assert "Checking every hour." in alerts_sent[0][2]
    entry = saved(state_file, ALICE)
    assert entry["status"] == ISSUE and entry["format"] == storage.STATE_FORMAT and entry["label"] == "Alice"

    alerts_sent.clear()
    assert watcher.run_round([ALICE, BOB], state_file, set(), 3600)
    assert alerts_sent == []  # nothing changed

    statuses["A1234567"] = APPROVED
    watcher.run_round([ALICE, BOB], state_file, set(), 3600)
    [(title, _, html)] = alerts_sent
    assert title == "EMGS visa status changed: Alice (…4567)"
    assert html.startswith("🔔 <b>Status changed</b>\n<b>Alice</b>")
    assert "<b>What changed</b>" in html
    assert "changed_at" in saved(state_file, ALICE)


def test_a_date_only_change_is_an_update(statuses, alerts_sent, state_file):
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)
    alerts_sent.clear()
    statuses["A1234567"] = ISSUE.replace("17/12/2026", "18/12/2026")
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent[0][0] == "EMGS visa update: Alice (…4567)"


def test_startup_message_off(statuses, alerts_sent, state_file, monkeypatch):
    monkeypatch.setenv("EMGS_STARTUP_MESSAGE", "false")
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, {ALICE}, 3600)
    assert alerts_sent == []


def test_failures_warn_once_after_the_limit(statuses, alerts_sent, state_file, monkeypatch):
    monkeypatch.setenv("EMGS_FAIL_ALERT_AFTER", "0")  # 0: never warn
    monkeypatch.setenv("TELEGRAM_TOPIC_ID", "7")  # failure warnings go to the default topic
    statuses["A1234567"] = RuntimeError("site down")
    assert not watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent == []
    monkeypatch.setenv("EMGS_FAIL_ALERT_AFTER", "1s")
    state = storage.load_state(state_file)
    [entry] = state["apps"].values()
    entry["failing_since"] = "2000-01-01T00:00:00"  # pretend it has failed for ages
    storage.save_state(state_file, state)
    watcher.run_round([ALICE], state_file, set(), 3600)
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert [(t, topic) for t, topic, _ in alerts_sent] == [("EMGS watcher: checks are failing", "7")]
    assert saved(state_file, ALICE)["failures"] == 3

    statuses["A1234567"] = ISSUE  # works again: the failure count and warning reset
    assert watcher.run_round([ALICE], state_file, set(), 3600)
    entry = saved(state_file, ALICE)
    assert entry["failures"] == 0 and "fail_alerted" not in entry and "failing_since" not in entry


def test_a_failed_startup_message_is_posted_after_the_next_good_check(statuses, alerts_sent, state_file):
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)  # saved earlier
    alerts_sent.clear()
    announce = {ALICE}
    statuses["A1234567"] = RuntimeError("down")
    watcher.run_round([ALICE], state_file, announce, 3600)
    assert announce == {ALICE} and alerts_sent == []
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, announce, 3600)
    assert announce == set() and alerts_sent[0][0] == "EMGS current status: Alice (…4567)"


def test_settings_problems_stop_the_round(statuses, state_file, monkeypatch):
    statuses["A1234567"] = ConfigError("nationality 'XX' isn't one of the site's codes")
    with pytest.raises(ConfigError):
        watcher.run_round([ALICE], state_file, set(), 3600)


# --- saved state from earlier versions: a redeploy must not send false change alerts


def copy_previous_version_state(state_file):
    """tests/state holds a state file and key written by the single-script version
    (af5f795) after one check of tests/pages/result_issue.html for Alice. They are
    fixed files, so a change to fingerprints or summaries can't go unnoticed."""
    for suffix in ("", ".key"):
        shutil.copy(STATE_DIR / f"previous_version.json{suffix}", state_file + suffix)


def test_state_saved_by_the_previous_version_sends_no_alert(statuses, alerts_sent, state_file):
    copy_previous_version_state(state_file)
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent == []
    assert list(storage.load_state(state_file)["apps"]) == ["e44c473f6860d3fbe504"]


def test_redeploy_with_previous_version_state_posts_only_the_startup_message(statuses, alerts_sent, state_file):
    """What a redeploy does: watch_forever announces every application once."""
    copy_previous_version_state(state_file)
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, {ALICE}, 3600)
    assert [title for title, _, _ in alerts_sent] == ["EMGS current status: Alice (…4567)"]


def test_redeploy_over_whole_page_state_posts_only_the_startup_message(statuses, alerts_sent, state_file):
    secret = storage.load_secret(state_file)
    storage.save_state(state_file, {"apps": {ALICE.key(secret): {"status": "the whole page", "failures": 0}}})
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, {ALICE}, 3600)
    assert [title for title, _, _ in alerts_sent] == ["EMGS current status: Alice (…4567)"]


def test_old_whole_page_format_is_updated_quietly(statuses, alerts_sent, state_file):
    secret = storage.load_secret(state_file)
    storage.save_state(state_file, {"apps": {ALICE.key(secret): {"status": "the whole page", "failures": 0}}})
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent == []
    assert saved(state_file, ALICE)["status"] == ISSUE


def test_plain_hash_ids_are_carried_over(statuses, alerts_sent, state_file):
    storage.save_state(state_file, {"apps": {ALICE.old_key: {"status": ISSUE, "format": 2, "failures": 0}}})
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent == []
    assert list(storage.load_state(state_file)["apps"]) == [ALICE.key(storage.load_secret(state_file))]


def test_single_passport_state_is_carried_over(statuses, alerts_sent, state_file):
    with open(state_file, "w") as f:
        json.dump({"status": "the whole page", "failures": 0}, f)
    statuses["A1234567"] = ISSUE
    watcher.run_round([ALICE], state_file, set(), 3600)
    assert alerts_sent == []
    assert "legacy" not in storage.load_state(state_file)


def test_buttons_only_when_the_bot_runs(statuses, alerts_sent, state_file):
    statuses.update(A1234567=ISSUE)
    watcher.run_round([ALICE], state_file, {ALICE}, 3600)
    assert alerts_sent.markups == [None]
    statuses.update(A1234567=APPROVED)
    watcher.run_round([ALICE], state_file, set(), 3600, buttons=True)
    [_, markup] = alerts_sent.markups
    key = ALICE.key(storage.load_secret(state_file))
    data = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]
    assert data == [f"wagain:{key}", f"whist:{key}", f"winfo:{key}"]
    assert "A1234567" not in json.dumps(markup)  # the passport never rides in the buttons


def test_no_record_alert_has_check_again_only(statuses, alerts_sent, state_file):
    statuses.update(A1234567=parser.NO_RECORD)
    watcher.run_round([ALICE], state_file, {ALICE}, 3600, buttons=True)
    [markup] = alerts_sent.markups
    key = ALICE.key(storage.load_secret(state_file))
    assert markup == {"inline_keyboard": [[{"text": "🔄 Check again", "callback_data": f"wagain:{key}"}]]}
