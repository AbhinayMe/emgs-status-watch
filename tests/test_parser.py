import pytest

from emgs_watch import parser

from conftest import page_text


def test_text_skips_the_form_scripts_and_the_rest_of_the_page():
    text = page_text("result_issue")
    assert "Site menu" not in text and "Footer" not in text
    assert "Check Application Status" not in text and "INDIA" not in text
    assert "not text" not in text
    assert "Application Status :" in text


def test_summarize_keeps_only_what_is_watched():
    summary = parser.summarize(page_text("result_issue"))
    assert summary == (
        "Status: Pending additional document from institution (20%)\n"
        "Additional document(s) are required to process your application. "
        "Please be informed that a notification has been sent to your institution.\n"
        "Issue: Marriage Certificate: Open (updated 17/12/2026)\n"
        "1) The copy has no attestation. 2) Please submit the original.\n"
        "Issue: Offer Letter: Closed (updated 10/12/2026)\n"
        "Received, thank you.\n"
        "Latest update: 11/12/2026: Pending additional document from institution"
    )
    for private in ("JANE DOE", "700000001", "A1234567", "4567"):
        assert private not in summary


def test_summarize_approved():
    assert parser.summarize(page_text("result_approved", "B7654321")) == (
        "Status: Approval Letter Issued (100%)\n"
        "Your eVAL has been issued.\n"
        "Latest update: 20/12/2026: Approval Letter Issued"
    )


def test_no_record():
    text = page_text("no_record")
    assert parser.summarize(text) == parser.NO_RECORD
    assert parser.history_parts(text) is None
    assert parser.history(text) == parser.NO_RECORD


def test_a_page_without_a_status_is_an_error_not_a_change():
    with pytest.raises(RuntimeError, match="didn't show an application status"):
        parser.summarize(page_text("maintenance"))


def test_history_parts():
    parts = parser.history_parts(page_text("result_issue"))
    assert parts["status"] == "Status: Pending additional document from institution (20%)"
    assert parts["issues"] == [
        (
            "Marriage Certificate",
            [
                ("17/12/2026", "Open", "1) The copy has no attestation. 2) Please submit the original."),
                ("15/12/2026", "Open", "1) The copy has no attestation."),
            ],
        ),
        ("Offer Letter", [("10/12/2026", "Closed", "Received, thank you.")]),
    ]
    assert parts["progress"] == [
        ("11/12/2026", "Pending additional document from institution", "Additional document(s) are required."),
        ("04/12/2026", "Document checking in progress", "Your documents are being vetted."),
        ("03/12/2026", "Application Received by EMGS", ""),
    ]


def test_history_as_plain_text():
    text = parser.history(page_text("result_approved", "B7654321"))
    assert text.splitlines() == [
        "Status: Approval Letter Issued (100%)",
        "",
        "Progress history:",
        " • 20/12/2026: Approval Letter Issued",
        "   Your eVAL has been issued.",
    ]


def test_details_keep_the_summary_fields_but_never_the_passport():
    d = parser.details(page_text("result_issue"))
    assert d["fields"] == [
        ("Full Name", "JANE DOE"),
        ("Travel Document Number", "…4567"),
        ("Application Number", "700000001"),
        ("Application Type", "Student Pass"),
    ]
    assert d["summary"] == parser.summarize(page_text("result_issue"))
    assert "A1234567" not in str(d)
    assert parser.details(page_text("result_approved", "B7654321"))["fields"] == [
        ("Full Name", "JOHN ROE"),
        ("Travel Document Number", "…4321"),
    ]
    assert parser.details(page_text("no_record")) is None
    with pytest.raises(RuntimeError):
        parser.details(page_text("maintenance"))
