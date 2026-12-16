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

All of them are made up. Never commit a real page without first replacing the
name, passport, and application and document numbers.

## What each test file covers

| File | Covers |
|---|---|
| `test_config.py` | Settings, `.env` files, durations, true/false values |
| `test_applications.py` | Parsing `EMGS_APPLICATIONS`, masking, fingerprints |
| `test_parser.py` | Page text, summary, history, no record, broken pages |
| `test_client.py` | The form submission and nationality checks |
| `test_layout.py` | Telegram layout, "What changed", History splitting |
| `test_storage.py` | State file, damaged files, the key file |
| `test_watcher.py` | When alerts go out, failure warnings, and that old state files send no false alerts |
| `test_bot.py` | Every bot command, button and conversation step |
| `test_alerts.py` | Sending to each channel, and fallbacks |
| `test_cli.py` | Flags, exit codes, SIGTERM, both ways of starting |

## Writing a new test

- Put the test next to the module it tests, in `tests/test_<module>.py`.
- Test what a person would notice: the message text, whether an alert went
  out, what was saved. Don't test how the code got there.
- For any change to what's saved or compared, add a test that a state file
  written by the current version sends **no** alert after the change. See
  `test_state_saved_by_the_previous_version_sends_no_alert`.
- For a parser change, add or extend a page in `tests/pages/`, and check both
  `summarize()` and `history_parts()`.

## Known gaps

The suite covers about 90% of branches. Ranked by risk, the gaps to close next are:

1. **No real pages.** Every page in `tests/pages/` is hand-made. The real page
   shows the issues and history twice, once for desktop and once for mobile,
   and the mobile copy writes dates in a different order. An anonymised copy
   of a real page for each state would catch layout changes and double
   counting.
2. **The Telegram connection** (`telegram.telegram_call`) is only ever faked.
   Its error handling, including keeping the token out of error text, needs a
   test against a fake HTTP server.
3. **The bot's polling loop** (`bot.run_bot`): offsets, skipping stale
   messages, back-off, and surviving a bad update.
4. **`watcher.watch_forever`**: stopping after a settings error, and warning
   once on a crash.
5. **ntfy**: the URL, the title and the auth header.

Coverage isn't checked in CI yet. Adding a 90% branch-coverage floor is the
next step.
