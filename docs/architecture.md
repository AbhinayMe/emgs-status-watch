# Architecture

EMGS status watch is one Python program (standard library, plus `cryptography`
for the stored passports) that does two jobs in one process:

- **The watcher** checks a fixed list of applications (`EMGS_APPLICATIONS`) on
  a schedule and alerts on Telegram or ntfy when anything changes. With Notify
  me on, it also checks the applications people follow through the bot, and
  messages each follower privately when one changes.
- **The lookup bot** (optional, `EMGS_BOT=true`) answers anyone who messages it
  with a passport number and country, and (with `EMGS_PASSPORT_KEY`) offers
  **🔔 Notify me** under results in private chats.

Both read the same page: the public EMGS "Track My Application" result page.
That page is the only source of data. EMGS offers no API and only one lookup,
Student Visa by passport and nationality.

## How the pieces fit

```mermaid
flowchart LR
    subgraph process["One container: python3 /app/emgs_status_watch.py --loop"]
        cli[cli] --> watcher
        cli -->|EMGS_BOT=true| bot["bot (own thread)"]
        watcher --> client
        bot --> client
        client --> parser
        watcher --> storage
        watcher --> layout
        bot --> layout
        bot --> parser
        watcher --> alerts
        cli -.->|one-off commands| client
        cli -.-> alerts
        alerts --> telegram
        bot --> telegram
    end
    client -->|"GET form, POST lookup (one at a time)"| emgs[(EMGS site)]
    telegram -->|Bot API| tg[(Telegram)]
    alerts -->|optional| ntfy[(ntfy)]
    storage --> state[("/data/emgs.db + emgs.db.key")]
```

