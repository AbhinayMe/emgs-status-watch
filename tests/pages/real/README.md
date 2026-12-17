# Pages saved from the live EMGS site

These are result pages from the live "Track My Application" site, saved on
17 Dec 2026. Only the part the parser reads (`div.col-main`) is kept. A
minimal page is wrapped around it, so the parser still has to find that part.

Before saving, each page was changed as follows:

- the applicant's name, passport number and application number were replaced
  with made-up ones (JANE DOE / A1234567, JOHN ROE / B7654321);
- every date was moved back one year, to 2025;
- `<script>` contents and HTML comments were removed.

The layout and the EMGS wording are otherwise unchanged. The real page shows
each section twice, a desktop copy and a mobile copy. The mobile copy of the
history leaves out its first date and writes the others month first.

| Page | Made from |
|---|---|
| `in_progress.html` | A dependant application at 50%, with six history rows (two on the same day) |
| `documents_received.html` | An application at 20% after EMGS received additional documents |
| `issue_open.html` | `documents_received.html` with an "Application Issues" section added (an open issue with three entries), in the desktop and mobile copies. Its layout follows a live page from 16 Dec 2026; the issue's name and comments are made up |
| `no_record.html` | The answer for a passport EMGS doesn't know |

Never add a page without replacing the name, passport, application and
document numbers first.
