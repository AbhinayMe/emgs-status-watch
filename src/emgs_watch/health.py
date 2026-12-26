"""The container's healthcheck, and the alerts when it changes.

The watcher and the bot each leave a heartbeat file saying when they'll next
report in at the latest. `--healthcheck`, which Docker runs every minute as a
process of its own, checks that none is overdue. So a loop that hangs is
noticed within minutes, while the long wait between rounds is fine. And since
the check isn't part of the process that hung, it can still send the alert.

Healthy means the loops are moving. The EMGS site or Telegram being down isn't
a health problem: the loops keep retrying, and the watcher warns about it itself."""

import contextlib
import json
import os
import sys
import time
from datetime import datetime

from . import alerts
from .config import env

# The longest any one step may take: a lookup, a message to answer, a back-off
# (5 minutes at most). Generous, since a lookup can wait for its turn on the site.
STEP = 15 * 60
FAILURES_BEFORE_ALERT = 3  # in a row; the same as --retries in the Dockerfile

_folder = None  # set by start(): one-off commands must not beat for the running watcher


def now():
    return time.time()


def write(path, text):
    """Replaces the file in one go, so a reader never sees half of it."""
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def start(*parts):
    """Called once by the long-running commands, with the loops that will run."""
    global _folder
    _folder = env("EMGS_HEARTBEAT_DIR")
    if not _folder:  # not in Docker
        return
    try:
        os.makedirs(_folder, exist_ok=True)
        for name in os.listdir(_folder):  # left from before a restart
            os.remove(os.path.join(_folder, name))
    except OSError as e:
        print(f"(heartbeats can't be saved, so the container will look unhealthy: {e})", file=sys.stderr, flush=True)
    for part in parts:
        beat(part)


def beat(part, within=STEP):
    """This loop is alive, and will report again within this many seconds (0: it has stopped)."""
    if _folder:
        # Never stop the loop over a failed write; the healthcheck reports it as overdue.
        with contextlib.suppress(OSError):
            write(os.path.join(_folder, part), str(now() + within))


def problems(folder):
    """(the parts that report in, what's wrong with them)."""
    try:
        parts = sorted(name for name in os.listdir(folder) if not name.endswith(".tmp"))
    except OSError:
        parts = []
    if not parts:
        return parts, ["no heartbeat: the watcher hasn't started"]
    wrong = []
    for part in parts:
        try:
            with open(os.path.join(folder, part), encoding="utf-8") as f:
                due = float(f.read())
        except (OSError, ValueError) as e:
            wrong.append(f"{part}: unreadable heartbeat ({e})")
            continue
        if due <= now():
            wrong.append(f"{part}: stopped or stuck (should have reported by {datetime.fromtimestamp(due):%H:%M})")
    return parts, wrong


def healthcheck():
    """The --healthcheck command. Exit code 0: healthy; 1: not."""
    folder = env("EMGS_HEARTBEAT_DIR")
    if not folder:
        print("EMGS_HEARTBEAT_DIR isn't set, so there's no heartbeat to check.")
        return 1
    parts, wrong = problems(folder)
    print("Unhealthy: " + "; ".join(wrong) if wrong else "Healthy: " + ", ".join(parts))
    alert_on_change(wrong)
    return 1 if wrong else 0


def alert_on_change(wrong):
    """One alert when it goes unhealthy and one when it recovers. What was sent is
    kept next to the database, so a redeploy that fixes it still sends the second."""
    path = os.path.expanduser(env("EMGS_DB_FILE", "~/.emgs_status.db")) + ".health"
    try:
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        failures, since, alerted = int(saved["failures"]), float(saved["since"]), bool(saved["alerted"])
    except (OSError, ValueError, KeyError, TypeError):
        failures, since, alerted = 0, now(), False

    def save():
        write(path, json.dumps({"failures": failures, "since": since, "alerted": alerted}))

    topic = env("TELEGRAM_TOPIC_ID")
    try:
        if wrong:
            failures += 1
            save()  # before sending: if this fails, an alert would repeat every minute
            if failures >= FAILURES_BEFORE_ALERT and not alerted:
                alerted = alerts.notify(
                    "🔴 EMGS watcher: unhealthy",
                    "\n".join(f"• {x}" for x in wrong)
                    + "\n\nStatus checks or bot replies may have stopped. Look at the container's logs, "
                    "then restart or redeploy it. You'll get a message when it's healthy again.",
                    topic,
                )
                save()
        elif os.path.exists(path):
            minutes = max(1, round((now() - since) / 60))
            if not alerted or alerts.notify(
                "🟢 EMGS watcher: healthy again",
                f"It was unhealthy for about {minutes} minute{'s' if minutes != 1 else ''}.",
                topic,
            ):
                os.remove(path)
    except OSError as e:
        print(f"(health alerts are off: can't save to {path}: {e})", file=sys.stderr)
