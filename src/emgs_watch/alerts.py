"""Alerts: printed, desktop, Telegram and ntfy."""

import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from datetime import datetime

from . import telegram
from .config import ConfigError, env


def telegram_enabled():
    return bool(env("TELEGRAM_BOT_TOKEN"))


def ntfy_enabled():
    return bool(env("NTFY_TOPIC"))


def check_alert_settings():
    """Catches alert-setting mistakes at startup, not when the first alert fails."""
    topic = env("TELEGRAM_TOPIC_ID")
    if topic and not topic.isdigit():
        raise ConfigError(
            f"TELEGRAM_TOPIC_ID must be a number (the topic's ID, not its name); "
            f"got {topic!r}. Run with --telegram-ids to find it."
        )
    if telegram_enabled() and not env("TELEGRAM_CHAT_ID"):
        raise ConfigError("TELEGRAM_BOT_TOKEN is set but TELEGRAM_CHAT_ID isn't. Run with --telegram-ids to find it.")


def send_ntfy(title, message):
    topic = env("NTFY_TOPIC")
    server = env("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    headers = {}
    token = env("NTFY_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The title goes in the URL: HTTP headers can't carry the "…" in names.
    url = f"{server}/{urllib.parse.quote(topic)}?{urllib.parse.urlencode({'title': title})}"
    req = urllib.request.Request(url, data=message.encode(), headers=headers)
    urllib.request.urlopen(req, timeout=30).close()


def notify(title, message, topic="", html=None, markup=None):
    """Prints the alert and sends it to every configured channel; a failed channel never stops checks.
    html: a formatted Telegram version of the alert; the other channels get title and message.
    markup: buttons under the Telegram message (only with html).
    Returns False if channels are configured and none of them got it."""
    print(f"\n=== {title} ({datetime.now():%Y-%m-%d %H:%M}) ===\n{message}\n", flush=True)
    try:
        if platform.system() == "Darwin":
            script = f"display notification {json.dumps(message[:200])} with title {json.dumps(title)}"
            subprocess.run(["osascript", "-e", script], check=False, timeout=15)
        elif platform.system() == "Linux" and os.environ.get("DISPLAY") and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message[:500]], check=False, timeout=15)
    except Exception as e:
        print(f"(desktop notification failed: {e})", file=sys.stderr)
    sent = not (telegram_enabled() or ntfy_enabled())
    if telegram_enabled():
        try:
            plain = f"{title}\n\n{message}"
            if html:
                telegram.send_telegram(html, topic, html=True, fallback=plain, markup=markup)
            else:
                telegram.send_telegram(plain, topic)
            sent = True
        except Exception as e:
            print(f"(Telegram message failed: {e})", file=sys.stderr)
    if ntfy_enabled():
        try:
            send_ntfy(title, message)
            sent = True
        except Exception as e:
            print(f"(ntfy push failed: {e})", file=sys.stderr)
    return sent
