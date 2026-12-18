"""EMGS status watch: checks EMGS student visa applications, alerts on changes,
and answers status lookups as a Telegram bot.

Modules:
  config        settings from the environment (and .env files)
  applications  the applications to watch (EMGS_APPLICATIONS)
  client        the EMGS site: the search form and a lookup
  parser        the result page: its text, the summary and the full history
  layout        Telegram HTML for summaries, changes and history
  telegram      the Telegram Bot API
  alerts        sending an alert to every configured channel
  storage       the SQLite database of watched applications and last-seen statuses
  watcher       checking every application on a schedule
  bot           the /track and /status lookup bot
  cli           the command line
"""