| Module | Job |
|---|---|
| `config.py` | Reads settings from the environment or a `.env` file and rejects bad values at startup |
| `applications.py` | Parses `EMGS_APPLICATIONS` into `Application` objects; masks passport numbers |
| `client.py` | Talks to the EMGS site. `SITE_LOCK` makes the bot and watcher take turns |
| `parser.py` | Turns the result page into text, then into a **summary** (what's watched) or the full **history** |
| `layout.py` | Formats summaries, "What changed" and History as Telegram HTML |
| `telegram.py` | Calls the Bot API; resends as plain text if Telegram rejects the HTML |
| `alerts.py` | Sends one alert to every configured channel; a failing channel never stops the others |
| `storage.py` | The SQLite database of applications and saved statuses, its fingerprint key, and the one-time import of the old JSON state file |
| `watcher.py` | `run_round()` checks every application once; `watch_forever()` repeats it |
| `bot.py` | `/status`, `/track`, the country buttons, Check again, History and Application details (also under the watcher's alerts) |
| `health.py` | Heartbeats from the watcher and bot loops, the `--healthcheck` command Docker runs, and the alerts when health changes |
| `cli.py` | Command-line flags, exit codes and SIGTERM handling |

`emgs_status_watch.py` at the top of the repository only starts `cli.run()`.
It is kept so the existing commands, cron lines and the Docker `CMD` don't
change.

## One check, step by step

```mermaid
sequenceDiagram
    participant W as watcher
    participant C as client
    participant E as EMGS site
    participant P as parser
    participant S as storage
    participant A as alerts
    W->>C: check_status(app)
    C->>E: GET search form (cookie, form_key, nationality list)
    C->>E: POST passport, nationality, agreement=1
    E-->>C: result page (HTML)
    C->>P: visible text of div.col-main, passport masked
    P-->>W: summary (status, %, explanation, issues, latest update)
    W->>S: compare with the saved summary
    alt first check or startup (if EMGS_STARTUP_MESSAGE)
        W->>A: post the current status
    else summary differs
        W->>A: "What changed" alert
    else same
        W->>W: log "no change"
    end
    W->>S: save summary, format=2
```

A failed check, such as the site being down or a maintenance page, is never
treated as a change. Once an application's checks have kept failing for
`EMGS_FAIL_ALERT_AFTER` (6h by default; 0 turns it off), one warning goes out.
An entry saved by an old version that kept the whole page is updated to a
summary quietly, with no change alert.

## What is stored, and what isn't

| Data | Where | Kept? |
|---|---|---|
| Passport numbers | Environment (`EMGS_APPLICATIONS`) | Never written to disk or logs. Alerts show the last 4 characters at most |
| Passports people follow (Notify me) | `emgs.db`, `applications.passport_enc` | Only after someone taps Notify me, and only encrypted (AES-256-GCM, key in `EMGS_PASSPORT_KEY`, never on disk; the row's fingerprint is bound in, so a value moved to another row won't open). Deleted when the last follower stops, sends `/forget`, or blocks the bot |
| Who follows what | `emgs.db`, `subscriptions` | Chat ID, application fingerprint, when. Deleted with the subscription |
| Applicant name, application and document numbers | The result page | Left out of the summary, alerts and History, and never saved. Sent only when someone taps **Application details**, as a reply in that chat (the travel document number masked). `--show --raw` prints them locally |
| Watched applications and their last-seen summaries | `emgs.db` (SQLite, mode 600) | Yes, keyed by an HMAC fingerprint of passport + nationality, with the label, nationality code and Telegram topic. No passport number |
| Fingerprint key | `emgs.db.key` (mode 600) | Yes, random, created on first run (or carried over from `state.json.key`) |
| Bot lookups | Telegram button data only | The bot itself saves nothing. Check again, History and Application details carry the passport in the button's `callback_data` |
| Buttons on watcher alerts | Telegram button data only | They carry the application's saved fingerprint (`wagain:<key>`, `whist:<key>`, `winfo:<key>`), never the passport. The bot maps it back using the configured applications, only in `TELEGRAM_CHAT_ID`. Tapping them never touches the database |

### The database

`emgs.db` is a SQLite file (standard library `sqlite3`, so still nothing to
install). Its schema version is SQLite's `PRAGMA user_version`; `storage.py`
holds a list of migrations and runs, in one transaction each, any a database
hasn't had yet. A database from a newer version is refused rather than
guessed at.

**`applications`**: one row per application ever watched.

| Column | Meaning |
|---|---|
| `key` | Primary key: 20-hex HMAC fingerprint of passport + nationality |
| `nationality`, `label`, `topic` | From `EMGS_APPLICATIONS` (nationality is NULL for a row only known from an import) |
| `source` | Where it came from: `env` (`EMGS_APPLICATIONS`) or `bot` (someone tapped Notify me). An `env` one taken off the list while someone follows it becomes `bot` |
| `passport_enc` | The encrypted passport, only while someone follows it (see `secrets_box.py`); NULL otherwise |
| `active` | 1 while it's listed; 0 once it's taken off the list. The status is kept, so listing it again sends no alert |
| `status`, `format` | The last-seen summary; `format = 2` means it is a summary, not the whole page |
| `failures`, `failing_since`, `fail_alerted` | Failed checks in a row, and whether the one warning went out |
| `checked_at`, `changed_at`, `created_at` | Times, Malaysia time, ISO 8601 |

**`subscriptions`**: one row per chat following an application (Notify me):
`chat_id`, `app_key` (references `applications.key`, deleted with it),
`created_at`; primary key `chat_id, app_key`. Many chats can follow one
application, which is still checked once per round.

**`meta`**: name/value pairs, such as `json_import` (when and from where the
old JSON file was imported).

Each round, the watcher syncs `EMGS_APPLICATIONS` into `applications`, checks
those, then checks every `bot` application someone follows (decrypting its
passport with `EMGS_PASSPORT_KEY`; without the key they wait), saving each row
as it goes (one transaction per save). A change goes to the alerts chat for an
`env` application, and to every follower's private chat for any application. A
`bot` application's first check is saved quietly, and it never gets startup
messages. A follower who blocked the bot is unfollowed when a message to them
fails with `Forbidden`.

### Upgrading from the JSON state file

Versions before R3 kept statuses in `state.json` (and its key in
`state.json.key`). On first start, if the database has never imported one and
`EMGS_STATE_FILE` exists:

1. `state.json.key` is copied to `emgs.db.key`, so every fingerprint still
   matches;
2. each entry becomes a row, with its `format` marker kept, so the usual
   upgrade rules apply and nothing looks like a change;
3. the file is renamed `state.json.imported` (kept, not deleted) and the import
   is recorded in `meta`, so it never runs twice.

The old shapes of that file are still understood: the single-passport file
(no `apps` key), entries keyed by a plain SHA-256 hash, and entries without
`format`, which held the whole page. A damaged file is moved aside as
`state.json.broken-<time>` and nothing is imported: no change alerts go out,
but each application's current status is posted once, as on a first check
(unless `EMGS_STARTUP_MESSAGE=false`).

The saved summary is plain text, never Telegram HTML, so a change to the
message layout can never cause a change alert.

Database version 2 added `passport_enc` and `subscriptions` (R4, R5, R6).

## Key decisions

- **Standard library, plus one dependency.** Storage is SQLite (`sqlite3`
  ships with Python) rather than a database server. The one exception is
  `cryptography`, for the passports stored for Notify me: the person chose
  audited AES-GCM over home-made encryption (2026-12-25). It installs from a
  prebuilt Alpine wheel, so the image still compiles nothing.
- **One lookup at a time, with a 5-second pause between applications, a
  10-minute minimum interval and a 30-second wait per bot chat.** This keeps
  the load on the EMGS site low. The biggest risk to the project is EMGS
  blocking the server.
- **Alert on the summary, not the page.** The page carries banners and help
  text that change for no reason. The summary holds only what matters to the
  applicant.
- **Polling, not webhooks, for the bot.** The bot needs no domain, TLS or open
  port, which suits a Coolify background worker. Only one process may poll a
  bot token at a time, so `--telegram-ids` and the running bot conflict.
- **Once running, `--loop` never exits on its own.** Docker would restart it,
  and every restart would check the site again. A settings error found during a
  check sends one notice, then waits to be fixed. A settings error found at
  startup exits with code 2, so Docker restarts it and the error repeats in the
  logs.
- **Heartbeats carry a deadline.** Each loop saves the latest time it will next
  report in (`/tmp/emgs-heartbeats/watcher` and `bot`): 15 minutes ahead while it
  works, or the end of the wait plus 15 minutes between rounds. So a hang shows
  within minutes even with a 1-day interval. The healthcheck is a separate process,
  which is why it can alert about a loop that hung. Whether it has alerted is
  kept in `/data/emgs.db.health`, so it survives a redeploy.
- **SIGTERM exits at once.** Each save is one SQLite transaction, so stopping
  mid-round loses nothing.
