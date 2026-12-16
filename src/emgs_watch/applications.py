"""The applications to watch, from EMGS_APPLICATIONS."""

import hashlib
import hmac
import re
from dataclasses import dataclass

from .config import ConfigError, env


@dataclass(frozen=True)
class Application:
    passport: str
    nationality: str
    label: str = ""
    topic: str = ""

    def key(self, secret):
        """The application's ID in the state file: a keyed fingerprint. Passport
        numbers are short enough to guess from a plain hash, so the fingerprint
        uses a random secret kept in a separate file."""
        msg = f"{self.passport}:{self.nationality}".encode()
        return hmac.new(secret, msg, hashlib.sha256).hexdigest()[:20]

    @property
    def old_key(self):
        """The plain-hash ID earlier versions used; only read, to carry state over."""
        return hashlib.sha256(f"{self.passport}:{self.nationality}".encode()).hexdigest()[:16]

    @property
    def tail(self):
        """The end of the passport number shown in alerts: 4 characters at most,
        and always fewer than half of a short number."""
        n = min(4, len(self.passport) // 2)
        return f"…{self.passport[-n:]}"

    @property
    def name(self):
        return f"{self.label} ({self.tail})" if self.label else f"{self.tail} ({self.nationality})"

    def redact(self, text):
        """Masks this passport number wherever the page repeats it."""
        return re.sub(re.escape(self.passport), self.tail, text, flags=re.I)

    @property
    def telegram_topic(self):
        return self.topic or env("TELEGRAM_TOPIC_ID")


ENTRY = re.compile(
    r"^(?:(?P<label>[^=:#]+?)\s*=\s*)?(?P<pp>[A-Za-z0-9]{5,16})\s*:\s*"
    r"(?P<nat>[A-Za-z]{2})\s*(?:#\s*(?P<topic>\d+))?$"
)


def has_applications():
    return bool(env("EMGS_APPLICATIONS") or env("EMGS_PASSPORT"))


def load_applications():
    raw = env("EMGS_APPLICATIONS")
    if not raw:
        pp = env("EMGS_PASSPORT")
        nat = env("EMGS_NATIONALITY")
        if not (pp and nat):
            raise ConfigError(
                "Set EMGS_APPLICATIONS (or EMGS_PASSPORT and EMGS_NATIONALITY) first; see .env.example or the README."
            )
        raw = f"{pp}:{nat}"
    apps, seen = [], set()  # seen: passport+nationality pairs, to drop repeats
    for n, entry in enumerate((e.strip() for e in re.split(r"[,;\n]", raw)), 1):
        if not entry:
            continue
        m = ENTRY.match(entry)
        if not m:
            # Don't echo the entry: it holds a passport number.
            raise ConfigError(
                f"Application #{n} isn't in the form [label=]PASSPORT:NATIONALITY[#topic] "
                "(passport: 5 to 16 letters and digits)."
            )
        app = Application(m["pp"].upper(), m["nat"].upper(), (m["label"] or "").strip(), m["topic"] or "")
        if (app.passport, app.nationality) not in seen:
            seen.add((app.passport, app.nationality))
            apps.append(app)
    if not apps:
        raise ConfigError("EMGS_APPLICATIONS has no applications in it.")
    return apps
