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
    "https://go.example.nyc/own": "https://careers.globex.example/jobs/1",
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
    assert "not a job site (ATS): careers.globex.example" in short_links.check("https://careers.globex.example/jobs/1")
    assert "not https" in short_links.check("http://jobs.example.com/1")
    assert "another short link" in short_links.check("https://go.example.nyc/a", HOSTS)
    assert "look-alike" in short_links.check("https://jobs.ashbyhq.com.evil.example/1")


@pytest.mark.parametrize("short,ok,terminal", [
    ("https://go.example.nyc/a", True, False), ("http://go.example.nyc/a", True, False),   # asked over https
    ("https://go.example.nyc/http", False, True), ("https://go.example.nyc/loop", False, True),
    ("https://go.example.nyc/fake", False, True), ("https://go.example.nyc/own", False, True),
    ("https://go.example.nyc/gone", False, False),                 # no answer: retried next run
])
def test_resolve(short, ok, terminal):
    final, why, dest = short_links.resolve(short, follow=follow, hosts_=HOSTS)
    assert (final is not None) is ok and (why is None) is ok and bool(dest) is terminal


def test_plain_http_hop_and_redirect_cap(monkeypatch):
    import urllib.error
    import urllib.request
    h = short_links._Redirects()
    req = urllib.request.Request("https://go.example.nyc/a")
    with pytest.raises(short_links.Refused, match="plain-http"):
        h.redirect_request(req, None, 302, "Found", {}, "http://jobs.lever.co/globex/1")
    assert h.redirect_request(req, None, 302, "Found", {}, "https://jobs.lever.co/globex/1") is not None
    assert short_links._Redirects.max_redirections == short_links.MAX_REDIRECTS == 5

    def too_many(req, timeout):  # what urllib raises once it stops following
        raise urllib.error.HTTPError(req.full_url, 302, "redirect loop", {}, None)
    monkeypatch.setattr(short_links._OPENER, "open", too_many)
    final, why, dest = short_links.resolve("https://go.example.nyc/a", hosts_=HOSTS)
    assert final is None and "more than 5 redirects" in why and dest


def test_off_ats_link_goes_to_needs_you_at_once(tmp_path, monkeypatch):
    import needs_you
    monkeypatch.setattr(needs_you, "FILE", tmp_path / "needs_you.md")
    store = {}
    ok, retry, lost = short_links.resolve_jobs([J(1, "https://go.example.nyc/own")], store, "2026-11-30",
                                               follow=follow)
    assert ok == [] and retry == [] and len(lost) == 1
    e = store["https://go.example.nyc/own"]
    assert e["host"] == "careers.globex.example" and e["fails"] == 0 and short_links.given_up(e)
    off = {}
    assert discover.off_site.add(lost, store, off, "2026-11-30") == 1   # ranked in off_site.md instead
    assert off["https://go.example.nyc/own"]["host"] == "careers.globex.example"
    discover.short_link_section(store, n_off_site=1)
    text = needs_you.FILE.read_text()
    assert "1 tracker job(s) on careers sites" in text and "careers.globex.example" not in text


def test_each_short_link_counts_once_per_run():
    store, calls = {}, []

    def counting(url, timeout):
        calls.append(url)
        return follow(url, timeout)
    jobs = [J(i, "https://go.example.nyc/gone") for i in range(3)] + [J(9, "https://go.example.nyc/a"),
                                                                       J(8, "https://go.example.nyc/a")]
    ok, retry, lost = short_links.resolve_jobs(jobs, store, "2026-11-30", follow=counting)
    assert sorted(calls) == ["https://go.example.nyc/a", "https://go.example.nyc/gone"]
    assert store["https://go.example.nyc/gone"]["fails"] == 1 and len(retry) == 3 and len(ok) == 2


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


