"""The lookup bot: /status in one line, or /track step by step."""

import re
import sys
import threading
import time
from datetime import datetime

from . import client, health, secrets_box, telegram
from .applications import Application
from .config import bot_allowed_chats, describe, env, notify_max, notify_per_chat
from .layout import app_heading, details_html, escape, flag, history_html, render_html
from .parser import NO_RECORD, details, history_parts
from .storage import Store

BOT_COOLDOWN = 30  # seconds a chat waits between lookups, to go easy on the site
BOT_STALE = 10 * 60  # messages older than this (sent while it was down) are skipped
BOT_CONVERSATION = 10 * 60  # a /track conversation left this long is forgotten
BOT_COUNTRIES = ("IN", "NG", "BD", "PK", "ID", "CN")  # the buttons /track offers
BOT_HELP = (
    "I look up EMGS visa application statuses.\n\n"
    "/track: I'll ask for the passport number, then the country.\n"
    "/status A1234567 IN: the same in one line (the country can also be its name, "
    "e.g. India). In a private chat you can leave out /status.\n"
    "/cancel: stop a /track you've started.\n"
    "/country_code India: the two-letter code EMGS uses for a country.\n"
    "/country_list: every country with its code.\n\n"
    "Each result has a Check again button, a History button for every update "
    "and comment EMGS shows, and an Application details button (name, application "
    "number and type). If EMGS has no record, you can check again or try another "
    "passport. Passport numbers aren't saved or logged."
)
# The help when "Notify me" is on: what's stored, and how to stop.
BOT_HELP_NOTIFY = (
    "I look up EMGS visa application statuses, and can watch one for you.\n\n"
    "/track: I'll ask for the passport number, then the country.\n"
    "/status A1234567 IN: the same in one line (the country can also be its name, "
    "e.g. India). In a private chat you can leave out /status.\n"
    "/cancel: stop a /track you've started.\n"
    "/mine: the applications I'm watching for you, each with a Stop button.\n"
    "/forget: stop them all and delete what I stored for you.\n"
    "/country_code India: the two-letter code EMGS uses for a country.\n"
    "/country_list: every country with its code.\n\n"
    "Each result has Check again, History and Application details buttons. In this "
    "private chat it also has 🔔 Notify me: I then check every {every} and message "
    "you here only when something changes.\n\n"
    "Privacy: a lookup saves nothing. Only when you tap Notify me do I store that "
    "passport number, encrypted, with your chat, so I can check it for you. Stop it, "
    "or send /forget, and it's deleted. The code is open source: "
    "github.com/AbhinayMe/emgs-status-watch"
)
COMMANDS = ("", "/start", "/help", "/status", "/track", "/cancel", "/country_code", "/country_list", "/mine", "/forget")
LOOKUP = re.compile(r"^(?P<pp>[A-Za-z0-9]{5,16})\s*[:\s,]\s*(?P<nat>[A-Za-z][A-Za-z .'()-]*)$")


class Countries:
    """The site's nationality codes and names, fetched when first needed and
    refreshed daily, so people can type "India" as well as "IN"."""

    def __init__(self):
        self.codes, self.fetched = {}, 0.0

    def resolve(self, text):
        """A two-letter code for what was typed, or None if it matches nothing."""
        if time.monotonic() - self.fetched > 86400 or not self.codes:
            with client.SITE_LOCK:
                page, _ = client.get_form_page(client.http_opener())
            self.codes, self.fetched = client.nationalities(page), time.monotonic()
        text = re.sub(r"\s+", " ", text).strip()
        if text.upper() in self.codes:
            return text.upper()
        by_name = {name.lower(): code for code, name in self.codes.items()}
        if text.lower() in by_name:
            return by_name[text.lower()]
        starts = [code for name, code in by_name.items() if name.startswith(text.lower())]
        return starts[0] if len(starts) == 1 else None

    def names(self):
        """Code -> the site's name for it (fetched if needed)."""
        if not self.codes:
            self.resolve("IN")
        return self.codes


# What a lookup found, which decides the buttons under its reply.
FOUND, NOT_FOUND, FAILED = "found", "not found", "failed"


