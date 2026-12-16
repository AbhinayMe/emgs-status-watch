# EMGS visa status watcher

Checks one or more applications on the EMGS "Track My Application" page as
often as you choose (every hour by default), and sends a Telegram message (or an
ntfy push) **only when a status changes**. If checks keep failing for 6 hours,
it sends one warning, so it can't stop working without you knowing.

Alerts name each passport by its label and the end of its number, e.g.
`Bob (…4321)`, never the full number. Each alert holds only what matters:

```
EMGS visa status changed: Bob (…4321)

Status: Pending additional document from institution (20%)
Additional document(s) are required to process your application.
Issue: Marriage Certificate: Open (updated 15/12/2026)
1) We have received the copy of the translated marriage certificate. ...
Latest update: 11/12/2026: Pending additional document from institution

Before:
Status: Document checking in progress (10%)
```

The applicant's name, the passport and application numbers, and the page's
fixed help text are left out, so they're never sent or saved. A change in any
of the lines above (status, percentage, issues, latest update) sends an alert.
A page that isn't a result, such as a maintenance page, counts as a failed
check, never as a change.

To see what it reads, run `--show`. `--show --raw` prints the whole page text
(passport masked, names included), for checking the summary.

It's a small Python script (standard library only) packaged as a Docker
container, so it runs anywhere: a VPS, a home server or NAS, a Raspberry Pi,
your own computer, or a platform like Coolify. See [Run it](#3-run-it).

## 1. Settings

All settings are environment variables (see `.env.example`):

| Variable | Example | Notes |
|---|---|---|
| `EMGS_APPLICATIONS` | `Alice=A1234567:IN, Bob=B7654321:IN#42` | **required**: one or more `label=PASSPORT:NATIONALITY#topic`, comma-separated |
| `TELEGRAM_BOT_TOKEN` | `123456:ABC…` | from @BotFather |
| `TELEGRAM_CHAT_ID` | `-1001234567890` | your chat with the bot, or a group |
| `TELEGRAM_TOPIC_ID` | `7` | optional default topic (also gets failure warnings) |
| `NTFY_TOPIC` / `NTFY_SERVER` / `NTFY_TOKEN` | | optional, instead of or as well as Telegram |
| `EMGS_CHECK_INTERVAL` | `30m` | how often to check: `15m`, `30m`, `1h`, `6h`, `1d`… Default `1h`, minimum `10m` |
| `EMGS_FAIL_ALERT_AFTER` | `6h` | warn once if checks keep failing this long; `0` = never |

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
   - **A group with a topic per person:** create a group, turn on **Topics** in
     the group settings, add your bot, and create a topic for each person (e.g.
     "Alice visa", "Bob visa"). Send `/start` in each topic.
3. Find the IDs, with Python:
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
   Use the chat ID for `TELEGRAM_CHAT_ID`, and add each topic ID to its passport
   as `#42`. A topic's ID is also the last number in a link to any message in it.

## 3. Run it

Pick whichever suits you. In every case:

- Last-seen statuses are kept between restarts. The state file holds no passport
  numbers: each passport is identified by a fingerprint made with a random key
  kept in a separate `.key` file next to it. Someone who gets the state file
  alone can't match it to a passport, but anyone with both files could, so keep
  the folder private (the Docker setup keeps both in the `emgs-data` volume).
- Adding a passport later is safe: its first check is saved quietly.
- If the state file is ever damaged, it's set aside and the watcher starts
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

1. In Coolify: **+ New Resource → Public Repository** and paste the repo URL
   (or your fork's; for a private repo, use **Private Repository (GitHub App)**).
2. Set **Build Pack** to **Docker Compose**. No domain or port is needed: this
   is a background worker, not a website.
3. In **Environment Variables**, set the variables from step 1 (no quotes needed).
4. **Deploy.** The **Logs** tab shows each passport's first status, then one
   `no change` line per passport at each check.
5. To check alerts work, open the container's **Terminal** and run
   `python3 /app/emgs_status_watch.py --test-notify`. It sends one test
   message to each topic you use.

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

## License

MIT. See [LICENSE](LICENSE).
