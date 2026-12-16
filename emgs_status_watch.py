#!/usr/bin/env python3
"""Check EMGS student visa applications and report only when a status changes.

Settings come from environment variables, so nothing personal is in this file.

Applications to check (pick one way):
  EMGS_APPLICATIONS   One or more, separated by commas or new lines:
                        [label=]PASSPORT:NATIONALITY[#telegram-topic-id]
                      e.g.  Alice=A1234567:IN, Bob=B7654321:IN#42
                      The label and topic are optional. NATIONALITY is the
                      site's two-letter code (see --list-nationalities).
  EMGS_PASSPORT +     The single-application form of the above.
  EMGS_NATIONALITY

Where alerts go (any or all; with none, changes are only printed):
  TELEGRAM_BOT_TOKEN  Your Telegram bot's token, from @BotFather
  TELEGRAM_CHAT_ID    Chat to send to: your own chat with the bot, or a group
  TELEGRAM_TOPIC_ID   Optional default topic in a group with topics enabled;
                      a #topic on an application overrides it for that one
                      (run with --telegram-ids to find chat and topic IDs)
  NTFY_TOPIC          Push to the ntfy phone app
  NTFY_SERVER         ntfy server (default: https://ntfy.sh)
  NTFY_TOKEN          Access token, for a protected ntfy server

Startup message:
  EMGS_STARTUP_MESSAGE    In --loop mode, post each application's current status
                          when the watcher starts (deploy, redeploy, restart).
                          true (default) or false, for change alerts only.

Lookup bot (/track asks for a passport number and country, /status takes both
in one line; the bot replies with the status):
  EMGS_BOT            true to run the bot alongside the watcher in --loop mode
                      (default false). With no applications set, only the bot runs.
  EMGS_BOT_CHATS      Optional: the chat IDs the bot answers, comma-separated.
                      Empty: it answers anyone who messages it.

How often:
  EMGS_CHECK_INTERVAL     Time between checks in --loop mode, e.g. 15m, 30m, 1h,
                          6h, 1d (a plain number means minutes). Default: 1h.
                          Minimum: 10m, to go easy on the EMGS site.
  EMGS_FAIL_ALERT_AFTER   Warn once when a passport's checks have kept failing
                          this long, e.g. 3h, 12h. Default: 6h. 0 = never warn.

Other:
  EMGS_STATE_FILE     Where last-seen statuses are kept
                      (default: ~/.emgs_status_state.json). A random key for
                      its passport fingerprints is kept next to it, in .key.

Usage:
  python3 emgs_status_watch.py                 check once (use with cron)
  python3 emgs_status_watch.py --loop          keep running, check every EMGS_CHECK_INTERVAL
  python3 emgs_status_watch.py --show          print each current status
  python3 emgs_status_watch.py --show --history  print every update and comment
  python3 emgs_status_watch.py --telegram-ids  list chats and topics your bot has seen
  python3 emgs_status_watch.py --test-notify   send a test alert to every channel
  python3 emgs_status_watch.py --bot           only run the lookup bot
  Add --env-file .env to any of these to read settings from a .env file.

Each check submits the public "Track My Application" form, which includes
ticking the box that agrees to the tracker's terms and privacy policy.
An application's first check saves its status without alerting. After that,
an alert goes out only when it changes. Only the status, percentage,
explanation, open issues and latest update are kept from the result page;
names and document/application numbers are dropped. Alerts name each
application by its label and the end of the passport number (4 characters at
most). Errors, such as the site being down, are never
counted as a change; if checks keep failing, one warning is sent.
"""

import argparse
import hashlib
import hmac
import http.cookiejar
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
import html as htmllib
from html.parser import HTMLParser

FORM_URL = "https://visa.educationmalaysia.gov.my/emgs/application/searchForm/"
POST_URL = "https://visa.educationmalaysia.gov.my/emgs/application/searchPost/"
USER_AGENT = "Mozilla/5.0 (compatible; emgs-status-watch/1.0)"
TIMEOUT = 60
DEFAULT_INTERVAL = "1h"
MIN_INTERVAL = 10 * 60   # seconds; shorter only adds load on the EMGS site
DEFAULT_FAIL_ALERT = "6h"
STATE_FORMAT = 2         # 2: saved statuses are summaries, not the whole page
PAUSE = 5             # seconds between applications, to go easy on the site
TELEGRAM_API = "https://api.telegram.org"


class ConfigError(Exception):
    """A settings mistake that retrying won't fix."""


def env(name, default=""):
    """A setting, trimmed. Surrounding quotes are dropped, so values copied from a
    quoted .env file work even where they're passed on literally (docker --env-file)."""
    value = os.environ.get(name, "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1].strip()
    return value or default


def load_env_file(path):
    """Reads KEY=VALUE lines into the environment, like Docker Compose does.
    Settings already in the environment win."""
    try:
        f = open(path, encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"Couldn't read {path}: {e.strerror}") from None
    with f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].lstrip()
            key, sep, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not sep or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise ConfigError(f"{path} line {n} isn't KEY=VALUE.")
            if value[:1] in ("'", '"') and value[0] in value[1:]:
                value = value[1:value.index(value[0], 1)]
            else:
                value = re.split(r"\s+#", value, maxsplit=1)[0].strip()  # "value  # comment"
            os.environ.setdefault(key, value)


# ---------------------------------------------------------------- durations

UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value, setting):
    """'30m', '1.5h', '1d', or a plain number of minutes -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", value.lower())
    if not m:
        raise ConfigError(f"{setting}={value!r} isn't a duration like 30m, 1h or 1d.")
    return float(m[1]) * UNITS[m[2] or "m"]


def describe(seconds):
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size and seconds % size == 0:
            n = int(seconds // size)
            return f"{n} {unit}{'s' if n != 1 else ''}"
    return f"{seconds / 60:g} minutes"


def check_interval():
    seconds = parse_duration(env("EMGS_CHECK_INTERVAL") or DEFAULT_INTERVAL,
                             "EMGS_CHECK_INTERVAL")
    if seconds < MIN_INTERVAL:
        raise ConfigError(f"EMGS_CHECK_INTERVAL must be at least {describe(MIN_INTERVAL)}, "
                          "to go easy on the EMGS site.")
    return seconds


def fail_alert_after():
    value = env("EMGS_FAIL_ALERT_AFTER") or DEFAULT_FAIL_ALERT
    return parse_duration(value, "EMGS_FAIL_ALERT_AFTER")


# ---------------------------------------------------------------- applications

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


ENTRY = re.compile(r"^(?:(?P<label>[^=:#]+?)\s*=\s*)?(?P<pp>[A-Za-z0-9]{5,16})\s*:\s*"
                   r"(?P<nat>[A-Za-z]{2})\s*(?:#\s*(?P<topic>\d+))?$")


def has_applications():
    return bool(env("EMGS_APPLICATIONS") or env("EMGS_PASSPORT"))


def load_applications():
    raw = env("EMGS_APPLICATIONS")
    if not raw:
        pp = env("EMGS_PASSPORT")
        nat = env("EMGS_NATIONALITY")
        if not (pp and nat):
            raise ConfigError("Set EMGS_APPLICATIONS (or EMGS_PASSPORT and EMGS_NATIONALITY) first; "
                              "see the top of this file.")
        raw = f"{pp}:{nat}"
    apps, seen = [], set()  # seen: passport+nationality pairs, to drop repeats
    for n, entry in enumerate((e.strip() for e in re.split(r"[,;\n]", raw)), 1):
        if not entry:
            continue
        m = ENTRY.match(entry)
        if not m:
            # Don't echo the entry: it holds a passport number.
            raise ConfigError(f"Application #{n} isn't in the form [label=]PASSPORT:NATIONALITY[#topic] "
                              "(passport: 5 to 16 letters and digits).")
        app = Application(m["pp"].upper(), m["nat"].upper(), (m["label"] or "").strip(), m["topic"] or "")
        if (app.passport, app.nationality) not in seen:
            seen.add((app.passport, app.nationality))
            apps.append(app)
    if not apps:
        raise ConfigError("EMGS_APPLICATIONS has no applications in it.")
    return apps


# ---------------------------------------------------------------- the EMGS site

class ResultText(HTMLParser):
    """Collects the visible text of the page's main column, skipping the search form."""

    SKIP = {"form", "script", "style", "noscript"}
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input",
            "link", "meta", "source", "track", "wbr"}
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "br", "td", "th", "dt", "dd"}

    # HTML lets many end tags be left out (</p>, </li>, </option>...), so only
    # tags that always get closed are counted: <div> for the main column, and
    # the skipped element's own tag while inside it.

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.divs = 0         # open <div>s inside div.col-main, itself included
        self.skip_tag = None  # the skipped element we're inside, if any
        self.skip_n = 0       # how deep in skip_tag (it's 1 unless nested)
        self.found = False
        self.done = False     # col-main has closed; ignore the rest of the page
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if self.done:
            return
        if not self.divs:
            classes = (dict(attrs).get("class") or "").split()
            if tag == "div" and "col-main" in classes:
                self.divs = 1
                self.found = True
            return
        if tag == "div":
            self.divs += 1
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_n += 1
            return
        if tag in self.SKIP:
            self.skip_tag, self.skip_n = tag, 1
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_startendtag(self, tag, attrs):
        # <div/> isn't a real empty element in HTML, so treat it as an opening tag;
        # <br/> and the like just break the line.
        if tag == "div":
            self.handle_starttag(tag, attrs)
        elif self.divs and not self.skip_tag and tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if not self.divs or self.done:
            return
        if tag == "div":
            self.divs -= 1
            if not self.divs:
                self.done = True
                return
        if self.skip_tag:
            if tag == self.skip_tag:
                self.skip_n -= 1
                if not self.skip_n:
                    self.skip_tag = None
            return
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self.divs and not self.skip_tag and not self.done:
            self.parts.append(data)

    def text(self):
        lines = (re.sub(r"\s+", " ", line).strip() for line in "".join(self.parts).split("\n"))
        lines = [l for l in lines if l and l != "Check Application Status"]
        return "\n".join(lines)


def http_opener():
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.addheaders = [("User-Agent", USER_AGENT)]
    return opener


