import hashlib

import pytest

from emgs_watch.applications import Application, has_applications, load_applications
from emgs_watch.config import ConfigError


def test_load_applications(monkeypatch):
    monkeypatch.setenv("EMGS_APPLICATIONS", "Alice = a1234567:in, B7654321:NG#42\nCarol=C1112223:BD; a1234567:IN")
    apps = load_applications()
    assert apps == [
        Application("A1234567", "IN", "Alice"),
        Application("B7654321", "NG", "", "42"),
        Application("C1112223", "BD", "Carol"),
    ]  # the repeat of Alice's passport is dropped


def test_single_passport_settings(monkeypatch):
    assert not has_applications()
    monkeypatch.setenv("EMGS_PASSPORT", "A1234567")
    monkeypatch.setenv("EMGS_NATIONALITY", "IN")
    assert has_applications()
    assert load_applications() == [Application("A1234567", "IN")]


def test_bad_entry_never_echoes_the_passport(monkeypatch):
    monkeypatch.setenv("EMGS_APPLICATIONS", "A1234567:IN, Z98765432:INDIA")
    with pytest.raises(ConfigError) as e:
        load_applications()
    assert "Application #2" in str(e.value)
    assert "Z98765432" not in str(e.value)


def test_no_applications(monkeypatch):
    with pytest.raises(ConfigError, match="Set EMGS_APPLICATIONS"):
        load_applications()
    monkeypatch.setenv("EMGS_APPLICATIONS", " , ")
    with pytest.raises(ConfigError, match="no applications"):
        load_applications()


def test_names_show_only_the_end_of_the_passport():
    assert Application("A1234567", "IN", "Alice").name == "Alice (…4567)"
    assert Application("A1234567", "IN").name == "…4567 (IN)"
    assert Application("AB123", "IN").tail == "…23"  # fewer than half of a short number


def test_redact():
    app = Application("A1234567", "IN")
    assert app.redact("Travel Document Number : a1234567") == "Travel Document Number : …4567"


def test_keys_are_keyed_fingerprints():
    app = Application("A1234567", "IN")
    k1, k2 = app.key(b"s" * 32), app.key(b"t" * 32)
    assert len(k1) == 20 and k1 != k2
    assert "A1234567" not in k1
    assert app.old_key == hashlib.sha256(b"A1234567:IN").hexdigest()[:16]


def test_fingerprints_match_the_previous_versions():
    """Saved state is found by these values: if they change, every entry is lost."""
    app = Application("A1234567", "IN")
    assert app.key(bytes(range(32))) == "e44c473f6860d3fbe504"
    assert app.old_key == "2a2aea9154f93ab3"


def test_telegram_topic(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOPIC_ID", "7")
    assert Application("A1234567", "IN").telegram_topic == "7"
    assert Application("A1234567", "IN", topic="42").telegram_topic == "42"
