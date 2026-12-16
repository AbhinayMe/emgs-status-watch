"""The state file: last-seen statuses, and the key for its passport fingerprints."""

import json
import os
import sys
from datetime import datetime

STATE_FORMAT = 2  # 2: saved statuses are summaries, not the whole page


def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        return {"apps": {}}
    except ValueError as e:  # empty, cut short or not JSON
        return set_aside(path, f"it isn't valid JSON ({e})")
    if not isinstance(state, dict) or not isinstance(state.get("apps", {}), dict):
        return set_aside(path, "it isn't in the expected format")
    if "apps" not in state:  # file from the single-passport version
        state = {"apps": {}, "legacy": state}
    return state


def set_aside(path, reason):
    """Keeps a damaged state file for inspection and starts fresh. Each
    application's next check is then saved as its new starting point, with no
    change alert."""
    broken = f"{path}.broken-{datetime.now():%Y%m%d-%H%M%S}"
    os.replace(path, broken)
    print(
        f"The state file couldn't be read because {reason}. Moved it to {broken} "
        "and started fresh; current statuses will be saved without alerts.",
        file=sys.stderr,
        flush=True,
    )
    return {"apps": {}}


def load_secret(state_file):
    """The random key for state-file fingerprints, created on first use. It sits in
    its own file, so a copy of the state file alone can't be matched to passports."""
    path = state_file + ".key"
    try:
        with open(path, encoding="ascii") as f:
            secret = bytes.fromhex(f.read().strip())
        if len(secret) >= 16:
            return secret
    except FileNotFoundError:
        pass
    except ValueError:
        print(f"{path} was unreadable; making a new one.", file=sys.stderr, flush=True)
    secret = os.urandom(32)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(secret.hex() + "\n")
    os.replace(tmp, path)
    return secret


def save_state(path, state):
    state.pop("legacy", None)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)
