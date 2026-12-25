"""The bot's polling loop: getUpdates, offsets, back-off and staying up."""

import threading
import time

import pytest

from emgs_watch import bot as botmod
from emgs_watch import telegram


class Polling:
    """A Bot API whose getUpdates answers come from a script: a list of updates,
    or an exception to raise. When the script runs out, the loop is stopped."""

    def __init__(self, *script):
        self.script = list(script)
        self.stop = threading.Event()
        self.calls = []

    def __call__(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method != "getUpdates":
            return {"message_id": 1}
        if not self.script:
            self.stop.set()
            return []
        answer = self.script.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def polls(self):
        return [p for m, p in self.calls if m == "getUpdates"]

    def sent(self):
        return [p["text"] for m, p in self.calls if m == "sendMessage"]


def message(update_id, text, age=0):
    msg = {
        "message_id": update_id,
        "date": int(time.time() - age),
        "chat": {"id": 5, "type": "private"},
        "from": {"id": 7},
        "text": text,
    }
    return {"update_id": update_id, "message": msg}


@pytest.fixture
def sleeps(monkeypatch):
    waited = []
    monkeypatch.setattr(botmod.time, "sleep", waited.append)
    return waited


def run(monkeypatch, api):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setattr(telegram, "telegram_call", api)
    botmod.run_bot(stop=api.stop)


def test_sets_the_command_menu_then_polls(monkeypatch, capsys):
    api = Polling()
    run(monkeypatch, api)
    method, params = api.calls[0]
    assert method == "setMyCommands"
    assert [c["command"] for c in params["commands"]] == ["track", "status", "country_code", "country_list", "help"]
    assert api.polls()[0] == {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
    assert "Bot: answering status lookups from anyone" in capsys.readouterr().out


def test_allowed_chats_are_announced(monkeypatch, capsys):
    monkeypatch.setenv("EMGS_BOT_CHATS", "5, 6")
    run(monkeypatch, Polling())
    assert "Bot: answering status lookups in 2 chat(s)" in capsys.readouterr().out


def test_the_offset_moves_past_every_update(monkeypatch):
    api = Polling([message(10, "/help"), message(11, "/help")], [message(12, "/help")])
    run(monkeypatch, api)
    assert [p.get("offset") for p in api.polls()] == [None, 12, 13]
    assert api.sent() == [botmod.BOT_HELP] * 3


def test_messages_sent_while_it_was_down_are_skipped(monkeypatch):
    api = Polling([message(10, "/help", age=botmod.BOT_STALE + 60), message(11, "/start")])
    run(monkeypatch, api)
    assert api.sent() == [botmod.BOT_HELP]  # only the recent one
    assert api.polls()[-1]["offset"] == 12  # the stale one isn't fetched again


def test_one_bad_message_never_stops_the_bot(monkeypatch, capsys):
    real_handle = botmod.Bot.handle

    def handle(self, msg):
        if msg["text"] == "boom":
            raise ValueError("unexpected")
        real_handle(self, msg)

    monkeypatch.setattr(botmod.Bot, "handle", handle)
    api = Polling([message(10, "boom"), message(11, "/help")])
    run(monkeypatch, api)
    assert api.sent() == [botmod.BOT_HELP]
    assert api.polls()[-1]["offset"] == 12
    assert "bot: couldn't answer a message: unexpected" in capsys.readouterr().err


def test_button_taps_are_answered(monkeypatch):
    tap = {"id": "q1", "data": "again:bad", "from": {"id": 7}, "message": {"chat": {"id": 5}, "message_id": 3}}
    api = Polling([{"update_id": 10, "callback_query": tap}])
    run(monkeypatch, api)
    [answer] = [p for m, p in api.calls if m == "answerCallbackQuery"]
    assert answer["callback_query_id"] == "q1"


def test_failed_polls_back_off_and_recover(monkeypatch, sleeps, capsys):
    down = RuntimeError("couldn't reach Telegram: timed out")
    api = Polling(down, down, down, [message(10, "/help")], down)
    run(monkeypatch, api)
    assert sleeps == [10, 20, 40, 10]  # doubles while failing, starts over after a success
    assert api.sent() == [botmod.BOT_HELP]
    assert "bot: couldn't get messages: couldn't reach Telegram: timed out" in capsys.readouterr().err


def test_back_off_stops_growing_at_five_minutes(monkeypatch, sleeps):
    api = Polling(*[RuntimeError("Conflict")] * 8)
    run(monkeypatch, api)
    assert sleeps == [10, 20, 40, 80, 160, 300, 300, 300]


def test_a_failed_command_menu_doesnt_stop_it(monkeypatch, capsys):
    api = Polling([message(10, "/help")])

    def menu_fails(method, params, timeout=30):
        if method == "setMyCommands":
            raise RuntimeError("Telegram said: Unauthorized")
        return api(method, params, timeout)

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setattr(telegram, "telegram_call", menu_fails)
    botmod.run_bot(stop=api.stop)
    assert api.sent() == [botmod.BOT_HELP]
    assert "couldn't set the bot's command menu" in capsys.readouterr().err


def test_run_bot_forever_restarts_after_a_crash(monkeypatch, sleeps, capsys):
    class Done(BaseException):
        pass

    runs = []

    def run_bot(watched=None, **kwargs):
        runs.append(1)
        if len(runs) == 1:
            raise RuntimeError("bad settings")
        raise Done

    monkeypatch.setattr(botmod, "run_bot", run_bot)
    with pytest.raises(Done):
        botmod.run_bot_forever()
    assert len(runs) == 2 and sleeps == [60]
    assert "bot stopped: RuntimeError: bad settings; restarting in a minute" in capsys.readouterr().err
