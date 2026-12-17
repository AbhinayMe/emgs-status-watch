from emgs_watch import layout, parser
from emgs_watch.applications import Application

from conftest import page_text

ISSUE = parser.summarize(page_text("result_issue"))
APPROVED = parser.summarize(page_text("result_approved", "B7654321"))


def test_progress_bar():
    assert layout.progress_bar("0") == "▱" * 10
    assert layout.progress_bar("45") == "▰" * 5 + "▱" * 5
    assert layout.progress_bar("100") == "▰" * 10


def test_parse_summary_round_trip():
    p = layout.parse_summary(ISSUE)
    assert p["status"] == "Pending additional document from institution"
    assert p["percent"] == "20"
    assert p["explanation"].startswith("Additional document(s)")
    assert [i["name"] for i in p["issues"]] == ["Marriage Certificate", "Offer Letter"]
    assert p["issues"][0]["comment"].startswith("1) The copy")
    assert p["latest"] == ("11/12/2026", "Pending additional document from institution")


def test_render_html():
    html = layout.render_html(ISSUE, "<b>Alice</b>", "<i>footer</i>")
    assert html.splitlines()[:4] == [
        "<b>Alice</b>",
        "",
        "⚠️ <b>Pending additional document from institution</b>",
        "▰▰▱▱▱▱▱▱▱▱  20%",
    ]
    assert "📌 <b>Marriage Certificate</b>: Open" in html
    assert "<blockquote>1) The copy has no attestation.\n2) Please submit the original.</blockquote>" in html
    # the latest update repeats the status, so only its date is shown
    assert "🗓 Last updated 11/12/2026" in html
    assert html.endswith("<i>footer</i>")


def test_render_html_approved_and_no_record():
    assert "✅ <b>Approval Letter Issued</b>" in layout.render_html(APPROVED, "h")
    assert layout.render_html(parser.NO_RECORD, "h") == "h\n\nEMGS has no record for this passport."


def test_render_html_escapes_and_falls_back():
    assert layout.render_html("Something <odd> & new", "h") == "h\n\nSomething &lt;odd&gt; &amp; new"


def test_long_comments_fold():
    summary = "Status: X (10%)\nIssue: Doc: Open (updated 1/1/2027)\n" + "word " * 60
    assert "<blockquote expandable>" in layout.render_html(summary, "h")


def test_what_changed_status():
    moved, plain, html = layout.what_changed(ISSUE, APPROVED)
    assert moved
    assert plain[0] == "Status: Pending additional document from institution (20%) → Approval Letter Issued (100%)"
    assert html[0].startswith("Status: <s>")
    assert "Issue no longer listed: Marriage Certificate" in plain
    assert "New progress update, 20/12/2026: Approval Letter Issued" in plain


def test_what_changed_only_an_issue_date():
    later = ISSUE.replace("(updated 17/12/2026)", "(updated 18/12/2026)")
    moved, plain, _ = layout.what_changed(ISSUE, later)
    assert not moved
    assert plain == ["Marriage Certificate: updated 17/12/2026 → 18/12/2026, with the same comment"]


def test_what_changed_issue_state_comment_and_new_issue():
    before = "Open (updated 17/12/2026)\n1) The copy"
    later = ISSUE.replace(before, "Closed (updated 18/12/2026)\nNow fine. 1) The copy")
    later += "\nIssue: Insurance: Open (updated 19/12/2026)"
    _, plain, _ = layout.what_changed(ISSUE, later)
    assert "Marriage Certificate: Open → Closed" in plain
    assert "Marriage Certificate: new comment (updated 18/12/2026)" in plain
    assert "New issue: Insurance (Open)" in plain


def test_what_changed_record_appears_or_goes():
    assert layout.what_changed(parser.NO_RECORD, ISSUE)[1] == ["EMGS now has a record for this passport."]
    assert layout.what_changed(ISSUE, parser.NO_RECORD)[1] == ["EMGS now has no record for this passport."]


def test_what_changed_something_else():
    assert layout.what_changed("odd", "odder")[1] == ["Some details on the EMGS page changed."]


def test_app_heading():
    assert layout.app_heading(Application("A1234567", "IN", "A&B"), "📜") == "📜 <b>A&amp;B</b> · <code>…4567</code> 🇮🇳"
    assert layout.app_heading(Application("A1234567", "NG")) == "<b>Passport</b> · <code>…4567</code> 🇳🇬"


def test_history_html_fits_one_message():
    parts = parser.history_parts(page_text("result_issue"))
    [message] = layout.history_html(parts, "H")
    assert message.startswith("H\n\n<b>Pending additional document from institution (20%)</b>")
    assert "🗓 <b>Progress history</b>" in message
    assert "• 03/12/2026: Application Received by EMGS" in message


def thirty_rows():
    rows = [(f"{d}/01/2027", "Step", "r" * 80) for d in range(1, 31)]
    return {"status": "Status: X", "issues": [], "progress": rows}


def test_history_html_splits_between_whole_entries():
    parts = thirty_rows()
    messages = layout.history_html(parts, "H", limit=900, most=10)
    assert len(messages) > 1
    assert all(len(m) <= 900 for m in messages)
    assert messages[0].endswith("<i>(continued below)</i>")
    assert messages[1].startswith("H\n\n🗓 <b>Progress history</b> <i>(continued)</i>")
    assert sum(m.count("• ") for m in messages) == 30


def test_history_html_stops_after_the_most_messages():
    parts = thirty_rows()
    messages = layout.history_html(parts, "H", limit=900, most=2)
    assert len(messages) == 2
    shown = sum(m.count("• ") for m in messages)
    assert f"…and {30 - shown} older entries not shown here" in messages[-1]
    assert messages[-1].endswith(layout.FORM_URL)


def test_details_html():
    d = parser.details(page_text("result_issue"))
    text = layout.details_html(d, layout.app_heading(Application("A1234567", "IN", "Alice")))
    assert text.split("\n")[2:8] == [
        "🪪 <b>Application details</b>",
        "Full Name: JANE DOE",
        "Travel Document Number: <code>…4567</code>",
        "Application Number: <code>700000001</code>",
        "Application Type: Student Pass",
        "",
    ]
    assert "📌 Open issues: Marriage Certificate" in text and "🗓 Last updated 11/12/2026" in text
    assert "A1234567" not in text