def fetch(opener, url, data=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    with opener.open(url, body, timeout=TIMEOUT) as resp:
        charset = resp.headers.get_content_charset() or "utf-8"
        return resp.read().decode(charset, errors="replace")


def get_form_page(opener):
    page = fetch(opener, FORM_URL)
    m = re.search(r'name="form_key"[^>]*value="([^"]+)"', page)
    if not m:
        raise RuntimeError("Couldn't find the form's security key; the page layout may have changed.")
    return page, m.group(1)


def nationalities(page):
    m = re.search(r'<select name="nationality".*?</select>', page, re.S)
    if not m:
        return {}
    return {code: name.strip() for code, name in
            re.findall(r'<option[^>]*value="([A-Z]{2})"[^>]*>\s*([^<]+)', m.group(0))}


DATE = re.compile(r"\d{1,2}/\d{1,2}/\d{4}$")
NO_RECORD = "No record found."


def after(lines, label):
    """Index of the line after the first line equal to label, or None."""
    try:
        return lines.index(label) + 1
    except ValueError:
        return None


def summarize(text):
    """Turns the result page's text into the few lines worth watching: the status
    and percentage, the site's explanation, open issues and the latest update.
    Everything else on the page (the applicant's name, document and application
    numbers, the fixed help text) is left out, so it's never shown, sent or saved.

    Raises RuntimeError if the page isn't a result, e.g. a maintenance or
    session-expired page, so that it counts as a failed check, not a change."""
    lines = text.split("\n")
    if NO_RECORD in lines:
        return NO_RECORD

    i = after(lines, "Application Status :")
    if i is None or i >= len(lines) or lines[i].endswith(":"):
        raise RuntimeError("The page didn't show an application status (the site may be down "
                           "or its layout may have changed).")
    status = lines[i]
    out = []

    # The percentage, and the site's explanation of it.
    percent, explanation = "", []
    j = after(lines, "What does the percentage mean?")
    if j is not None and j < len(lines) and re.fullmatch(r"\d{1,3}%", lines[j]):
        percent = lines[j]
        for line in lines[j + 1:]:
            if line == "Color Info:" or line.startswith("Application "):
                break
            explanation.append(line)
    out.append(f"Status: {status}" + (f" ({percent})" if percent else ""))
    if explanation:
        out.append(" ".join(explanation))

    # Open issues for the institution: "1." / name / (status / comment / date)...
    # The newest status/comment/date comes first.
    j = after(lines, "Updated At")
    while j is not None and j + 4 < len(lines) and re.fullmatch(r"\d+\.", lines[j]):
        name, state, k = lines[j + 1], lines[j + 2], j + 3
        comment = []
        while k < len(lines) and not DATE.fullmatch(lines[k]):
            comment.append(lines[k])
            k += 1
        if k >= len(lines):
            break
        out.append(f"Issue: {name}: {state} (updated {lines[k]})")
        if comment:
            out.append(" ".join(comment))
        # skip this issue's older entries, up to the next "2." or the end of the table
        k += 1
        while k < len(lines) and not re.fullmatch(r"\d+\.", lines[k]) \
                and not lines[k].startswith("Application "):
            k += 1
        j = k

    # The latest progress update: Date / Status / Remark header, newest row first.
    j = after(lines, "Remark")
    if j is not None and j + 1 < len(lines) and DATE.fullmatch(lines[j]):
        out.append(f"Latest update: {lines[j]}: {lines[j + 1]}")
    return "\n".join(out)


TABLE_HEADS = {"No.", "Date", "Status", "Remark", "Comment", "Updated At"}


def history_parts(text):
    """The application's full trail from the result page's text: the status line,
    every entry of each open issue and every row of the progress table, newest first
    as the site lists them. Like summarize(), it leaves out the applicant's name and
    document numbers, and raises RuntimeError if the page isn't a result.

    Returns None for no record, else {"status": "Status: ...", "issues": [(name,
    [(date, state, comment)])], "progress": [(date, status, remark)]}."""
    lines = text.split("\n")
    if NO_RECORD in lines:
        return None
    parts = {"status": summarize(text).split("\n")[0], "issues": [], "progress": []}

    # Open issues: "1." / name / then (status / comment... / date) per entry.
    j = after(lines, "Updated At")
    while j is not None and j + 4 < len(lines) and re.fullmatch(r"\d+\.", lines[j]):
        name, k, entries = lines[j + 1], j + 2, []
        while k + 1 < len(lines) and not re.fullmatch(r"\d+\.", lines[k]) \
                and not lines[k].startswith("Application ") and lines[k] not in TABLE_HEADS:
            state, k, comment = lines[k], k + 1, []
            while k < len(lines) and not DATE.fullmatch(lines[k]):
                comment.append(lines[k])
                k += 1
            if k >= len(lines):
                break
            entries.append((lines[k], state, " ".join(comment)))
            k += 1
        parts["issues"].append((name, entries))
        j = k

    # Progress table: Date / Status / Remark header, then date / status / remark rows.
    # A remark may be empty, or run over a few lines.
    j = after(lines, "Remark")
    while j is not None and j + 1 < len(lines) and DATE.fullmatch(lines[j]):
        date, status, k, remark = lines[j], lines[j + 1], j + 2, []
        while k < len(lines) and not DATE.fullmatch(lines[k]) and len(remark) < 3 \
                and not lines[k].startswith("Application ") and lines[k] not in TABLE_HEADS:
            remark.append(lines[k])
            k += 1
        parts["progress"].append((date, status, " ".join(remark)))
        j = k
    return parts


def history(text):
    """history_parts() as plain text, for --show --history."""
    p = history_parts(text)
    if p is None:
        return NO_RECORD
    out = [p["status"]]
    for name, entries in p["issues"]:
        out.append(f"\nIssue: {name}")
        out += [f" • {d}: {st}" + (f"\n   {c}" if c else "") for d, st, c in entries]
    out.append("\nProgress history:" if p["progress"] else "\nNo progress history is shown yet.")
    out += [f" • {d}: {st}" + (f"\n   {r}" if r else "") for d, st, r in p["progress"]]
    return "\n".join(out)


# ---------------------------------------------------------------- Telegram layout

def escape(text):
    """Text made safe for Telegram HTML."""
    return htmllib.escape(text, quote=False)


def progress_bar(percent, cells=10):
    filled = max(0, min(cells, int(int(percent) * cells / 100 + 0.5)))
    return "▰" * filled + "▱" * (cells - filled)


def parse_summary(summary):
    """Splits summarize()'s lines back into parts, for laying them out."""
    parts = {"status": "", "percent": "", "explanation": "", "issues": [], "latest": None}
    lines = summary.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        nxt = lines[i + 1] if i + 1 < len(lines) else None
        follows = nxt is not None and not re.match(r"(Status|Issue|Latest update): ", nxt)
        if m := re.fullmatch(r"Status: (.*?)(?: \((\d{1,3})%\))?", line):
            parts["status"], parts["percent"] = m[1], m[2] or ""
            if follows:
                parts["explanation"], i = nxt, i + 1
        elif m := re.fullmatch(r"Issue: (.*): (.*?) \(updated (.*)\)", line):
            parts["issues"].append({"name": m[1], "state": m[2], "date": m[3],
                                    "comment": nxt if follows else ""})
            i += 1 if follows else 0
        elif m := re.fullmatch(r"Latest update: ([\d/]+): (.*)", line):
            parts["latest"] = (m[1], m[2])
        i += 1
    return parts


def numbered_lines(text):
    """Puts each "1) ... 2) ..." point of a long comment on its own line."""
    return re.sub(r"\s+(?=\d{1,2}\)\s)", "\n", text.strip())


def status_icon(parts):
    if any(x["state"].lower() == "open" for x in parts["issues"]):
        return "⚠️"
    if parts["percent"] == "100":
        return "✅"
    return "⏳"


def render_html(summary, heading, footer=""):
    """The Telegram version of a summary: the status in bold with a progress bar,
    open issues set apart, long comments folded, and the latest update only when
    it says something the status doesn't. Telegram HTML; every value is escaped."""
    out = [heading]
    if summary == NO_RECORD:
        return "\n".join(out + ["", "EMGS has no record for this passport."])
    p = parse_summary(summary)
    if not p["status"]:  # not a layout we know: show it as it is
        return "\n".join(out + ["", escape(summary)] + (["", footer] if footer else []))
    out += ["", f"{status_icon(p)} <b>{escape(p['status'])}</b>"]
    if p["percent"]:
        out.append(f"{progress_bar(p['percent'])}  {p['percent']}%")
    if p["explanation"]:
        out += ["", f"<i>{escape(p['explanation'])}</i>"]
    for issue in p["issues"]:
        out += ["", f"📌 <b>{escape(issue['name'])}</b>: {escape(issue['state'])}",
                f"Updated {escape(issue['date'])}"]
        if issue["comment"]:
            comment = escape(numbered_lines(issue["comment"]))
            fold = " expandable" if len(issue["comment"]) > 220 else ""
            out.append(f"<blockquote{fold}>{comment}</blockquote>")
    if p["latest"]:
        date, text = p["latest"]
        if text.strip().lower() == p["status"].strip().lower():
            out += ["", f"🗓 Last updated {escape(date)}"]
        else:
            out += ["", f"🗓 Last update, {escape(date)}: {escape(text)}"]
    if footer:
        out += ["", footer]
    return "\n".join(out)


def what_changed(before, after):
    """What differs between two summaries, as (status changed?, lines in plain
    text, the same lines in Telegram HTML), so an alert can say why it was sent:
    e.g. only an issue's date moved, with the same comment."""
    plain, html = [], []

    def add(text, markup=None):
        plain.append(text)
        html.append(markup if markup is not None else escape(text))

    if NO_RECORD in (before, after):
        add("EMGS now has no record for this passport." if after == NO_RECORD
            else "EMGS now has a record for this passport.")
        return True, plain, html
    b, a = parse_summary(before), parse_summary(after)
    show = lambda p: p["status"] + (f" ({p['percent']}%)" if p["percent"] else "")
    status_changed = (b["status"], b["percent"]) != (a["status"], a["percent"])
    if status_changed:
        add(f"Status: {show(b)} → {show(a)}",
            f"Status: <s>{escape(show(b))}</s> → <b>{escape(show(a))}</b>")
    elif b["explanation"] != a["explanation"]:
        add("EMGS's explanation of the status changed.")
    old = {i["name"]: i for i in b["issues"]}
    new = {i["name"]: i for i in a["issues"]}
    for name, i in new.items():
        was = old.get(name)
        if not was:
            add(f"New issue: {name} ({i['state']})")
            continue
        if was["state"] != i["state"]:
            add(f"{name}: {was['state']} → {i['state']}")
        if was["comment"] != i["comment"]:
            add(f"{name}: new comment (updated {i['date']})")
        elif was["date"] != i["date"]:
            add(f"{name}: updated {was['date']} → {i['date']}, with the same comment")
    for name in old.keys() - new.keys():
        add(f"Issue no longer listed: {name}")
    if b["latest"] != a["latest"] and a["latest"]:
        add(f"New progress update, {a['latest'][0]}: {a['latest'][1]}")
    if not plain:  # something else in the summary moved
        add("Some details on the EMGS page changed.")
    return status_changed, plain, html


def app_heading(app, icon=""):
    who = escape(app.label) if app.label else "Passport"
    lead = f"{icon} " if icon else ""
    return f"{lead}<b>{who}</b> · <code>{escape(app.tail)}</code> {flag(app.nationality)}"


HISTORY_MESSAGES = 3  # the most messages one History tap sends


def history_html(p, heading, limit=3800, most=HISTORY_MESSAGES):
    """history_parts() as Telegram HTML, in the same style as render_html(): issue
    entries with their comments quoted, then the progress table. Returns a list of
    messages: Telegram allows 4,096 characters a message and a cut one can't be
    read, so a long history goes on in the next message, between whole entries.
    Past `most` messages, the oldest entries are left out and counted."""
    status = re.sub(r"^Status: ", "", p["status"])
    sections = []
    for name, entries in p["issues"]:
        rows = []
        for date, state, comment in entries:
            row = f"• {escape(date)}: {escape(state)}"
            if comment:
                fold = " expandable" if len(comment) > 220 else ""
                row += f"\n<blockquote{fold}>{escape(numbered_lines(comment))}</blockquote>"
            rows.append(row)
        sections.append((f"📌 <b>{escape(name)}</b>", rows))
    sections.append(("🗓 <b>Progress history</b>" if p["progress"] else
                     "🗓 No progress history is shown yet.",
                     [f"• {escape(d)}: {escape(st)}" + (f"\n   <i>{escape(r)}</i>" if r else "")
                      for d, st, r in p["progress"]]))

    messages, text = [], "\n".join([heading, "", f"<b>{escape(status)}</b>"])
    left = sum(len(rows) for _, rows in sections)
    room = 200  # kept free for the closing note
    for title, rows in sections:
        text += "\n\n" + title
        for row in rows:
            if len(text) + len(row) + room > limit:
                if len(messages) + 1 >= most:
                    messages.append(text + f"\n\n<i>…and {left} older entr{'y' if left == 1 else 'ies'} "
                                    "not shown here. See the full history on the EMGS site:</i>\n"
                                    + FORM_URL)
                    return messages
                messages.append(text + "\n<i>(continued below)</i>")
                text = f"{heading}\n\n{title} <i>(continued)</i>"
            text += "\n" + row
            left -= 1
    messages.append(text)
    return messages


# One EMGS lookup at a time, so the watcher and the bot never hit the site at once.
SITE_LOCK = threading.Lock()


def check_status(app, raw=False, full=False):
    """The summary of the result page; with full, its whole history();
    with raw, all its text."""
    with SITE_LOCK:
        return _check_status(app, raw, full)


def _check_status(app, raw=False, full=False):
    opener = http_opener()
    page, form_key = get_form_page(opener)  # also sets the session cookie
    codes = nationalities(page)
    if codes and app.nationality not in codes:
        raise ConfigError(f"{app.name}: nationality {app.nationality!r} isn't one of the site's codes. "
                          "Run with --list-nationalities.")
    result = fetch(opener, POST_URL, {
        "form_key": form_key,
        "type": "visa",
        "travel_doc_no": app.passport,
        "nationality": app.nationality,
        "agreement": "1",
    })
    parser = ResultText()
    parser.feed(result)
    text = app.redact(parser.text())
    if not parser.found or not text:
        raise RuntimeError("The result page had no readable status; the page layout may have changed.")
    if raw:
        return text
    return history(text) if full else summarize(text)


# ---------------------------------------------------------------- alerts

def telegram_enabled():
    return bool(env("TELEGRAM_BOT_TOKEN"))


def ntfy_enabled():
    return bool(env("NTFY_TOPIC"))


def check_alert_settings():
    """Catches alert-setting mistakes at startup, not when the first alert fails."""
    topic = env("TELEGRAM_TOPIC_ID")
    if topic and not topic.isdigit():
        raise ConfigError(f"TELEGRAM_TOPIC_ID must be a number (the topic's ID, not its name); "
                          f"got {topic!r}. Run with --telegram-ids to find it.")
    if telegram_enabled() and not env("TELEGRAM_CHAT_ID"):
        raise ConfigError("TELEGRAM_BOT_TOKEN is set but TELEGRAM_CHAT_ID isn't. "
                          "Run with --telegram-ids to find it.")


def telegram_call(method, params, timeout=30):
    """Calls the Bot API. Errors never include the URL, which holds the token."""
    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN isn't set")
    req = urllib.request.Request(
        f"{TELEGRAM_API}/bot{token}/{method}",
        data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            reply = json.load(resp)
    except urllib.error.HTTPError as e:
        try:
            reply = json.load(e)
        except Exception:
            raise RuntimeError(f"Telegram answered HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"couldn't reach Telegram: {e.reason}") from None
    if not reply.get("ok"):
        raise RuntimeError(f"Telegram said: {reply.get('description', 'unknown error')}")
    return reply["result"]


def send_telegram(text, topic="", html=False, fallback=None):
    """Sends a message; with html=True, text is Telegram HTML. If Telegram can't
    read the HTML, fallback (plain text) is sent instead, so no alert is lost."""
    chat_id = env("TELEGRAM_CHAT_ID")
    if not chat_id:
        raise RuntimeError("TELEGRAM_CHAT_ID isn't set (run with --telegram-ids)")
    params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
    if topic:
        params["message_thread_id"] = int(topic)
    if html:
        params["parse_mode"] = "HTML"
    try:
        telegram_call("sendMessage", params)
    except RuntimeError as e:
        if not (html and fallback and "parse" in str(e).lower()):
            raise
        print(f"(Telegram couldn't read the formatted message, sent it plain: {e})", file=sys.stderr)
        params.pop("parse_mode")
        params["text"] = fallback[:4000]
        telegram_call("sendMessage", params)


def plain_text(html_text):
    """Telegram HTML back to plain text: tags dropped, entities read."""
    return htmllib.unescape(re.sub(r"<[^>]+>", "", html_text))


def telegram_call_html(method, params):
    """telegram_call() for a message that may be Telegram HTML. If Telegram can't
    read the HTML, the same words are sent as plain text, so a reply never goes
    missing."""
    try:
        return telegram_call(method, params)
    except RuntimeError as e:
        if params.get("parse_mode") != "HTML" or "parse" not in str(e).lower():
            raise
        print(f"(Telegram couldn't read the formatted message, sent it plain: {e})", file=sys.stderr)
        plain = dict(params, text=plain_text(params["text"]))
        plain.pop("parse_mode")
        return telegram_call(method, plain)


def send_ntfy(title, message):
    topic = env("NTFY_TOPIC")
    server = env("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    headers = {}
    token = env("NTFY_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # The title goes in the URL: HTTP headers can't carry the "…" in names.
    url = f"{server}/{urllib.parse.quote(topic)}?{urllib.parse.urlencode({'title': title})}"
    req = urllib.request.Request(url, data=message.encode(), headers=headers)
    urllib.request.urlopen(req, timeout=30).close()


def notify(title, message, topic="", html=None):
    """Prints the alert and sends it to every configured channel; a failed channel never stops checks.
    html: a formatted Telegram version of the alert; the other channels get title and message."""
    print(f"\n=== {title} ({datetime.now():%Y-%m-%d %H:%M}) ===\n{message}\n", flush=True)
    try:
        if platform.system() == "Darwin":
            script = f"display notification {json.dumps(message[:200])} with title {json.dumps(title)}"
            subprocess.run(["osascript", "-e", script], check=False, timeout=15)
        elif platform.system() == "Linux" and os.environ.get("DISPLAY") and shutil.which("notify-send"):
            subprocess.run(["notify-send", title, message[:500]], check=False, timeout=15)
    except Exception as e:
        print(f"(desktop notification failed: {e})", file=sys.stderr)
    if telegram_enabled():
        try:
            plain = f"{title}\n\n{message}"
            if html:
                send_telegram(html, topic, html=True, fallback=plain)
            else:
                send_telegram(plain, topic)
        except Exception as e:
            print(f"(Telegram message failed: {e})", file=sys.stderr)
    if ntfy_enabled():
        try:
            send_ntfy(title, message)
        except Exception as e:
            print(f"(ntfy push failed: {e})", file=sys.stderr)


def show_telegram_ids():
    updates = telegram_call("getUpdates", {"allowed_updates": ["message", "channel_post"]})
    seen = {}
    for u in updates:
        msg = u.get("message") or u.get("channel_post") or {}
        chat = msg.get("chat") or {}
        if not chat:
            continue
        name = chat.get("title") or " ".join(
            x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username", "")
        topic = msg.get("message_thread_id") if msg.get("is_topic_message") else None
        topic_name = ((msg.get("reply_to_message") or {}).get("forum_topic_created") or {}).get("name") \
            or (msg.get("forum_topic_created") or {}).get("name") or ""
        seen[(chat["id"], topic)] = (chat.get("type", ""), name, topic_name)
    if not seen:
        print("Your bot hasn't seen any messages yet. Send it a message (or post in the group\n"
              "topic you want alerts in, with the bot added to the group), then run this again.\n"
              "In a group, the bot only sees normal messages if it's an admin or privacy mode\n"
              "is off; a message that starts with /start always works.")
        return
    print("TELEGRAM_CHAT_ID      topic ID            chat")
    for (chat_id, topic), (kind, name, topic_name) in seen.items():
        t = str(topic) if topic else "(none)"
        label = f"{kind}: {name}" + (f" / topic: {topic_name}" if topic_name else "")
        print(f"{chat_id:<21} {t:<19} {label}")


# ---------------------------------------------------------------- state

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
    application's next check is then saved quietly as its new starting point."""
    broken = f"{path}.broken-{datetime.now():%Y%m%d-%H%M%S}"
    os.replace(path, broken)
    print(f"The state file couldn't be read because {reason}. Moved it to {broken} "
          "and started fresh; current statuses will be saved without alerts.",
          file=sys.stderr, flush=True)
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


# ---------------------------------------------------------------- the lookup bot

BOT_COOLDOWN = 30        # seconds a chat waits between lookups, to go easy on the site
BOT_STALE = 10 * 60      # messages older than this (sent while it was down) are skipped
BOT_CONVERSATION = 10 * 60  # a /track conversation left this long is forgotten
BOT_COUNTRIES = ("IN", "NG", "BD", "PK", "ID", "CN")  # the buttons /track offers
BOT_HELP = (
    "I look up EMGS visa application statuses.\n\n"
    "/track: I'll ask for the passport number, then the country.\n"
    "/status A1234567 IN: the same in one line (the country can also be its name, "
    "e.g. India). In a private chat you can leave out /status.\n"
    "/cancel: stop a /track you've started.\n\n"
    "Each result has a Check again button, and a History button for every update "
    "and comment EMGS shows. Passport numbers aren't saved or logged.")
LOOKUP = re.compile(r"^(?P<pp>[A-Za-z0-9]{5,16})\s*[:\s,]\s*(?P<nat>[A-Za-z][A-Za-z .'()-]*)$")


def bot_enabled():
    value = env("EMGS_BOT", "false").lower()
    if value not in ("true", "false"):
        raise ConfigError(f"EMGS_BOT must be true or false; got {value!r}.")
    return value == "true"


def bot_allowed_chats():
    """Chat IDs the bot answers; an empty set means anyone."""
    raw = env("EMGS_BOT_CHATS")
    chats = set()
    for part in re.split(r"[,\s]+", raw):
        if not part:
            continue
        if not re.fullmatch(r"-?\d+", part):
            raise ConfigError(f"EMGS_BOT_CHATS must be chat IDs (numbers) separated by commas; "
                              f"got {part!r}. Run with --telegram-ids to find them.")
        chats.add(int(part))
    return chats


class Countries:
    """The site's nationality codes and names, fetched when first needed and
    refreshed daily, so people can type "India" as well as "IN"."""

    def __init__(self):
        self.codes, self.fetched = {}, 0.0

    def resolve(self, text):
        """A two-letter code for what was typed, or None if it matches nothing."""
        if time.monotonic() - self.fetched > 86400 or not self.codes:
            with SITE_LOCK:
                page, _ = get_form_page(http_opener())
            self.codes, self.fetched = nationalities(page), time.monotonic()
        text = re.sub(r"\s+", " ", text).strip()
        if text.upper() in self.codes:
            return text.upper()
        by_name = {name.lower(): code for code, name in self.codes.items()}
        if text.lower() in by_name:
            return by_name[text.lower()]
        starts = [code for name, code in by_name.items() if name.startswith(text.lower())]
        return starts[0] if len(starts) == 1 else None

    def names(self):
        """Code -> the site's name for it (fetched if needed)."""
        if not self.codes:
            self.resolve("IN")
        return self.codes


def bot_lookup(app):
    """Looks up one application and returns the reply, as Telegram HTML."""
    try:
        summary = check_status(app)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: lookup failed: {e}", file=sys.stderr, flush=True)
        return "I couldn't get the status from the EMGS site just now. Please try again in a few minutes."
    if summary == NO_RECORD:
        return (f"EMGS has no record for passport {escape(app.tail)} ({app.nationality}). Check the "
                "number and the country; a new application can take a few days to show up.")
    return render_html(summary, app_heading(app))


def resolve_country(countries, text):
    """(code, None) or (None, the reply explaining what went wrong)."""
    try:
        code = countries.resolve(text)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't load the country list: {e}",
              file=sys.stderr, flush=True)
        return None, "I couldn't reach the EMGS site just now. Please try again in a few minutes."
    if not code:
        return None, (f"I don't know the country {escape(repr(text.strip()))}. Use its two-letter code "
                      "(e.g. IN for India, NG for Nigeria) or its full name as EMGS spells it.")
    return code, None


def bot_answer(text, countries):
    """The reply to a one-line lookup (the words after /status, or a private message):
    (text as Telegram HTML, the application looked up or None)."""
    m = LOOKUP.match(text.strip())
    if not m:
        return ("I need a passport number and a country, e.g.\n/status A1234567 IN\n\n"
                "Or send /track and I'll ask for them one at a time."), None
    code, problem = resolve_country(countries, m["nat"])
    if problem:
        return problem, None
    app = Application(m["pp"].upper(), code)
    return bot_lookup(app), app


def flag(code):
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)


def again_button(app):
    """The buttons under a result: Check again, and History. The passport rides in
    the buttons' data, which Telegram keeps with the message; nothing is stored by
    the bot."""
    ref = f"{app.passport}:{app.nationality}"
    return {"inline_keyboard": [[{"text": "🔄 Check again", "callback_data": f"again:{ref}"},
                                 {"text": "📜 History", "callback_data": f"hist:{ref}"}]]}


def bot_history(app):
    """Looks up one application's full history: a list of messages, Telegram HTML."""
    try:
        with SITE_LOCK:
            text = _check_status(app, raw=True)
        parts = history_parts(text)
    except Exception as e:
        print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: history lookup failed: {e}",
              file=sys.stderr, flush=True)
        return ["I couldn't get the history from the EMGS site just now. Please try again in a few minutes."]
    if parts is None:
        return [f"EMGS has no record for passport {escape(app.tail)} ({app.nationality})."]
    messages = history_html(parts, app_heading(app, "📜"))
    messages[-1] += f"\n\n<i>As of {datetime.now():%d/%m/%Y %H:%M}</i>"
    return messages


class Bot:
    """Answers lookups: /status in one line, or /track step by step."""

    def __init__(self, allowed=frozenset()):
        self.allowed = allowed
        self.countries = Countries()
        self.last_lookup = {}   # chat ID -> when it last looked something up
        self.chats = {}         # (chat ID, user ID) -> a /track conversation in progress

    # --- sending

    def send(self, chat_id, text, reply_to=None, topic=None, markup=None, html=False):
        params = {"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True}
        if html:
            params["parse_mode"] = "HTML"
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if topic:
            params["message_thread_id"] = topic
        if markup:
            params["reply_markup"] = markup
        return telegram_call_html("sendMessage", params)

    def reply(self, msg, text, markup=None, html=False):
        topic = msg.get("message_thread_id") if msg.get("is_topic_message") else None
        return self.send(msg["chat"]["id"], text, msg["message_id"], topic, markup, html)

    def ask(self, msg, text, placeholder, html=False):
        """A question whose answer box opens by itself; in a group, only for the asker."""
        return self.reply(msg, text, {"force_reply": True, "selective": True,
                                      "input_field_placeholder": placeholder}, html)

    # --- rules

    def cooldown(self, chat_id):
        """Seconds this chat must still wait before its next lookup (0: go ahead)."""
        wait = BOT_COOLDOWN - (time.monotonic() - self.last_lookup.get(chat_id, -BOT_COOLDOWN))
        return int(wait) + 1 if wait > 0 else 0

    def conversation(self, chat_id, user_id):
        conv = self.chats.get((chat_id, user_id))
        if conv and time.monotonic() - conv["at"] > BOT_CONVERSATION:
            del self.chats[(chat_id, user_id)]
            return None
        return conv

    # --- messages

    def handle(self, msg):
        """Answers one incoming message, if it's for the bot."""
        chat = msg.get("chat") or {}
        sender = msg.get("from") or {}
        text = (msg.get("text") or "").strip()
        if not chat or not text or sender.get("is_bot"):
            return
        private = chat.get("type") == "private"
        command, _, rest = text.partition(" ") if text.startswith("/") else ("", "", text)
        command = command.split("@")[0].lower()
        conv = self.conversation(chat["id"], sender.get("id"))
        # In a group, plain text counts only as an answer to the bot's question.
        answering = conv and not command and (private or (
            (msg.get("reply_to_message") or {}).get("from") or {}).get("is_bot"))
        if not answering and (command not in ("", "/start", "/help", "/status", "/track", "/cancel")
                              or (not command and not private)):
            return
        if self.allowed and chat["id"] not in self.allowed:
            self.reply(msg, "Sorry, this bot only answers in the chats it's set up for.")
            return
        key = (chat["id"], sender.get("id"))
        if command == "/cancel":
            self.chats.pop(key, None)
            self.reply(msg, "OK, stopped. Send /track to start again.")
        elif command in ("/start", "/help") or (command == "/status" and not rest.strip()):
            self.reply(msg, BOT_HELP)
        elif command == "/track":
            self.chats[key] = {"step": "passport", "at": time.monotonic()}
            self.ask(msg, "What's the passport number?", "e.g. A1234567")
        elif answering:
            self.answer(msg, key, conv, text)
        else:  # /status PASSPORT COUNTRY, or the same in a private chat without /status
            if not LOOKUP.match(rest.strip()):
                self.reply(msg, bot_answer(rest, self.countries)[0], html=True)  # explains the format
                return
            if self.wait_reply(msg, chat["id"]):
                return
            text, app = bot_answer(rest, self.countries)
            self.reply(msg, text, again_button(app) if app else None, html=True)

    def wait_reply(self, msg, chat_id):
        """Replies and returns True if the chat must wait; otherwise starts its wait."""
        wait = self.cooldown(chat_id)
        if wait:
            self.reply(msg, f"One lookup at a time, please: try again in {wait} seconds.")
            return True
        self.last_lookup[chat_id] = time.monotonic()
        return False

    def answer(self, msg, key, conv, text):
        """The next step of /track: the passport number, then a typed country."""
        conv["at"] = time.monotonic()
        if conv["step"] == "passport":
            passport = re.sub(r"[\s-]", "", text).upper()
            if not re.fullmatch(r"[A-Z0-9]{5,16}", passport):
                self.ask(msg, "That doesn't look like a passport number (5 to 16 letters and "
                         "digits). What's the passport number? Or /cancel.", "e.g. A1234567")
                return
            conv.update(step="country", passport=passport)
            self.reply(msg, "Which country issued it? Tap one, or tap Other to type it.",
                       self.country_buttons())
            return
        code, problem = resolve_country(self.countries, text)
        if problem:
            self.ask(msg, problem + "\n\nWhich country? Or /cancel.", "e.g. India or IN", html=True)
            return
        self.finish(msg, key, conv, code)

    def finish(self, msg, key, conv, code):
        """Looks up the passport and country collected by /track."""
        if self.wait_reply(msg, key[0]):
            return  # the conversation stays, so they can answer again after the wait
        del self.chats[key]
        app = Application(conv["passport"], code)
        self.reply(msg, bot_lookup(app), again_button(app), html=True)

    def country_buttons(self):
        try:
            names = self.countries.names()
        except Exception:
            names = {}
        buttons = [{"text": f"{flag(c)} {names.get(c, c).title()}", "callback_data": f"cc:{c}"}
                   for c in BOT_COUNTRIES]
        rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
        rows.append([{"text": "Other: type it", "callback_data": "cc:other"}])
        return {"inline_keyboard": rows}

    # --- button taps

    def tap(self, query):
        """Handles a button tap: a country for /track, or Check again. Telegram wants
        a tap acknowledged within seconds, so that comes first and the lookup after."""
        data, sender = query.get("data") or "", query.get("from") or {}
        msg = query.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        note, work = "", None
        if chat_id is None or (self.allowed and chat_id not in self.allowed):
            note = "This button isn't available here."
        elif data.startswith("cc:"):
            note, work = self.tap_country(msg, (chat_id, sender.get("id")), data[3:])
        elif data.startswith("again:"):
            note, work = self.tap_again(msg, chat_id, data)
        elif data.startswith("hist:"):
            note, work = self.tap_history(msg, chat_id, data)
        try:
            telegram_call("answerCallbackQuery", {"callback_query_id": query["id"], "text": note})
        except RuntimeError as e:  # e.g. a tap from before a restart: still do the work
            print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't acknowledge a button tap: {e}",
                  file=sys.stderr, flush=True)
        if work:
            work()

    def tap_country(self, msg, key, code):
        """(the note shown on the tap, the work to do after it, or None)."""
        conv = self.conversation(*key)
        if not conv or conv["step"] != "country":
            return "This question has expired, or it's someone else's. Send /track to start.", None
        conv["at"] = time.monotonic()
        if code == "other":
            conv["step"] = "country-typed"

            def other():
                self.edit(msg, "Which country issued it?")
                self.ask(msg, "Type the country's name or two-letter code.", "e.g. India or IN")
            return "", other
        if code not in BOT_COUNTRIES:
            return "Unknown country.", None
        wait = self.cooldown(key[0])
        if wait:  # keep the buttons, so they can tap again after the wait
            return f"One lookup at a time, please: try again in {wait} seconds.", None

        def look_up():
            self.edit(msg, f"Country: {flag(code)} {code}")
            self.finish(msg, key, conv, code)
        return "Checking…", look_up

    def tapped_app(self, chat_id, data):
        """(the application a button names, or None, and the note if it can't go ahead)."""
        _, passport, code = (data.split(":") + ["", ""])[:3]
        if not (re.fullmatch(r"[A-Z0-9]{5,16}", passport) and re.fullmatch(r"[A-Z]{2}", code)):
            return None, "This button no longer works. Send /track to look it up again."
        wait = self.cooldown(chat_id)
        if wait:
            return None, f"One lookup at a time, please: try again in {wait} seconds."
        self.last_lookup[chat_id] = time.monotonic()
        return Application(passport, code), ""

    def tap_again(self, msg, chat_id, data):
        """(the note shown on the tap, the work to do after it, or None)."""
        app, problem = self.tapped_app(chat_id, data)
        if not app:
            return problem, None

        def look_up():
            # Update the result in place, with the time, so it's clear it was rechecked.
            self.edit(msg, f"{bot_lookup(app)}\n\n<i>Checked again {datetime.now():%d/%m/%Y %H:%M}</i>",
                      again_button(app), html=True)
        return "Checking…", look_up

    def tap_history(self, msg, chat_id, data):
        """Posts the full history as a reply to the result, which stays as it is."""
        app, problem = self.tapped_app(chat_id, data)
        if not app:
            return problem, None
        def post():
            for text in bot_history(app):  # a long history comes as a few messages, in order
                self.reply(msg, text, html=True)
        return "Getting the history…", post

    def edit(self, msg, text, markup=None, html=False):
        params = {"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                  "text": text[:4000], "disable_web_page_preview": True}
        if html:
            params["parse_mode"] = "HTML"
        if markup:
            params["reply_markup"] = markup
        try:
            telegram_call_html("editMessageText", params)
        except RuntimeError as e:
            if "not modified" not in str(e):
                raise


def run_bot():
    """Answers lookups sent to the bot, forever. Runs on its own thread in --loop
    mode (with EMGS_BOT=true), or on its own with --bot."""
    bot = Bot(bot_allowed_chats())
    offset, failures = None, 0
    try:
        telegram_call("setMyCommands", {"commands": [
            {"command": "track", "description": "Check a status, step by step"},
            {"command": "status", "description": "Check a status: /status PASSPORT COUNTRY"},
            {"command": "help", "description": "How to use this bot"}]})
    except Exception as e:
        print(f"(couldn't set the bot's command menu: {e})", file=sys.stderr, flush=True)
    print("Bot: answering status lookups"
          + (f" in {len(bot.allowed)} chat(s)" if bot.allowed else " from anyone"), flush=True)
    while True:
        try:
            params = {"timeout": 50, "allowed_updates": ["message", "callback_query"]}
            if offset is not None:
                params["offset"] = offset
            updates = telegram_call("getUpdates", params, timeout=60)
            failures = 0
        except Exception as e:
            failures += 1
            # Another copy polling (e.g. --telegram-ids) or a network blip: back off and retry.
            print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't get messages: {e}",
                  file=sys.stderr, flush=True)
            time.sleep(min(300, 5 * 2 ** min(failures, 6)))
            continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "callback_query" in u:
                    bot.tap(u["callback_query"])
                    continue
                msg = u.get("message") or {}
                if time.time() - msg.get("date", 0) > BOT_STALE:
                    continue
                bot.handle(msg)
            except Exception as e:  # never let one message stop the bot
                print(f"[{datetime.now():%Y-%m-%d %H:%M}] bot: couldn't answer a message: {e}",
                      file=sys.stderr, flush=True)


def run_bot_forever():
    while True:
        try:
            run_bot()
        except Exception as e:
            print(f"bot stopped: {type(e).__name__}: {e}; restarting in a minute",
                  file=sys.stderr, flush=True)
            time.sleep(60)


def start_bot_thread():
    threading.Thread(target=run_bot_forever, name="bot", daemon=True).start()


# ---------------------------------------------------------------- main logic

def startup_message_enabled():
    value = env("EMGS_STARTUP_MESSAGE", "true").lower()
    if value not in ("true", "false"):
        raise ConfigError(f"EMGS_STARTUP_MESSAGE must be true or false; got {value!r}.")
    return value == "true"


def run_round(apps, state_file, announce=None, every=None):
    """Checks every application once. Returns True if every check worked.

    announce: applications whose current status should be posted even if it
    hasn't changed (the startup message); each is removed once posted, so one
    that fails now is posted after its next successful check. An application's
    very first check is always posted too, unless startup messages are off.
    every: the check interval, mentioned in those messages."""
    announce = set() if announce is None else announce
    state = load_state(state_file)
    secret = load_secret(state_file)
    keys = {app: app.key(secret) for app in apps}
    legacy = state.get("legacy")
    if legacy and len(apps) == 1 and keys[apps[0]] not in state["apps"]:
        state["apps"][keys[apps[0]]] = {"status": legacy.get("status"),
                                        "failures": legacy.get("failures", 0)}
    for app in apps:  # carry over entries saved under the old plain-hash IDs
        if app.old_key in state["apps"] and keys[app] not in state["apps"]:
            state["apps"][keys[app]] = state["apps"].pop(app.old_key)
    limit = fail_alert_after()
    newly_failing, all_ok = [], True

    for i, app in enumerate(apps):
        if i:
            time.sleep(PAUSE)
        now = datetime.now()
        entry = state["apps"].setdefault(keys[app], {"status": None, "failures": 0})
        entry["label"] = app.label  # makes the state file readable; never the passport
        try:
            text = check_status(app)
        except ConfigError:
            raise
        except Exception as e:
            all_ok = False
            entry["failures"] = int(entry.get("failures", 0)) + 1
            entry.setdefault("failing_since", now.isoformat(timespec="seconds"))
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: check failed "
                  f"({entry['failures']} in a row): {e}", file=sys.stderr, flush=True)
            since = datetime.fromisoformat(entry["failing_since"])
            if limit and not entry.get("fail_alerted") and (now - since).total_seconds() >= limit:
                entry["fail_alerted"] = True
                newly_failing.append((app, e, since))
            save_state(state_file, state)
            continue

        previous = entry.get("status")
        migrated = previous is not None and entry.get("format") != STATE_FORMAT
        if migrated:
            # Saved by an older version, which kept the whole page. Comparing
            # would look like a change, so save the new summary quietly instead.
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: updated the saved status to the "
                  "new format (no alert):\n" + text, flush=True)
            previous = text
        entry.pop("failing_since", None)
        entry.pop("fail_alerted", None)
        entry.update(status=text, format=STATE_FORMAT, failures=0,
                     checked_at=now.isoformat(timespec="seconds"))
        changed = previous is not None and previous != text
        if previous is None:
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: first check, saved the current status:\n{text}",
                  flush=True)
        elif changed:
            entry["changed_at"] = now.isoformat(timespec="seconds")
            # Say what moved: often it's only an issue's date, with the status the same.
            moved, lines, marked = what_changed(previous, text)
            kind = "Status changed" if moved else "Update"
            notify(f"EMGS visa {'status changed' if moved else 'update'}: {app.name}",
                   f"What changed:\n" + "\n".join(f"• {l}" for l in lines) + f"\n\nNow:\n{text}",
                   app.telegram_topic,
                   html=render_html(text, f"🔔 <b>{kind}</b>\n" + app_heading(app) + "\n\n"
                                    + "<b>What changed</b>\n" + "\n".join(f"• {l}" for l in marked)))
        elif not migrated:
            print(f"[{now:%Y-%m-%d %H:%M}] {app.name}: no change", flush=True)
        if not changed and startup_message_enabled() and (app in announce or previous is None):
            pace = f", checking every {describe(every)}" if every else ""
            often = f"Checking every {describe(every)}".replace("every 1 ", "every ") if every \
                else "Watching for changes"
            notify(f"EMGS current status: {app.name}",
                   f"{text}\n\nWatching for changes{pace}. "
                   "You'll get a message here when anything changes.", app.telegram_topic,
                   html=render_html(text, app_heading(app),
                                    f"<i>{often}. You'll hear here when anything changes.</i>"))
        announce.discard(app)
        save_state(state_file, state)  # save as we go, so a crash loses nothing

    if newly_failing:
        lines = "\n".join(f"• {app.name}: failing since {since:%Y-%m-%d %H:%M}: {err}"
                          for app, err, since in newly_failing)
        notify("EMGS watcher: checks are failing",
               f"Checks have kept failing for {describe(limit)} or more:\n{lines}\n\n"
               "You'll get no more warnings until they work again.",
               env("TELEGRAM_TOPIC_ID"))
    return all_ok


