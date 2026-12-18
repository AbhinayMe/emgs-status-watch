import time

import pytest

from emgs_watch import bot as botmod
from emgs_watch import telegram
from emgs_watch.applications import Application


def message(text, chat=5, kind="private", user=7, reply_to_bot=False, topic=None):
    msg = {
        "message_id": 1,
        "date": int(time.time()),
        "chat": {"id": chat, "type": kind},
        "from": {"id": user},
        "text": text,
    }
    if reply_to_bot:
        msg["reply_to_message"] = {"from": {"id": 1, "is_bot": True}}
    if topic:
        msg.update(message_thread_id=topic, is_topic_message=True)
    return msg


def tap(data, chat=5, user=7, topic=None):
    msg = {"chat": {"id": chat}, "message_id": 50}
    if topic:
        msg.update(message_thread_id=topic, is_topic_message=True)
    return {"id": "q1", "data": data, "from": {"id": user}, "message": msg}


@pytest.fixture
def bot(site, tg):
    site.results["A1234567"] = "result_issue"
    return botmod.Bot()


def ready(bot):
    """Skips the wait between lookups."""
    bot.last_lookup.clear()


def test_help(bot, tg):
    for text in ("/start", "/help", "/status", "/help@emgs_tracker_bot"):
        bot.handle(message(text))
    assert tg.texts() == [botmod.BOT_HELP] * 4


