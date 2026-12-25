# Development guide

## Set up (about 5 minutes)

You need Python 3.9 or newer and git. The program uses the standard library,
plus `cryptography` for Notify me's encrypted passports (installed for you below).

```bash
git clone https://github.com/AbhinayMe/emgs-status-watch.git
cd emgs-status-watch
python3 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"     # pytest and ruff, plus the emgs-status-watch command
pytest                      # about 1 second
```

To try it against the real site, copy `.env.example` to `.env` and fill in
your own application, then:

```bash
python3 emgs_status_watch.py --env-file .env --show
python3 emgs_status_watch.py --env-file .env --show --history
```

## Things to know before you change anything

- **Don't run `--bot` or `--loop` with the production bot token** while the
  deployed watcher is running. Only one process can poll a token at a time,
  so yours would take messages away from the live bot. For bot work, create a
  second bot with @BotFather and use its token locally.
- **Go easy on the EMGS site.** Use `--show` by hand. Never write a loop or a
  test that calls it. A block would take the bot down for everyone.
- **Never log or store a passport number** in the clear. Use `app.name` or
  `app.tail` in messages, and `app.redact()` on any page text. The only
  stored passports are Notify me's, sealed with `secrets_box.seal()`.
- **Don't change what `summarize()` returns without a plan.** Its output is
  what's saved and compared. Any change to it sends one change alert per
  watched application on the next deploy. Layout changes belong in
  `layout.py`, which never touches saved state.
- **Keep to the standard library** (and `cryptography`, only for
  `secrets_box.py`). Adding a dependency means changing the Dockerfile and
  `uv.lock` too, and it should be a deliberate decision.

## Where to make a change

| You want to… | Change |
|---|---|
| Add or change a setting | `config.py`, `.env.example`, `docker-compose.yml`, and the main README |
| Read something new from the result page | `parser.py`, with a fixture in `tests/pages/` |
| Change how a message looks on Telegram | `layout.py` |
| Add a bot command or button | `bot.py` (`Bot.handle` for commands, `Bot.tap` for buttons), `COMMANDS`, `BOT_HELP` and the `setMyCommands` menu in `run_bot` |
| Change when alerts go out | `watcher.py` (`run_round`) |
| Change what is saved | `storage.py`: a new entry at the end of `MIGRATIONS` (never edit a released one), plus a test that a database from before it sends no alert |

Call other modules through the module (`client.check_status(...)`,
`telegram.telegram_call(...)`, `alerts.notify(...)`), not through a name
imported from it. That way the tests' fakes take effect everywhere.

## Style

- `ruff check .` and `ruff format .`, configured in `pyproject.toml`
  (120-character lines).
- User-facing text is plain English and names things the way the person sees
  them. Errors say what to do, for example `Run with --telegram-ids to find it.`

## Getting a change merged

1. Branch from `main`, make the change, add or update tests.
2. Run `ruff check . && ruff format --check . && pytest`.
3. Open a pull request. CI runs the lint, the tests on Python 3.9 to 3.13, and
   a Docker build.
4. Before merging, run `--show --history` and `--test-notify` locally with a
   real application, because CI never touches the real site or Telegram.
5. After merging, redeploy (see the [runbook](operations.md#deploy-a-new-version)).
   If the bot's features or data handling changed, also update its description
   in @BotFather.