def main():
    ap = argparse.ArgumentParser(description="Alert when an EMGS visa application status changes.")
    ap.add_argument("--loop", action="store_true",
                    help="keep running, checking every EMGS_CHECK_INTERVAL (default 1h)")
    ap.add_argument("--show", action="store_true", help="print each current status and exit")
    ap.add_argument("--raw", action="store_true",
                    help="with --show: print all the page's text (passport masked, names "
                         "included), to check what the summary is made from")
    ap.add_argument("--history", action="store_true",
                    help="with --show: print each application's full history (every "
                         "progress update and issue comment) instead of the summary")
    ap.add_argument("--list-nationalities", action="store_true",
                    help="print the site's nationality codes and exit")
    ap.add_argument("--telegram-ids", action="store_true",
                    help="list the chat and topic IDs your Telegram bot has seen, and exit")
    ap.add_argument("--test-notify", action="store_true",
                    help="send a test alert to every configured channel, and exit")
    ap.add_argument("--bot", action="store_true",
                    help="only run the Telegram lookup bot (no watching); "
                         "--loop with EMGS_BOT=true runs both")
    ap.add_argument("--env-file", metavar="PATH",
                    help="read settings from a .env file (quoted or not); "
                         "settings already in the environment win")
    args = ap.parse_args()

    if args.env_file:
        try:
            load_env_file(args.env_file)
        except ConfigError as e:
            print(e, file=sys.stderr)
            return 2

    if args.list_nationalities:
        page, _ = get_form_page(http_opener())
        for code, name in sorted(nationalities(page).items(), key=lambda kv: kv[1]):
            print(f"{code}  {name}")
        return 0

    if args.telegram_ids:
        show_telegram_ids()
        return 0

    try:
        if args.bot or (args.loop and bot_enabled() and not has_applications()):
            if not telegram_enabled():
                raise ConfigError("The bot needs TELEGRAM_BOT_TOKEN.")
            bot_allowed_chats()  # report bad values now
            if not args.bot:
                print("No applications to watch (EMGS_APPLICATIONS is empty), "
                      "so only the bot is running.", flush=True)
            return run_bot_forever()
        apps = load_applications()
        check_alert_settings()
        state_file = os.path.expanduser(env("EMGS_STATE_FILE", "~/.emgs_status_state.json"))

        if args.test_notify:
            if not (telegram_enabled() or ntfy_enabled()):
                print("No alert channel is set: set TELEGRAM_BOT_TOKEN or NTFY_TOPIC.", file=sys.stderr)
                return 2
            if telegram_enabled():
                for topic in sorted({a.telegram_topic for a in apps}):
                    who = ", ".join(a.name for a in apps if a.telegram_topic == topic)
                    send_telegram(f"EMGS watcher: test alert. Status changes for {who} will be posted here.",
                                  topic)
                    print(f"Telegram: sent{f' to topic {topic}' if topic else ''} ({who})")
            if ntfy_enabled():
                send_ntfy("EMGS watcher: test alert", "Status changes will be posted here.")
                print("ntfy: sent")
            return 0

        if args.show:
            for i, app in enumerate(apps):
                if i:
                    time.sleep(PAUSE)
                print(f"--- {app.name}\n{check_status(app, raw=args.raw, full=args.history)}")
            return 0

        interval = check_interval() if args.loop else None
        fail_alert_after()  # report bad values now, not hours later
        startup_message_enabled()
        bot = args.loop and bot_enabled()
        if bot:
            bot_allowed_chats()
        print(f"Watching {len(apps)} application(s): {', '.join(a.name for a in apps)}"
              + (f", checking every {describe(interval)}" if interval else ""), flush=True)
        if not (telegram_enabled() or ntfy_enabled()):
            print("Note: no Telegram or ntfy settings, so changes are only printed here.",
                  file=sys.stderr, flush=True)

        if not args.loop:  # e.g. from cron: no startup message, but first checks are posted
            return 0 if run_round(apps, state_file) else 1
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    if bot:
        start_bot_thread()
    return watch_forever(apps, state_file, interval)


