"""Off-site jobs (tracker links ending on non-ATS careers sites): stored,
ranked by sponsor tier / score / age, and scored only on listed hosts.
Names and hosts are made up."""
import pytest

import off_site

LINKS = {"https://go.example.nyc/a": {"url": None, "dest": "https://careers.globex.example/j/1",
                                      "host": "careers.globex.example"},
         "https://go.example.nyc/b": {"url": None, "dest": "https://jobs.initech.example/2", "host": "jobs.initech.example"},
         "https://go.example.nyc/c": {"url": None, "fails": 3}}


def J(short, company, posted="2026-11-25"):
    return {"company": company, "title": "Software Engineer, New Grad", "url": short, "posted": posted,
            "source": "tracker", "short_link_error": "not a job site"}


def test_add_keeps_only_resolved_off_ats_links_and_existing_scores():
    store = {}
    jobs = [J("https://go.example.nyc/a", "Globex"), J("https://go.example.nyc/b", "Initech"),
            J("https://go.example.nyc/c", "Hooli")]
    assert off_site.add(jobs, LINKS, store, "2026-12-01") == 2
    assert set(store) == {"https://go.example.nyc/a", "https://go.example.nyc/b"}
    store["https://go.example.nyc/a"]["score"] = 70
    assert off_site.add(jobs, LINKS, store, "2026-12-02") == 0
    assert store["https://go.example.nyc/a"]["score"] == 70 and store["https://go.example.nyc/a"]["found"] == "2026-12-01"


@pytest.mark.parametrize("url,ok", [
    ("https://careers.globex.example/j/1", True),
    ("https://globex.example/j/1", True),
    ("https://careers.globex.example.evil.example/j/1", False),
    ("http://careers.globex.example/j/1", False),
    ("https://jobs.initech.example/2", False),
])
def test_only_listed_hosts_are_read(url, ok):
    assert off_site.allowed(url, ["globex.example"]) is ok


def test_pending_skips_scored_old_and_unlisted(monkeypatch):
    import datetime as dt
    today = dt.date(2026, 12, 3)
    store = {"a": {"dest": "https://careers.globex.example/1", "posted": "2026-11-30"},
             "b": {"dest": "https://careers.globex.example/2", "posted": "2026-12-02"},
             "c": {"dest": "https://careers.globex.example/3", "posted": "2026-10-01"},      # too old
             "d": {"dest": "https://careers.globex.example/4", "posted": "2026-12-01", "score": 50},
             "e": {"dest": "https://jobs.initech.example/5", "posted": "2026-12-02"}}         # host not listed
    got = off_site.pending(store, 10, ["globex.example"], today)
    assert [e["dest"][-1] for e in got] == ["2", "1"]
    assert len(off_site.pending(store, 1, ["globex.example"], today)) == 1


def test_ranking_tier_declining_score_age():
    import datetime as dt
    today = dt.date(2026, 12, 3)
    tiers = {"Strong Co": {"tier": "strong", "flags": []}, "Falling Co": {"tier": "strong", "flags": ["h1b_declining"]},
             "Some Co": {"tier": "some", "flags": []}, "None Co": {"tier": "not_found", "flags": []}}
    store = {
        "1": {"company": "None Co", "title": "t", "posted": "2026-12-02", "dest": "https://x/1"},
        "2": {"company": "Some Co", "title": "t", "posted": "2026-11-20", "dest": "https://x/2"},
        "3": {"company": "Strong Co", "title": "t", "posted": "2026-11-10", "dest": "https://x/3"},
        "4": {"company": "Strong Co", "title": "t", "posted": "2026-11-30", "dest": "https://x/4", "score": 80},
        "5": {"company": "Falling Co", "title": "t", "posted": "2026-12-01", "dest": "https://x/5"},
        "6": {"company": "Strong Co", "title": "t", "posted": "2026-12-01", "dest": "https://x/6", "score": 90,
              "gate": "requires 5+ years"},
        "7": {"company": "Strong Co", "title": "t", "posted": "2026-09-01", "dest": "https://x/7"},  # too old
    }
    md = off_site.render(store, lambda c: tiers[c], today)
    order = [line.split("](https://x/")[1][0] for line in md.splitlines() if "](https://x/" in line]
    assert order == ["4", "3", "5", "2", "1", "6"]
    assert "1 older than 30 days not shown" in md and "strong ↓" in md and "skip: requires 5+ years" in md


def test_record_screen():
    e = {}
    off_site.record_screen(e, {"fit_score": 61, "evidence": "a\nb", "red_flags": ["skills_gap"]}, None, "2026-12-03")
    assert e == {"score": 61, "evidence": "a b", "gate": "", "red_flags": ["skills_gap"], "screened": "2026-12-03"}
