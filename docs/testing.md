# Testing

```bash
pytest                       # everything, about 1 second
pytest tests/test_bot.py -k track   # one area
```

The tests never reach the EMGS site or Telegram. `tests/conftest.py`:

- clears every `EMGS_*`, `TELEGRAM_*` and `NTFY_*` setting, so a real `.env`
  in your shell can't leak in;
- blocks network calls, so a test that tries one fails at once;
- turns off the pauses between checks.

## The fakes

| Fixture | Stands in for | Use it to |
|---|---|---|
| `site` | The EMGS site, behind `client.fetch` | Serve a page from `tests/pages/` for a passport: `site.results["A1234567"] = "result_issue"`. Read what was submitted in `site.posts` |
| `tg` | The Telegram Bot API, behind `telegram.telegram_call` | Read what was sent: `tg.texts()`, `tg.sent("editMessageText")`. Set `tg.fail_html = True` to make Telegram refuse formatted text |
| `local_server` | A real HTTP server on 127.0.0.1, for testing the Telegram and ntfy connections themselves | Set `local_server.reply` to `(status, body)` or a function of the request. Read what arrived in `local_server.requests`. Only this server can be reached during the test |
| `Polling` (in `test_bot_polling.py`) | `getUpdates` | Script what each poll returns, or the error it raises; the loop stops when the script runs out |
| `statuses` (in `test_watcher.py`) | `client.check_status` | Set each passport's next result, or an exception to raise |
| `alerts_sent` (in `test_watcher.py`) | `alerts.notify` | See every alert's title, topic and Telegram text |

Sample pages in `tests/pages/`:

| Page | What it is |
|---|---|
| `form.html` | The search form, with its `form_key` and the nationality list |
| `result_issue.html` | An application at 20% with one open and one closed issue, plus progress history |
| `result_approved.html` | An approved application at 100% |
| `no_record.html` | "No record found." |
| `maintenance.html` | A page with no status, which must count as a failed check |

All of them are made up. `tests/pages/real/` holds pages saved from the live
site, with names, numbers and dates replaced; its README says how each was
made. They pin the parser to the real layout, including the mobile copy of
each section that must not be counted twice. Never commit a real page without
first replacing the name, passport, and application and document numbers.

## What each test file covers

| File | Covers |
|---|---|
| `test_config.py` | Settings, `.env` files, durations, true/false values |
| `test_applications.py` | Parsing `EMGS_APPLICATIONS`, masking, fingerprints |
| `test_parser.py` | Page text, summary, history, no record, broken pages |
| `test_real_pages.py` | Golden output for the pages saved from the live site |
| `test_client.py` | The form submission and nationality checks |
| `test_layout.py` | Telegram layout, "What changed", History splitting |
| `test_storage.py` | The SQLite database and its migrations, syncing applications, importing the old JSON file, the key file |
| `test_watcher.py` | When alerts go out, failure warnings, that imported JSON state sends no false alerts, and that no passport reaches disk |
| `test_bot.py` | Every bot command, button and conversation step |
| `test_bot_polling.py` | The polling loop: offsets, skipping stale messages, back-off, surviving bad updates and crashes |
| `test_telegram.py` | The Telegram and ntfy connections over HTTP: errors without the token, the plain-text fallback, `--telegram-ids` |
| `test_alerts.py` | Sending to each channel, and fallbacks |
| `test_health.py` | Heartbeats, `--healthcheck`, and the unhealthy and recovery alerts |
| `test_cli.py` | Flags, exit codes, SIGTERM, both ways of starting |
| `test_notify.py` | Notify me: encryption and its key setting, following and unfollowing in the database (and the version 1 upgrade), the bot's buttons, limits, `/mine` and `/forget`, the watcher messaging followers, and unfollowing a chat that blocked the bot |

## Writing a new test

- Put the test next to the module it tests, in `tests/test_<module>.py`.
- Test what a person would notice: the message text, whether an alert went
  out, what was saved. Don't test how the code got there.
- For any change to what's saved or compared, add a test that state saved by
  the current version sends **no** alert after the change. See
  `test_state_saved_by_the_previous_version_sends_no_alert`. For a schema
  change, add a new entry to `storage.MIGRATIONS` (never edit a released one)
  and test that a database made before it still works.
- For a parser change, add or extend a page in `tests/pages/`, and check both
  `summarize()` and `history_parts()`.

## Known gaps

The suite covers about 92% of branches. Still to do:

1. **`watcher.watch_forever`**: stopping after a settings error, and warning
   once on a crash.
2. **A coverage floor in CI**, so coverage can't quietly drop.
3. **More real pages** as applications reach new stages, especially an
   approved one and a live page with an open issue (`issue_open.html` is
   rebuilt from a live layout, not saved whole).
