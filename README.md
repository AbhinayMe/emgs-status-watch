# EMGS visa status watcher

Checks one or more applications on the EMGS "Track My Application" page as
often as you choose (every hour by default) and keeps you posted on Telegram
(or ntfy):

- **When it starts** (first deploy, redeploy, server restart), it posts each
  application's **current status**, so you know where things stand and that
  it's running.
- **After that, it posts only when something changes.**
- If checks keep failing for 6 hours, it sends one warning, so it can't stop
  working without you knowing.
- Optionally, the same Telegram bot can **answer lookups**: anyone sends it a
  passport number and country, and it replies with that application's current
  status. See [Status lookup bot](#status-lookup-bot-optional).

Alerts name each passport by its label and the end of its number, e.g.
`Bob · …4321 🇮🇳`, never the full number. Each alert holds only what matters.
On Telegram it's laid out for a phone (bold status, a progress bar, open
issues set apart, long comments folded until tapped):

```
🔔 Status changed
Bob · …4321 🇮🇳

What changed
• Status: Document checking in progress (10%) → Pending additional document from institution (20%)
• New issue: Marriage Certificate (Open)

⚠️ Pending additional document from institution
▰▰▱▱▱▱▱▱▱▱  20%

Additional document(s) are required to process your application.

📌 Marriage Certificate: Open
Updated 15/12/2026
┃ 1) We have received the copy of the translated marriage certificate. ...

🗓 Last updated 11/12/2026
```

ntfy and the logs get the same facts as plain lines.

The applicant's name, the passport and application numbers, and the page's
fixed help text are left out, so they're never sent or saved. A change in any
of the lines above (status, percentage, issues, latest update) sends an alert,
and the alert opens with what changed. When the status stays the same it's
titled **Update** instead of **Status changed**: EMGS sometimes only moves an
issue's "updated" date, and the alert then says the comment is the same.
A page that isn't a result, such as a maintenance page, counts as a failed
check, never as a change.

To see what it reads, run `--show`. `--show --raw` prints the whole page text
(passport masked, names included), for checking the summary, and
`--show --history` prints every progress update and issue comment.

