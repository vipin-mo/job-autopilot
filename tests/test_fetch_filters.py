"""fetch_jobs filters added for volume: posting dates per source, the age
limits, and 🇺🇸 (requires U.S. citizenship) rows. Fixture rows copy the
shape of the real trackers; URLs are made up."""
from datetime import date

import pytest

import fetch_jobs as F

TODAY = date(2026, 11, 30)
US = "\U0001F1FA\U0001F1F8"

VANSH_LEGEND = f"""# New Grad 2027
 - \U0001F6C2 - Does NOT offer Sponsorship
 - {US} - Requires U.S. Citizenship

| Company | Role | Location | Application/Link | Date Posted |
| --- | --- | --- | :---: | :---: |
"""
# the RTX example row (link made up), plus a normal row
RTX = (f"| **RTX** | Software Engineer I {US} | Cedar Rapids, IA | <a href=\"https://example.com/rtx\">"
       f"<img src=\"x.png\" alt=\"Apply\"></a> | {{d}} |")
OK = ("| **Acme** | Software Engineer, New Grad | Austin, TX | <a href=\"https://example.com/acme\">"
      "<img src=\"x.png\" alt=\"Apply\"></a> | {d} |")


@pytest.fixture(autouse=True)
def fixed_today(monkeypatch):
    class D(date):
        @classmethod
        def today(cls):
            return TODAY
    monkeypatch.setattr(F, "date", D)
    F.DROPPED.clear()


@pytest.mark.parametrize("cell,want", [
    ("5d", "2026-11-25"), ("0d", "2026-11-30"), ("3h", "2026-11-30"), ("2w", "2026-11-16"),
    ("29d", "2026-11-01"), ("1mo", "2026-10-30"),          # "1mo" = past 30 days
    ("Nov 26", "2026-11-26"), ("Dec 12", "2025-12-12"),    # no year: never in the future
    ("Sept 3", "2026-09-03"), ("<b>Oct 1</b>", "2026-10-01"),
    ("", ""), ("Apply", ""), ("Feb 30", ""),
])
def test_tracker_day(cell, want):
    assert F.tracker_day(cell, TODAY) == want


def test_iso_and_epoch_days():
    assert F.iso_day("2026-11-19T12:12:24-05:00") == "2026-11-19"   # Greenhouse
    assert F.iso_day("2026-04-07T17:12:35.753+00:00") == "2026-04-07"  # Ashby
    assert F.iso_day("2026-11-30 05:55:57") == "2026-11-30"          # Jobright
    assert F.iso_day(None) == ""
    assert F.epoch_ms_day(1792767640768) == "2026-10-23"             # Lever
    assert F.epoch_ms_day("x") == ""


def test_too_old_keeps_undated_and_counts_drops():
    assert not F.too_old("", 30, "Acme", TODAY)
    assert not F.too_old("2026-10-31", 30, "Acme", TODAY)   # exactly 30 days: kept
    assert F.too_old("2026-10-30", 30, "Acme", TODAY)
    assert F.DROPPED == [("too_old", "Acme")]


def test_legend_detection():
    assert F.us_flag_means_citizenship(VANSH_LEGEND)
    assert F.us_flag_means_citizenship(f"## Legend\n\n{US} Requires U.S. Citizenship\n")      # Simplify
    assert not F.us_flag_means_citizenship(f"| a | b {US} | c | d |\n")                      # rows only
    assert not F.us_flag_means_citizenship(f" - {US} - US-based team\n| a | b {US} | c | d |")


def test_rtx_row_dropped_when_not_us_person(monkeypatch):
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    page = VANSH_LEGEND + RTX.format(d="Nov 18") + "\n" + OK.format(d="Nov 26") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    jobs = F.fetch_tracker("https://example.com/o/r/README.md")
    assert [j["company"] for j in jobs] == ["Acme"]
    assert jobs[0]["posted"] == "2026-11-26"
    assert F.DROPPED == [("us_citizen_only", "RTX")]


def test_rtx_row_flagged_when_us_person(monkeypatch):
    monkeypatch.setattr(F, "NOT_US_PERSON", False)
    page = VANSH_LEGEND + RTX.format(d="Nov 18") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    (job,) = F.fetch_tracker("https://example.com/o/r/README.md")
    assert job["red_flags"] == ["us_citizen_only"] and F.DROPPED == []


def test_unexplained_flag_is_kept_and_flagged(monkeypatch):
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    page = VANSH_LEGEND.replace("Requires U.S. Citizenship", "US-based team") + RTX.format(d="Nov 18") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    (job,) = F.fetch_tracker("https://example.com/o/r/README.md")
    assert job["red_flags"] == ["us_flag_unclear"] and F.DROPPED == []


