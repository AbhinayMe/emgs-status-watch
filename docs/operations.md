# Operations runbook

For whoever runs the watcher in production. The steps use Coolify, where it
runs today. With plain Docker Compose, `docker compose logs`, `exec` and
`up -d --build` do the same jobs.

**Before you start, you need:**

- access to the Coolify project and its `emgs-watch` resource;
- the bot's token, only if you are rotating it (from @BotFather);
- for a local check, a clone of this repository and your own `.env`.

## Is it healthy?

1. Coolify shows **Running (healthy)**. That means the watcher and bot loops are
   moving, not that the EMGS site or Telegram is up. For the detail, open the
   resource's **Logs** and pick the `emgs-watch` container.
2. A healthy watcher logs a line for each application every interval:

   ```
   [2026-12-16 14:00] Me (…4567): no change
   ```

3. With the bot on, startup logs `Bot: answering status lookups from anyone`
   (or `in N chat(s)`). Send the bot `/help` in a private chat; it should reply
   within a few seconds.
4. For an end-to-end test, open **Terminal** on the container and run:

   ```
   python3 /app/emgs_status_watch.py --test-notify   # a test message per topic
   python3 /app/emgs_status_watch.py --show          # looks up every application now
   ```

   `--show` queries the EMGS site, so don't run it in a loop.

### Health alerts

Docker runs `--healthcheck` in the container every minute. After 3 failures in a
row it sends one "🔴 unhealthy" alert to `TELEGRAM_CHAT_ID` / `TELEGRAM_TOPIC_ID`
(and ntfy), and one "🟢 healthy again" alert once it recovers, even if a redeploy
is what fixed it. A loop that hangs is reported about 18 minutes after its last
sign of life, or, if it hangs while waiting for the next round, that long after
the round was due. Docker and Coolify don't restart an unhealthy container by
themselves.

The check runs inside the container, so it can't report that the container or
the server is down. For that, turn on Coolify's own resource status change
notifications (**Notifications** → **Telegram**).

## Deploy a new version

1. Merge the pull request to `main`.
2. In Coolify, click **Redeploy**. The repository isn't watched for new
   commits, so nothing deploys by itself.
3. The deployment log should end with `New container started.`
4. Expect one "current status" message per application (unless
   `EMGS_STARTUP_MESSAGE=false`). A **change** alert right after a redeploy,
   with no real change on the EMGS site, is a bug. Roll back (below) and
   report it.

To change a setting, edit it under **Environment Variables**, then **Redeploy**.
A plain restart keeps the old values.

## Roll back

1. On GitHub, open the merged pull request that caused the problem and click
   **Revert**. Merge the revert pull request it opens.
2. In Coolify, **Redeploy**.
3. The `emgs-data` volume is kept. Rolling back to a version that still used
   `state.json` (before R3, the SQLite storage) is safe but loses the saved
   statuses for that version: it finds no `state.json` (it was renamed
   `state.json.imported`) and posts each current status once, as on a first
   check, with no change alerts. To keep the history instead, open the
   Terminal and run `cp /data/state.json.imported /data/state.json` before
   redeploying the old version. Going forward again afterwards sends no false
   alerts either: the database is used, and the JSON file isn't imported a
   second time. A change the old version already alerted on may be alerted
   once more, since the database didn't see it.

## When something goes wrong

