# Architecture

EMGS status watch is one Python program, standard library only, that does two
jobs in one process:

- **The watcher** checks a fixed list of applications (`EMGS_APPLICATIONS`) on
  a schedule and alerts on Telegram or ntfy when anything changes.
- **The lookup bot** (optional, `EMGS_BOT=true`) answers anyone who messages it
  with a passport number and country.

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
    storage --> state[("/data/state.json + state.json.key")]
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
| `storage.py` | Reads and writes the state file and its fingerprint key |
| `watcher.py` | `run_round()` checks every application once; `watch_forever()` repeats it |
| `bot.py` | `/status`, `/track`, the country buttons, Check again, History and Application details (also under the watcher's alerts) |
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
| Passport numbers | Environment only (`EMGS_APPLICATIONS`) | Never written to disk or logs. Alerts show the last 4 characters at most |
| Applicant name, application and document numbers | The result page | Left out of the summary, alerts and History, and never saved. Sent only when someone taps **Application details**, as a reply in that chat (the travel document number masked). `--show --raw` prints them locally |
| Last-seen summary per application | `state.json` | Yes, keyed by an HMAC fingerprint of passport + nationality |
| Fingerprint key | `state.json.key` (mode 600) | Yes, random, created on first run |
| Bot lookups | Telegram button data only | The bot itself saves nothing. Check again, History and Application details carry the passport in the button's `callback_data` |
| Buttons on watcher alerts | Telegram button data only | They carry the application's state-file fingerprint (`wagain:<key>`, `whist:<key>`, `winfo:<key>`), never the passport. The bot maps it back using the configured applications, only in `TELEGRAM_CHAT_ID`. Tapping them never touches `state.json` |

### State file format

```json
{
  "apps": {
    "<20-hex HMAC fingerprint>": {
      "status": "Status: ... (45%)\n...",
      "format": 2,
      "label": "Alice",
      "failures": 0,
      "checked_at": "2026-12-16T13:00:00",
      "changed_at": "2026-12-10T09:00:00"
    }
  }
}
```

While checks are failing, `failures` counts them and `failing_since` and
`fail_alerted` are added; the next good check removes them.

`format: 2` means `status` is a summary. When the watcher meets an older file,
it upgrades it quietly, without alerts:

- the single-passport file (no `apps` key);
- entries keyed by a plain SHA-256 hash;
- entries without `format`, which held the whole page.

A damaged file is moved aside as `state.json.broken-<time>`, and the watcher
starts fresh. No change alerts go out, but each application's current status
is posted once, as on a first check (unless `EMGS_STARTUP_MESSAGE=false`). The saved summary is plain text, never
Telegram HTML, so a change to the message layout can never cause a change
alert.

## Key decisions

- **Standard library only.** The image needs no package installs, and there
  are no dependencies to update or to break.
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
- **SIGTERM exits at once.** State files are replaced atomically, so stopping
  mid-round loses nothing.