It's a small Python program (standard library only, plus `cryptography` to
encrypt passports stored for [Notify me](#notify-me-the-bot-watches-for-people)) packaged as a Docker
container, so it runs anywhere: a VPS, a home server or NAS, a Raspberry Pi,
your own computer, or a platform like Coolify. See [Run it](#3-run-it).

## 1. Settings

All settings are environment variables (see `.env.example`):

| Variable | Example | Notes |
|---|---|---|
| `EMGS_APPLICATIONS` | `Alice=A1234567:IN, Bob=B7654321:IN#42` | **required** (unless only the lookup bot runs): one or more `label=PASSPORT:NATIONALITY#topic`, comma-separated |
| `TELEGRAM_BOT_TOKEN` | `123456:ABC…` | from @BotFather |
| `TELEGRAM_CHAT_ID` | `-1001234567890` | your chat with the bot, or a group |
| `TELEGRAM_TOPIC_ID` | `7` | optional default topic (also gets failure warnings) |
| `NTFY_TOPIC` / `NTFY_SERVER` / `NTFY_TOKEN` | | optional, instead of or as well as Telegram |
| `EMGS_CHECK_INTERVAL` | `30m` | how often to check: `15m`, `30m`, `1h`, `6h`, `1d`… Default `1h`, minimum `10m` |
| `EMGS_FAIL_ALERT_AFTER` | `6h` | warn once if checks keep failing this long; `0` = never |
| `EMGS_STARTUP_MESSAGE` | `true` | `true`: post current statuses when the watcher starts; `false`: change alerts only |
| `EMGS_BOT` | `false` | `true`: the bot also answers status lookups (see [Status lookup bot](#status-lookup-bot-optional)) |
| `EMGS_BOT_CHATS` | `123456789, -1001234567890` | optional: the only chat IDs the bot answers; empty = anyone |
| `EMGS_PASSPORT_KEY` | from `--new-passport-key` | optional: turns on [Notify me](#notify-me-the-bot-watches-for-people), and encrypts the passports it stores. **Keep it secret, and keep a copy** |
| `EMGS_NOTIFY_PER_CHAT` | `5` | applications one person can follow with Notify me (default 5) |
| `EMGS_NOTIFY_MAX` | `200` | applications followed with Notify me in all (default 200), to keep the load on EMGS bounded |
| `EMGS_DB_FILE` | `/data/emgs.db` | where saved statuses are kept (SQLite). Default `~/.emgs_status.db`; already set in the Docker image, so leave it alone there |
| `EMGS_STATE_FILE` | `/data/state.json` | the JSON file versions before SQLite used; imported once if it exists. Also preset in the Docker image |

In each application entry:
- **label** (optional): a name for the alerts.
- **NATIONALITY**: the site's two-letter code (`IN` India, `NG` Nigeria, `BD` Bangladesh…).
  Full list: `python3 emgs_status_watch.py --list-nationalities`.
- **#topic** (optional): send this passport's alerts to its own Telegram topic.

Visa statuses usually move over days, so checking every hour is plenty for most
people. Please don't go below the 10-minute minimum: it's a public government site.

## 2. Telegram bot setup

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token.
2. Choose where alerts go:
   - **Just you:** open a chat with your bot and send `/start`.
   - **A group with topics:** create a group, turn on **Topics** in the group
     settings, add your bot and make it an **admin**, and create a topic for the
     alerts (one shared topic, or one per person). Send a message in each topic,
     e.g. `/start@YourBotName`.
3. Find the IDs. The easiest way is your browser: open this link, with your
   token right after `bot` and no spaces:
   ```
   https://api.telegram.org/bot123456789:AAF.../getUpdates
   ```
   - `"chat":{"id":-100…}` is the **TELEGRAM_CHAT_ID** (keep the minus sign).
   - `"message_thread_id": 702` on a message with `"is_topic_message": true`
     is that **topic's ID**. The topic's name is under `"forum_topic_created"`.
   - `"ok":false … "Not Found"` means the token or link is mistyped, usually a
     missing `bot` before the token. `"result":[]` means the bot hasn't seen a
     message yet: send one and reload.

   Or, with Python:
   ```bash
   TELEGRAM_BOT_TOKEN=123456:ABC... python3 emgs_status_watch.py --telegram-ids
   ```
   or with Docker, from this folder:
   ```bash
   docker build -t emgs-watch .
   docker run --rm -e TELEGRAM_BOT_TOKEN=123456:ABC... emgs-watch python3 /app/emgs_status_watch.py --telegram-ids
   ```
   ```
   TELEGRAM_CHAT_ID      topic ID            chat
   -1001234567890        42                  supergroup: Visa Watch / topic: Bob visa
   ```
   Use the chat ID for `TELEGRAM_CHAT_ID`. For one shared topic, put its ID in
   `TELEGRAM_TOPIC_ID`; for a topic per person, add each ID to its passport as
   `#42`. A topic's ID is also the last number in a link to any message in it.

### Status lookup bot (optional)

Set `EMGS_BOT=true` and the bot also answers people who message it, in two ways.

**`/track`, step by step.** The bot asks for the passport number, then shows
buttons for the common countries (India, Nigeria, Bangladesh, Pakistan,
Indonesia, China) and **Other** to type any country:

```
You:  /track
Bot:  What's the passport number?
You:  A1234567
Bot:  Which country issued it?  [🇮🇳 India] [🇳🇬 Nigeria] … [Other: type it]
You:  (taps 🇮🇳 India)
Bot:  EMGS visa status for passport …4567 (IN):

      Status: Pending Submission of Dependant Passport (45%)
      ...
      [🔄 Check again] [📜 History]
```

**`/status`, in one line**, for people who know what to send:

```
/status A1234567 IN
/status A1234567 India
```

Every result has a **🔄 Check again** button: tapping it looks the status up
again and updates the same message, with the time it was checked.

Next to it, **📜 History** replies with everything EMGS shows for the
application, newest first: each row of the progress table (date, status and
remark) and every entry of each open issue, with its comment. It's looked up
fresh from the site, so it counts toward the 30-second wait like any lookup.
A history too long for one Telegram message continues in the next (up to 3);
beyond that, the oldest entries are counted and it links to the EMGS site.

Under those, **🪪 Application details** replies with what EMGS shows at the top
of the result page: the full name, the travel document number (masked to its
last 4 characters at most), the application number, the application type, and
the status at a glance (percentage, open issues, last update). It's looked up
fresh, counts toward the 30-second wait, and is never saved or logged. In a
group, everyone in it can read the reply, name and application number included.

History and Application details appear only when EMGS has the application.
When it has no record, the reply has **🔄 Check again** (a new application can
take a few days to show up) and **✏️ Another passport**, which starts `/track`
so you can enter a different number or country. When the EMGS site can't be
reached, the reply has only Check again. Once a Check again finds the
application, the full set of buttons appears.

- **In a private chat** with the bot, the `/status` can be left out:
  `A1234567 IN` is enough. `/start` or `/help` shows how to use it, and
  `/cancel` stops a `/track` in progress (one left for 10 minutes is dropped).
- **In a group**, it answers only its commands (`/track@YourBotName`,
  `/status@YourBotName …`) and replies to its own questions, in the same topic,
  so ordinary chat is ignored. Each person's `/track` is kept separate, and
  only the person who started it can answer it. Everyone in the group sees the
  passport number that was typed, so a private chat is better for that.
- The country can be the two-letter code or the name as EMGS spells it
  (`India`, `Nigeria`; the start of a name works if it matches only one).
- **Country codes:** `/country_code India` replies with the code EMGS uses
  (`IN`); part of a name lists every match (`/country_code ni` gives Niger
  `NE` and Nigeria `NG`). `/country_list` lists every country on the EMGS form
  with its code, A to Z, over a few messages if it's long. Both work in private
  chats and groups, and don't count toward the 30-second wait (the list is
  fetched from the site once a day).
- Lookups aren't saved or logged and don't change what the watcher tracks
  (the result buttons carry the passport in the message's button data,
  which only the bot can read). To
  go easy on the EMGS site, a chat can look up once every 30 seconds, and the
  bot and the watcher never query the site at the same time.
- By default **anyone** who finds the bot can use it. To keep it to yourself
  or a group, list the chat IDs in `EMGS_BOT_CHATS` (from `--telegram-ids`;
  your private chat's ID is your own user ID).
- **Buttons on the watcher's own messages.** With `EMGS_BOT=true` in `--loop`
  mode, the startup status and each change alert in your alerts chat also get
  **🔄 Check again**, **📜 History** and **🪪 Application details** (only Check
  again when EMGS has no record). They reply under the alert (which stays
  as it was) with the status or history looked up fresh, and never change what
  the watcher has saved, so they can't cause or hide a change alert. These
  buttons name the application by its saved fingerprint, not its
  passport number, so other members of the group can't read it from them. They
  work only in `TELEGRAM_CHAT_ID` (whatever `EMGS_BOT_CHATS` says) and only for
  applications still in `EMGS_APPLICATIONS`. Without the bot, alerts have no
  buttons, since nothing would answer them.
- With `EMGS_BOT=true` and `EMGS_APPLICATIONS` empty, only the bot runs.
  `python3 emgs_status_watch.py --bot` also runs just the bot.
- While the bot is running it reads the bot's messages itself, so
  `--telegram-ids` (and the `getUpdates` link above) may show nothing or
  fail with `Conflict`. Find the IDs with the bot off, or note them first.

### Notify me: the bot watches for people

With `EMGS_BOT=true`, `--loop` mode and `EMGS_PASSPORT_KEY` set, every result
in a **private chat** with the bot gets one more button: **🔔 Notify me when
this changes**. Tapping it is all a person does. From then on the watcher checks
that application every `EMGS_CHECK_INTERVAL`, together with its own, and
messages that chat only when something changes, with the usual result buttons
and **🔕 Stop notifications**.

- **`/mine`** lists what the bot is watching for you (masked passport, country,
  last status), each with a Stop button. **`/forget`** stops them all and
  deletes what was stored.
- **What's stored, and how.** Only when someone taps Notify me: the passport
  number, encrypted with AES-256-GCM under `EMGS_PASSPORT_KEY`, the country, the
  chat ID and the last-seen summary. The key is only in the environment, never
  on the data volume, so a copy of the database (or the whole volume) reveals
  no passport. When the last person following an application stops (Stop,
  `/forget`, or blocking the bot), its row and encrypted passport are deleted.
- **What people get.** The first check after they tap is saved quietly (they've
  just seen the status). After that, a message per change, never a startup
  message on redeploys. Failed checks warn you, the operator, in your alerts
  chat, never the people following.
- **Limits.** One chat can follow `EMGS_NOTIFY_PER_CHAT` applications (5) and
  the bot follows `EMGS_NOTIFY_MAX` in all (200); an application several people
  follow is checked once. Every followed application is one more EMGS lookup
  per round, 5 seconds apart: 200 of them at `1h` is about 4,800 lookups a day.
- **It runs without your own applications too.** With `EMGS_APPLICATIONS`
  empty, the watcher runs just for what people follow.
- Turn it on: `python3 emgs_status_watch.py --new-passport-key` prints a key.
  Put it in `EMGS_PASSPORT_KEY` (in Coolify, as a runtime-only secret) and save a
  copy somewhere safe, such as your password manager. If the key is lost or
  changed, stored passports can't be read: they're skipped (logged), and people
  have to tap Notify me again.
- Not in groups: there everyone would see whose application it is, and the
  alerts would go to everyone.

## 3. Run it

Pick whichever suits you. In every case:

- Watched applications and their last-seen statuses are kept between restarts
  in a small SQLite database (`EMGS_DB_FILE`; `/data/emgs.db` in Docker). It
  holds no passport numbers: each passport is identified by a fingerprint made
  with a random key kept in a separate `.key` file next to it. Someone who gets
  the database alone can't match it to a passport, but anyone with both files
  could, so keep the folder private (the Docker setup keeps both in the
  `emgs-data` volume).
- Upgrading from a version that used `state.json` needs nothing from you: on
  first start its statuses and key are imported into the database, with no
  change alerts, and the old file is kept as `state.json.imported`.
- Adding a passport later is safe: its current status is posted on its first
  check, and from then on it's watched like the others.
- If an old `state.json` is damaged, it's set aside and the watcher starts
  fresh, without false alerts.
- A settings mistake (e.g. a wrong nationality code) sends one notice and then
  pauses checks until you fix it, rather than crashing and restarting.
- Times in the logs are Malaysia time.

### Docker Compose (any server or computer with Docker)

```bash
git clone https://github.com/AbhinayMe/emgs-status-watch.git
cd emgs-status-watch
cp .env.example .env          # then edit .env with your passports and Telegram details
docker compose up -d --build
docker compose logs -f        # see the checks
docker compose exec emgs-watch python3 /app/emgs_status_watch.py --test-notify
```

To change settings later, edit `.env` and run `docker compose up -d` again.

### Plain Docker

```bash
docker build -t emgs-watch .
docker run -d --name emgs-watch --restart unless-stopped \
  --env-file .env -v emgs-data:/data emgs-watch
```

The same `.env` file works here: plain `docker run` passes quotes along as part
of the value, and the watcher removes them.

### Coolify

These are the steps as tested on Coolify v4.7. Set up the Telegram bot first
([step 2](#2-telegram-bot-setup)) so you have the token, chat ID and topic ID.

**Create the resource**

1. **Projects** → open or create a project (e.g. "EMGS Project") and its
   environment (e.g. "production") → **+ New** → **Public Repository**.
2. **Repository URL:** `https://github.com/AbhinayMe/emgs-status-watch`
   (or your fork's), then **Check Repository**. For a private fork, use
   **Private Repository (GitHub App)** instead.
3. Under **Build configuration**, Coolify's **Smart Scan** should find:
   - **Docker Compose selected**: found `docker-compose.yml` in the base directory.
   - **.env.example**: 10 variables, imported when you continue.

   Check the fields below it: **Branch** `main`, **Build pack** `Docker Compose`,
   **Docker Compose File** `docker-compose.yml`, **Base directory** `/`,
   **Compose file** `/docker-compose.yml`.

**Fill in the variables**

4. Next to **.env.example**, click **Edit**. The **Import environment
   variables** dialog shows the example values: **replace them all** before
   importing, without quotes:

   | Variable | What to enter |
   |---|---|
   | `EMGS_APPLICATIONS` | your real passports, e.g. `Me=A1234567:IN, Wife=B7654321:IN` (not the Alice/Bob examples; drop the `#42` unless that topic exists) |
   | `TELEGRAM_BOT_TOKEN` | the token from BotFather; if left empty, nothing is sent |
   | `TELEGRAM_CHAT_ID` | e.g. `-1001234567890` |
   | `TELEGRAM_TOPIC_ID` | e.g. `702`, or empty for a private chat |
   | `NTFY_TOPIC` | leave empty for Telegram only |
   | `EMGS_CHECK_INTERVAL` | `1h` |
   | `EMGS_FAIL_ALERT_AFTER` | `6h` |
   | `EMGS_STARTUP_MESSAGE` | `true` (post current statuses when it starts), or `false` |
   | `EMGS_BOT` | `true` to also answer status lookups (see [Status lookup bot](#status-lookup-bot-optional)), or `false` |
   | `EMGS_BOT_CHATS` | empty (anyone can use the bot), or the chat IDs allowed to |
   | `EMGS_PASSPORT_KEY` | empty, or a key from `--new-passport-key` to turn on [Notify me](#notify-me-the-bot-watches-for-people) |

   Click **Import 11 Variables**, then **Continue**. Leave the domain empty: this
   is a background worker, not a website.

5. Recommended: in the resource's **Environment Variables**, open
   `TELEGRAM_BOT_TOKEN`, `EMGS_APPLICATIONS` and `EMGS_PASSPORT_KEY` and untick **Available at
   Buildtime** (keep **Available at Runtime** on). Otherwise Coolify also passes
   them to the image build (`Added 7 ARG declarations to Dockerfile` in the
   deployment log), where they can stay in the image's build details. The
   watcher only needs them at runtime.

**Deploy and check**

6. Click **Deploy**. The deployment log should end with `New container started.`
7. Open **Logs** (not the deployment log) and pick the `emgs-watch` container:
   ```
   Watching 2 application(s): Me (…4567), Wife (…4321), checking every 1 hour
   [2026-12-16 13:00] Me (…4567): first check, saved the current status:
   Status: Pending Submission of Dependant Passport (45%)
   ...
   ```
   Each application's current status is also posted to your Telegram topic.
8. If you turned the bot on, send it `/track` in a private chat and answer its
   questions; the log shows `Bot: answering status lookups …` at startup.
9. Optional: open **Terminal**, pick the `emgs-watch` container, and run
   ```
   python3 /app/emgs_status_watch.py --test-notify   # a test message per topic
   python3 /app/emgs_status_watch.py --show          # current status summaries
   python3 /app/emgs_status_watch.py --show --history  # every update and comment
   ```

**Later**

- **Change settings** (add a passport, change the interval): edit the
  variables, then **Redeploy**. A plain restart doesn't pick up new values.
- **Get code updates:** click **Redeploy**. A public repository isn't watched
  for new commits unless you add a webhook.
- **Storage volume.** The compose file mounts a named volume, `emgs-data`, at
  `/data`. Coolify creates it on the first deploy and keeps it across redeploys:
  you can see it under the resource's **Persistent Storage** (as
  `…_emgs-data` → `/data`). Don't delete it. It holds the database
  `/data/emgs.db` and its key `/data/emgs.db.key`, so redeploys don't cause
  false "changed" alerts. Each start does post the current statuses once (turn
  that off with `EMGS_STARTUP_MESSAGE=false`).
- **Upgrading from the JSON version.** No changes in Coolify: the same volume is
  used. The first start after the upgrade logs `Imported N saved status(es)
  from /data/state.json into /data/emgs.db`, sends no change alerts, and leaves
  `/data/state.json.imported` behind as a backup. See
  [docs/operations.md](docs/operations.md#back-up-and-restore-state) for backups.
- **Health.** Coolify shows **Running (healthy)** while the watcher and the bot
  keep working, and unhealthy if one of them stops or gets stuck. There is
  nothing to set up in Coolify: the check is in the Dockerfile. You also get an
  alert when it goes unhealthy and another when it's healthy again, wherever your
  other alerts go.
- **Get told if the container stops altogether.** Nothing inside a stopped
  container can send a message, so let Coolify do it: **Notifications** →
  **Telegram**, enter the bot token and chat ID, and turn on the resource
  status change events.

**If something goes wrong**

| What you see | Fix |
|---|---|
| Logs: `Set EMGS_APPLICATIONS…` or `isn't in the form…` | Typo in `EMGS_APPLICATIONS`: use `label=PASSPORT:CC`, comma-separated |
| Logs: `TELEGRAM_TOPIC_ID must be a number` | You entered the topic's name; use its ID |
| `--test-notify`: `Telegram said: chat not found` | Wrong chat ID, or the bot isn't in the group |
| Logs: `Telegram message failed: … message thread not found` | Wrong topic ID (e.g. the example `#42` left in) |
| Telegram: `settings problem: nationality … isn't one of the site's codes` | Wrong country code: fix it and redeploy |

Other platforms that run a Dockerfile or Compose file (Portainer, CapRover,
Dokploy, a Synology NAS…) work the same way: build from this repo, set the
environment variables, and keep `/data` on a persistent volume.

### Without Docker (Python 3.9+)

```bash
cp .env.example .env                               # then edit it
python3 emgs_status_watch.py --env-file .env --loop  # keep running
```

Or check on a schedule with cron instead of `--loop`, e.g. hourly:

```
7 * * * * cd /path/to/emgs-status-watch && python3 emgs_status_watch.py --env-file .env >> watch.log 2>&1
```

`--env-file` reads the file the way Docker Compose does, so quoted values and
`#topic` IDs work the same everywhere.

`python3 -m emgs_watch` (from the `src` folder) does the same as
`python3 emgs_status_watch.py`, and `pip install .` adds an
`emgs-status-watch` command.

## 4. Working on the code

The code is a small package in `src/emgs_watch`, one module per job:

| Module | What it does |
|---|---|
| `config.py` | Settings from the environment and `.env` files, checked at startup |
| `applications.py` | The applications to watch (`EMGS_APPLICATIONS`) |
| `client.py` | The EMGS site: fetches the search form and submits a lookup |
| `parser.py` | Reads the result page: the summary that's watched, and the full history |
| `layout.py` | Telegram layout: statuses, "What changed" and History as Telegram HTML |
| `telegram.py` | The Telegram Bot API |
| `alerts.py` | Sends an alert to every configured channel (Telegram, ntfy, desktop) |
| `storage.py` | The SQLite database of applications and last-seen statuses, its fingerprint key, and the import of the old JSON state file |
| `watcher.py` | Checks every application on a schedule and alerts on changes |
| `bot.py` | The `/track` and `/status` lookup bot |
| `cli.py` | The command line (`--loop`, `--show`, `--bot`…) |

`emgs_status_watch.py` at the top of the repository only starts the package,
so every command above keeps working.

Tests use saved sample pages and fakes for the EMGS site and Telegram, so
they never reach either:

```bash
pip install -e ".[dev]"
pytest              # tests
ruff check .        # lint
ruff format .       # formatting
```

GitHub Actions runs the lint, the tests (Python 3.9 to 3.13) and a Docker
build on every pull request.

More in [`docs/`](docs/README.md): the [architecture](docs/architecture.md),
an [operations runbook](docs/operations.md) (health checks, deploys,
rollback, fixing problems), the [development guide](docs/development.md)
and [testing](docs/testing.md).

## License

MIT. See [LICENSE](LICENSE).
