import pytest

from emgs_watch import alerts
from emgs_watch.config import ConfigError


def test_check_alert_settings(monkeypatch):
    alerts.check_alert_settings()
    monkeypatch.setenv("TELEGRAM_TOPIC_ID", "General")
    with pytest.raises(ConfigError, match="must be a number"):
        alerts.check_alert_settings()
    monkeypatch.setenv("TELEGRAM_TOPIC_ID", "42")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:x")
    with pytest.raises(ConfigError, match="TELEGRAM_CHAT_ID isn't"):
        alerts.check_alert_settings()


def test_notify_sends_html_to_the_topic(tg, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    alerts.notify("Title", "message", "42", html="<b>x</b>")
    [sent] = tg.sent()
    assert sent == {
        "chat_id": "-100",
        "text": "<b>x</b>",
        "disable_web_page_preview": True,
        "message_thread_id": 42,
        "parse_mode": "HTML",
    }
    assert "=== Title (" in capsys.readouterr().out


def test_notify_keeps_buttons_on_the_plain_fallback(tg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    tg.fail_html = True
    buttons = {"inline_keyboard": [[{"text": "x", "callback_data": "y"}]]}
    alerts.notify("Title", "message", html="<b>x", markup=buttons)
    assert [p["reply_markup"] for p in tg.sent()] == [buttons, buttons]


def test_notify_falls_back_to_plain_text(tg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    tg.fail_html = True
    alerts.notify("Title", "message", html="<b>x")
    assert tg.texts() == ["<b>x", "Title\n\nmessage"]


def test_a_failed_channel_never_stops_the_others(tg, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    monkeypatch.setenv("NTFY_TOPIC", "mine")
    pushed = []
    monkeypatch.setattr(alerts, "send_ntfy", lambda title, message: pushed.append(title))

    def broken(method, params, timeout=30):
        raise RuntimeError("Telegram said: Forbidden")

    monkeypatch.setattr(alerts.telegram, "telegram_call", broken)
    alerts.notify("Title", "message")
    assert pushed == ["Title"]
    assert "Telegram message failed" in capsys.readouterr().err


def test_notify_says_whether_any_channel_got_it(tg, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100")
    assert alerts.notify("Title", "message") is True
    monkeypatch.delenv("TELEGRAM_CHAT_ID")  # now Telegram fails
    assert alerts.notify("Title", "message") is False
    monkeypatch.setenv("NTFY_TOPIC", "mine")
    monkeypatch.setattr(alerts, "send_ntfy", lambda title, message: None)
    assert alerts.notify("Title", "message") is True
    monkeypatch.delenv("NTFY_TOPIC")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    assert alerts.notify("Title", "message") is True  # no channels: printing is all there is
