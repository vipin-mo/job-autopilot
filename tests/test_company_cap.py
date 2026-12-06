"""Per-company application cap (company_cap.py). Made-up companies and dates."""
import datetime as dt
import json
import subprocess
import sys

import pytest

import company_cap
from job_scout.runner import config, run

TODAY = dt.date(2026, 12, 6)


def ago(n):
    return (TODAY - dt.timedelta(days=n)).isoformat()


def attempt(company, title, days, status="submitted", url=None):
    url = url or f"https://jobs.lever.co/{company.lower().replace(' ', '')}/{title.lower().replace(' ', '-')}"
    return {"key": url, "url": url, "company": company, "title": title, "status": status, "date": ago(days) + "T10:00:00"}


def usage(log=(), manual=None, caps=None, aliases=None):
    return company_cap.Usage(today=TODAY, log=list(log), manual=manual or {}, aliases=aliases or {},
                             config={"company_caps": caps or {}}, cap=2, window=30)


@pytest.mark.parametrize("days,counted", [(0, True), (29, True), (30, False), (31, False)])
def test_window_edges(days, counted):
    assert usage([attempt("Globex", "SWE", days)]).used("Globex") == (1 if counted else 0)


def test_names_and_aliases_are_one_company():
    log = [attempt("Stripe", "SWE", 3), attempt("Stripe, Inc.", "MLE", 5), attempt("stripe", "SRE", 7)]
    assert usage(log).used("STRIPE INC") == 3
    u = usage([attempt("Globex Systems", "SWE", 2), attempt("Globex", "MLE", 4)], aliases={"globex systems": "globex"})
    assert u.used("Globex") == 2


def test_manual_applications_count_once():
    manual = {"globex::swe": {"company": "Globex", "title": "SWE", "date": ago(2), "via": "linkedin"},
              "globex::mle": {"company": "Globex", "title": "MLE", "date": ago(40), "via": "other"}}   # outside
    assert usage([], manual).used("Globex") == 1
    both = usage([attempt("Globex", "SWE", 2)], manual)            # the same job logged both ways
    assert both.used("Globex") == 1


def test_unverified_counts_and_blocked_does_not():
    log = [attempt("Globex", "SWE", 1, "unverified"), attempt("Globex", "MLE", 1, "blocked"),
           attempt("Globex", "SRE", 1, "failed")]
    assert usage(log).used("Globex") == 1


def test_one_job_tried_twice_counts_once():
    log = [attempt("Globex", "SWE", 3, "unverified"), attempt("Globex", "SWE", 2, "submitted")]
    assert usage(log).used("Globex") == 1


def test_per_company_override():
    log = [attempt("Initech", "SWE", 1), attempt("Initech", "MLE", 2)]
    assert usage(log).reached("Initech").startswith("company cap reached (2/2 in 30d")
    assert usage(log, caps={"Initech": 3}).reached("Initech") is None
    assert usage(log, caps={"Initech, Inc.": 3}).cap("initech") == 3          # override keys normalized too


def test_highest_score_wins_when_over_the_cap():
    u = usage([attempt("Globex", "Old", 10)])                      # 1 of 2 used
    work = [{"company": "Globex", "title": "A", "url": "u/a", "score": 90},
            {"company": "Initech", "title": "B", "url": "u/b", "score": 80},
            {"company": "Globex, Inc.", "title": "C", "url": "u/c", "score": 70}]
    out, held = company_cap.hold(work, u)                           # the list comes sorted by score
    assert [j["title"] for j in out] == ["A", "B"]
    assert held == [{"company": "Globex, Inc.", "title": "C", "url": "u/c", "used": 1, "cap": 2,
                     "frees_on": (TODAY + dt.timedelta(days=20)).isoformat()}]   # the 10-day-old one expires


def test_labels():
    u = usage([attempt("Globex", "SWE", 5), attempt("Globex", "MLE", 1)])
    assert u.label("Globex") == "[Globex 2/2 in 30d]"
    assert u.slots("Globex") == f"0 of 2 left (frees {(TODAY + dt.timedelta(days=25)).isoformat()})"
    assert u.slots("Initech") == "2 of 2 left"
    assert u.companies() == [("globex", "Globex", 2, 2, ago(1))]


