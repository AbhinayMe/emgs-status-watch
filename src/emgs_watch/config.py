"""Settings: read from environment variables (or a .env file), checked early."""

import os
import re

DEFAULT_INTERVAL = "1h"
MIN_INTERVAL = 10 * 60  # seconds; shorter only adds load on the EMGS site
DEFAULT_FAIL_ALERT = "6h"


class ConfigError(Exception):
    """A settings mistake that retrying won't fix."""


def env(name, default=""):
    """A setting, trimmed. Surrounding quotes are dropped, so values copied from a
    quoted .env file work even where they're passed on literally (docker --env-file)."""
    value = os.environ.get(name, "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value or default


def load_env_file(path):
    """Reads KEY=VALUE lines into the environment, like Docker Compose does.
    Settings already in the environment win."""
    try:
        f = open(path, encoding="utf-8")  # noqa: SIM115 (closed by the with below)
    except OSError as e:
        raise ConfigError(f"Couldn't read {path}: {e.strerror}") from None
    with f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ConfigError(f"{path} line {n} isn't KEY=VALUE.")
            if value[:1] in ("'", '"') and value[0] in value[1:]:
                value = value[1 : value.index(value[0], 1)]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()  # "value  # comment"
            os.environ.setdefault(key, value)


# ---------------------------------------------------------------- durations

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value, setting):
    """'30m', '1.5h', '1d', or a plain number of minutes -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", value.lower())
    if not m:
        raise ConfigError(f"{setting}={value!r} isn't a duration like 30m, 1h or 1d.")
    return float(m[1]) * UNITS[m[2] or "m"]


def describe(seconds):
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            n = int(seconds // size)
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{seconds / 60:g} minutes"


def check_interval():
    seconds = parse_duration(env("EMGS_CHECK_INTERVAL") or DEFAULT_INTERVAL, "EMGS_CHECK_INTERVAL")
    if seconds < MIN_INTERVAL:
        raise ConfigError(
            f"EMGS_CHECK_INTERVAL must be at least {describe(MIN_INTERVAL)}, to go easy on the EMGS site."
        )
    return seconds


def fail_alert_after():
    value = env("EMGS_FAIL_ALERT_AFTER") or DEFAULT_FAIL_ALERT
    return parse_duration(value, "EMGS_FAIL_ALERT_AFTER")


def bot_enabled():
    value = env("EMGS_BOT", "false").lower()
    if value not in ("true", "false"):
        raise ConfigError(f"EMGS_BOT must be true or false; got {value!r}.")
    return value == "true"


def bot_allowed_chats():
    """Chat IDs the bot answers; an empty set means anyone."""
    raw = env("EMGS_BOT_CHATS")
    chats = set()
    for part in re.split(r"[,\s]+", raw):
        if not part:
            continue
        if not re.fullmatch(r"-?\d+", part):
            raise ConfigError(
                f"EMGS_BOT_CHATS must be chat IDs (numbers) separated by commas; "
                f"got {part!r}. Run with --telegram-ids to find them."
            )
        chats.add(int(part))
    return chats


def startup_message_enabled():
    value = env("EMGS_STARTUP_MESSAGE", "true").lower()
    if value not in ("true", "false"):
        raise ConfigError(f"EMGS_STARTUP_MESSAGE must be true or false; got {value!r}.")
    return value == "true"


# ---------------------------------------------------------------- Notify me (subscriptions)

DEFAULT_NOTIFY_PER_CHAT = 5  # applications one chat can follow
DEFAULT_NOTIFY_MAX = 200  # applications followed through the bot, in all; keeps the load on EMGS bounded


def _count(name, default):
    value = env(name, str(default))
    if not value.isdigit():
        raise ConfigError(f"{name} must be a whole number; got {value!r}.")
    return int(value)


def notify_per_chat():
    return _count("EMGS_NOTIFY_PER_CHAT", DEFAULT_NOTIFY_PER_CHAT)


def notify_max():
    return _count("EMGS_NOTIFY_MAX", DEFAULT_NOTIFY_MAX)
