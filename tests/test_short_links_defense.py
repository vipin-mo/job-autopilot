"""Tracker short links resolved to the real job URL, and the defense /
clearance skip. No network: the redirect follower is faked. Names are made up."""
import pytest

import defense
import short_links
from job_scout.runner import discover

HOSTS = ["go.example.nyc"]
REDIRECTS = {
    "https://go.example.nyc/a": "https://jobs.ashbyhq.com/globex/1",
    "https://go.example.nyc/b": "https://globex.wd5.myworkdayjobs.com/en-US/External/job/X_R1",
    "https://go.example.nyc/dup": "https://jobs.ashbyhq.com/globex/1?utm_source=tracker",
    "https://go.example.nyc/http": "http://jobs.example.com/1",
    "https://go.example.nyc/loop": "https://go.example.nyc/a",
    "https://go.example.nyc/fake": "https://jobs.ashbyhq.com.evil.example/1",
}


def follow(url, timeout):
    if url not in REDIRECTS:
        raise OSError("connection refused")
    return REDIRECTS[url]


@pytest.fixture(autouse=True)
def short_hosts(monkeypatch):
    monkeypatch.setattr(short_links, "hosts", lambda: HOSTS)


def J(n, url, company="Globex", title="Software Engineer"):
    return {"company": company, "title": f"{title} {n}", "url": url, "source": "tracker"}


def test_is_short_and_check():
    assert short_links.is_short("https://go.example.nyc/x8?s=A")
    assert not short_links.is_short("https://go.example.nyc.evil.example/x8")
    assert not short_links.is_short("https://jobs.ashbyhq.com/globex/1")
    assert short_links.check("https://jobs.ashbyhq.com/globex/1") is None
    assert short_links.check("https://careers.globex.example/jobs/1") is None     # an employer's own site is fine
    assert "not https" in short_links.check("http://jobs.example.com/1")
    assert "another short link" in short_links.check("https://go.example.nyc/a", HOSTS)
    assert "look-alike" in short_links.check("https://jobs.ashbyhq.com.evil.example/1")


@pytest.mark.parametrize("short,ok", [
    ("https://go.example.nyc/a", True), ("https://go.example.nyc/http", False),
    ("https://go.example.nyc/loop", False), ("https://go.example.nyc/fake", False),
    ("https://go.example.nyc/gone", False),
])
def test_resolve(short, ok):
    final, why = short_links.resolve(short, follow=follow, hosts_=HOSTS)
    assert (final is not None) is ok and (why is None) is ok


def test_resolve_jobs_store_retries_and_gives_up():
    store = {}
    jobs = [J(1, "https://go.example.nyc/a"), J(2, "https://go.example.nyc/gone")]
    ok, retry, lost = short_links.resolve_jobs(jobs, store, "2026-11-28", follow=follow)
    assert [j["url"] for j in ok] == ["https://jobs.ashbyhq.com/globex/1"]
    assert ok[0]["short_url"] == "https://go.example.nyc/a"
    assert [j["short_url"] if "short_url" in j else j["url"] for j in retry] == ["https://go.example.nyc/gone"]
    assert store["https://go.example.nyc/gone"]["fails"] == 1 and "OSError" in retry[0]["short_link_error"]
    calls = []

    def counting(url, timeout):
        calls.append(url)
        return follow(url, timeout)
    for day in ("2026-11-29", "2026-11-30"):
        jobs = [J(1, "https://go.example.nyc/a"), J(2, "https://go.example.nyc/gone")]
        ok, retry, lost = short_links.resolve_jobs(jobs, store, day, follow=counting)
    assert "https://go.example.nyc/a" not in calls                  # known links aren't fetched again
    assert len(lost) == 1 and store["https://go.example.nyc/gone"]["fails"] == 3 and retry == []


def test_discover_resolves_dedupes_and_marks_seen(monkeypatch, capsys):
    store, screened = {}, []
    todo = [J(1, "https://go.example.nyc/a"), J(2, "https://go.example.nyc/dup"), J(3, "https://go.example.nyc/b"),
            J(4, "https://go.example.nyc/gone"), J(5, "https://jobs.lever.co/hooli/1", "Hooli")]
    known = {discover.norm_url("https://globex.wd5.myworkdayjobs.com/en-US/External/job/X_R1")}   # already queued
    out, counts = discover.resolve_short_links(todo, known, screened, store, follow=follow)
    assert [j["url"] for j in out] == ["https://jobs.ashbyhq.com/globex/1", "https://jobs.lever.co/hooli/1"]
    assert counts == {"resolved": 3, "retry": 1, "gave_up": 0}
    assert sorted(j["short_url"] for j in screened) == ["https://go.example.nyc/b", "https://go.example.nyc/dup"]
    keys = {j["url"] for j in discover.seen_keys(screened + out)}
    assert "https://go.example.nyc/a" in keys and "https://jobs.ashbyhq.com/globex/1" in keys   # both forms seen
    assert "retry Globex — Software Engineer 4" in capsys.readouterr().out


def test_short_link_section_lists_given_up(tmp_path, monkeypatch):
    import needs_you
    monkeypatch.setattr(needs_you, "FILE", tmp_path / "needs_you.md")
    discover.short_link_section({"https://go.example.nyc/gone": {"url": None, "fails": 3, "reason": "OSError",
                                                                  "last_try": "2026-11-30"},
                                 "https://go.example.nyc/a": {"url": "https://jobs.ashbyhq.com/globex/1", "fails": 0}})
    text = needs_you.FILE.read_text()
    assert "https://go.example.nyc/gone" in text and "go.example.nyc/a " not in text


