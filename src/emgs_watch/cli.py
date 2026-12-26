"""Check EMGS student visa applications and report only when a status changes.

Settings come from environment variables, so nothing personal is in the code.

Applications to check (pick one way):
  EMGS_APPLICATIONS   One or more, separated by commas or new lines:
                        [label=]PASSPORT:NATIONALITY[#telegram-topic-id]
                      e.g.  Alice=A1234567:IN, Bob=B7654321:IN#42
                      The label and topic are optional. NATIONALITY is the
                      site's two-letter code (see --list-nationalities).
  EMGS_PASSPORT +     The single-application form of the above.
  EMGS_NATIONALITY

Where alerts go (any or all; with none, changes are only printed):
  TELEGRAM_BOT_TOKEN  Your Telegram bot's token, from @BotFather
  TELEGRAM_CHAT_ID    Chat to send to: your own chat with the bot, or a group
  TELEGRAM_TOPIC_ID   Optional default topic in a group with topics enabled;
                      a #topic on an application overrides it for that one
                      (run with --telegram-ids to find chat and topic IDs)
  NTFY_TOPIC          Push to the ntfy phone app
  NTFY_SERVER         ntfy server (default: https://ntfy.sh)
  NTFY_TOKEN          Access token, for a protected ntfy server

Startup message:
  EMGS_STARTUP_MESSAGE    In --loop mode, post each application's current status
                          when the watcher starts (deploy, redeploy, restart).
                          true (default) or false, for change alerts only.

Lookup bot (/track asks for a passport number and country, /status takes both
in one line; the bot replies with the status):
  EMGS_BOT            true to run the bot alongside the watcher in --loop mode
                      (default false). With no applications set, only the bot runs.
                      The watcher's alerts then get its result buttons.
  EMGS_BOT_CHATS      Optional: the chat IDs the bot answers, comma-separated.
                      Empty: it answers anyone who messages it.

"Notify me" (in --loop mode with EMGS_BOT=true): a 🔔 button under results in
private chats; the watcher then checks that application every round and
messages that chat when it changes:
  EMGS_PASSPORT_KEY   Turns it on: the key that encrypts the passport numbers it
                      stores (make one with --new-passport-key). Keep it secret
                      and keep it: without it, stored passports can't be read.
  EMGS_NOTIFY_PER_CHAT  Applications one chat can follow (default 5).
  EMGS_NOTIFY_MAX     Applications followed through the bot in all (default 200).

How often:
  EMGS_CHECK_INTERVAL     Time between checks in --loop mode, e.g. 15m, 30m, 1h,
                          6h, 1d (a plain number means minutes). Default: 1h.
                          Minimum: 10m, to go easy on the EMGS site.
  EMGS_FAIL_ALERT_AFTER   Warn once when a passport's checks have kept failing
                          this long, e.g. 3h, 12h. Default: 6h. 0 = never warn.

Saved state:
  EMGS_DB_FILE        The SQLite database of watched applications and their
                      last-seen statuses (default: ~/.emgs_status.db). A random
                      key for its passport fingerprints is kept next to it, in
                      .key. No passport number is saved in either.
  EMGS_STATE_FILE     The JSON state file earlier versions used (default:
                      ~/.emgs_status_state.json). If it exists, it's imported
                      into the database once and renamed .imported.

Usage:
  python3 emgs_status_watch.py                 check once (use with cron)
  python3 emgs_status_watch.py --loop          keep running, check every EMGS_CHECK_INTERVAL
  python3 emgs_status_watch.py --show          print each current status
  python3 emgs_status_watch.py --show --history  print every update and comment
  python3 emgs_status_watch.py --telegram-ids  list chats and topics your bot has seen
  python3 emgs_status_watch.py --test-notify   send a test alert to every channel
  python3 emgs_status_watch.py --bot           only run the lookup bot
  python3 emgs_status_watch.py --new-passport-key  print a new EMGS_PASSPORT_KEY
  python3 emgs_status_watch.py --healthcheck   for Docker: is the running watcher healthy?
  Add --env-file .env to any of these to read settings from a .env file.

Each check submits the public "Track My Application" form, which includes
ticking the box that agrees to the tracker's terms and privacy policy.
An application's first check saves its status and posts it once (unless
EMGS_STARTUP_MESSAGE=false). After that, an alert goes out only when it changes. Only the status, percentage,
explanation, open issues and latest update are kept from the result page;
names and document/application numbers are dropped (the bot's Application
details button shows them on request, unsaved). Alerts name each
application by its label and the end of the passport number (4 characters at
most). Errors, such as the site being down, are never
counted as a change; if checks keep failing, one warning is sent.
"""

import argparse
import os
import signal
import sqlite3
import sys
import time

from . import alerts, bot, client, health, secrets_box, telegram, watcher
from .applications import has_applications, load_applications
from .config import (
    ConfigError,
    bot_allowed_chats,
    bot_enabled,
    check_interval,
    describe,
    env,
    fail_alert_after,
    load_env_file,
    notify_max,
    notify_per_chat,
    startup_message_enabled,
)
from .storage import Store


