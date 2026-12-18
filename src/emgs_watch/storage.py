"""Saved state: a small SQLite database of the watched applications and their
last-seen statuses, the key for its passport fingerprints, and the one-time
import of the JSON state file that earlier versions wrote.

No passport number is ever stored. Each application is saved under a keyed
fingerprint of passport + nationality; the key sits in its own file next to
the database, so a copy of the database alone can't be matched to passports.
"""

import json
import os
import sqlite3
import sys
from datetime import datetime

STATE_FORMAT = 2  # 2: saved statuses are summaries, not the whole page

# Each entry upgrades the database by one version (PRAGMA user_version). Add new
# ones at the end and never edit a released one: databases out in the wild run
# every step they haven't had yet, in order. Planned next steps (see
# docs/architecture.md): a subscriptions table (chat -> application) for R4 and
# /mine, /forget (R5), and an encrypted passport column for bot-added
# applications (R6).
MIGRATIONS = [
    """
    CREATE TABLE meta (
        name  TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE applications (
        key           TEXT PRIMARY KEY,  -- keyed fingerprint of passport + nationality
        nationality   TEXT,              -- two-letter code; NULL if only known from an import
        label         TEXT NOT NULL DEFAULT '',
        topic         TEXT NOT NULL DEFAULT '',  -- Telegram topic for its alerts, '' for the default
        source        TEXT NOT NULL DEFAULT 'env',  -- where it came from: 'env' = EMGS_APPLICATIONS
        active        INTEGER NOT NULL DEFAULT 1,   -- 0: no longer listed; its status is kept
        status        TEXT,              -- the last-seen summary (never the whole page)
        format        INTEGER,           -- STATE_FORMAT the status was saved in
        failures      INTEGER NOT NULL DEFAULT 0,  -- failed checks in a row
        failing_since TEXT,
        fail_alerted  INTEGER NOT NULL DEFAULT 0,
        checked_at    TEXT,
        changed_at    TEXT,
        created_at    TEXT NOT NULL
    );
    """,
]

# The saved-status fields, as the watcher reads and writes them.
STATUS_FIELDS = ("status", "format", "failures", "failing_since", "fail_alerted", "checked_at", "changed_at", "label")


def now():
    return datetime.now().isoformat(timespec="seconds")