def test_tracker_age_limit(monkeypatch):
    page = VANSH_LEGEND + OK.format(d="Sep 1") + "\n" + OK.format(d="").replace("acme", "acme2") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    jobs = F.fetch_tracker("https://example.com/o/r/README.md")
    assert [j["url"] for j in jobs] == ["https://example.com/acme2"]  # undated kept, 90-day-old dropped
    assert F.DROPPED == [("too_old", "Acme")]


def test_closed_tracker_rows_are_skipped(monkeypatch):
    closed = "| **Globex** | Software Engineer, New Grad | Austin, TX | \U0001F512 | Nov 25 |"
    page = VANSH_LEGEND + closed + "\n" + OK.format(d="") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    assert [j["company"] for j in F.fetch_tracker("https://example.com/o/r/README.md")] == ["Acme"]


SIMPLIFY = f"""## Legend

{US} Requires U.S. Citizenship

<table><thead><tr>
<th style="w">Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th>
</tr></thead><tbody>
<tr>
<td><strong><a href="https://simplify.example/c/Globex">Globex</a></strong></td>
<td>Software Engineer, New Grad</td>
<td>Boston, MA</td>
<td><div align="center"><a href="https://example.com/g1"><img src="x" alt="Apply"></a></div></td>
<td>2d</td>
</tr>
<tr>
<td>↳</td>
<td>Software Engineer II {US}</td>
<td>Boston, MA</td>
<td><div align="center"><a href="https://example.com/g2"><img src="x" alt="Apply"></a></div></td>
<td>3d</td>
</tr>
<tr>
<td>↳</td>
<td>Backend Engineer</td>
<td>Boston, MA</td>
<td><div align="center"><a href="https://example.com/g3"><img src="x" alt="Apply"></a></div></td>
<td>1mo</td>
</tr>
</tbody></table>
"""


def test_html_table_age_and_citizenship(monkeypatch):
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    monkeypatch.setattr(F, "get", lambda url, timeout=20: SIMPLIFY)
    jobs = F.fetch_html_table("https://example.com/o/r/README.md")
    assert [(j["url"], j["posted"]) for j in jobs] == [("https://example.com/g1", "2026-11-28")]
    assert sorted(F.DROPPED) == [("too_old", "Globex"), ("us_citizen_only", "Globex")]


def test_board_dates_and_limits(monkeypatch):
    monkeypatch.setattr(F, "MAX_AGE_BOARDS", 60)
    gh = {"jobs": [
        {"id": 1, "title": "Software Engineer, New Grad", "location": {"name": "Austin, TX"},
         "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/1",
         "first_published": "2026-11-01T10:00:00-05:00", "updated_at": "2026-11-29T10:00:00-05:00"},
        {"id": 2, "title": "Software Engineer, New Grad", "location": {"name": "Austin, TX"},
         "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/2",
         # first_published wins over a recent bulk updated_at
         "first_published": "2026-08-01T10:00:00-05:00", "updated_at": "2026-11-29T10:00:00-05:00"},
        {"id": 3, "title": "Software Engineer, New Grad", "location": {"name": "Austin, TX"},
         "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/3"}]}   # no date: kept
    import json
    monkeypatch.setattr(F, "get", lambda url, timeout=20: json.dumps(gh))
    jobs = F.fetch_greenhouse("acme")
    assert [(j["url"][-1], j["posted"]) for j in jobs] == [("1", "2026-11-01"), ("3", "")]
    assert F.DROPPED == [("too_old", "acme")]


def test_report_lists_drops_by_company(monkeypatch, tmp_path, capsys):
    import manual_only
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    monkeypatch.setattr(F, "OUT_DIR", tmp_path / "raw")
    monkeypatch.setattr(manual_only, "STORE", tmp_path / "m.json")
    monkeypatch.setattr(manual_only, "REPORT", tmp_path / "m.md")
    monkeypatch.setattr(F.seen_store, "STORE", tmp_path / "seen.json")
    monkeypatch.setattr(F, "CFG", {"tracker_pages": ["https://example.com/o/r/README.md"]})
    monkeypatch.setattr(F, "JOBRIGHT_SESSION", tmp_path / "none")
    page = VANSH_LEGEND + "\n".join([RTX.format(d="Nov 18"), RTX.format(d="Nov 19").replace("/rtx", "/rtx2"),
                                     OK.format(d="Nov 26"), OK.format(d="Jun 1").replace("acme", "old")]) + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    F.main()
    out = capsys.readouterr().out
    assert f"tracker o: 1 (-2 {US}, -1 older than limit)" in out
    assert f"{US} drops by company: RTX (2)" in out
    assert not (tmp_path / "seen.json").exists()   # nothing dropped is marked seen


# --- bad company names (vanshb03 lists some companies as a UUID) -----------

