"""The watcher: checks every application, alerts on changes, and keeps going."""

import sys
import time
from datetime import datetime

from . import alerts, bot, client, health
from .config import ConfigError, describe, env, fail_alert_after, startup_message_enabled
from .layout import app_heading, render_html, what_changed
from .parser import NO_RECORD
from .storage import STATE_FORMAT, Store

PAUSE = 5  # seconds between applications, to go easy on the site


def run_round(apps, db_file, announce=None, every=None, buttons=False, import_from=None):
    """Checks every application once. Returns True if every check worked.

    db_file: the SQLite database of saved statuses (see storage.py).
    announce: applications whose current status should be posted even if it
    hasn't changed (the startup message); each is removed once posted, so one
    that fails now is posted after its next successful check. An application's
    very first check is always posted too, unless startup messages are off.
    every: the check interval, mentioned in those messages.
    buttons: put the bot's result buttons (Check again, History, details) under the Telegram messages;
    only when the bot is running, since it's what answers them.
    import_from: a JSON state file from an earlier version, carried into the database once."""
    with Store(db_file, import_from) as store:
        return check_all(apps, store, set() if announce is None else announce, every, buttons)


def check_all(apps, store, announce, every, buttons):
    keys = {app: app.key(store.secret) for app in apps}
    for app in apps:  # carry over entries saved under the old plain-hash IDs
        store.rename(app.old_key, keys[app])
    legacy = store.pop_legacy()
    if legacy and len(apps) == 1 and store.entry(keys[apps[0]]) is None:
        store.save_entry(keys[apps[0]], {"status": legacy.get("status"), "failures": legacy.get("failures", 0)})
    store.sync_applications(apps, keys)
    limit = fail_alert_after()
    newly_failing, all_ok = [], True

    for i, app in enumerate(apps):
        if i:
            time.sleep(PAUSE)
        health.beat("watcher")
        now = datetime.now()
        entry = store.entry(keys[app]) or {"status": None, "failures": 0}
        entry["label"] = app.label  # makes the saved state readable; never the passport
        try:
            text = client.check_status(app)
        except ConfigError:
            raise
        except Exception as e:
            all_ok = False
            entry["failures"] = int(entry.get("failures", 0)) + 1
            entry.setdefault("failing_since", now.isoformat(timespec="seconds"))
            print(
                f"[{now:%Y-%m-%d %H:%M}] {app.name}: check failed ({entry['failures']} in a row): {e}",
                file=sys.stderr,
                flush=True,
            )
            since = datetime.fromisoformat(entry["failing_since"])
            if limit and not entry.get("fail_alerted") and (now - since).total_seconds() >= limit:
                entry["fail_alerted"] = True
                newly_failing.append((app, e, since))
            store.save_entry(keys[app], entry)
            continue

        outcome = bot.NOT_FOUND if text == NO_RECORD else bot.FOUND
        markup = bot.watched_buttons(keys[app], outcome) if buttons else None
        previous = entry.get("status")
        migrated = previous is not None and entry.get("format") != STATE_FORMAT
        if migrated:
            # Saved by an older version, which kept the whole page. Comparing
            # would look like a change, so save the new summary quietly instead.
            print(
                f"[{now:%Y-%m-%d %H:%M}] {app.name}: updated the saved status to the new format (no alert):\n" + text,
                flush=True,
            )
            previous = text
        entry.pop("failing_since", None)
        entry.pop("fail_alerted", None)
        entry.update(status=text, format=STATE_FORMAT, failures=0, checked_at=now.isoformat(timespec="seconds"))
        changed = previous is not None and previous != text
        if previous is None:
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: first check, saved the current status:\n{text}", flush=True)
        elif changed:
            entry["changed_at"] = now.isoformat(timespec="seconds")
            # Say what moved: often it's only an issue's date, with the status the same.
            moved, lines, marked = what_changed(previous, text)
            kind = "Status changed" if moved else "Update"
            alerts.notify(
                f"EMGS visa {'status changed' if moved else 'update'}: {app.name}",
                "What changed:\n" + "\n".join(f"• {x}" for x in lines) + f"\n\nNow:\n{text}",
                app.telegram_topic,
                html=render_html(
                    text,
                    f"🔔 <b>{kind}</b>\n"
                    + app_heading(app)
                    + "\n\n"
                    + "<b>What changed</b>\n"
                    + "\n".join(f"• {x}" for x in marked),
                ),
                markup=markup,
            )
        elif not migrated:
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: no change", flush=True)
        if not changed and startup_message_enabled() and (app in announce or previous is None):
            pace = f", checking every {describe(every)}" if every else ""
            often = (
                f"Checking every {describe(every)}".replace("every 1 ", "every ") if every else "Watching for changes"
            )
            alerts.notify(
                f"EMGS current status: {app.name}",
                f"{text}\n\nWatching for changes{pace}. You'll get a message here when anything changes.",
                app.telegram_topic,
                html=render_html(text, app_heading(app), f"<i>{often}. You'll hear here when anything changes.</i>"),
                markup=markup,
            )
        announce.discard(app)
        store.save_entry(keys[app], entry)  # save as we go, so a crash loses nothing

    if newly_failing:
        lines = "\n".join(
            f"• {app.name}: failing since {since:%Y-%m-%d %H:%M}: {err}" for app, err, since in newly_failing
        )
        alerts.notify(
            "EMGS watcher: checks are failing",
            f"Checks have kept failing for {describe(limit)} or more:\n{lines}\n\n"
            "You'll get no more warnings until they work again.",
            env("TELEGRAM_TOPIC_ID"),
        )
    return all_ok


def watch_forever(apps, db_file, interval, buttons=False, import_from=None):
    """The --loop mode. It never exits on its own: if it did, Docker would restart it
    and each restart would check the site again, however short the interval."""
    warned = False  # told the user about an unexpected error since the last good round
    # Post everyone's current status once at startup (deploy, redeploy, restart),
    # so you know it's running and where things stand.
    announce = set(apps) if startup_message_enabled() else set()
    while True:
        started = time.monotonic()
        health.beat("watcher")
        try:
            run_round(apps, db_file, announce, interval, buttons, import_from)
            warned = False
        except ConfigError as e:
            # Retrying won't help, so say so once and wait to be fixed and restarted.
            health.beat("watcher", 0)
            alerts.notify("EMGS watcher: settings problem", f"{e}\n\nNo more checks until it's fixed.")
            while True:
                time.sleep(3600)
        except Exception as e:  # e.g. the data folder isn't writable
            print(
                f"[{datetime.now():%Y-%m-%d %H:%M}] this round stopped early: {type(e).__name__}: {e}",
                file=sys.stderr,
                flush=True,
            )
            if not warned:  # the usual failure warning needs a working database
                warned = True
                alerts.notify(
                    "EMGS watcher: checks are stopping early",
                    f"{type(e).__name__}: {e}\n\nIt will keep retrying at each check. "
                    "You'll get no more of these until a round works again.",
                )
        # Keep a steady rhythm: the time spent checking counts toward the wait.
        wait = max(60, interval - (time.monotonic() - started))
        health.beat("watcher", wait + health.STEP)
        time.sleep(wait)
