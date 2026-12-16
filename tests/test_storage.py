import json
import os
import stat

from emgs_watch import storage


def test_missing_state_file(tmp_path):
    assert storage.load_state(str(tmp_path / "state.json")) == {"apps": {}}


def test_save_and_load(tmp_path):
    path = str(tmp_path / "state.json")
    storage.save_state(path, {"apps": {"k": {"status": "Status: Ü"}}, "legacy": {"x": 1}})
    assert storage.load_state(path) == {"apps": {"k": {"status": "Status: Ü"}}}
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert not os.path.exists(path + ".tmp")


def test_damaged_state_file_is_set_aside(tmp_path, capsys):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    assert storage.load_state(str(path)) == {"apps": {}}
    assert not path.exists()
    assert len(list(tmp_path.glob("state.json.broken-*"))) == 1
    assert "started fresh" in capsys.readouterr().err

    path.write_text('{"apps": []}')
    assert storage.load_state(str(path)) == {"apps": {}}


def test_single_passport_state_is_kept_as_legacy(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"status": "old", "failures": 2}))
    assert storage.load_state(str(path)) == {"apps": {}, "legacy": {"status": "old", "failures": 2}}


def test_secret_is_made_once_and_kept(tmp_path):
    state = str(tmp_path / "state.json")
    first = storage.load_secret(state)
    assert len(first) == 32
    assert storage.load_secret(state) == first
    assert stat.S_IMODE(os.stat(state + ".key").st_mode) == 0o600
    (tmp_path / "state.json.key").write_text("not hex")
    assert storage.load_secret(state) != first