| What you see | What it means | What to do |
|---|---|---|
| Logs: `check failed (N in a row): … timed out` or `HTTP Error 5xx` | The EMGS site is slow or down | Nothing. It retries every interval, and one warning goes out after `EMGS_FAIL_ALERT_AFTER` (6h by default) |
| Telegram: `checks are failing` for every application | The site has been down for hours, the server IP may be blocked, or the page layout changed | Run `--show` in the Terminal. `didn't show an application status` means the site returned a page that isn't a result: maintenance, or a layout change. If it lasts, look at the page text with `--show --raw` (it includes names: don't share it) and open an issue. Don't shorten the interval |
| Telegram: `settings problem: …`, and checks stop | A setting is wrong, such as a nationality code | Fix the variable and **Redeploy**. The message names the problem |
| Logs: `Set EMGS_APPLICATIONS…` or `isn't in the form…`, repeated as the container restarts | A typo in `EMGS_APPLICATIONS` | Use `label=PASSPORT:CC`, comma-separated, without quotes in Coolify |
| Logs: `bot: couldn't get messages: … Conflict` | Something else is polling the same bot token: a second deploy, a local `--bot` run, or `--telegram-ids` | Stop the other copy. Only one process may use a token at a time |
| Logs: `Telegram message failed: … chat not found` or `message thread not found` | Wrong `TELEGRAM_CHAT_ID` or `TELEGRAM_TOPIC_ID`, or the bot was removed from the group | Check the IDs and that the bot is still in the group |
| Logs: `Imported N saved status(es) from /data/state.json into /data/emgs.db` | The first start after the upgrade to SQLite | Nothing. It happens once; `state.json.imported` stays as a backup |
| Logs: `… was written by a newer version of the watcher` | You rolled back past a database change | Redeploy the newer version, or restore a backup of `emgs.db` from before it |
| Logs: `The state file couldn't be read … Moved it to …broken-…` | An old `state.json` was damaged when it came to be imported | Nothing. It started fresh: no change alerts, but each current status is posted once, as on a first check. The old file stays in the volume for inspection |
| Logs: `this round stopped early: PermissionError…` or `OperationalError: unable to open database file` | `/data` isn't writable | Check that the volume is mounted and owned by uid 10001 |
| Telegram: `🔴 EMGS watcher: unhealthy` | The watcher or bot loop named in the message has stopped or is stuck. After a `settings problem` alert this is expected | Check the logs, fix the setting if there is one, then **Redeploy** (or **Restart** if no setting changed) |
| Unhealthy in Coolify, but no alert | The alert couldn't be sent, or `/data` isn't writable | Check the Telegram settings and that the volume is owned by uid 10001 |
| A change alert that isn't a real change | A bug, or EMGS reworded its page | Compare with `--show`. If EMGS changed its wording, one alert per application is expected and harmless |

## Rotate the bot token

Do this if the token may have leaked.

1. In Telegram, send @BotFather `/revoke`, pick the bot, and copy the new
   token.
2. In Coolify, update `TELEGRAM_BOT_TOKEN`. Keep **Available at Buildtime**
   unticked, and **Redeploy**.
3. Run `--test-notify` from the Terminal to confirm.

The chat and topic IDs don't change when the token does.

## Back up and restore state

All state is in the `emgs-data` volume, mounted at `/data`: the SQLite database
`emgs.db` and its fingerprint key `emgs.db.key` (after the upgrade, also
`state.json.imported` and `state.json.key`, which are no longer used).

- **To back up**, open the Terminal on the `emgs-watch` container and make a
  consistent copy while it runs (a plain `cp` mid-save could catch half a
  transaction):
  ```
  python3 -c "import sqlite3; s=sqlite3.connect('/data/emgs.db'); d=sqlite3.connect('/data/emgs-backup.db'); s.backup(d); d.close()"
  ```
  then copy `/data/emgs-backup.db` and `/data/emgs.db.key` off the server.
- **To restore**, stop the resource, put the files back as `/data/emgs.db` and
  `/data/emgs.db.key` (owned by uid 10001, mode 600), and start it.
- **To look inside** (no passport numbers are in it), the same Terminal can run
  ```
  python3 -c "import sqlite3; print(*sqlite3.connect('/data/emgs.db').execute('select label, nationality, active, checked_at, changed_at from applications'), sep='\n')"
  ```
- **Losing both** is harmless. The next run saves current statuses again and
  posts each once, as on a first check, with no change alerts. The "changed
  at" times and failure counts are lost.
- **Back up both together, or neither.** The key is what links state entries
  to passports. Keep backups private, like the volume itself.
- **`EMGS_PASSPORT_KEY` (Notify me) is not on the volume.** It's in Coolify's
  environment variables, and a copy belongs in your password manager. Without
  it, a restored database's followed applications can't be checked: they're
  skipped (logged as "a followed application was skipped") until the right key
  is back. Don't change the key while people follow applications. If it's lost
  for good, set a new one; the old followed applications stay skipped, and
  people have to tap Notify me again (their `/forget` still clears the old rows).

## Escalation

There is no on-call. Problems with the EMGS site itself are out of our hands:
the watcher waits and retries. For a bug in the watcher, open an issue on
GitHub with the log lines. Remove any passport numbers and names first.
