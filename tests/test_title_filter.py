"""Title filter (search.json title_include/exclude regexes via keep()) and
manual-only company handling. Run with `pytest -s` to see the keep/drop table.

Uses profile.example/search.json (conftest), whose title regexes are the same
generic role patterns as a real profile's. Company names are made up."""
import pytest

import fetch_jobs
import manual_only

LOC = "San Francisco, CA"

TITLES = [  # (title, expected keep)
    ("Technical Sourcer - Data Science/Machine Learning", False),
    ("Talent Acquisition Partner, Engineering", False),
    ("Recruiting Coordinator, Early Career", False),
    ("Software Engineer, Recruiting Platform", True),
    ("Software Engineer II - Supply Chain Sourcing Core", True),
    ("Software Engineer, New Grad", True),
    ("Machine Learning Engineer I", True),
    ("Machine Learning Engineer II", True),
    ("Software Engineer III", True),
    ("Software Development Engineer I", True),
    ("Backend Engineer, Entry Level", True),
    ("Full Stack Engineer - University Grad", True),
    ("Cloud Engineer", True),
    ("Site Reliability Engineer (SRE)", True),
    ("Platform Engineer, Infrastructure", True),
    ("DevOps Engineer", True),
    ("Forward Deployed Engineer", True),
    ("Deployment Strategist", True),
    ("Solutions Engineer", True),
    ("Customer Engineer, AI Platform", True),
    ("Software Engineer, Distributed Systems", True),
    ("Embedded Software Engineer, New Grad", True),
    ("Firmware Engineer I", True),
    ("Hardware Engineer, New Grad", True),
    ("Software Engineer IV", False),
    ("Senior Software Engineer II", False),
    ("Sr. Software Engineer", False),
    ("Software Engineer 5", False),
    ("Software Engineering Intern", False),
    ("Staff Machine Learning Engineer", False),
    ("Tech Lead, Backend", False),
    ("Engineering Manager, Infrastructure", False),
    ("Sales Engineer", False),
    ("Solutions Consultant", False),
    ("Technical Recruiter", False),
]

# non-software engineering: each title passes the include regex, so the drop
# comes from the exclusion (hardware / embedded / firmware above stay in)
NON_SOFTWARE = [
    "Mechanical Engineer, New Grad",
    "Electrical Engineer I",
    "Civil Engineer - Entry Level",
    "Chemical Engineer, New Grad",
    "Structural Engineer, University Grad",
    "Manufacturing Engineer I",
    "Process Engineer, Entry Level",
    "Quality Engineer, New Grad",
    "Field Service Engineer, Entry Level",
    "RF / Analog Mixed-Signal Design Engineer, New Grad",
]
# volume exclusions: sales/support/admin roles the include terms let through
MORE = [
    ("(New Grad) Account Development Representative II", False),
    ("Sales Development Representative, New Grad", False),
    ("SDR - Entry Level", False),
    ("BDR, University Grad", False),
    ("Capital Markets Specialist I (Early Career)", False),
    ("Support Engineer I", False),
    ("Contract Student Worker - Software Engineer", False),
    ("Contract Student - Software Engineer (20 hrs/week)", False),
    ("Software Engineer, Full Stack (High Seniority)", False),
    ("Salesforce Developer, Entry Level", False),
    ("Salesforce Administrator - New Grad", False),
    ("Salesforce Platform Admin, Early Career", False),
    ("Customer Engineer", True),
    ("Solutions Engineer, New Grad", True),
    ("Machine Learning Specialist Engineer", True),
    ("Software Engineer, Salesforce Platform", True),
]
ALL = TITLES + [(t, False) for t in NON_SOFTWARE] + MORE


def test_counts():
    assert len(TITLES) == 35 and len(NON_SOFTWARE) == 10 and len(MORE) == 16


def test_print_table():
    w = max(len(t) for t, _ in ALL)
    print(f"\n{'title':<{w}}  expect  got")
    for t, want in ALL:
        got = fetch_jobs.keep(t, LOC, "Acme")
        print(f"{t:<{w}}  {'keep' if want else 'drop':<6}  {'keep' if got else 'drop'}{'' if got == want else '  <-- MISMATCH'}")


@pytest.mark.parametrize("title,want", ALL)
def test_keep(title, want):
    assert fetch_jobs.keep(title, LOC, "Acme") is want


@pytest.mark.parametrize("title", NON_SOFTWARE)
def test_non_software_dropped_by_exclusion(title):
    assert fetch_jobs.INCLUDE.search(title)
    assert fetch_jobs.EXCLUDE.search(title)


def test_test_technician_excluded():
    assert fetch_jobs.EXCLUDE.search("Test Technician, Entry Level")


def test_internal_and_salesforce_not_blocked():
    assert fetch_jobs.keep("Software Engineer, Internal Tools", LOC)
    assert fetch_jobs.keep("Software Engineer, Salesforce Platform", LOC)


NAMES = ["Globex", "Initech Cloud", "OpenThing", "Hooli"]


