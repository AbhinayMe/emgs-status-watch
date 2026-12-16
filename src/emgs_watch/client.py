"""The EMGS site: fetching the search form and submitting a lookup."""

import http.cookiejar
import re
import threading
import urllib.parse
import urllib.request

from .config import ConfigError
from .parser import ResultText, history, summarize

FORM_URL = "https://visa.educationmalaysia.gov.my/emgs/application/searchForm/"
POST_URL = "https://visa.educationmalaysia.gov.my/emgs/application/searchPost/"
USER_AGENT = "Mozilla/5.0 (compatible; emgs-status-watch/1.0)"
TIMEOUT = 60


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
    return {
        code: name.strip() for code, name in re.findall(r'<option[^>]*value="([A-Z]{2})"[^>]*>\s*([^<]+)', m.group(0))
    }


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
        raise ConfigError(
            f"{app.name}: nationality {app.nationality!r} isn't one of the site's codes. Run with --list-nationalities."
        )
    result = fetch(
        opener,
        POST_URL,
        {
            "form_key": form_key,
            "type": "visa",
            "travel_doc_no": app.passport,
            "nationality": app.nationality,
            "agreement": "1",
        },
    )
    parser = ResultText()
    parser.feed(result)
    text = app.redact(parser.text())
    if not parser.found or not text:
        raise RuntimeError("The result page had no readable status; the page layout may have changed.")
    if raw:
        return text
    return history(text) if full else summarize(text)
