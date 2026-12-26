"""Notify me (R4), /mine and /forget (R5), and the encrypted passports behind them (R6)."""

import sqlite3
import sys
import time

import pytest

from emgs_watch import bot as botmod
from emgs_watch import cli, parser, secrets_box, storage, watcher
from emgs_watch.applications import Application
from emgs_watch.config import ConfigError

from conftest import page_text

KEY = secrets_box.new_key()
ISSUE = parser.summarize(page_text("result_issue"))
APPROVED = parser.summarize(page_text("result_approved"))


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "emgs.db")


@pytest.fixture
def notify_key(monkeypatch):
    monkeypatch.setenv("EMGS_PASSPORT_KEY", KEY)
    return secrets_box.passport_key()


@pytest.fixture
def bot(site, tg, db, notify_key):
    site.results["A1234567"] = "result_issue"
    return botmod.Bot(db_file=db, every=3600)


def private(text, chat=5):
    return {
        "message_id": 1,
        "date": int(time.time()),
        "chat": {"id": chat, "type": "private"},
        "from": {"id": 7},
        "text": text,
    }


def tap(data, chat=5, kind="private", markup=None):
    msg = {"chat": {"id": chat, "type": kind}, "message_id": 50}
    if markup:
        msg["reply_markup"] = markup
    return {"id": "q1", "data": data, "from": {"id": 7}, "message": msg}


def buttons(params):
    return [b["callback_data"] for row in params["reply_markup"]["inline_keyboard"] for b in row]


def key_of(db, passport="A1234567", code="IN"):
    with storage.Store(db) as store:
        return Application(passport, code).key(store.secret)


# ---------------------------------------------------------------- encryption


def test_sealed_passports_open_only_with_the_same_key_and_row(notify_key):
    token = secrets_box.seal(notify_key, "A1234567", "row1")
    assert token.startswith("v1:") and "A1234567" not in token
    assert secrets_box.unseal(notify_key, token, "row1") == "A1234567"
    assert secrets_box.seal(notify_key, "A1234567", "row1") != token  # a fresh nonce each time
    with pytest.raises(ValueError):
        secrets_box.unseal(notify_key, token, "row2")  # moved to another row
    with pytest.raises(ValueError):
        secrets_box.unseal(b"\0" * 32, token, "row1")  # another key
    with pytest.raises(ValueError):
        secrets_box.unseal(notify_key, token[:-4] + "AAAA", "row1")  # tampered


def test_the_key_setting_is_checked(monkeypatch):
    assert secrets_box.passport_key() is None
    monkeypatch.setenv("EMGS_PASSPORT_KEY", "too-short")
    with pytest.raises(ConfigError, match="--new-passport-key"):
        secrets_box.passport_key()