class Store:
    """The database at `path`. On first use it's created (mode 600) and, if
    `import_from` names a JSON state file from an earlier version, that file's
    statuses and key are carried over and the file is renamed *.imported."""

    def __init__(self, path, import_from=None):
        self.path = path
        if not os.path.exists(path):
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))  # private from the start
        self.db = sqlite3.connect(path, timeout=30)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            self.migrate()
            if import_from and self.meta("json_import") is None:
                self.import_json(import_from)
        except BaseException:
            self.db.close()
            raise
        self._secret = None

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------ schema

    def migrate(self):
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise RuntimeError(
                f"{self.path} was written by a newer version of the watcher (database version "
                f"{version}); update the watcher, or restore a backup."
            )
        for n in range(version, len(MIGRATIONS)):
            # executescript commits first, so run each step as one explicit transaction.
            self.db.executescript(f"BEGIN; {MIGRATIONS[n]} PRAGMA user_version = {n + 1}; COMMIT;")

    def meta(self, name, default=None):
        row = self.db.execute("SELECT value FROM meta WHERE name = ?", (name,)).fetchone()
        return row[0] if row else default

    def set_meta(self, name, value):
        with self.db:
            if value is None:
                self.db.execute("DELETE FROM meta WHERE name = ?", (name,))
            else:
                self.db.execute("INSERT OR REPLACE INTO meta (name, value) VALUES (?, ?)", (name, value))

    # ------------------------------------------------------------ the fingerprint key

    @property
    def key_file(self):
        return self.path + ".key"

    @property
    def secret(self):
        if self._secret is None:
            self._secret = load_secret(self.key_file)
        return self._secret

    # ------------------------------------------------------------ applications

    def sync_applications(self, apps, keys):
        """Records the configured applications (EMGS_APPLICATIONS): each is added
        or updated, and any other one from that setting is marked inactive. An
        inactive one keeps its status, so listing it again sends no alert."""
        stamp = now()
        with self.db:
            for app in apps:
                self.db.execute(
                    """INSERT INTO applications (key, nationality, label, topic, source, active, created_at)
                       VALUES (?, ?, ?, ?, 'env', 1, ?)
                       ON CONFLICT (key) DO UPDATE SET nationality = excluded.nationality,
                           label = excluded.label, topic = excluded.topic, source = 'env', active = 1""",
                    (keys[app], app.nationality, app.label, app.topic, stamp),
                )
            listed = [keys[a] for a in apps]
            self.db.execute(
                f"UPDATE applications SET active = 0 WHERE source = 'env' "
                f"AND key NOT IN ({','.join('?' * len(listed))})",
                listed,
            )

    def applications(self, active_only=False):
        """Every saved application as a dict of its columns, by fingerprint."""
        sql = "SELECT * FROM applications" + (" WHERE active = 1" if active_only else "") + " ORDER BY created_at, key"
        return {row["key"]: dict(row) for row in self.db.execute(sql)}

    def entry(self, key):
        """An application's saved status, as the watcher uses it, or None if
        there's none yet. Fields that aren't set are left out."""
        row = self.db.execute("SELECT * FROM applications WHERE key = ?", (key,)).fetchone()
        if row is None:
            return None
        entry = {f: row[f] for f in STATUS_FIELDS if row[f] is not None}
        entry["failures"] = row["failures"]
        if not row["fail_alerted"]:
            entry.pop("fail_alerted", None)
        else:
            entry["fail_alerted"] = True
        return entry

    def save_entry(self, key, entry):
        """Saves an application's status (the entry() dict), creating its row if needed."""
        with self.db:
            self._write(key, entry)

    def _write(self, key, entry, active=1):
        values = {f: entry.get(f) for f in STATUS_FIELDS}
        values["failures"] = int(values["failures"] or 0)
        values["fail_alerted"] = 1 if values["fail_alerted"] else 0
        values["label"] = str(values["label"] or "")
        self.db.execute(
            "INSERT INTO applications (key, created_at, active) VALUES (?, ?, ?) ON CONFLICT (key) DO NOTHING",
            (key, now(), active),
        )
        sets = ", ".join(f"{f} = :{f}" for f in STATUS_FIELDS)
        self.db.execute(f"UPDATE applications SET {sets} WHERE key = :key", {**values, "key": key})

    def rename(self, old, new):
        """Moves a saved status to a new fingerprint (e.g. from the old plain-hash
        IDs), unless the new one already has a row."""
        with self.db:
            if not self.db.execute("SELECT 1 FROM applications WHERE key = ?", (new,)).fetchone():
                self.db.execute("UPDATE applications SET key = ? WHERE key = ?", (new, old))

    def pop_legacy(self):
        """The status saved by the single-passport version, if one was imported
        and not yet used: {"status": ..., "failures": ...} or None."""
        value = self.meta("legacy")
        if value is None:
            return None
        self.set_meta("legacy", None)
        return json.loads(value)

    # ------------------------------------------------------------ the JSON state file

    def import_json(self, state_file):
        """Carries over a JSON state file once. Its statuses keep their format
        marker, so the watcher's usual migration rules apply and nothing looks
        like a change. The file is then renamed *.imported (kept, not deleted)."""
        if not os.path.exists(self.key_file) and os.path.exists(state_file + ".key"):
            # Without the same key the fingerprints wouldn't match, and every
            # application would start over as a first check.
            with open(state_file + ".key", encoding="ascii") as f:
                write_private(self.key_file, f.read())
        state = load_state(state_file) if os.path.exists(state_file) else {"apps": {}}
        stamp = now()
        with self.db:
            for key, entry in state["apps"].items():
                if isinstance(entry, dict):
                    # Inactive until the watcher next sees it in EMGS_APPLICATIONS.
                    self._write(key, entry, active=0)
            if isinstance(state.get("legacy"), dict):
                self.db.execute(
                    "INSERT OR REPLACE INTO meta (name, value) VALUES ('legacy', ?)", (json.dumps(state["legacy"]),)
                )
            self.db.execute(
                "INSERT OR REPLACE INTO meta (name, value) VALUES ('json_import', ?)",
                (json.dumps({"at": stamp, "from": state_file, "applications": len(state["apps"])}),),
            )
        if os.path.exists(state_file):
            os.replace(state_file, state_file + ".imported")
            print(
                f"Imported {len(state['apps'])} saved status(es) from {state_file} into {self.path}; "
                f"the old file is kept as {state_file}.imported.",
                flush=True,
            )


def write_private(path, text):
    """Writes a file only its owner can read, replacing it atomically."""
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def load_secret(path):
    """The random key for fingerprints, in the file at `path`, created on first use."""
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
    write_private(path, secret.hex() + "\n")
    return secret


# ---------------------------------------------------------------- the old JSON file (read only, to import it)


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
    """Keeps a damaged state file for inspection and imports nothing from it.
    Each application's next check is then saved as its new starting point, with
    no change alert."""
    broken = f"{path}.broken-{datetime.now():%Y%m%d-%H%M%S}"
    os.replace(path, broken)
    print(
        f"The state file couldn't be read because {reason}. Moved it to {broken} "
        "and started fresh; current statuses will be saved without alerts.",
        file=sys.stderr,
        flush=True,
    )
    return {"apps": {}}
