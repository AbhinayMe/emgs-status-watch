"""Golden tests: pages saved from the live EMGS site (see tests/pages/real)."""

import pytest

from emgs_watch import layout, parser
from emgs_watch.applications import Application

from conftest import page_text

DOCS_RECEIVED = (
    "EMGS has received the additional document(s) required for the processing of your application. "
    "Please note that the document(s) will be reviewed and upon approval, the application process "
    "will resume as normal."
)
COMMENT_LATEST = (
    "1) We have received the copy of the document. However, it does not carry the original attestation. "
    "2) The institution is required to submit the copy with the original attestation."
)
COMMENT_EARLIER = "1) We have received the copy of the document. However, it does not carry the original attestation."


def real(name, passport):
    return page_text(f"real/{name}", passport)


def test_in_progress_summary():
    assert parser.summarize(real("in_progress", "A1234567")) == (
        "Status: In Progress with EMGS (50%)\n"
        "Your Passport has been received by EMGS.\n"
        "Latest update: 17/12/2025: In Progress with EMGS"
    )


def test_in_progress_history_counts_each_row_once():
    """The page repeats the history for phones; only the desktop copy is read, and
    two rows on the same day are both kept."""
    parts = parser.history_parts(real("in_progress", "A1234567"))
    assert parts["issues"] == []
    assert [(date, status) for date, status, _ in parts["progress"]] == [
        ("17/12/2025", "In Progress with EMGS"),
        ("11/12/2025", "Pending Submission of Dependant Passport"),
        ("11/12/2025", "In Progress with EMGS"),
        ("04/12/2025", "Document checking in progress"),
        ("03/12/2025", "Application Received by EMGS"),
        ("01/12/2025", "Dependant Record Created"),
    ]
    assert parts["progress"][0][2] == "Your Passport has been received by EMGS."


def test_documents_received_summary():
    assert parser.summarize(real("documents_received", "B7654321")) == (
        f"Status: In Progress with EMGS (20%)\n{DOCS_RECEIVED}\nLatest update: 17/12/2025: In Progress with EMGS"
    )


def test_issue_open_summary_shows_the_newest_entry_once():
    assert parser.summarize(real("issue_open", "B7654321")) == (
        "Status: In Progress with EMGS (20%)\n"
        f"{DOCS_RECEIVED}\n"
        "Issue: Supporting Document: Open (updated 17/12/2025)\n"
        f"{COMMENT_LATEST}\n"
        "Latest update: 17/12/2025: In Progress with EMGS"
    )


def test_issue_open_history_reads_the_desktop_copy_only():
    parts = parser.history_parts(real("issue_open", "B7654321"))
    assert parts["issues"] == [
        (
            "Supporting Document",
            [
                ("17/12/2025", "Open", COMMENT_LATEST),
                ("15/12/2025", "Open", COMMENT_EARLIER),
                ("11/12/2025", "Open", COMMENT_EARLIER),
            ],
        )
    ]
    assert len(parts["progress"]) == 5


def test_no_record():
    assert parser.summarize(real("no_record", "A0000000")) == parser.NO_RECORD


@pytest.mark.parametrize(
    "name, passport",
    [("in_progress", "A1234567"), ("documents_received", "B7654321"), ("issue_open", "B7654321")],
)
def test_private_details_never_leave_the_parser(name, passport):
    text = real(name, passport)
    assert passport not in text  # masked as soon as the page is read
    out = parser.summarize(text) + parser.history(text)
    for private in ("JANE DOE", "JOHN ROE", "700000001", "700000002", passport[-4:]):
        assert private not in out


@pytest.mark.parametrize(
    "name, passport",
    [("in_progress", "A1234567"), ("documents_received", "B7654321"), ("issue_open", "B7654321")],
)
def test_the_same_page_never_looks_like_a_change(name, passport):
    assert parser.summarize(real(name, passport)) == parser.summarize(real(name, passport))


def test_telegram_messages_fit():
    text = real("issue_open", "B7654321")
    app = Application("B7654321", "IN", "John")
    assert len(layout.render_html(parser.summarize(text), layout.app_heading(app))) < 4096
    for message in layout.history_html(parser.history_parts(text), layout.app_heading(app, "📜")):
        assert len(message) < 4096


def test_application_details_from_a_real_page():
    """The Application details button reads the summary block; on the real page the
    labels and values sit in the same list item."""
    details = parser.details(real("in_progress", "A1234567"))
    assert details["fields"] == [
        ("Full Name", "JANE DOE"),
        ("Travel Document Number", "…4567"),
        ("Application Number", "700000001"),
        ("Application Type", "Social Visit Pass"),
    ]
    assert details["summary"] == parser.summarize(real("in_progress", "A1234567"))
    assert parser.details(real("no_record", "A0000000")) is None
