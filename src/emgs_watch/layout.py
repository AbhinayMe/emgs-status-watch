"""Telegram message layout: summaries, changes and history as Telegram HTML."""

import html as htmllib
import re

from .client import FORM_URL
from .parser import NO_RECORD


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
            parts["issues"].append({"name": m[1], "state": m[2], "date": m[3], "comment": nxt if follows else ""})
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
        out += ["", f"📌 <b>{escape(issue['name'])}</b>: {escape(issue['state'])}", f"Updated {escape(issue['date'])}"]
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
        add(
            "EMGS now has no record for this passport."
            if after == NO_RECORD
            else "EMGS now has a record for this passport."
        )
        return True, plain, html
    b, a = parse_summary(before), parse_summary(after)
    show = lambda p: p["status"] + (f" ({p['percent']}%)" if p["percent"] else "")
    status_changed = (b["status"], b["percent"]) != (a["status"], a["percent"])
    if status_changed:
        add(f"Status: {show(b)} → {show(a)}", f"Status: <s>{escape(show(b))}</s> → <b>{escape(show(a))}</b>")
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


def details_html(d, heading):
    """parser.details() as Telegram HTML: the page's own fields (name, masked travel
    document number, application number and type...), then the status at a glance."""
    out = [heading, "", "🪪 <b>Application details</b>"]
    for label, value in d["fields"]:
        shown = f"<code>{escape(value)}</code>" if re.search(r"\d", value) else escape(value)
        out.append(f"{escape(label)}: {shown}")
    p = parse_summary(d["summary"])
    if p["status"]:
        out += ["", f"{status_icon(p)} <b>{escape(p['status'])}</b>"]
        if p["percent"]:
            out.append(f"{progress_bar(p['percent'])}  {p['percent']}%")
        open_issues = [i["name"] for i in p["issues"] if i["state"].lower() == "open"]
        if open_issues:
            out.append("📌 Open issues: " + ", ".join(escape(n) for n in open_issues))
        if p["latest"]:
            out.append(f"🗓 Last updated {escape(p['latest'][0])}")
    return "\n".join(out)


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
    sections.append(
        (
            "🗓 <b>Progress history</b>" if p["progress"] else "🗓 No progress history is shown yet.",
            [f"• {escape(d)}: {escape(st)}" + (f"\n   <i>{escape(r)}</i>" if r else "") for d, st, r in p["progress"]],
        )
    )

    messages, text = [], "\n".join([heading, "", f"<b>{escape(status)}</b>"])
    left = sum(len(rows) for _, rows in sections)
    room = 200  # kept free for the closing note
    for title, rows in sections:
        text += "\n\n" + title
        for row in rows:
            if len(text) + len(row) + room > limit:
                if len(messages) + 1 >= most:
                    messages.append(
                        text + f"\n\n<i>…and {left} older entr{'y' if left == 1 else 'ies'} "
                        "not shown here. See the full history on the EMGS site:</i>\n" + FORM_URL
                    )
                    return messages
                messages.append(text + "\n<i>(continued below)</i>")
                text = f"{heading}\n\n{title} <i>(continued)</i>"
            text += "\n" + row
            left -= 1
    messages.append(text)
    return messages


def flag(code):
    return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in code)
