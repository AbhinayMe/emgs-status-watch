"""Reads the EMGS result page: its visible text, the summary worth watching,
and the full history."""

import re
from html.parser import HTMLParser


class ResultText(HTMLParser):
    """Collects the visible text of the page's main column, skipping the search form."""

    SKIP = {"form", "script", "style", "noscript"}
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
    BLOCK = {"p", "div", "li", "tr", "h1", "h2", "h3", "h4", "br", "td", "th", "dt", "dd"}

    # HTML lets many end tags be left out (</p>, </li>, </option>...), so only
    # tags that always get closed are counted: <div> for the main column, and
    # the skipped element's own tag while inside it.

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.divs = 0  # open <div>s inside div.col-main, itself included
        self.skip_tag = None  # the skipped element we're inside, if any
        self.skip_n = 0  # how deep in skip_tag (it's 1 unless nested)
        self.found = False
        self.done = False  # col-main has closed; ignore the rest of the page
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
        lines = [s for s in lines if s and s != "Check Application Status"]
        return "\n".join(lines)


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
        raise RuntimeError(
            "The page didn't show an application status (the site may be down or its layout may have changed)."
        )
    status = lines[i]
    out = []

    # The percentage, and the site's explanation of it.
    percent, explanation = "", []
    j = after(lines, "What does the percentage mean?")
    if j is not None and j < len(lines) and re.fullmatch(r"\d{1,3}%", lines[j]):
        percent = lines[j]
        for line in lines[j + 1 :]:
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
        while k < len(lines) and not re.fullmatch(r"\d+\.", lines[k]) and not lines[k].startswith("Application "):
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
        while (
            k + 1 < len(lines)
            and not re.fullmatch(r"\d+\.", lines[k])
            and not lines[k].startswith("Application ")
            and lines[k] not in TABLE_HEADS
        ):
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
        while (
            k < len(lines)
            and not DATE.fullmatch(lines[k])
            and len(remark) < 3
            and not lines[k].startswith("Application ")
            and lines[k] not in TABLE_HEADS
        ):
            remark.append(lines[k])
            k += 1
        parts["progress"].append((date, status, " ".join(remark)))
        j = k
    return parts


def details(text):
    """The applicant's details from the result page's summary block, for the
    Application details button: every "Label :" / value pair up to the status
    (Full Name, Travel Document Number, Application Number, Application Type...),
    plus the status, percentage, open issues and latest update. Unlike summarize(),
    this keeps the name and application number: it's shown only when asked for,
    and never saved. The travel document number is already masked by the caller.

    Returns None for no record; raises RuntimeError if the page isn't a result."""
    lines = text.split("\n")
    if NO_RECORD in lines:
        return None
    summary = summarize(text)  # also checks it's a real result page
    fields = []
    end = lines.index("Application Status :")
    for i, line in enumerate(lines[:end]):
        if line.endswith(" :") and i + 1 < end and not lines[i + 1].endswith(":"):
            fields.append((line[:-2].strip(), lines[i + 1]))
    return {"fields": fields, "summary": summary}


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
