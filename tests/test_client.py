import pytest

from emgs_watch import client
from emgs_watch.applications import Application
from emgs_watch.config import ConfigError

from conftest import page


def test_form_key_and_nationalities():
    html = page("form")
    assert client.nationalities(html)["IN"] == "INDIA"
    assert "" not in client.nationalities(html)


def test_get_form_page_needs_the_key(monkeypatch):
    monkeypatch.setattr(client, "fetch", lambda opener, url, data=None: page("form"))
    assert client.get_form_page(None)[1] == "KEY123"
    monkeypatch.setattr(client, "fetch", lambda opener, url, data=None: "<html></html>")
    with pytest.raises(RuntimeError, match="security key"):
        client.get_form_page(None)


def test_check_status_submits_the_form(site):
    site.results["A1234567"] = "result_issue"
    summary = client.check_status(Application("A1234567", "IN"))
    assert summary.startswith("Status: Pending additional document from institution (20%)")
    assert site.posts == [
        {"form_key": "KEY123", "type": "visa", "travel_doc_no": "A1234567", "nationality": "IN", "agreement": "1"}
    ]


def test_check_status_raw_and_full(site):
    site.results["A1234567"] = "result_issue"
    app = Application("A1234567", "IN")
    raw = client.check_status(app, raw=True)
    assert "JANE DOE" in raw and "A1234567" not in raw and "…4567" in raw
    assert client.check_status(app, full=True).startswith("Status: ")
    assert "Progress history:" in client.check_status(app, full=True)


def test_unknown_nationality_is_a_settings_problem(site):
    with pytest.raises(ConfigError, match="isn't one of the site's codes"):
        client.check_status(Application("A1234567", "XX"))
    assert site.posts == []


def test_an_empty_result_page_is_an_error(site):
    site.results["A1234567"] = "form"  # its only text is inside the form, which is skipped
    with pytest.raises(RuntimeError, match="no readable status"):
        client.check_status(Application("A1234567", "IN"))
