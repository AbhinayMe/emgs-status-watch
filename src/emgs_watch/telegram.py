"""The Telegram Bot API: calls, sending messages, and finding chat IDs."""

import html as htmllib
import json
import re
import sys
import urllib.error
import urllib.request

from .config import env

TELEGRAM_API = "https://api.telegram.org"


def telegram_call(method, params, timeout=30):
    """Calls the Bot API. Errors never include the URL, which holds the token."""
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN isn't set")
    req = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            reply = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            reply = json.load(e)
        except Exception:
            raise RuntimeError(f"Telegram answered HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"couldn't reach Telegram: {e.reason}") from None
    if not reply.get("ok"):
        raise RuntimeError(f"Telegram said: {reply.get('description', 'unknown error')}")
    return reply["result"]


def send_telegram(text, topic="", html=False, fallback=None, markup=None):
    """Sends a message; with html=True, text is Telegram HTML. If Telegram can't
    read the HTML, fallback (plain text) is sent instead, so no alert is lost.
    markup: buttons under the message (a reply_markup), kept on the fallback too."""
    chat_id = env("TELEGRAM_CHAT_ID")
    if not chat_id:
        raise RuntimeError("TELEGRAM_CHAT_ID isn't set (run with --telegram-ids)")
    params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
    if topic:
        params["message_thread_id"] = int(topic)
    if html:
        params["parse_mode"] = "HTML"
    if markup:
        params["reply_markup"] = markup
    try:
        telegram_call("sendMessage", params)
    except RuntimeError as e:
        if not (html and fallback and "parse" in str(e).lower()):
            raise
        print(f"(Telegram couldn't read the formatted message, sent it plain: {e})", file=sys.stderr)
        params.pop("parse_mode")
        params["text"] = fallback[:4000]
        telegram_call("sendMessage", params)


def plain_text(html_text):
    """Telegram HTML back to plain text: tags dropped, entities read."""
    return htmllib.unescape(re.sub(r"<[^>]+>", "", html_text))


def telegram_call_html(method, params):
    """telegram_call() for a message that may be Telegram HTML. If Telegram can't
    read the HTML, the same words are sent as plain text, so a reply never goes
    missing."""
    try:
        return telegram_call(method, params)
    except RuntimeError as e:
        if params.get("parse_mode") != "HTML" or "parse" not in str(e).lower():
            raise
        print(f"(Telegram couldn't read the formatted message, sent it plain: {e})", file=sys.stderr)
        plain = dict(params, text=plain_text(params["text"]))
        plain.pop("parse_mode")
        return telegram_call(method, plain)


def show_telegram_ids():
    updates = telegram_call("getUpdates", {"allowed_updates": ["message", "channel_post"]})
    seen = {}
    for u in updates:
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if not chat:
            continue
        name = (
            chat.get("title")
            or " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x)
            or chat.get("username", "")
        )
        topic = msg.get("message_thread_id") if msg.get("is_topic_message") else None
        topic_name = (
            ((msg.get("reply_to_message") or {}).get("forum_topic_created") or {}).get("name")
            or (msg.get("forum_topic_created") or {}).get("name")
            or ""
        )
        seen[(chat["id"], topic)] = (chat.get("type", ""), name, topic_name)
    if not seen:
        print(
            "Your bot hasn't seen any messages yet. Send it a message (or post in the group\n"
            "topic you want alerts in, with the bot added to the group), then run this again.\n"
            "In a group, the bot only sees normal messages if it's an admin or privacy mode\n"
            "is off; a message that starts with /start always works."
        )
        return
    print("TELEGRAM_CHAT_ID      topic ID            chat")
    for (chat_id, topic), (kind, name, topic_name) in seen.items():
        t = str(topic) if topic else "(none)"
        label = f"{kind}: {name}" + (f" / topic: {topic_name}" if topic_name else "")
        print(f"{chat_id:<21} {t:<19} {label}")