def watch_forever(apps, state_file, interval):
    """The --loop mode. It never exits on its own: if it did, Docker would restart it
    and each restart would check the site again, however short the interval."""
    warned = False  # told the user about an unexpected error since the last good round
    # Post everyone's current status once at startup (deploy, redeploy, restart),
    # so you know it's running and where things stand.
    announce = set(apps) if startup_message_enabled() else set()
    while True:
        started = time.monotonic()
        try:
            run_round(apps, state_file, announce, interval)
            warned = False
        except ConfigError as e:
            # Retrying won't help, so say so once and wait to be fixed and restarted.
            notify("EMGS watcher: settings problem", f"{e}\n\nNo more checks until it's fixed.")
            while True:
                time.sleep(3600)
        except Exception as e:  # e.g. the state folder isn't writable
            print(f"[{datetime.now():%Y-%m-%d %H:%M}] this round stopped early: "
                  f"{type(e).__name__}: {e}", file=sys.stderr, flush=True)
            if not warned:  # the usual failure warning needs a working state file
                warned = True
                notify("EMGS watcher: checks are stopping early",
                       f"{type(e).__name__}: {e}\n\nIt will keep retrying at each check. "
                       "You'll get no more of these until a round works again.")
        # Keep a steady rhythm: the time spent checking counts toward the wait.
        time.sleep(max(60, interval - (time.monotonic() - started)))


def stop(signum, frame):
    # Docker sends SIGTERM to stop the container. As its main process, Python
    # would otherwise ignore it and be force-killed after a 10-second wait.
    # State files are replaced atomically, so stopping mid-round is safe.
    print("Stopping.", flush=True)
    sys.exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (RuntimeError, OSError) as e:  # network, Telegram or file errors in one-off commands
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
