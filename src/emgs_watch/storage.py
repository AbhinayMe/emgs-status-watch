"""Saved state: a small SQLite database of the watched applications and their
last-seen statuses, who follows which application ("Notify me"), the key for
its passport fingerprints, and the one-time import of the JSON state file that
earlier versions wrote.

Each application is saved under a keyed fingerprint of passport + nationality;
the key sits in its own file next to the database, so a copy of the database
alone can't be matched to passports. Passports from EMGS_APPLICATIONS are never
stored. A passport someone asks the bot to watch is stored only encrypted
(passport_enc, see secrets_box.py), and deleted once nobody follows it.
"""

import json
import os
import sqlite3
import sys
from datetime import datetime

STATE_FORMAT = 2  # 2: saved statuses are summaries, not the whole page

# Each entry upgrades the database by one version (PRAGMA user_version). Add new
# ones at the end and never edit a released one: databases out in the wild run
# every step they haven't had yet, in order.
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
    # 2: "Notify me when this changes" (R4), /mine and /forget (R5), and the
    # encrypted passport of each application the bot watches for someone (R6).
    """
    ALTER TABLE applications ADD COLUMN passport_enc TEXT;  -- sealed passport; NULL for EMGS_APPLICATIONS ones
    CREATE TABLE subscriptions (
        chat_id    INTEGER NOT NULL,  -- the Telegram chat that gets the alerts (a private chat)
        app_key    TEXT NOT NULL REFERENCES applications (key) ON DELETE CASCADE,
        created_at TEXT NOT NULL,
        PRIMARY KEY (chat_id, app_key)
    );
    CREATE INDEX subscriptions_by_app ON subscriptions (app_key);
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
            others = f"source = 'env' AND key NOT IN ({','.join('?' * len(listed))})"
            # One that someone follows through the bot stays watched, as a bot one.
            self.db.execute(
                f"UPDATE applications SET source = 'bot' WHERE {others} AND passport_enc IS NOT NULL "
                "AND key IN (SELECT app_key FROM subscriptions)",
                listed,
            )
            self.db.execute(f"UPDATE applications SET active = 0 WHERE {others}", listed)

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

    # ------------------------------------------------------------ Notify me (subscriptions)

    def follow(self, chat_id, key, nationality, passport_enc):
        """Records that a chat wants alerts for an application, adding the
        application (source 'bot') if it isn't watched yet. Returns False if the
        chat already follows it."""
        stamp = now()
        with self.db:
            self.db.execute(
                """INSERT INTO applications (key, nationality, source, active, passport_enc, created_at)
                   VALUES (?, ?, 'bot', 1, ?, ?)
                   ON CONFLICT (key) DO UPDATE SET passport_enc = excluded.passport_enc,
                       nationality = excluded.nationality,
                       source = CASE WHEN source = 'env' AND active = 1 THEN 'env' ELSE 'bot' END,
                       active = 1""",
                (key, nationality, passport_enc, stamp),
            )
            cur = self.db.execute(
                "INSERT OR IGNORE INTO subscriptions (chat_id, app_key, created_at) VALUES (?, ?, ?)",
                (chat_id, key, stamp),
            )
            return cur.rowcount == 1

    def unfollow(self, chat_id, key=None):
        """Stops a chat's alerts for one application, or for all of them (key=None).
        Any bot application nobody follows any more is deleted, encrypted passport
        and all; an EMGS_APPLICATIONS one just loses its stored passport.
        Returns how many subscriptions ended."""
        with self.db:
            if key is None:
                cur = self.db.execute("DELETE FROM subscriptions WHERE chat_id = ?", (chat_id,))
            else:
                cur = self.db.execute("DELETE FROM subscriptions WHERE chat_id = ? AND app_key = ?", (chat_id, key))
            self._drop_unfollowed()
            return cur.rowcount

    def _drop_unfollowed(self):
        followed = "key IN (SELECT app_key FROM subscriptions)"
        self.db.execute(f"DELETE FROM applications WHERE source = 'bot' AND NOT {followed}")
        self.db.execute(
            f"UPDATE applications SET passport_enc = NULL WHERE passport_enc IS NOT NULL AND NOT {followed}"
        )

    def following(self, chat_id):
        """The applications a chat follows: dicts of their columns, oldest first."""
        rows = self.db.execute(
            """SELECT a.*, s.created_at AS followed_at FROM subscriptions s
               JOIN applications a ON a.key = s.app_key WHERE s.chat_id = ? ORDER BY s.rowid""",
            (chat_id,),
        )
        return [dict(r) for r in rows]

    def followers(self, key):
        """The chat IDs that follow an application."""
        rows = self.db.execute("SELECT chat_id FROM subscriptions WHERE app_key = ? ORDER BY rowid", (key,))
        return [r[0] for r in rows]

    def bot_applications(self):
        """The applications watched only because someone follows them: dicts with
        their encrypted passport, oldest first."""
        rows = self.db.execute(
            "SELECT * FROM applications WHERE source = 'bot' AND active = 1 AND passport_enc IS NOT NULL "
            "AND key IN (SELECT app_key FROM subscriptions) ORDER BY created_at, key"
        )
        return [dict(r) for r in rows]

    def count_followed(self):
        """How many applications are being watched for someone through the bot."""
        return self.db.execute("SELECT COUNT(DISTINCT app_key) FROM subscriptions").fetchone()[0]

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
