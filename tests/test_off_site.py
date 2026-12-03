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
             "c": {"dest": "https://careers.globex.example/3", "posted": "2026-10-01"},      # old, but a listed host
             "d": {"dest": "https://careers.globex.example/4", "posted": "2026-12-01", "score": 50},
             "e": {"dest": "https://jobs.initech.example/5", "posted": "2026-12-02"},         # host not listed
             "f": {"dest": "https://careers.globex.example/6", "posted": "2026-12-02", "gate": "posting closed"}}
    got = off_site.pending(store, 10, ["globex.example"], today)
    assert [e["dest"][-1] for e in got] == ["2", "1", "3"]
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


def test_page_date_closed_and_listed_hosts(monkeypatch):
    import datetime as dt
    today = dt.date(2026, 12, 3)
    monkeypatch.setattr(off_site, "hosts", lambda: ["globex.example"])
    e = {"company": "Globex", "title": "t", "posted": "2026-10-01", "dest": "https://careers.globex.example/1"}
    assert off_site.current(e, today)                         # tracker date too old: kept (listed host)
    off_site.record_screen(e, {"fit_score": 55, "evidence": "", "posted_date": "2026-11-28"}, None, "2026-12-03")
    assert off_site.posted(e) == "2026-11-28" and off_site.age_days(e, today) == 5
    other = {"company": "Initech", "title": "t", "posted": "2026-10-01", "dest": "https://jobs.initech.example/2"}
    assert not off_site.current(other, today)                 # not listed: the age limit applies
    gone = {"company": "Globex", "title": "t", "posted": "2026-12-01", "dest": "https://careers.globex.example/3"}
    off_site.record_screen(gone, {"fit_score": 0, "evidence": "", "posted_date": ""}, "posting closed")
    assert not off_site.current(gone, today) and "page_posted" not in gone
    md = off_site.render({"1": e, "2": other, "3": gone}, lambda c: {"tier": "strong", "flags": []}, today)
    assert "2026-11-28 (page)" in md and "1 listed; 1 older than 30 days not shown; 1 closed" in md


def test_screening_reads_the_page_date():
    from job_scout.runner import answerer
    assert "posted_date" in answerer.ELIGIBILITY_SCHEMA["required"]
    assert "count back from <today>" in answerer.ELIGIBILITY_SYSTEM


GH = {"company": "Globex Systems", "title": "SWE", "posted": "2026-11-20", "source": "tracker",
      "dest": "https://www.globex.example/company/careers?gh_jid=6224936004"}


def test_gh_jid_and_candidates():
    assert off_site.gh_jid(GH["dest"]) == "6224936004"
    assert off_site.gh_jid("https://www.globex.example/careers?gh_jid=abc") is None
    assert off_site.board_candidates(GH, ["acme", "globexsys", "initech"]) == [
        "globexsys", "globexsystems", "globex", "globex-systems"]
    many = dict(GH, company="Globex Systems Labs", dest="https://careers.globexlabs.example/x?gh_jid=1")
    got = off_site.board_candidates(many, ["globexsystemslabs", "globexlabs", "glob", "globex1", "globex2", "gx"])
    assert len(got) == off_site.GH_MAX_TRIES and got[:2] == ["globexsystemslabs", "globexlabs"]


def test_converted_only_on_an_exact_job_id():
    calls = []

    def get(url):
        calls.append(url)
        if "/globex/" in url:
            return {"id": 6224936004, "title": "SWE"}
        if "/globexsystems/" in url:
            return {"id": 999}                 # a board, but not this job
        raise off_site.urllib.error.HTTPError(url, 404, "nf", None, None)
    store = {"s1": dict(GH), "s2": dict(GH, dest="https://www.initech.example/c?x=1")}
    done = off_site.convert_gh(store, [], get, "2026-12-03")
    assert [e["greenhouse_url"] for e in done] == ["https://job-boards.greenhouse.io/globex/jobs/6224936004"]
    assert len(calls) <= off_site.GH_MAX_TRIES and calls[0].endswith("/globexsystems/jobs/6224936004")
    assert off_site.convert_gh(store, [], get) == []          # tried once only
    assert off_site.to_screen(store) == [{"company": "Globex Systems", "title": "SWE",
                                          "url": "https://job-boards.greenhouse.io/globex/jobs/6224936004",
                                          "posted": "2026-11-20", "source": "tracker", "red_flags": [],
                                          "from_off_site": "s1"}]
    store["s1"]["moved"] = "2026-12-04"
    assert off_site.to_screen(store) == []
    assert "6224936004" not in off_site.render(store)                          # left the off-site list


def test_no_match_stays_off_site():
    store = {"s1": dict(GH)}
    off_site.convert_gh(store, [], lambda url: {"id": 1})
    assert "greenhouse_url" not in store["s1"] and store["s1"]["gh_checked"]


def test_a_match_teaches_the_board_for_that_site():
    def get(url):
        if "/globexsystems/" in url:
            return {"id": int(url.rsplit("/", 1)[1])}
        raise off_site.urllib.error.HTTPError(url, 404, "nf", None, None)
    store = {"a": dict(GH, company="Globex", dest="https://www.globex.example/c?gh_jid=11"),   # tries only "globex"
             "b": dict(GH, dest="https://www.globex.example/c?gh_jid=22")}                     # finds globexsystems
    done = off_site.convert_gh(store, [], get)
    assert sorted(e["greenhouse_url"] for e in done) == [
        "https://job-boards.greenhouse.io/globexsystems/jobs/11", "https://job-boards.greenhouse.io/globexsystems/jobs/22"]
    assert all(len(e["gh_tried"]) <= off_site.GH_MAX_TRIES for e in store.values())