NAMES = ["Vandelay Defense", "Initech Federal", "The Aerospace Corporation"]


SKIP, FLAG = "skip", "flag"


@pytest.mark.parametrize("company,title,want", [
    ("Vandelay Defense", "Software Engineer", SKIP),
    ("Vandelay Defense Systems, Inc.", "Software Engineer", SKIP),
    ("Initech Federal", "Data Engineer", SKIP),
    ("Aerospace", "Embedded Engineer", SKIP),                      # same company_key as The Aerospace Corporation
    ("Globex Aerospace", "Embedded Engineer", None),               # a different company
    ("Globex", "Software Engineer (TS/SCI)", SKIP),
    ("Globex", "Software Engineer, Secret Clearance Required", SKIP),
    ("Globex", "Top Secret Cleared Backend Engineer", SKIP),
    ("Globex", "Software Engineer - Public Trust", SKIP),
    ("Globex", "U.S. Person Required - Backend Engineer", SKIP),
    ("Globex", "Software Engineer (US Citizenship Required)", SKIP),
    ("Globex", "ITAR Embedded Engineer", SKIP),
    ("Globex", "Software Engineer, DoD Programs", SKIP),
    # soft terms: kept, screened as usual, flagged defense_maybe
    ("Globex", "Software Engineer, Fraud Defense", FLAG),
    ("Globex", "Threat Defense Engineer", FLAG),
    ("Globex", "Abuse Defense Engineer", FLAG),
    ("Globex", "Software Engineer, Government Products", FLAG),
    ("Globex", "Software Engineer, Federal Reserve Payments", FLAG),
    ("Globex", "Federal Solutions Engineer", FLAG),
    ("Globex", "Forward Deployed Engineer - US Government", FLAG),
    ("Globex", "Cloud Engineer, Gov Cloud", FLAG),
    ("Globex", "Software Engineer, National Security", FLAG),
    ("Globex", "Software Engineer, Public Sector", FLAG),
    ("Globex", "Software Engineer", None),
    ("Globex", "Data Governance Engineer", None),
    ("Globex", "Secrets Management Engineer", None),
])
def test_defense_skip_or_flag(company, title, want):
    got = SKIP if defense.reason(company, title, NAMES) else FLAG if defense.maybe(title) else None
    assert got == want


def test_discover_keeps_and_flags_soft_titles_without_marking_seen(monkeypatch, tmp_path):
    """The real discover loop: a soft-term job goes on to screening with the
    defense_maybe flag; only the hard-term job is skipped and marked seen."""
    import json
    jobs = [J(1, "https://jobs.lever.co/globex/1", title="Software Engineer, Fraud Defense"),
            J(2, "https://jobs.lever.co/globex/2", title="Federal Solutions Engineer"),
            J(3, "https://jobs.lever.co/globex/3", title="Engineer (TS/SCI)")]
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "latest.json").write_text(json.dumps({"jobs": jobs}))
    monkeypatch.setattr(discover.config.paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr(discover, "NEEDS_SPONSOR", True)
    monkeypatch.setattr(defense, "names", lambda: [])
    monkeypatch.setattr(discover.answerer, "assert_sandboxed", lambda: None)
    monkeypatch.setattr(discover.subprocess, "run", lambda *a, **k: None)
    for f in ("TO_APPLY", "APPROVALS", "APPLICATIONS"):
        monkeypatch.setattr(discover.auto_apply, f, tmp_path / f"{f}.json")
    monkeypatch.setattr(discover, "sponsor_check", lambda todo: (todo, [], []))
    monkeypatch.setattr(discover, "sponsor_report", lambda *a: None)
    got = {}

    class Stop(Exception):
        pass

    def stop(todo):  # capture what would be screened, then end the run
        got["todo"] = todo
        raise Stop
    monkeypatch.setattr(discover, "screen_order", stop)
    monkeypatch.setattr(discover.sys, "argv", ["discover", "--dry-run"])
    with pytest.raises(Stop):
        discover.main()
    titles = {j["title"]: j.get("red_flags") for j in got["todo"]}
    assert titles == {"Software Engineer, Fraud Defense 1": ["defense_maybe"],
                      "Federal Solutions Engineer 2": ["defense_maybe"]}


def test_defense_maybe_is_a_gating_flag():
    from auto_apply import GATING_FLAGS
    assert defense.FLAG in GATING_FLAGS


def test_defense_report(tmp_path, monkeypatch):
    monkeypatch.setattr(defense, "STORE", tmp_path / "defense.json")
    monkeypatch.setattr(defense, "REPORT", tmp_path / "defense.md")
    store = defense.add([(J(1, "https://jobs.lever.co/globex/1", title="Engineer (TS/SCI)"), "title says 'TS/SCI'")],
                        defense.load(), "2026-11-30")
    defense.add([(J(1, "https://jobs.lever.co/globex/1"), "again")], store)   # already listed: kept as is
    defense.save(store)
    md = (tmp_path / "defense.md").read_text()
    assert "Engineer (TS/SCI) 1" in md and "title says 'TS/SCI'" in md and "again" not in md
    assert defense.load() == store