def main():
    ap = argparse.ArgumentParser(description="Alert when an EMGS visa application status changes.")
    ap.add_argument("--loop", action="store_true", help="keep running, checking every EMGS_CHECK_INTERVAL (default 1h)")
    ap.add_argument("--show", action="store_true", help="print each current status and exit")
    ap.add_argument(
        "--raw",
        action="store_true",
        help="with --show: print all the page's text (passport masked, names "
        "included), to check what the summary is made from",
    )
    ap.add_argument(
        "--history",
        action="store_true",
        help="with --show: print each application's full history (every "
        "progress update and issue comment) instead of the summary",
    )
    ap.add_argument("--list-nationalities", action="store_true", help="print the site's nationality codes and exit")
    ap.add_argument(
        "--telegram-ids", action="store_true", help="list the chat and topic IDs your Telegram bot has seen, and exit"
    )
    ap.add_argument(
        "--test-notify", action="store_true", help="send a test alert to every configured channel, and exit"
    )
    ap.add_argument(
        "--bot",
        action="store_true",
        help="only run the Telegram lookup bot (no watching); --loop with EMGS_BOT=true runs both",
    )
    ap.add_argument(
        "--new-passport-key", action="store_true", help="print a new random key for EMGS_PASSPORT_KEY, and exit"
    )
    ap.add_argument(
        "--healthcheck",
        action="store_true",
        help="for Docker: exit 0 if the running watcher and bot are healthy, 1 if not; alerts when that changes",
    )
    ap.add_argument(
        "--env-file",
        metavar="PATH",
        help="read settings from a .env file (quoted or not); settings already in the environment win",
    )
    args = ap.parse_args()

    if args.env_file:
        try:
            load_env_file(args.env_file)
        except ConfigError as e:
            print(e, file=sys.stderr)
            return 2

    if args.new_passport_key:
        print(secrets_box.new_key())
        return 0

    if args.healthcheck:
        return health.healthcheck()

    if args.list_nationalities:
        page, _ = client.get_form_page(client.http_opener())
        for code, name in sorted(client.nationalities(page).items(), key=lambda kv: kv[1]):
            print(f"{code}  {name}")
        return 0

    if args.telegram_ids:
        telegram.show_telegram_ids()
        return 0

    try:
        # Notify me: the watcher checks what people follow, so it runs even with no
        # applications of its own.
        notify = args.loop and bot_enabled() and secrets_box.passport_key() is not None
        if args.bot or (args.loop and bot_enabled() and not has_applications() and not notify):
            if not alerts.telegram_enabled():
                raise ConfigError("The bot needs TELEGRAM_BOT_TOKEN.")
            bot_allowed_chats()  # report bad values now
            if not args.bot:
                print("No applications to watch (EMGS_APPLICATIONS is empty), so only the bot is running.", flush=True)
            health.start("bot")
            return bot.run_bot_forever()
        apps = load_applications() if has_applications() or not notify else []
        alerts.check_alert_settings()
        db_file = os.path.expanduser(env("EMGS_DB_FILE", "~/.emgs_status.db"))
        state_file = os.path.expanduser(env("EMGS_STATE_FILE", "~/.emgs_status_state.json"))  # to import

        if args.test_notify:
            if not (alerts.telegram_enabled() or alerts.ntfy_enabled()):
                print("No alert channel is set: set TELEGRAM_BOT_TOKEN or NTFY_TOPIC.", file=sys.stderr)
                return 2
            if alerts.telegram_enabled():
                for topic in sorted({a.telegram_topic for a in apps}):
                    who = ", ".join(a.name for a in apps if a.telegram_topic == topic)
                    telegram.send_telegram(
                        f"EMGS watcher: test alert. Status changes for {who} will be posted here.", topic
                    )
                    print(f"Telegram: sent{f' to topic {topic}' if topic else ''} ({who})")
            if alerts.ntfy_enabled():
                alerts.send_ntfy("EMGS watcher: test alert", "Status changes will be posted here.")
                print("ntfy: sent")
            return 0

        if args.show:
            for i, app in enumerate(apps):
                if i:
                    time.sleep(watcher.PAUSE)
                print(f"--- {app.name}\n{client.check_status(app, raw=args.raw, full=args.history)}")
            return 0

        interval = check_interval() if args.loop else None
        fail_alert_after()  # report bad values now, not hours later
        startup_message_enabled()
        with_bot = args.loop and bot_enabled()
        if with_bot:
            bot_allowed_chats()
        if notify:
            notify_per_chat()  # report bad values now
            notify_max()
        print(
            f"Watching {len(apps)} application(s)"
            + (f": {', '.join(a.name for a in apps)}" if apps else "")
            + (" and any that people follow through the bot (Notify me)" if notify else "")
            + (f", checking every {describe(interval)}" if interval else ""),
            flush=True,
        )
        if not (alerts.telegram_enabled() or alerts.ntfy_enabled()):
            print("Note: no Telegram or ntfy settings, so changes are only printed here.", file=sys.stderr, flush=True)

        if not args.loop:  # e.g. from cron: no startup message, but first checks are posted
            return 0 if watcher.run_round(apps, db_file, import_from=state_file) else 1
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    health.start("watcher", *(["bot"] if with_bot else []))
    buttons = False
    if with_bot:
        # The bot answers the buttons under the watcher's messages; they name each
        # application by its saved fingerprint, never the passport.
        watched = None
        try:
            with Store(db_file, state_file) as store:
                watched = {app.key(store.secret): app for app in apps}
            buttons = True
        except (OSError, sqlite3.Error) as e:  # the watcher reports this itself, at each round
            print(f"(no buttons under alerts: couldn't open the database: {e})", file=sys.stderr, flush=True)
        bot.start_bot_thread(watched, db_file, interval)
    return watcher.watch_forever(apps, db_file, interval, buttons, state_file)


def stop(signum, frame):
    # Docker sends SIGTERM to stop the container. As its main process, Python
    # would otherwise ignore it and be force-killed after a 10-second wait.
    # Each save is one SQLite transaction, so stopping mid-round is safe.
    print("Stopping.", flush=True)
    sys.exit(0)


def run():
    """The command-line entry point: emgs_status_watch.py, python -m emgs_watch,
    and the emgs-status-watch command all start here."""
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, OSError, sqlite3.Error) as e:  # network, Telegram, file or database errors
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
