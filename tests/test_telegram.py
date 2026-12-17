"""The Telegram connection, against a local stand-in for the Bot API."""

import socket

import pytest

from emgs_watch import alerts, telegram

TOKEN = "123456:SECRET-token"


@pytest.fixture
def api(local_server, monkeypatch):
    monkeypatch.setattr(telegram, "TELEGRAM_API", local_server.url)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "-100123")
    return local_server


def test_a_call_posts_json_to_the_method(api):
    assert telegram.telegram_call("sendMessage", {"chat_id": 1, "text": "hi"}) == {"message_id": 1}
    method, path, headers, _ = api.requests[0]
    assert (method, path) == ("POST", f"/bot{TOKEN}/sendMessage")
    assert headers["Content-Type"] == "application/json"
    assert api.json() == {"chat_id": 1, "text": "hi"}


@pytest.mark.parametrize(
    "status, body, error",
    [
        (
            400,
            {"ok": False, "description": "Bad Request: chat not found"},
            "Telegram said: Bad Request: chat not found",
        ),
        (401, {"ok": False, "description": "Unauthorized"}, "Telegram said: Unauthorized"),
        (200, {"ok": False}, "Telegram said: unknown error"),
        (502, b"<html>Bad Gateway</html>", "Telegram answered HTTP 502"),
    ],
)
def test_errors_say_what_happened_without_the_token(api, status, body, error):
    api.reply = (status, body)
    with pytest.raises(RuntimeError) as e:
        telegram.telegram_call("sendMessage", {})
    assert str(e.value) == error
    assert TOKEN not in str(e.value) and e.value.__cause__ is None


def test_unreachable_telegram(api, monkeypatch):
    with socket.socket() as s:  # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{s.getsockname()[1]}"
    api.url = closed  # let the guard allow it
    monkeypatch.setattr(telegram, "TELEGRAM_API", closed)
    with pytest.raises(RuntimeError) as e:
        telegram.telegram_call("getMe", {})
    assert str(e.value).startswith("couldn't reach Telegram:")
    assert TOKEN not in str(e.value)


def test_no_token():
    with pytest.raises(RuntimeError, match="TELEGRAM_BOT_TOKEN isn't set"):
        telegram.telegram_call("getMe", {})


def test_send_telegram(api):
    telegram.send_telegram("x" * 5000, topic="42", html=True)
    sent = api.json()
    assert sent["chat_id"] == "-100123" and sent["message_thread_id"] == 42
    assert sent["parse_mode"] == "HTML" and len(sent["text"]) == 4000
    assert sent["disable_web_page_preview"] is True


def test_send_telegram_falls_back_to_plain_text(api):
    def refuse_html(request):
        if b'"parse_mode"' in request[3]:
            return 400, {"ok": False, "description": "Bad Request: can't parse entities"}
        return 200, {"ok": True, "result": {}}

    api.reply = refuse_html
    buttons = {"inline_keyboard": [[{"text": "🔄 Check again", "callback_data": "wagain:abc"}]]}
    telegram.send_telegram("<b>x", html=True, fallback="plain words", markup=buttons)
    assert len(api.requests) == 2
    assert api.json()["text"] == "plain words" and "parse_mode" not in api.json()
    assert api.json()["reply_markup"] == buttons  # the buttons survive the fallback


def test_other_errors_are_not_retried_as_plain_text(api):
    api.reply = (400, {"ok": False, "description": "Bad Request: chat not found"})
    with pytest.raises(RuntimeError, match="chat not found"):
        telegram.send_telegram("<b>x</b>", html=True, fallback="plain")
    assert len(api.requests) == 1


def test_send_telegram_needs_a_chat(api, monkeypatch):
    monkeypatch.delenv("TELEGRAM_CHAT_ID")
    with pytest.raises(RuntimeError, match="TELEGRAM_CHAT_ID isn't set"):
        telegram.send_telegram("hi")
    assert api.requests == []


def test_ntfy(local_server, monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", "my alerts")
    monkeypatch.setenv("NTFY_SERVER", local_server.url + "/")
    monkeypatch.setenv("NTFY_TOKEN", "tk_secret")
    alerts.send_ntfy("EMGS visa update: Alice (…4567)", "What changed: …")
    _, path, headers, body = local_server.requests[0]
    assert path == "/my%20alerts?title=EMGS+visa+update%3A+Alice+%28%E2%80%A64567%29"
    assert headers["Authorization"] == "Bearer tk_secret"
    assert body.decode() == "What changed: …"


def test_telegram_ids(monkeypatch, capsys):
    updates = [
        {"message": {"chat": {"id": 5, "type": "private", "first_name": "Ann", "last_name": "Lee"}}},
        {
            "message": {
                "chat": {"id": -100, "type": "supergroup", "title": "Family"},
                "message_thread_id": 42,
                "is_topic_message": True,
                "reply_to_message": {"forum_topic_created": {"name": "Visa"}},
            }
        },
        {"channel_post": {"chat": {"id": -200, "type": "channel", "title": "News"}}},
        {"edited_message": {}},
    ]
    monkeypatch.setattr(telegram, "telegram_call", lambda method, params: updates)
    telegram.show_telegram_ids()
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["TELEGRAM_CHAT_ID", "topic", "ID", "chat"]
    assert out[1].split() == ["5", "(none)", "private:", "Ann", "Lee"]
    assert out[2].split() == ["-100", "42", "supergroup:", "Family", "/", "topic:", "Visa"]
    assert out[3].split() == ["-200", "(none)", "channel:", "News"]


def test_telegram_ids_with_nothing_seen(monkeypatch, capsys):
    monkeypatch.setattr(telegram, "telegram_call", lambda method, params: [])
    telegram.show_telegram_ids()
    assert capsys.readouterr().out.startswith("Your bot hasn't seen any messages yet.")