def test_new_passport_key(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py", "--new-passport-key"])
    assert cli.main() == 0
    monkeypatch.setenv("EMGS_PASSPORT_KEY", capsys.readouterr().out.strip())
    assert len(secrets_box.passport_key()) == 32


# ---------------------------------------------------------------- storage


def test_follow_and_unfollow(db):
    with storage.Store(db) as store:
        assert store.follow(5, "k1", "IN", "v1:sealed")
        assert not store.follow(5, "k1", "IN", "v1:sealed")  # already following
        store.follow(6, "k1", "IN", "v1:sealed")
        store.follow(6, "k2", "NG", "v1:other")
        assert store.followers("k1") == [5, 6]
        assert [r["key"] for r in store.bot_applications()] == ["k1", "k2"]
        assert store.count_followed() == 2
        assert store.unfollow(5, "k1") == 1
        assert "k1" in store.applications()  # 6 still follows it
        assert store.unfollow(6) == 2  # /forget
        assert store.applications() == {}  # nobody follows them: rows and passports gone


def test_a_configured_application_can_be_followed_too(db):
    alice = Application("A1234567", "IN", "Alice")
    with storage.Store(db) as store:
        key = alice.key(store.secret)
        store.sync_applications([alice], {alice: key})
        store.follow(5, key, "IN", "v1:sealed")
        row = store.applications()[key]
        assert row["source"] == "env" and row["passport_enc"] == "v1:sealed"
        assert store.bot_applications() == []  # the watcher checks it as a configured one
        # Taken off EMGS_APPLICATIONS: still watched, for its follower.
        store.sync_applications([], {})
        row = store.applications()[key]
        assert row["source"] == "bot" and row["active"] == 1
        # Unfollowed too: gone.
        store.unfollow(5)
        assert key not in store.applications()


def test_unfollowing_a_configured_one_drops_only_its_stored_passport(db):
    alice = Application("A1234567", "IN", "Alice")
    with storage.Store(db) as store:
        key = alice.key(store.secret)
        store.sync_applications([alice], {alice: key})
        store.follow(5, key, "IN", "v1:sealed")
        store.unfollow(5)
        row = store.applications()[key]
        assert row["passport_enc"] is None and row["source"] == "env" and row["active"] == 1


def test_a_version_1_database_is_upgraded(db):
    con = sqlite3.connect(db)
    con.executescript(f"BEGIN; {storage.MIGRATIONS[0]} PRAGMA user_version = 1; COMMIT;")
    con.execute("INSERT INTO applications (key, created_at, status) VALUES ('k1', 'now', 'Status: x')")
    con.commit()
    con.close()
    with storage.Store(db) as store:
        assert store.db.execute("PRAGMA user_version").fetchone()[0] == len(storage.MIGRATIONS)
        assert store.entry("k1")["status"] == "Status: x"
        store.follow(5, "k1", "IN", "v1:sealed")
        assert store.followers("k1") == [5]


# ---------------------------------------------------------------- the bot


def test_notify_me_shows_only_in_private_chats_with_a_key(site, tg, db, monkeypatch):
    site.results["A1234567"] = "result_issue"
    botmod.Bot(db_file=db).handle(private("A1234567 IN"))  # no key: off
    assert "sub:A1234567:IN" not in buttons(tg.sent()[-1])
    monkeypatch.setenv("EMGS_PASSPORT_KEY", KEY)
    b = botmod.Bot(db_file=db)
    b.handle(private("A1234567 IN"))
    assert buttons(tg.sent()[-1])[-1] == "sub:A1234567:IN"
    b.last_lookup.clear()
    group = dict(private("/status A1234567 IN"), chat={"id": -1, "type": "supergroup"})
    b.handle(group)
    assert "sub:A1234567:IN" not in buttons(tg.sent()[-1])
    assert "/mine" in b.help_text() and "encrypted" in b.help_text()
    assert "/mine" not in botmod.Bot().help_text()


def test_tapping_notify_me_stores_the_passport_encrypted(bot, tg, db, tmp_path):
    markup = {"inline_keyboard": [[{"callback_data": "again:A1234567:IN"}], [{"callback_data": "sub:A1234567:IN"}]]}
    bot.tap(tap("sub:A1234567:IN", markup=markup))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Notifications on"
    key = key_of(db)
    assert tg.sent("editMessageReplyMarkup")[-1]["reply_markup"]["inline_keyboard"][-1] == [
        {"text": "🔕 Stop notifications", "callback_data": f"unsub:{key}"}
    ]
    assert "I'll check passport <code>…4567</code> (IN) every hour" in tg.texts()[-1]
    with storage.Store(db) as store:
        [row] = store.following(5)
    assert row["key"] == key and row["source"] == "bot"
    assert secrets_box.unseal(secrets_box.passport_key(), row["passport_enc"], key) == "A1234567"
    assert b"A1234567" not in (tmp_path / "emgs.db").read_bytes()  # never in the clear

    bot.tap(tap("sub:A1234567:IN", markup=markup))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "You're already getting notifications for this one."
    # A later result for the same passport offers Stop instead.
    bot.handle(private("A1234567 IN"))
    assert buttons(tg.sent()[-1])[-1] == f"unsub:{key}"


def test_notify_me_needs_a_private_chat(bot, tg):
    bot.tap(tap("sub:A1234567:IN", chat=-1, kind="supergroup"))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Notifications work in a private chat with me."


def test_limits(bot, tg, db, monkeypatch):
    monkeypatch.setenv("EMGS_NOTIFY_PER_CHAT", "1")
    bot.tap(tap("sub:A1234567:IN"))
    bot.tap(tap("sub:B7654321:NG"))
    assert tg.sent("answerCallbackQuery")[-1]["text"].startswith("You can follow up to 1 applications")
    monkeypatch.setenv("EMGS_NOTIFY_PER_CHAT", "5")
    monkeypatch.setenv("EMGS_NOTIFY_MAX", "1")
    bot.tap(tap("sub:B7654321:NG", chat=6))
    assert tg.sent("answerCallbackQuery")[-1]["text"].startswith("Sorry, I'm watching as many")
    bot.tap(tap("sub:A1234567:IN", chat=6))  # one already watched costs nothing more
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Notifications on"


def test_mine_stop_and_forget(bot, tg, db):
    bot.handle(private("/mine"))
    assert tg.texts()[-1].startswith("I'm not watching any applications for you")
    bot.tap(tap("sub:A1234567:IN"))
    bot.tap(tap("sub:B7654321:NG"))
    bot.handle(private("/mine"))
    mine = tg.sent()[-1]
    assert "<code>…4567</code>" in mine["text"] and "Not checked yet" in mine["text"]
    key = key_of(db)
    assert buttons(mine) == [f"unsub:{key}", f"unsub:{key_of(db, 'B7654321', 'NG')}"]

    bot.tap(tap(f"unsub:{key}", markup=mine["reply_markup"]))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Notifications off"
    assert buttons(tg.sent("editMessageReplyMarkup")[-1]) == [f"unsub:{key_of(db, 'B7654321', 'NG')}"]
    bot.tap(tap(f"unsub:{key}"))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "You weren't getting notifications for this one."

    bot.handle(private("/forget"))
    assert tg.texts()[-1].startswith("Done. I stopped 1 notification and deleted")
    with storage.Store(db) as store:
        assert store.applications() == {}
    bot.handle(private("/forget"))
    assert tg.texts()[-1] == "I have nothing stored for you."


# ---------------------------------------------------------------- the watcher


@pytest.fixture
def statuses(monkeypatch):
    from emgs_watch import client

    now = {}
    monkeypatch.setattr(client, "check_status", lambda app, raw=False, full=False: now[app.passport])
    return now


@pytest.fixture
def alerts_sent(monkeypatch):
    from emgs_watch import alerts

    sent = []
    monkeypatch.setattr(alerts, "notify", lambda title, message, topic="", html=None, markup=None: sent.append(title))
    return sent


def follow(db, chat, passport="A1234567", code="IN"):
    key = key_of(db, passport, code)
    with storage.Store(db) as store:
        store.follow(chat, key, code, secrets_box.seal(secrets_box.passport_key(), passport, key))
    return key


def test_followers_hear_about_changes_and_the_alert_chat_doesnt(statuses, alerts_sent, tg, db, notify_key):
    key = follow(db, 5)
    statuses["A1234567"] = ISSUE
    assert watcher.run_round([], db, set(), 3600)
    assert tg.sent() == [] and alerts_sent == []  # first check: saved quietly (they just saw it)

    statuses["A1234567"] = APPROVED
    watcher.run_round([], db, set(), 3600)
    assert alerts_sent == []
    [dm] = tg.sent()
    assert dm["chat_id"] == 5 and dm["text"].startswith("🔔 <b>Status changed</b>\n<b>Passport</b> · <code>…4567")
    assert buttons(dm)[0] == "again:A1234567:IN" and buttons(dm)[-1] == f"unsub:{key}"


def test_a_configured_application_with_followers_is_checked_once(statuses, alerts_sent, tg, db, notify_key, site):
    alice = Application("A1234567", "IN", "Alice")
    follow(db, 5)
    statuses["A1234567"] = ISSUE
    watcher.run_round([alice], db, set(), 3600)
    statuses["A1234567"] = APPROVED
    watcher.run_round([alice], db, set(), 3600)
    # The alert chat gets its usual messages; the follower, only the change.
    assert alerts_sent == ["EMGS current status: Alice (…4567)", "EMGS visa status changed: Alice (…4567)"]
    assert [p["chat_id"] for p in tg.sent()] == [5]


def test_a_follower_who_blocked_the_bot_is_unfollowed(statuses, alerts_sent, tg, db, notify_key, monkeypatch):
    from emgs_watch import telegram

    follow(db, 5)
    statuses["A1234567"] = ISSUE
    watcher.run_round([], db, set(), 3600)

    def blocked(method, params, timeout=30):
        raise RuntimeError("Telegram said: Forbidden: bot was blocked by the user")

    monkeypatch.setattr(telegram, "telegram_call", blocked)
    statuses["A1234567"] = APPROVED
    watcher.run_round([], db, set(), 3600)
    with storage.Store(db) as store:
        assert store.applications() == {}


def test_without_the_key_followed_applications_wait(statuses, alerts_sent, tg, db, notify_key, monkeypatch):
    follow(db, 5)
    monkeypatch.delenv("EMGS_PASSPORT_KEY")
    statuses["A1234567"] = ISSUE
    assert watcher.run_round([], db, set(), 3600)
    with storage.Store(db) as store:
        assert store.applications()[key_of(db)]["status"] is None  # not checked, still followed


def test_loop_runs_the_watcher_for_followers_with_no_applications_of_its_own(monkeypatch, tmp_path, notify_key):
    from emgs_watch import bot

    started, watched = {}, {}
    monkeypatch.setattr(bot, "start_bot_thread", lambda w, db_file=None, every=None: started.update(db=db_file))
    monkeypatch.setattr(
        watcher, "watch_forever", lambda apps, db_file, interval, buttons, import_from: watched.update(apps=apps)
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("EMGS_BOT", "true")
    monkeypatch.setenv("EMGS_DB_FILE", str(tmp_path / "emgs.db"))
    monkeypatch.setattr(sys, "argv", ["emgs_status_watch.py", "--loop"])
    cli.main()
    assert watched["apps"] == [] and started["db"] == str(tmp_path / "emgs.db")


def test_checking_and_telling_followers_keeps_the_heartbeat_going(
    statuses, alerts_sent, tg, db, notify_key, monkeypatch
):
    from emgs_watch import health

    beats = []
    monkeypatch.setattr(health, "beat", lambda part, within=health.STEP: beats.append(part))
    follow(db, 5)
    follow(db, 6)
    statuses["A1234567"] = ISSUE
    watcher.run_round([], db, set(), 3600)
    assert beats == ["watcher"]  # one followed application checked
    beats.clear()
    statuses["A1234567"] = APPROVED
    watcher.run_round([], db, set(), 3600)
    assert beats == ["watcher"] * 3  # the check, then each follower