def bot_lookup(app):
    """Looks up one application: (the reply as Telegram HTML, FOUND, NOT_FOUND or FAILED)."""
    try:
        summary = client.check_status(app)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: lookup failed: {e}", file=sys.stderr, flush=True)
        return "I couldn't get the status from the EMGS site just now. Please try again in a few minutes.", FAILED
    if summary == NO_RECORD:
        return (
            f"EMGS has no record for passport {escape(app.tail)} ({app.nationality}). Check the "
            "number and the country; a new application can take a few days to show up."
        ), NOT_FOUND
    return render_html(summary, app_heading(app)), FOUND


def resolve_country(countries, text):
    """(code, None) or (None, the reply explaining what went wrong)."""
    try:
        code = countries.resolve(text)
    except Exception as e:
        print(
            f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't load the country list: {e}", file=sys.stderr, flush=True
        )
        return None, "I couldn't reach the EMGS site just now. Please try again in a few minutes."
    if not code:
        return None, (
            f"I don't know the country {escape(repr(text.strip()))}. Use its two-letter code "
            "(e.g. IN for India, NG for Nigeria) or its full name as EMGS spells it. "
            "/country_list shows them all."
        )
    return code, None


COUNTRY_UNAVAILABLE = "I couldn't load the country list from the EMGS site just now. Please try again in a few minutes."
COUNTRY_MATCHES = 15  # the most matches /country_code lists


def country_names(countries):
    """The site's code -> name, or None if it can't be loaded."""
    try:
        return countries.names()
    except Exception as e:
        print(
            f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't load the country list: {e}", file=sys.stderr, flush=True
        )
        return None


def country_line(code, name):
    return f"{flag(code)} <code>{code}</code> · {escape(name.title())}"


def country_code_reply(countries, text):
    """The reply to /country_code NAME: every country whose name (or code) matches,
    as Telegram HTML."""
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return "Send a country's name after the command, e.g.\n/country_code India\n\nOr /country_list for all of them."
    names = country_names(countries)
    if names is None:
        return COUNTRY_UNAVAILABLE
    wanted = text.lower()
    exact = [c for c, n in names.items() if n.lower() == wanted or c.lower() == wanted]
    starts = [c for c, n in names.items() if n.lower().startswith(wanted)]
    within = [c for c, n in names.items() if wanted in n.lower() and c not in starts]
    found = exact or sorted(starts, key=names.get) + sorted(within, key=names.get)
    if not found:
        return (
            f"No country on the EMGS form matches {escape(repr(text))}. "
            "Send /country_list to see every country with its code."
        )
    lines = [country_line(c, names[c]) for c in found[:COUNTRY_MATCHES]]
    if len(found) > COUNTRY_MATCHES:
        lines.append(f"<i>…and {len(found) - COUNTRY_MATCHES} more. Type more of the name to narrow it down.</i>")
    return "\n".join(lines)


def country_list_messages(countries, limit=3800):
    """The reply to /country_list: every country on the EMGS form with its code,
    A to Z, split into as many messages as it takes."""
    names = country_names(countries)
    if names is None:
        return [COUNTRY_UNAVAILABLE]
    messages, text = [], "🌍 <b>Countries and their EMGS codes</b>\n"
    for code, name in sorted(names.items(), key=lambda kv: kv[1]):
        line = "\n" + country_line(code, name)
        if len(text) + len(line) > limit:
            messages.append(text)
            text = "🌍 <b>Countries</b> <i>(continued)</i>\n"
        text += line
    messages.append(text + "\n\n<i>Use the code with /status, e.g. /status A1234567 IN</i>")
    return messages


def bot_answer(text, countries):
    """The reply to a one-line lookup (the words after /status, or a private message):
    (text as Telegram HTML, the buttons to show under it or None)."""
    m = LOOKUP.match(text.strip())
    if not m:
        return (
            "I need a passport number and a country, e.g.\n/status A1234567 IN\n\n"
            "Or send /track and I'll ask for them one at a time."
        ), None
    code, problem = resolve_country(countries, m["nat"])
    if problem:
        return problem, None
    app = Application(m["pp"].upper(), code)
    text, outcome = bot_lookup(app)
    return text, again_button(app, outcome)