def test_status_in_one_line(bot, tg, site):
    bot.handle(message("/status a1234567 india"))
    [sent] = tg.sent()
    assert sent["parse_mode"] == "HTML"
    assert sent["text"].startswith("<b>Passport</b> · <code>…4567</code> 🇮🇳\n\n⚠️ <b>Pending additional")
    assert sent["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "again:A1234567:IN"
    assert sent["reply_markup"]["inline_keyboard"][0][1]["callback_data"] == "hist:A1234567:IN"
    assert sent["reply_markup"]["inline_keyboard"][1][0]["callback_data"] == "info:A1234567:IN"
    assert site.posts[-1]["travel_doc_no"] == "A1234567"


def test_private_chats_need_no_command(bot, tg):
    bot.handle(message("A1234567 IN"))
    assert "Pending additional document" in tg.texts()[0]


def test_no_record_and_unknown_country(bot, tg):
    bot.handle(message("/status B7654321 NG"))
    ready(bot)
    bot.handle(message("/status B7654321 Atlantis"))
    bot.handle(message("/status nonsense"))
    no_record, unknown, usage = tg.texts()
    assert no_record.startswith("EMGS has no record for passport …4321 (NG)")
    assert unknown.startswith("I don't know the country 'Atlantis'")
    assert usage.startswith("I need a passport number and a country")


def test_country_names_match_by_prefix_only_when_unique(bot, tg):
    assert bot.countries.resolve("indo") == "ID"
    assert bot.countries.resolve("ni") is None  # Niger or Nigeria
    assert bot.countries.resolve("nigeria") == "NG"


def test_one_lookup_at_a_time(bot, tg):
    bot.handle(message("/status A1234567 IN"))
    bot.handle(message("/status A1234567 IN"))
    assert tg.texts()[1].startswith("One lookup at a time, please: try again in")


def test_track_step_by_step_with_a_country_button(bot, tg):
    bot.handle(message("/track"))
    bot.handle(message("not a passport!"))
    bot.handle(message("a123-4567"))
    ask, again, which = tg.sent()
    assert ask["reply_markup"]["force_reply"] is True
    assert again["text"].startswith("That doesn't look like a passport number")
    buttons = [b["callback_data"] for row in which["reply_markup"]["inline_keyboard"] for b in row]
    assert buttons == ["cc:IN", "cc:NG", "cc:BD", "cc:PK", "cc:ID", "cc:CN", "cc:other"]
    assert which["reply_markup"]["inline_keyboard"][0][0]["text"] == "🇮🇳 India"

    bot.tap(tap("cc:IN"))
    assert tg.sent("answerCallbackQuery")[-1]["text"] == "Checking…"
    assert tg.texts("editMessageText") == ["Country: 🇮🇳 IN"]
    assert "Pending additional document" in tg.texts()[-1]
    assert bot.chats == {}  # the conversation is over


def test_track_with_a_typed_country(bot, tg):
    bot.handle(message("/track"))
    bot.handle(message("A1234567"))
    bot.tap(tap("cc:other"))
    assert tg.texts()[-1] == "Type the country's name or two-letter code."
    bot.handle(message("Atlantis"))
    assert "I don't know the country" in tg.texts()[-1]
    bot.handle(message("india"))
    assert "Pending additional document" in tg.texts()[-1]


def test_expired_or_someone_elses_question(bot, tg):
    bot.tap(tap("cc:IN"))
    assert tg.sent("answerCallbackQuery")[0]["text"].startswith("This question has expired")


def test_track_conversations_expire(bot, tg, monkeypatch):
    bot.handle(message("/track"))
    bot.chats[(5, 7)]["at"] -= botmod.BOT_CONVERSATION + 1
    bot.handle(message("A1234567"))  # no longer an answer: read as a one-line lookup
    assert tg.texts()[-1].startswith("I need a passport number and a country")


def test_cancel(bot, tg):
    bot.handle(message("/track"))
    bot.handle(message("/cancel"))
    assert bot.chats == {} and tg.texts()[-1] == "OK, stopped. Send /track to start again."


def test_groups_only_hear_commands_and_answers(bot, tg):
    bot.handle(message("hello there", chat=-100, kind="supergroup"))
    assert tg.calls == []
    bot.handle(message("/track", chat=-100, kind="supergroup", topic=9))
    assert tg.sent()[-1]["message_thread_id"] == 9
    bot.handle(message("A1234567", chat=-100, kind="supergroup"))  # not a reply to the bot
    assert len(tg.sent()) == 1
    bot.handle(message("A1234567", chat=-100, kind="supergroup", reply_to_bot=True, topic=9))
    assert tg.texts()[-1].startswith("Which country issued it?")


def test_allowed_chats(site, tg):
    b = botmod.Bot(frozenset({-100}))
    b.handle(message("/status A1234567 IN"))
    b.tap(tap("again:A1234567:IN"))
    assert tg.texts() == ["Sorry, this bot only answers in the chats it's set up for."]
    assert tg.sent("answerCallbackQuery")[0]["text"] == "This button isn't available here."


def test_check_again_edits_the_result_in_place(bot, tg):
    bot.tap(tap("again:A1234567:IN"))
    [edit] = tg.sent("editMessageText")
    assert edit["message_id"] == 50 and "<i>Checked again " in edit["text"]
    assert edit["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "again:A1234567:IN"


def test_history_button(bot, tg):
    bot.tap(tap("hist:A1234567:IN"))
    assert tg.sent("answerCallbackQuery")[0]["text"] == "Getting the history…"
    [history] = tg.texts()
    assert history.startswith("📜 <b>Passport</b> · <code>…4567</code> 🇮🇳")
    assert "🗓 <b>Progress history</b>" in history and "<i>As of " in history
    assert "JANE DOE" not in history


def test_broken_buttons(bot, tg):
    bot.tap(tap("again:bad"))
    assert tg.sent("answerCallbackQuery")[0]["text"].startswith("This button no longer works")


def buttons(sent):
    """Each button's callback data, row by row."""
    return [[b["callback_data"] for b in row] for row in sent["reply_markup"]["inline_keyboard"]]


def test_no_record_offers_check_again_and_another_passport(bot, tg):
    bot.handle(message("/status B7654321 NG"))
    [sent] = tg.sent()
    assert buttons(sent) == [["again:B7654321:NG", "track"]]  # no History or Application details
    assert [b["text"] for b in sent["reply_markup"]["inline_keyboard"][0]] == ["🔄 Check again", "✏️ Another passport"]


def test_no_record_after_track_has_the_same_buttons(bot, tg):
    bot.handle(message("/track"))
    bot.handle(message("B7654321"))
    bot.tap(tap("cc:NG"))
    assert buttons(tg.sent()[-1]) == [["again:B7654321:NG", "track"]]


def test_another_passport_starts_track(bot, tg):
    bot.tap(tap("track", chat=-200, user=9, topic=9))
    [ask] = tg.sent()
    assert ask["text"] == "What's the passport number?" and ask["message_thread_id"] == 9
    assert ask["reply_markup"]["force_reply"] is True
    assert bot.chats[(-200, 9)]["step"] == "passport"
    bot.handle(message("A1234567", chat=-200, kind="supergroup", user=9, reply_to_bot=True, topic=9))
    assert tg.texts()[-1].startswith("Which country issued it?")


def test_check_again_gets_the_full_buttons_once_emgs_has_a_record(bot, tg, site):
    bot.tap(tap("again:B7654321:NG"))
    assert buttons(tg.sent("editMessageText")[-1]) == [["again:B7654321:NG", "track"]]
    site.results["B7654321"] = "result_issue"
    ready(bot)
    bot.tap(tap("again:B7654321:NG"))
    assert buttons(tg.sent("editMessageText")[-1]) == [
        ["again:B7654321:NG", "hist:B7654321:NG"],
        ["info:B7654321:NG"],
    ]


def test_no_record_under_a_watcher_alert_has_check_again_only(site, tg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    b = botmod.Bot(frozenset({5}), {"f1ngerpr1nt": Application("B7654321", "NG", "Bob")})
    b.tap(tap("wagain:f1ngerpr1nt", chat=-100))
    assert buttons(tg.sent()[-1]) == [["wagain:f1ngerpr1nt"]]


def test_site_down(bot, tg, monkeypatch):
    from emgs_watch import client

    def down(*args, **kwargs):
        raise RuntimeError("timed out")

    monkeypatch.setattr(client, "fetch", down)
    bot.handle(message("/status A1234567 IN"))
    assert tg.texts() == ["I couldn't reach the EMGS site just now. Please try again in a few minutes."]
    bot.countries.codes = {"IN": "INDIA"}
    bot.countries.fetched = time.monotonic()
    ready(bot)
    bot.handle(message("/status A1234567 IN"))
    assert tg.texts()[-1].startswith("I couldn't get the status from the EMGS site")
    assert buttons(tg.sent()[-1]) == [["again:A1234567:IN"]]  # just Check again


def test_formatting_refused_sends_plain_text(bot, tg):
    tg.fail_html = True
    bot.handle(message("/status A1234567 IN"))
    plain = tg.sent()[-1]
    assert "parse_mode" not in plain and plain["text"].startswith("Passport · …4567 🇮🇳")


def test_plain_text():
    assert telegram.plain_text("<b>A &amp; B</b>") == "A & B"


ALICE = Application("A1234567", "IN", "Alice")


@pytest.fixture
def watching(site, tg, monkeypatch):
    """A bot running beside the watcher, which posts to chat -100."""
    site.results["A1234567"] = "result_issue"
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    return botmod.Bot(frozenset({5}), {"f1ngerpr1nt": ALICE})


def test_check_again_under_a_watcher_alert_replies_in_its_topic(watching, tg):
    watching.tap(tap("wagain:f1ngerpr1nt", chat=-100, topic=42))
    assert tg.sent("answerCallbackQuery")[0]["text"] == "Checking…"
    assert not tg.sent("editMessageText")  # the alert itself stays as it was
    [reply] = tg.sent()
    assert reply["message_thread_id"] == 42 and reply["reply_parameters"]["message_id"] == 50
    assert reply["text"].startswith("<b>Alice</b> · <code>…4567</code>")
    assert "<i>Checked again " in reply["text"]
    assert reply["reply_markup"] == botmod.watched_buttons("f1ngerpr1nt")


def test_history_under_a_watcher_alert(watching, tg):
    watching.tap(tap("whist:f1ngerpr1nt", chat=-100, topic=42))
    [history] = tg.sent()
    assert history["message_thread_id"] == 42 and "🗓 <b>Progress history</b>" in history["text"]
    assert "A1234567" not in history["text"] and "JANE DOE" not in history["text"]


def test_watcher_buttons_work_only_in_the_alerts_chat(watching, tg):
    watching.tap(tap("whist:f1ngerpr1nt", chat=5))  # allowed for lookups, but not the alerts chat
    watching.tap(tap("whist:unknown", chat=-100))  # e.g. removed from EMGS_APPLICATIONS
    notes = [p["text"] for p in tg.sent("answerCallbackQuery")]
    assert notes == ["This button isn't available here.", "This application isn't being watched any more."]
    assert not tg.sent()


def test_watcher_buttons_wait_between_lookups(watching, tg):
    watching.tap(tap("wagain:f1ngerpr1nt", chat=-100))
    watching.tap(tap("whist:f1ngerpr1nt", chat=-100))
    assert tg.sent("answerCallbackQuery")[1]["text"].startswith("One lookup at a time")
    assert len(tg.sent()) == 1


def test_details_button_in_a_private_chat(bot, tg):
    bot.tap(tap("info:A1234567:IN"))
    assert tg.sent("answerCallbackQuery")[0]["text"] == "Getting the details…"
    [reply] = tg.sent()
    assert reply["reply_parameters"]["message_id"] == 50
    text = reply["text"]
    assert "Full Name: JANE DOE" in text and "Application Number: <code>700000001</code>" in text
    assert "Travel Document Number: <code>…4567</code>" in text and "A1234567" not in text
    assert "Application Type: Student Pass" in text and "<i>As of " in text


def test_details_button_in_a_group_topic(bot, tg):
    bot.tap(tap("info:A1234567:IN", chat=-200, topic=9))
    [reply] = tg.sent()
    assert reply["chat_id"] == -200 and reply["message_thread_id"] == 9
    assert "Full Name: JANE DOE" in reply["text"]


def test_details_for_no_record_and_the_wait(bot, tg):
    bot.tap(tap("info:B7654321:NG"))
    bot.tap(tap("info:A1234567:IN"))
    assert tg.texts() == ["EMGS has no record for passport …4321 (NG)."]
    assert tg.sent("answerCallbackQuery")[1]["text"].startswith("One lookup at a time")


def test_details_under_a_watcher_alert(watching, tg):
    watching.tap(tap("winfo:f1ngerpr1nt", chat=-100, topic=42))
    [reply] = tg.sent()
    assert reply["message_thread_id"] == 42
    assert reply["text"].startswith("<b>Alice</b> · <code>…4567</code>")
    assert "Application Number: <code>700000001</code>" in reply["text"]


def test_button_data_fits_telegram_limit():
    longest = Application("A" * 16, "IN")
    for row in botmod.again_button(longest)["inline_keyboard"] + botmod.watched_buttons("f" * 20)["inline_keyboard"]:
        assert all(len(b["callback_data"].encode()) <= 64 for b in row)


def test_country_code(bot, tg):
    bot.handle(message("/country_code india"))
    bot.handle(message("/country_code ni"))
    bot.handle(message("/country_code IN"))
    bot.handle(message("/country_code Atlantis"))
    bot.handle(message("/country_code"))
    india, ni, by_code, none, usage = tg.texts()
    assert india == "🇮🇳 <code>IN</code> · India"
    assert ni.split("\n") == ["🇳🇪 <code>NE</code> · Niger", "🇳🇬 <code>NG</code> · Nigeria"]
    assert by_code == india
    assert none.startswith("No country on the EMGS form matches 'Atlantis'")
    assert usage.startswith("Send a country's name after the command")


def test_country_commands_work_in_groups(bot, tg):
    bot.handle(message("/country_code@emgs_tracker_bot india", chat=-200, kind="supergroup", topic=9))
    [sent] = tg.sent()
    assert sent["message_thread_id"] == 9 and sent["text"] == "🇮🇳 <code>IN</code> · India"


def test_country_list(bot, tg):
    bot.handle(message("/country_list"))
    [text] = tg.texts()
    lines = text.split("\n")
    assert lines[0] == "🌍 <b>Countries and their EMGS codes</b>"
    assert lines[2:9] == [
        "🇧🇩 <code>BD</code> · Bangladesh",
        "🇨🇳 <code>CN</code> · China",
        "🇮🇳 <code>IN</code> · India",
        "🇮🇩 <code>ID</code> · Indonesia",
        "🇳🇪 <code>NE</code> · Niger",
        "🇳🇬 <code>NG</code> · Nigeria",
        "🇵🇰 <code>PK</code> · Pakistan",
    ]


def test_a_long_country_list_is_split(bot):
    bot.countries.codes = {f"{a}{b}": f"COUNTRY {a}{b}" for a in "ABCDEFGHIJ" for b in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    bot.countries.fetched = time.monotonic()
    messages = botmod.country_list_messages(bot.countries)
    assert len(messages) > 1 and all(len(m) <= 4000 for m in messages)
    assert sum(m.count("<code>") for m in messages) == 260
    assert messages[1].startswith("🌍 <b>Countries</b> <i>(continued)</i>")


def test_country_list_when_the_site_is_down(bot, tg, monkeypatch):
    from emgs_watch import client

    monkeypatch.setattr(client, "fetch", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    bot.handle(message("/country_list"))
    bot.handle(message("/country_code india"))
    assert tg.texts() == [botmod.COUNTRY_UNAVAILABLE] * 2