@pytest.mark.parametrize("name,bad", [
    ("F7d8749a 72d6 407c Bf98 292ea630c73a", True), ("f7d8749a-72d6-407c-bf98-292ea630c73a", True),
    ("", True), ("   ", True), ("12345", True), ("https://acme.com", True), ("www.acme.com", True),
    ("[Acme](https://acme.com)", True), ("\U0001F525 Acme", True), ("↳", True),
    ("Acme", False), ("3M", False), ("1Password", False), ("&pizza", False), ("Acme Labs, Inc.", False),
    ("Deadbeef", False),
])
def test_bad_company_name(name, bad):
    assert F.bad_company_name(name) is bad


class _Resp:
    def __init__(self, url):
        self.url = url

    def geturl(self):
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.mark.parametrize("final,want", [
    ("https://jobs.ashbyhq.com/globex/e4ac2482-6da7-4ab9-bab8-7bccbf3f6ae7", "Globex"),
    ("https://job-boards.greenhouse.io/initech-labs/jobs/123", "Initech Labs"),
    ("https://jobs.lever.co/hooli/abc", "Hooli"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/careers/job/1", "Acme"),
    ("https://careers.example.com/job/1", ""),          # not an ATS: can't tell
])
def test_company_from_link(monkeypatch, final, want):
    monkeypatch.setattr(F.urllib.request, "urlopen", lambda req, timeout=10: _Resp(final))
    assert F.company_from_link("https://short.example/1p5") == want


def test_uuid_company_row_gets_real_name(monkeypatch):
    """The fake row copies the bad vanshb03 row; its short link ends on Ashby."""
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    row = ("| **F7d8749a 72d6 407c Bf98 292ea630c73a** | New Grad 2027: Engineer I, Software - Perception "
           "| Washington, DC | <a href=\"https://short.example/1p5\"><img src=\"x.png\" alt=\"Apply\"></a> | Nov 09 |")
    bad_link = row.replace("1p5", "zzz").replace("Perception", "Autonomy")
    page = VANSH_LEGEND + row + "\n" + bad_link + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    monkeypatch.setattr(F, "company_from_link", lambda url: "Globex" if url.endswith("1p5") else "")
    jobs = F.fetch_tracker("https://example.com/o/r/README.md")
    assert [(j["company"], j["red_flags"]) for j in jobs] == [
        ("Globex", []), ("F7d8749a 72d6 407c Bf98 292ea630c73a", ["company_name_unclear"])]


# --- citizenship / clearance in the title ------------------------------------

@pytest.mark.parametrize("title", [
    "Software Engineer - U.S. Citizen", "Software Engineer (US Citizenship Required)",
    "Cloud Engineer, Citizenship Required", "DevOps Engineer - Clearance Required",
    "Software Engineer (TS/SCI)", "Junior Developer - Active Secret Clearance",
    "Software Engineer I - Public Trust", "ML Engineer (U.S. Person)", "Software Engineer, US Persons only",
])
def test_citizenship_titles(title):
    assert F.CITIZEN_TITLE.search(title)


@pytest.mark.parametrize("title", ["Software Engineer, New Grad", "Customer Engineer, Public Sector",
                                   "Security Engineer", "Engineer I, Trust & Safety"])
def test_ordinary_titles_not_citizenship(title):
    assert not F.CITIZEN_TITLE.search(title)


def test_citizenship_title_drop_or_flag(monkeypatch):
    job = {"company": "Acme", "title": "Software Engineer (TS/SCI)", "red_flags": []}
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    assert not F.citizenship_in_title(dict(job)) and F.DROPPED == [("citizen_title", "Acme")]
    monkeypatch.setattr(F, "NOT_US_PERSON", False)
    j = dict(job)
    assert F.citizenship_in_title(j) and j["red_flags"] == ["us_citizen_only"]


def test_report_counts_citizenship_titles(monkeypatch, tmp_path, capsys):
    import manual_only
    monkeypatch.setattr(F, "NOT_US_PERSON", True)
    monkeypatch.setattr(F, "OUT_DIR", tmp_path / "raw")
    monkeypatch.setattr(manual_only, "STORE", tmp_path / "m.json")
    monkeypatch.setattr(manual_only, "REPORT", tmp_path / "m.md")
    monkeypatch.setattr(F, "CFG", {"tracker_pages": ["https://example.com/o/r/README.md"]})
    monkeypatch.setattr(F, "JOBRIGHT_SESSION", tmp_path / "none")
    page = VANSH_LEGEND + OK.format(d="Nov 26") + "\n" + \
        OK.format(d="Nov 26").replace("New Grad", "New Grad - Clearance Required").replace("acme", "acme2") + "\n"
    monkeypatch.setattr(F, "get", lambda url, timeout=20: page)
    F.main()
    out = capsys.readouterr().out
    assert "tracker o: 1 (-1 citizenship/clearance in title)" in out
    assert "citizenship-in-title drops by company: Acme (1)" in out