def result_buttons(again, hist, info, outcome=FOUND, other=None):
    """The buttons under a result, given each one's callback data. History and
    Application details only make sense once EMGS has the application, so a "no
    record" or a failed lookup gets Check again alone, plus `other` (a button to
    look up another passport) when there's no record."""
    check = {"text": "🔄 Check again", "callback_data": again}
    if outcome != FOUND:
        rows = [[check]]
        if outcome == NOT_FOUND and other:
            rows[0].append({"text": "✏️ Another passport", "callback_data": other})
        return {"inline_keyboard": rows}
    return {
        "inline_keyboard": [
            [check, {"text": "📜 History", "callback_data": hist}],
            [{"text": "🪪 Application details", "callback_data": info}],
        ]
    }


def again_button(app, outcome=FOUND):
    """The buttons under a result: Check again, History and Application details
    (only Check again and Another passport when EMGS has no record). The passport
    rides in the buttons' data, which Telegram keeps with the message; nothing is
    stored by the bot."""
    ref = f"{app.passport}:{app.nationality}"
    return result_buttons(f"again:{ref}", f"hist:{ref}", f"info:{ref}", outcome, "track")


def watched_buttons(key, outcome=FOUND):
    """The same buttons, under the watcher's own messages. These name the application
    by its saved fingerprint, never its passport number: the alerts
    chat may have other members, and button data travels with the message. The
    watcher's passports come from its settings, so there's no Another passport."""
    return result_buttons(f"wagain:{key}", f"whist:{key}", f"winfo:{key}", outcome)


def bot_details(app):
    """Looks up one application's details (name, masked travel document number,
    application number and type, status), as Telegram HTML. Shown only when
    someone taps for it; never saved or logged."""
    try:
        with client.SITE_LOCK:
            text = client._check_status(app, raw=True)
        d = details(text)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: details lookup failed: {e}", file=sys.stderr, flush=True)
        return "I couldn't get the details from the EMGS site just now. Please try again in a few minutes."
    if d is None:
        return f"EMGS has no record for passport {escape(app.tail)} ({app.nationality})."
    return details_html(d, app_heading(app)) + f"\n\n<i>As of {datetime.now():%d/%m/%Y %H:%M}</i>"


def bot_history(app):
    """Looks up one application's full history: a list of messages, Telegram HTML."""
    try:
        with client.SITE_LOCK:
            text = client._check_status(app, raw=True)
        parts = history_parts(text)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: history lookup failed: {e}", file=sys.stderr, flush=True)
        return ["I couldn't get the history from the EMGS site just now. Please try again in a few minutes."]
    if parts is None:
        return [f"EMGS has no record for passport {escape(app.tail)} ({app.nationality})."]
    messages = history_html(parts, app_heading(app, "📜"))
    messages[-1] += f"\n\n<i>As of {datetime.now():%d/%m/%Y %H:%M}</i>"
    return messages