def test_a_duplicate_never_marks_the_kept_copy_seen():
    """A tracker short link resolving to a board job's exact URL: the board
    copy is kept (not screened yet this run), the tracker copy is a duplicate.
    Marking the duplicate seen must not mark the board job's URL."""
    board = {"company": "Globex", "title": "Engineer", "url": "https://jobs.ashbyhq.com/globex/1"}
    dup = {"company": "Globex", "title": "New Grad: Engineer", "url": "https://jobs.ashbyhq.com/globex/1",
           "short_url": "https://go.example.nyc/a"}
    other = {"company": "Hooli", "title": "Engineer", "url": "https://jobs.lever.co/hooli/2"}
    keys = [j["url"] for j in discover.to_mark_seen([dup, other], pending=[board])]
    assert keys == ["https://jobs.lever.co/hooli/2", "https://go.example.nyc/a"]
    assert [j["url"] for j in discover.to_mark_seen([dup], pending=[])] == [
        "https://jobs.ashbyhq.com/globex/1", "https://go.example.nyc/a"]   # once screened, both forms


def test_short_link_section_lists_given_up(tmp_path, monkeypatch):
    import needs_you
    monkeypatch.setattr(needs_you, "FILE", tmp_path / "needs_you.md")
    discover.short_link_section({"https://go.example.nyc/gone": {"url": None, "fails": 3, "reason": "OSError",
                                                                  "last_try": "2026-11-30"},
                                 "https://go.example.nyc/a": {"url": "https://jobs.ashbyhq.com/globex/1", "fails": 0}})
    text = needs_you.FILE.read_text()
    assert "https://go.example.nyc/gone" in text and "go.example.nyc/a " not in text


NAMES = ["Vandelay Defense", "Initech Federal", "The Orbital Works Corporation"]


SKIP, FLAG = "skip", "flag"


@pytest.mark.parametrize("company,title,want", [
    ("Vandelay Defense", "Software Engineer", SKIP),
    ("Vandelay Defense Systems, Inc.", "Software Engineer", SKIP),
    ("Initech Federal", "Data Engineer", SKIP),
    ("Orbital Works", "Embedded Engineer", SKIP),                    # same company_key as The Orbital Works Corporation
    ("Globex Orbital", "Embedded Engineer", None),                 # a different company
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


def test_auto_approve_holds_gating_flags(capsys):
    from auto_apply import GATING_FLAGS
    added = [dict(J(1, "https://jobs.lever.co/globex/1"), red_flags=[]),
             dict(J(2, "https://jobs.lever.co/globex/2"), red_flags=["defense_maybe"]),
             dict(J(3, "https://jobs.lever.co/globex/3"), red_flags=["no_h1b_history", "h1b_declining"]),
             dict(J(4, "https://jobs.lever.co/globex/4"), red_flags=["h1b_declining"])]   # info only
    approvals = {}
    held = discover.auto_approve(added, approvals)
    assert sorted(a["url"] for a in approvals.values()) == ["https://jobs.lever.co/globex/1",
                                                           "https://jobs.lever.co/globex/4"]
    assert [j["title"] for j in held] == ["Software Engineer 2", "Software Engineer 3"]
    assert "not auto-approved (defense_maybe)" in capsys.readouterr().out
    for flag in GATING_FLAGS:   # every gating flag holds a job
        assert discover.auto_approve([dict(J(5, "https://jobs.lever.co/globex/5"), red_flags=[flag])], {})


def test_limits_come_from_env(monkeypatch):
    import importlib
    from sponsors import lookup as L
    assert (short_links.MAX_FAILS, L.FUZZY_MIN, L.DECLINE_RATIO) == (3, 0.92, 0.5)   # defaults unchanged
    monkeypatch.setenv("SHORT_LINK_MAX_FAILS", "5")
    monkeypatch.setenv("SPONSOR_FUZZY_MIN", "0.95")
    monkeypatch.setenv("SPONSOR_DECLINE_RATIO", "0.4")
    try:
        importlib.reload(short_links)
        importlib.reload(L)
        assert (short_links.MAX_FAILS, L.FUZZY_MIN, L.DECLINE_RATIO) == (5, 0.95, 0.4)
    finally:
        monkeypatch.undo()
        importlib.reload(short_links)
        importlib.reload(L)
    assert discover.MAX_LOAD_FAILS == int(discover.config.get("RUNNER_MAX_LOAD_FAILS", "3"))
