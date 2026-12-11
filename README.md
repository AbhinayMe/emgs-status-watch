# EMGS visa status watcher

Checks one or more applications on the EMGS "Track My Application" page as
often as you choose (every hour by default), and sends a Telegram message (or an
ntfy push) **only when a status changes**. If checks keep failing for 6 hours,
it sends one warning, so it can't stop working without you knowing.

Alerts name each passport by its label and last 4 characters, e.g.
`Bob (…4321)`, never the full number.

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

Pick whichever suits you. In every case, last-seen statuses are kept between
restarts (passport numbers are never stored), adding a passport later is safe
(its first check is saved quietly), and times in the logs are Malaysia time.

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

With `--env-file`, write values in `.env` **without** quotes
(`EMGS_APPLICATIONS=Alice=A1234567:IN, Bob=B7654321:IN#42`):
plain `docker run` keeps quotes as part of the value, unlike Docker Compose.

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
export EMGS_APPLICATIONS='Alice=A1234567:IN'   # plus your Telegram variables
python3 emgs_status_watch.py --loop             # keep running
```

Or check on a schedule with cron instead of `--loop`, e.g. hourly:

```
7 * * * * cd /path/to/emgs-status-watch && set -a && . ./.env && python3 emgs_status_watch.py >> watch.log 2>&1
```

## License

MIT. See [LICENSE](LICENSE).