class Bot:
    """Answers lookups: /status in one line, or /track step by step."""

    def __init__(self, allowed=frozenset(), watched=None, db_file=None, every=None):
        self.allowed = allowed
        # The watcher's applications by fingerprint, for the buttons under its messages.
        self.watched = watched or {}
        # "Notify me" needs the watcher's database (it does the checking) and the
        # key that encrypts stored passports; without both it's off.
        self.db_file = db_file
        self.key = secrets_box.passport_key() if db_file else None
        self.every = every
        self.countries = Countries()
        self.last_lookup = {}  # chat ID -> when it last looked something up
        self.chats = {}  # (chat ID, user ID) -> a /track conversation in progress

    # --- sending

    def send(self, chat_id, text, reply_to=None, topic=None, markup=None, html=False):
        params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if html:
            params["parse_mode"] = "HTML"
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if topic:
            params["message_thread_id"] = topic
        if markup:
            params["reply_markup"] = markup
        return telegram.telegram_call_html("sendMessage", params)

    def reply(self, msg, text, markup=None, html=False):
        topic = msg.get("message_thread_id") if msg.get("is_topic_message") else None
        return self.send(msg["chat"]["id"], text, msg["message_id"], topic, markup, html)

    def ask(self, msg, text, placeholder, html=False):
        """A question whose answer box opens by itself; in a group, only for the asker."""
        return self.reply(
            msg, text, {"force_reply": True, "selective": True, "input_field_placeholder": placeholder}, html
        )

    # --- rules

    def cooldown(self, chat_id):
        """Seconds this chat must still wait before its next lookup (0: go ahead)."""
        wait = BOT_COOLDOWN - (time.monotonic() - self.last_lookup.get(chat_id, -BOT_COOLDOWN))
        return int(wait) + 1 if wait > 0 else 0

    def conversation(self, chat_id, user_id):
        conv = self.chats.get((chat_id, user_id))
        if conv and time.monotonic() - conv["at"] > BOT_CONVERSATION:
            del self.chats[(chat_id, user_id)]
            return None
        return conv

    # --- messages

    def handle(self, msg):
        """Answers one incoming message, if it's for the bot."""
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        text = (msg.get("text") or "").strip()
        if not chat or not text or sender.get("is_bot"):
            return
        private = chat.get("type") == "private"
        command, _, rest = text.partition(" ") if text.startswith("/") else ("", "", text)
        command = command.split("@")[0].lower()
        conv = self.conversation(chat["id"], sender.get("id"))
        # In a group, plain text counts only as an answer to the bot's question.
        answering = (
            conv and not command and (private or ((msg.get("reply_to_message") or {}).get("from") or {}).get("is_bot"))
        )
        if not answering and (command not in COMMANDS or (not command and not private)):
            return
        if self.allowed and chat["id"] not in self.allowed:
            self.reply(msg, "Sorry, this bot only answers in the chats it's set up for.")
            return
        key = (chat["id"], sender.get("id"))
        if command == "/cancel":
            self.chats.pop(key, None)
            self.reply(msg, "OK, stopped. Send /track to start again.")
        elif command in ("/start", "/help") or (command == "/status" and not rest.strip()):
            self.reply(msg, self.help_text())
        elif command == "/mine":
            self.show_mine(msg)
        elif command == "/forget":
            self.forget(msg)
        elif command == "/country_code":
            self.reply(msg, country_code_reply(self.countries, rest), html=True)
        elif command == "/country_list":
            for text in country_list_messages(self.countries):
                self.reply(msg, text, html=True)
        elif command == "/track":
            self.start_track(msg, key)
        elif answering:
            self.answer(msg, key, conv, text)
        else:  # /status PASSPORT COUNTRY, or the same in a private chat without /status
            if not LOOKUP.match(rest.strip()):
                self.reply(msg, bot_answer(rest, self.countries)[0], html=True)  # explains the format
                return
            if self.wait_reply(msg, chat["id"]):
                return
            text, markup = bot_answer(rest, self.countries)
            self.reply(msg, text, self.with_notify(msg, markup), html=True)

    def start_track(self, msg, key):
        """Starts /track: asks for the passport number."""
        self.chats[key] = {"step": "passport", "at": time.monotonic()}
        self.ask(msg, "What's the passport number?", "e.g. A1234567")

    def wait_reply(self, msg, chat_id):
        """Replies and returns True if the chat must wait; otherwise starts its wait."""
        wait = self.cooldown(chat_id)
        if wait:
            self.reply(msg, f"One lookup at a time, please: try again in {wait} seconds.")
            return True
        self.last_lookup[chat_id] = time.monotonic()
        return False

    def answer(self, msg, key, conv, text):
        """The next step of /track: the passport number, then a typed country."""
        conv["at"] = time.monotonic()
        if conv["step"] == "passport":
            passport = re.sub(r"[\s-]", "", text).upper()
            if not re.fullmatch(r"[A-Z0-9]{5,16}", passport):
                self.ask(
                    msg,
                    "That doesn't look like a passport number (5 to 16 letters and "
                    "digits). What's the passport number? Or /cancel.",
                    "e.g. A1234567",
                )
                return
            conv.update(step="country", passport=passport)
            self.reply(msg, "Which country issued it? Tap one, or tap Other to type it.", self.country_buttons())
            return
        code, problem = resolve_country(self.countries, text)
        if problem:
            self.ask(msg, problem + "\n\nWhich country? Or /cancel.", "e.g. India or IN", html=True)
            return
        self.finish(msg, key, conv, code)

    def finish(self, msg, key, conv, code):
        """Looks up the passport and country collected by /track."""
        if self.wait_reply(msg, key[0]):
            return  # the conversation stays, so they can answer again after the wait
        del self.chats[key]
        app = Application(conv["passport"], code)
        text, outcome = bot_lookup(app)
        self.reply(msg, text, self.with_notify(msg, again_button(app, outcome)), html=True)

    def country_buttons(self):
        try:
            names = self.countries.names()
        except Exception:
            names = {}
        buttons = [{"text": f"{flag(c)} {names.get(c, c).title()}", "callback_data": f"cc:{c}"} for c in BOT_COUNTRIES]
        rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
        rows.append([{"text": "Other: type it", "callback_data": "cc:other"}])
        return {"inline_keyboard": rows}

    # --- button taps

    def tap(self, query):
        """Handles a button tap: a country for /track, or Check again. Telegram wants
        a tap acknowledged within seconds, so that comes first and the lookup after."""
        data, sender = query.get("data") or "", query.get("from") or {}
        msg = query.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        note, work = "", None
        if data.startswith(("wagain:", "whist:", "winfo:")):
            note, work = self.tap_watched(msg, chat_id, data)
        elif chat_id is None or (self.allowed and chat_id not in self.allowed):
            note = "This button isn't available here."
        elif data.startswith("cc:"):
            note, work = self.tap_country(msg, (chat_id, sender.get("id")), data[3:])
        elif data.startswith("again:"):
            note, work = self.tap_again(msg, chat_id, data)
        elif data.startswith("hist:"):
            note, work = self.tap_history(msg, chat_id, data)
        elif data.startswith("info:"):
            note, work = self.tap_details(msg, chat_id, data)
        elif data.startswith("sub:"):
            note, work = self.tap_follow(msg, chat_id, data)
        elif data.startswith("unsub:"):
            note, work = self.tap_unfollow(msg, chat_id, data[6:])
        elif data == "track":  # Another passport, under a "no record" reply
            note, work = "", lambda: self.start_track(msg, (chat_id, sender.get("id")))
        try:
            telegram.telegram_call("answerCallbackQuery", {"callback_query_id": query["id"], "text": note})
        except RuntimeError as e:  # e.g. a tap from before a restart: still do the work
            print(
                f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't acknowledge a button tap: {e}",
                file=sys.stderr,
                flush=True,
            )
        if work:
            work()

    def tap_country(self, msg, key, code):
        """(the note shown on the tap, the work to do after it, or None)."""
        conv = self.conversation(*key)
        if not conv or conv["step"] != "country":
            return "This question has expired, or it's someone else's. Send /track to start.", None
        conv["at"] = time.monotonic()
        if code == "other":
            conv["step"] = "country-typed"

            def other():
                self.edit(msg, "Which country issued it?")
                self.ask(msg, "Type the country's name or two-letter code.", "e.g. India or IN")

            return "", other
        if code not in BOT_COUNTRIES:
            return "Unknown country.", None
        wait = self.cooldown(key[0])
        if wait:  # keep the buttons, so they can tap again after the wait
            return f"One lookup at a time, please: try again in {wait} seconds.", None

        def look_up():
            self.edit(msg, f"Country: {flag(code)} {code}")
            self.finish(msg, key, conv, code)

        return "Checking…", look_up

    def tapped_app(self, chat_id, data):
        """(the application a button names, or None, and the note if it can't go ahead)."""
        _, passport, code = (data.split(":") + ["", ""])[:3]
        if not (re.fullmatch(r"[A-Z0-9]{5,16}", passport) and re.fullmatch(r"[A-Z]{2}", code)):
            return None, "This button no longer works. Send /track to look it up again."
        wait = self.cooldown(chat_id)
        if wait:
            return None, f"One lookup at a time, please: try again in {wait} seconds."
        self.last_lookup[chat_id] = time.monotonic()
        return Application(passport, code), ""

    def tap_again(self, msg, chat_id, data):
        """(the note shown on the tap, the work to do after it, or None)."""
        app, problem = self.tapped_app(chat_id, data)
        if not app:
            return problem, None

        def look_up():
            # Update the result in place, with the time, so it's clear it was rechecked.
            # The buttons follow the new result: History appears once EMGS has a record.
            text, outcome = bot_lookup(app)
            self.edit(
                msg,
                f"{text}\n\n<i>Checked again {datetime.now():%d/%m/%Y %H:%M}</i>",
                self.with_notify(msg, again_button(app, outcome)),
                html=True,
            )

        return "Checking…", look_up

    def tap_history(self, msg, chat_id, data):
        """Posts the full history as a reply to the result, which stays as it is."""
        app, problem = self.tapped_app(chat_id, data)
        if not app:
            return problem, None

        def post():
            for text in bot_history(app):  # a long history comes as a few messages, in order
                self.reply(msg, text, html=True)

        return "Getting the history…", post

    def tap_details(self, msg, chat_id, data):
        """Posts the application's details as a reply to the result."""
        app, problem = self.tapped_app(chat_id, data)
        if not app:
            return problem, None
        return "Getting the details…", lambda: self.reply(msg, bot_details(app), html=True)

    def tap_watched(self, msg, chat_id, data):
        """A button under one of the watcher's messages. It works only in the chat the
        watcher posts to (whatever EMGS_BOT_CHATS says, since that chat already sees
        these statuses), and only for an application it's still watching. The answer
        is a reply, so the alert above stays as it was; nothing saved changes."""
        kind, _, key = data.partition(":")
        alert_chat = env("TELEGRAM_CHAT_ID")
        if chat_id is None or str(chat_id) != alert_chat:
            return "This button isn't available here.", None
        app = self.watched.get(key)
        if not app:
            return "This application isn't being watched any more.", None
        wait = self.cooldown(chat_id)
        if wait:
            return f"One lookup at a time, please: try again in {wait} seconds.", None
        self.last_lookup[chat_id] = time.monotonic()
        if kind == "whist":

            def post_history():
                for text in bot_history(app):
                    self.reply(msg, text, html=True)

            return "Getting the history…", post_history
        if kind == "winfo":
            return "Getting the details…", lambda: self.reply(msg, bot_details(app), html=True)

        def post_status():
            text, outcome = bot_lookup(app)
            text += f"\n\n<i>Checked again {datetime.now():%d/%m/%Y %H:%M}</i>"
            self.reply(msg, text, watched_buttons(key, outcome), html=True)

        return "Checking…", post_status

    # --- Notify me (subscriptions)

    @property
    def notify_on(self):
        return self.key is not None

    def help_text(self):
        if not self.notify_on:
            return BOT_HELP
        every = describe(self.every).replace("1 ", "", 1) if self.every else "hour"
        return BOT_HELP_NOTIFY.format(every=every)

    def store(self):
        return Store(self.db_file)

    def with_notify(self, msg, markup):
        """Adds the Notify me button (or Stop notifications, if this chat already
        follows it) under a result in a private chat. The application comes from
        the result's Check again button."""
        if not (self.notify_on and markup and (msg.get("chat") or {}).get("type") == "private"):
            return markup
        again = markup["inline_keyboard"][0][0]["callback_data"]
        if not again.startswith("again:"):
            return markup
        _, passport, code = again.split(":")
        app = Application(passport, code)
        try:
            with self.store() as store:
                key = app.key(store.secret)
                followed = key in {r["key"] for r in store.following(msg["chat"]["id"])}
        except Exception as e:  # never lose the result over this
            print(
                f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't read subscriptions: {e}", file=sys.stderr, flush=True
            )
            return markup
        button = (
            {"text": "🔕 Stop notifications", "callback_data": f"unsub:{key}"}
            if followed
            else {"text": "🔔 Notify me when this changes", "callback_data": f"sub:{passport}:{code}"}
        )
        return {"inline_keyboard": markup["inline_keyboard"] + [[button]]}

    def swap_notify(self, msg, button):
        """Replaces the last row of a result's buttons (Notify me / Stop) in place."""
        rows = ((msg.get("reply_markup") or {}).get("inline_keyboard") or [])[:-1]
        try:
            telegram.telegram_call(
                "editMessageReplyMarkup",
                {
                    "chat_id": msg["chat"]["id"],
                    "message_id": msg["message_id"],
                    "reply_markup": {"inline_keyboard": rows + [[button]]},
                },
            )
        except RuntimeError as e:
            if "not modified" not in str(e):
                print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't update the buttons: {e}", file=sys.stderr)

    def tap_follow(self, msg, chat_id, data):
        """🔔 Notify me: stores the passport (encrypted) and this chat, so the
        watcher checks it each round and messages here when it changes."""
        if not self.notify_on:
            return "Notifications aren't available on this bot.", None
        if (msg.get("chat") or {}).get("type") != "private":
            return "Notifications work in a private chat with me.", None
        _, passport, code = (data.split(":") + ["", ""])[:3]
        if not (re.fullmatch(r"[A-Z0-9]{5,16}", passport) and re.fullmatch(r"[A-Z]{2}", code)):
            return "This button no longer works. Send /track to look it up again.", None
        app = Application(passport, code)
        with self.store() as store:
            key = app.key(store.secret)
            mine = [r["key"] for r in store.following(chat_id)]
            if key in mine:
                self.swap_notify(msg, {"text": "🔕 Stop notifications", "callback_data": f"unsub:{key}"})
                return "You're already getting notifications for this one.", None
            if len(mine) >= notify_per_chat():
                return f"You can follow up to {notify_per_chat()} applications. Send /mine to stop one first.", None
            watched = {r["key"] for r in store.bot_applications()}
            if key not in watched and store.count_followed() >= notify_max():
                return "Sorry, I'm watching as many applications as I can right now. Please try again later.", None
            store.follow(chat_id, key, code, secrets_box.seal(self.key, passport, key))
        every = describe(self.every) if self.every else "hour"

        def confirm():
            self.swap_notify(msg, {"text": "🔕 Stop notifications", "callback_data": f"unsub:{key}"})
            self.reply(
                msg,
                f"🔔 Done. I'll check passport <code>{escape(app.tail)}</code> ({code}) every "
                f"{escape(every).replace('1 ', '', 1)} and message you here when anything changes.\n\n"
                "<i>The passport number is stored encrypted until you tap Stop or send /forget. "
                "/mine lists what I'm watching for you.</i>",
                html=True,
            )

        return "Notifications on", confirm

    def tap_unfollow(self, msg, chat_id, key):
        """🔕 Stop notifications (under a result, an alert or /mine)."""
        if not self.notify_on or not re.fullmatch(r"[0-9a-f]{20}", key):
            return "This button no longer works.", None
        with self.store() as store:
            row = next((r for r in store.following(chat_id) if r["key"] == key), None)
            if row is None:
                return "You weren't getting notifications for this one.", None
            store.unfollow(chat_id, key)

        def done():
            rows = (msg.get("reply_markup") or {}).get("inline_keyboard") or []
            kept = [r for r in rows if not any(b.get("callback_data") == f"unsub:{key}" for b in r)]
            if kept != rows:
                try:
                    telegram.telegram_call(
                        "editMessageReplyMarkup",
                        {
                            "chat_id": msg["chat"]["id"],
                            "message_id": msg["message_id"],
                            "reply_markup": {"inline_keyboard": kept},
                        },
                    )
                except RuntimeError as e:
                    print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't update the buttons: {e}", file=sys.stderr)
            self.reply(
                msg,
                "🔕 Stopped. I won't message you about that application, and its passport number "
                "is deleted (unless you follow others, they're unchanged).",
            )

        return "Notifications off", done

    def show_mine(self, msg):
        """/mine: what this chat follows, each with a Stop button."""
        if not self.notify_on:
            self.reply(msg, "This bot doesn't watch applications for people; it only looks them up.")
            return
        with self.store() as store:
            rows = store.following(msg["chat"]["id"])
        if not rows:
            self.reply(
                msg,
                "I'm not watching any applications for you. Look one up (/track) and tap "
                "🔔 Notify me under the result.",
            )
            return
        lines, buttons = ["🔔 <b>Watching for you</b>"], []
        for n, r in enumerate(rows, 1):
            try:
                passport = secrets_box.unseal(self.key, r["passport_enc"], r["key"])
                tail = Application(passport, r["nationality"]).tail
            except (ValueError, TypeError):
                tail = "…"
            status = (r["status"] or "Not checked yet").split("\n")[0].removeprefix("Status: ")
            since = (r["followed_at"] or "")[:10]
            lines.append(
                f"{n}. <code>{escape(tail)}</code> {flag(r['nationality'] or 'XX') if r['nationality'] else ''} "
                f"· {escape(status)}\n    <i>since {escape(since)}</i>"
            )
            buttons.append([{"text": f"🔕 Stop {n} ({tail})", "callback_data": f"unsub:{r['key']}"}])
        self.reply(msg, "\n".join(lines), {"inline_keyboard": buttons}, html=True)

    def forget(self, msg):
        """/forget: ends every subscription of this chat and deletes the stored passports."""
        if not self.notify_on:
            self.reply(msg, "I have nothing stored for you: this bot only looks applications up.")
            return
        with self.store() as store:
            n = store.unfollow(msg["chat"]["id"])
        self.reply(
            msg,
            f"Done. I stopped {n} notification{'s' if n != 1 else ''} and deleted the passport numbers "
            "I stored for you."
            if n
            else "I have nothing stored for you.",
        )

    def edit(self, msg, text, markup=None, html=False):
        params = {
            "chat_id": msg["chat"]["id"],
            "message_id": msg["message_id"],
            "text": text[:4000],
            "disable_web_page_preview": True,
        }
        if html:
            params["parse_mode"] = "HTML"
        if markup:
            params["reply_markup"] = markup
        try:
            telegram.telegram_call_html("editMessageText", params)
        except RuntimeError as e:
            if "not modified" not in str(e):
                raise