@pytest.mark.parametrize("company,want", [
    ("Globex", True),
    ("Globex LLC", True),
    ("globex web services", True),
    ("Globex, Inc.", True),
    ("The Initech Cloud Co.", True),
    ("Open Thing", True),
    ("OpenThing Labs", True),
    ("Hooli DeepThought", True),
    ("Globexia", False),           # whole words only
    ("Initech", False),            # only part of a multi-word name
    ("Hoolistic", False),
    ("", False),
])
def test_company_matches(company, want):
    assert manual_only.company_matches(company, NAMES) is want


def test_excluded_companies_use_same_matching(monkeypatch):
    monkeypatch.setattr(fetch_jobs, "EXCLUDED_COMPANIES", ["Globex"])
    assert not fetch_jobs.keep("Software Engineer, New Grad", LOC, "Globex LLC")
    assert fetch_jobs.keep("Software Engineer, New Grad", LOC, "Globexia")


def _job(company, title, url):
    return {"company": company, "title": title, "url": url, "location": LOC,
            "source": "tracker", "red_flags": []}


def test_store_add_pending_render():
    store = {}
    new = manual_only.add_found([_job("Globex", "Software Engineer", "https://example.com/1"),
                                 _job("Hooli", "ML Engineer | Search", "https://example.com/2"),
                                 _job("Hooli", "No Link Engineer", "")], store, today="2026-01-02")
    assert len(new) == 3
    # a second sighting doesn't duplicate or reset the found date
    assert manual_only.add_found([_job("Globex", "Software Engineer", "https://example.com/1")],
                                 store, today="2026-02-01") == []
    assert store["https://example.com/1"]["found"] == "2026-01-02"

    todo = manual_only.pending(store, 15)
    assert {e["url"] for e in todo} == {"https://example.com/1", "https://example.com/2"}  # no link: skipped
    assert len(manual_only.pending(store, 1)) == 1
    manual_only.record_screen(store["https://example.com/1"], 40, "Needs\n  Go and   k8s", today="2026-01-03")
    manual_only.record_screen(store["https://example.com/2"], 85, "x" * 500, "posting says no visa sponsorship")
    assert manual_only.pending(store, 15) == []

    md = manual_only.render(store)
    rows = [line for line in md.splitlines() if line.startswith("| ") and "Company" not in line]
    assert [r.split(" | ")[0] for r in rows] == ["| 85", "| 40", "| —"]  # best fit first, unscreened last
    assert "ML Engineer \\| Search" in md                                  # pipes escaped
    assert "Needs Go and k8s" in md                                        # one line
    assert max(len(r) for r in rows) < 400                                 # evidence trimmed
    assert "posting says no visa sponsorship" in rows[0]


def test_save_writes_both_files(tmp_path, monkeypatch):
    monkeypatch.setattr(manual_only, "STORE", tmp_path / "m.json")
    monkeypatch.setattr(manual_only, "REPORT", tmp_path / "m.md")
    store = manual_only.load()
    manual_only.add_found([_job("Globex", "Software Engineer", "https://example.com/1")], store)
    manual_only.save(store)
    assert manual_only.load() == store
    assert "Globex" in (tmp_path / "m.md").read_text()


def test_fetch_diverts_manual_only(monkeypatch, tmp_path):
    """main(): manual-only jobs go to the manual list, never to latest.json."""
    import json
    monkeypatch.setattr(fetch_jobs, "MANUAL_ONLY", ["Globex"])
    monkeypatch.setattr(fetch_jobs, "OUT_DIR", tmp_path / "raw")
    monkeypatch.setattr(manual_only, "STORE", tmp_path / "m.json")
    monkeypatch.setattr(manual_only, "REPORT", tmp_path / "m.md")
    monkeypatch.setattr(fetch_jobs.seen_store, "STORE", tmp_path / "seen.json")
    monkeypatch.setattr(fetch_jobs, "CFG", {"tracker_pages": ["https://example.com/a/b/c.md"]})
    monkeypatch.setattr(fetch_jobs, "JOBRIGHT_SESSION", tmp_path / "none")
    monkeypatch.setattr(fetch_jobs, "fetch_tracker", lambda url: [
        _job("Globex LLC", "Software Engineer, New Grad", "https://job-boards.greenhouse.io/globex/jobs/1"),
        _job("Acme", "Software Engineer, New Grad", "https://job-boards.greenhouse.io/acme/jobs/2")])
    fetch_jobs.main()
    out = json.loads((tmp_path / "raw" / "latest.json").read_text())
    assert [j["company"] for j in out["jobs"]] == ["Acme"]
    assert list(manual_only.load()) == ["https://job-boards.greenhouse.io/globex/jobs/1"]


@pytest.mark.parametrize("loc,keep", [
    ("Remote — AU-Sydney, New South Wales, Australia", False),   # "us" inside "Australia"
    ("Remote — Vienna, Austria", False),
    ("Remote — Remote United States, United States", True),
    ("Remote - US", True),
    ("Remote (U.S.)", True),
    ("Remote, North America", True),
    ("Remote", True),
])
def test_remote_locations_need_a_whole_word_us(loc, keep):
    assert fetch_jobs.keep("Software Engineer, New Grad", loc) is keep
