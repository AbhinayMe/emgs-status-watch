import json
import os
import sqlite3
import stat

import pytest

from emgs_watch import storage
from emgs_watch.applications import Application

ALICE = Application("A1234567", "IN", "Alice")


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "emgs.db")


def test_new_database_is_private_and_versioned(db):
    with storage.Store(db) as store:
        assert store.applications() == {}
    assert stat.S_IMODE(os.stat(db).st_mode) == 0o600
    con = sqlite3.connect(db)
    assert con.execute("PRAGMA user_version").fetchone()[0] == len(storage.MIGRATIONS)
    con.close()


def test_save_and_read_an_entry(db):
    with storage.Store(db) as store:
        assert store.entry("k") is None
        store.save_entry("k", {"status": "Status: Ü", "format": 2, "failures": 0, "label": "Alice"})
    with storage.Store(db) as store:  # survives reopening
        assert store.entry("k") == {"status": "Status: Ü", "format": 2, "failures": 0, "label": "Alice"}
        store.save_entry(
            "k", {"status": None, "failures": 3, "failing_since": "2026-01-01T00:00:00", "fail_alerted": True}
        )
        assert store.entry("k") == {
            "failures": 3,
            "failing_since": "2026-01-01T00:00:00",
            "fail_alerted": True,
            "label": "",
        }


def test_a_newer_database_is_refused(db):
    storage.Store(db).close()
    con = sqlite3.connect(db)
    con.execute("PRAGMA user_version = 99")
    con.close()
    with pytest.raises(RuntimeError, match="newer version"):
        storage.Store(db)


def test_sync_applications(db):
    bob = Application("B7654321", "NG", topic="42")
    with storage.Store(db) as store:
        keys = {a: a.key(store.secret) for a in (ALICE, bob)}
        store.sync_applications([ALICE, bob], keys)
        store.sync_applications([bob], keys)
        rows = store.applications()
        assert rows[keys[ALICE]]["active"] == 0 and rows[keys[bob]]["active"] == 1
        assert list(store.applications(active_only=True)) == [keys[bob]]
        assert (rows[keys[bob]]["nationality"], rows[keys[bob]]["topic"], rows[keys[bob]]["source"]) == (
            "NG",
            "42",
            "env",
        )


def test_json_state_and_its_key_are_imported(db, tmp_path, capsys):
    state = str(tmp_path / "state.json")
    secret = storage.load_secret(state + ".key")
    with open(state, "w") as f:
        json.dump({"apps": {"abc": {"status": "S", "format": 2, "failures": 1, "label": "Alice"}}}, f)
    with storage.Store(db, import_from=state) as store:
        assert store.secret == secret  # same key, so the fingerprints still match
        assert store.entry("abc") == {"status": "S", "format": 2, "failures": 1, "label": "Alice"}
        assert store.applications()["abc"]["active"] == 0  # until the watcher sees it configured
        assert json.loads(store.meta("json_import"))["applications"] == 1
    assert stat.S_IMODE(os.stat(db + ".key").st_mode) == 0o600
    assert os.path.exists(state + ".imported") and not os.path.exists(state)
    assert "Imported 1 saved status" in capsys.readouterr().out


def test_no_json_state_imports_nothing(db, tmp_path):
    with storage.Store(db, import_from=str(tmp_path / "missing.json")) as store:
        assert store.applications() == {}
        assert store.meta("json_import") is not None  # and won't look again


def test_damaged_json_state_is_set_aside(db, tmp_path, capsys):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    with storage.Store(db, import_from=str(path)) as store:
        assert store.applications() == {}
    assert not path.exists()
    assert len(list(tmp_path.glob("state.json.broken-*"))) == 1
    assert "started fresh" in capsys.readouterr().err


def test_json_reader_formats(tmp_path):
    path = tmp_path / "state.json"
    assert storage.load_state(str(path)) == {"apps": {}}
    path.write_text(json.dumps({"status": "old", "failures": 2}))
    assert storage.load_state(str(path)) == {"apps": {}, "legacy": {"status": "old", "failures": 2}}
    path.write_text('{"apps": []}')
    assert storage.load_state(str(path)) == {"apps": {}}


def test_secret_is_made_once_and_kept(tmp_path):
    path = str(tmp_path / "emgs.db.key")
    first = storage.load_secret(path)
    assert len(first) == 32
    assert storage.load_secret(path) == first
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    (tmp_path / "emgs.db.key").write_text("not hex")
    assert storage.load_secret(path) != first