def run_bot(watched=None, stop=None, db_file=None, every=None):
    """Answers lookups sent to the bot, forever. Runs on its own thread in --loop
    mode (with EMGS_BOT=true), or on its own with --bot.
    watched: the watcher's applications by fingerprint, for its messages' buttons.
    stop: a threading.Event that ends the loop after the current batch of updates
    (the tests use it).
    db_file, every: the watcher's database and check interval, for Notify me
    (on only when EMGS_PASSPORT_KEY is set too)."""
    bot = Bot(bot_allowed_chats(), watched, db_file, every)
    offset, failures = None, 0
    try:
        telegram.telegram_call(
            "setMyCommands",
            {
                "commands": [
                    {"command": "track", "description": "Check a status, step by step"},
                    {"command": "status", "description": "Check a status: /status PASSPORT COUNTRY"},
                    *(
                        [
                            {"command": "mine", "description": "Applications I'm watching for you"},
                            {"command": "forget", "description": "Stop them all and delete your data"},
                        ]
                        if bot.notify_on
                        else []
                    ),
                    {"command": "country_code", "description": "A country's code: /country_code India"},
                    {"command": "country_list", "description": "Every country with its code"},
                    {"command": "help", "description": "How to use this bot"},
                ]
            },
        )
    except Exception as e:
        print(f"(couldn't set the bot's command menu: {e})", file=sys.stderr, flush=True)
    print(
        "Bot: answering status lookups"
        + (f" in {len(bot.allowed)} chat(s)" if bot.allowed else " from anyone")
        + ("; Notify me is on" if bot.notify_on else ""),
        flush=True,
    )
    while stop is None or not stop.is_set():
        health.beat("bot")
        try:
            params = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            updates = telegram.telegram_call("getUpdates", params, timeout=60)
            failures = 0
        except Exception as e:
            failures += 1
            # Another copy polling (e.g. --telegram-ids) or a network blip: back off and retry.
            print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't get messages: {e}", file=sys.stderr, flush=True)
            time.sleep(min(300, 5 * 2 ** min(failures, 6)))
            continue
        for u in updates:
            offset = u["update_id"] + 1
            health.beat("bot")
            try:
                if "callback_query" in u:
                    bot.tap(u["callback_query"])
                    continue
                msg = u.get("message") or {}
                if time.time() - msg.get("date", 0) > BOT_STALE:
                    continue
                bot.handle(msg)
            except Exception as e:  # never let one message stop the bot
                print(
                    f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't answer a message: {e}",
                    file=sys.stderr,
                    flush=True,
                )


def run_bot_forever(watched=None, db_file=None, every=None):
    while True:
        try:
            run_bot(watched, db_file=db_file, every=every)
        except Exception as e:
            print(f"bot stopped: {type(e).__name__}: {e}; restarting in a minute", file=sys.stderr, flush=True)
            time.sleep(60)


def start_bot_thread(watched=None, db_file=None, every=None):
    threading.Thread(target=run_bot_forever, args=(watched, db_file, every), name="bot", daemon=True).start()
