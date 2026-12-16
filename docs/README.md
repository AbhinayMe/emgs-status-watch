# Documentation

The [main README](../README.md) is for people who want to run the watcher: its
settings, the Telegram setup and deployment, including Coolify. These pages are
for whoever runs it day to day or works on the code.

| Page | Read it when you want to… |
|---|---|
| [Architecture](architecture.md) | understand how the pieces fit, what is stored, and why it's built this way |
| [Operations runbook](operations.md) | deploy, check that it's healthy, fix a problem, roll back or rotate the bot token |
| [Development guide](development.md) | set up the code, make a change and get it merged |
| [Testing](testing.md) | run the tests, write new ones, and know what each kind of test is for |

Settings are documented in [`.env.example`](../.env.example) and explained in
the main README's [Settings](../README.md#1-settings) section. The docstring at
the top of `src/emgs_watch/cli.py` lists them too: keep the three in step.
