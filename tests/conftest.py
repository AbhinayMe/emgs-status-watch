"""Shared fakes. No test reaches the EMGS site or Telegram: settings from the
environment are cleared, the network is blocked, and fakes stand in for both."""

import copy
import os
import pathlib
import urllib.request

import pytest

from emgs_watch import applications, client, parser, telegram

PAGES = pathlib.Path(__file__).parent / "pages"


def page(name):
    return (PAGES / f"{name}.html").read_text(encoding="utf-8")


def page_text(name, passport="A1234567", nationality="IN"):
    """A fixture page as check_status(raw=True) would return it."""
    p = parser.ResultText()
    p.feed(page(name))
    return applications.Application(passport, nationality).redact(p.text())


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Every test starts with no settings, whatever the machine running it has set."""
    for key in list(os.environ):
        if key.startswith(("EMGS_", "TELEGRAM_", "NTFY_")):
            monkeypatch.delenv(key)
    monkeypatch.delenv("DISPLAY", raising=False)


@pytest.fixture(autouse=True)
def private_state_file(monkeypatch, tmp_path):
    """A state file of the test's own, never the default in the home folder."""
    monkeypatch.setenv("EMGS_STATE_FILE", str(tmp_path / "default-state.json"))


@pytest.fixture(autouse=True)
def no_desktop_notifications(monkeypatch):
    from emgs_watch import alerts

    monkeypatch.setattr(alerts.platform, "system", lambda: "Tests")


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to use the network")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    monkeypatch.setattr(urllib.request.OpenerDirector, "open", refuse)


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    """The watcher pauses between applications; tests don't. This patches the
    shared time module, so no sleep anywhere waits during a test."""
    from emgs_watch import watcher

    monkeypatch.setattr(watcher.time, "sleep", lambda seconds: None)


class FakeSite:
    """Stands in for the EMGS site: serves the form, then a result page per passport."""

    def __init__(self):
        self.results = {}  # passport -> fixture page name
        self.posts = []

    def fetch(self, opener, url, data=None):
        if url == client.FORM_URL:
            return page("form")
        assert url == client.POST_URL
        self.posts.append(dict(data))
        return page(self.results.get(data["travel_doc_no"], "no_record"))


@pytest.fixture
def site(monkeypatch):
    fake = FakeSite()
    monkeypatch.setattr(client, "fetch", fake.fetch)
    return fake


class FakeTelegram:
    """Records Bot API calls. Set fail_html to make Telegram refuse formatted text."""

    def __init__(self):
        self.calls = []
        self.fail_html = False
        self.next_id = 100

    def __call__(self, method, params, timeout=30):
        self.calls.append((method, copy.deepcopy(params)))  # callers may reuse the dict
        if self.fail_html and params.get("parse_mode") == "HTML":
            raise RuntimeError("Telegram said: Bad Request: can't parse entities")
        self.next_id += 1
        return {"message_id": self.next_id}

    def sent(self, method="sendMessage"):
        return [p for m, p in self.calls if m == method]

    def texts(self, method="sendMessage"):
        return [p["text"] for p in self.sent(method)]


@pytest.fixture
def tg(monkeypatch):
    fake = FakeTelegram()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setattr(telegram, "telegram_call", fake)
    return fake