def test_presubmit_recheck_blocks(monkeypatch):
    got = []
    monkeypatch.setattr(run, "record", lambda url, status, note, dry: got.append((status, note)) or status)
    at_cap = usage([attempt("Globex", "A", 1), attempt("Globex", "B", 2)])
    monkeypatch.setattr(run.company_cap, "Usage", lambda: at_cap)
    assert run.cap_block_before_submit({"company": "Globex", "url": "u"}, dry=False) == "blocked"
    assert got == [("blocked", "company cap reached")]
    assert run.cap_block_before_submit({"company": "Initech", "url": "u"}, dry=False) is None


def test_before_the_form_a_capped_job_is_held_not_skipped(monkeypatch):
    at_cap = usage([attempt("Globex", "A", 1), attempt("Globex", "B", 2)])
    monkeypatch.setattr(run.company_cap, "Usage", lambda: at_cap)
    monkeypatch.setattr(run, "skip", lambda *a: pytest.fail("a capped job must stay approved"))
    monkeypatch.setattr(run, "pre_form_reason", lambda job: None)
    assert run.skip_before_form({"company": "Globex", "title": "C", "url": "u"}, dry=False) == "held"


def test_next_holds_the_extra_job(tmp_path):
    data = config.paths.DATA_DIR
    data.mkdir(parents=True, exist_ok=True)
    urls = [f"https://jobs.lever.co/globex/{i}" for i in range(3)]
    (data / "to_apply.json").write_text(json.dumps(
        [{"company": "Globex", "title": f"Role {i}", "url": u, "score": 90 - i} for i, u in enumerate(urls)]))
    (data / "approvals.json").write_text(json.dumps({u: {"decision": "approve", "url": u, "company": "Globex",
                                                         "title": "x", "date": "2026-12-01"} for u in urls}))
    (data / "apply_log.json").write_text(json.dumps([attempt("Globex", "Earlier", 0)]))
    try:
        out = subprocess.run([sys.executable, str(config.ROOT / "job_scout" / "auto_apply.py"), "next"],
                             capture_output=True, text=True, env=config.child_env(), check=True).stdout
        d = json.loads(out)
        assert [j["title"] for j in d["jobs"]] == ["Role 0"]                       # 1 used + 1 handed out = 2
        assert [h["title"] for h in d["held_for_company_cap"]] == ["Role 1", "Role 2"]
        assert d["held_for_company_cap"][0]["cap"] == 2 and d["held_for_company_cap"][0]["used"] == 1
    finally:
        for f in ("to_apply.json", "approvals.json", "apply_log.json"):
            (data / f).unlink(missing_ok=True)


def test_approve_warns_and_lists_the_held_jobs(capsys):
    import auto_apply
    queue = [{"company": "Globex", "title": f"Role {i}", "url": f"https://jobs.lever.co/globex/{i}", "score": 90 - i}
             for i in range(3)]
    approvals = {j["url"]: {"decision": "approve"} for j in queue}
    held = auto_apply.warn_caps(queue, approvals, [], usage([attempt("Globex", "Earlier", 3)]))
    out = capsys.readouterr().out
    assert "Globex: 1 used + 3 approved = 4 > cap 2" in out
    assert [h["title"] for h in held] == ["Role 1", "Role 2"] and "held  Globex — Role 2" in out


def test_by_hand_lists_show_the_slots_left(monkeypatch):
    import off_site
    one_used = usage([attempt("Globex", "A", 4)])
    monkeypatch.setattr(company_cap, "Usage", lambda: one_used)
    md = off_site.render({"k": {"company": "Globex", "title": "SWE", "posted": TODAY.isoformat(), "dest": "https://x/1"}},
                         lambda c: {"tier": "strong", "flags": []}, TODAY)
    assert "| Cap |" in md and "1 of 2 left" in md
