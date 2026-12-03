"""A short company name two employers share is pinned to one legal name only
for jobs on that employer's own board (sponsor_overrides.json
"board_aliases"). Names are made up."""
import pytest

import ats_hosts
from job_scout.runner import discover
from sponsors import lookup as sponsors

OV = {"allow": [], "deny": [], "everify": {}, "cap_exempt_maybe": [],
      "board_aliases": {"workday/globex.wd1.myworkdayjobs.com": "Globex Data LLC"}}


@pytest.mark.parametrize("url,want", [
    ("https://boards.greenhouse.io/globex/jobs/1?gh_jid=1", "greenhouse/globex"),
    ("https://job-boards.greenhouse.io/Globex/jobs/1", "greenhouse/globex"),
    ("https://boards.greenhouse.io/embed/job_app?for=globex&token=1", "greenhouse/globex"),
    ("https://jobs.ashbyhq.com/globex/0f35", "ashby/globex"),
    ("https://jobs.lever.co/globex/90", "lever/globex"),
    ("https://globex.wd1.myworkdayjobs.com/External/job/X_R1", "workday/globex.wd1.myworkdayjobs.com"),
    ("https://wd3.myworkdaysite.com/recruiting/globex/Jobs/1", "workday/wd3.myworkdaysite.com/globex"),
    ("https://globex.example/careers/1", None),
    ("https://jobs.lever.co.evil.example/globex/1", None),
    ("http://jobs.lever.co/globex/1", None),
    ("https://boards.greenhouse.io/", None),
])
def test_board(url, want):
    assert ats_hosts.board(url) == want


def test_pin_applies_only_on_that_board():
    own = {"company": "Globex", "url": "https://globex.wd1.myworkdayjobs.com/External/job/X_R1"}
    other_board = {"company": "Globex", "url": "https://boards.greenhouse.io/globex/jobs/1"}
    tracker = {"company": "Globex", "url": "https://globex.example/careers/1"}
    assert sponsors.name_for(own, OV) == "Globex Data LLC"
    assert sponsors.name_for(other_board, OV) == "Globex"
    assert sponsors.name_for(tracker, OV) == "Globex"
    assert sponsors.name_for({"company": "Globex"}, OV) == "Globex"


def test_discover_looks_up_the_pinned_name(monkeypatch):
    monkeypatch.setattr(sponsors, "load_overrides", lambda path=None: OV)
    asked = []

    def fake(name):
        asked.append(name)
        return {"company": name, "tier": "strong" if name == "Globex Data LLC" else "not_found",
                "evidence": "", "matched_name": name, "match": "exact", "confidence": 1.0, "flags": []}
    jobs = [{"company": "Globex", "title": "SWE", "url": "https://globex.wd1.myworkdayjobs.com/External/job/X_R1"},
            {"company": "Globex", "title": "SWE", "url": "https://boards.greenhouse.io/globex/jobs/1"}]
    kept, skipped, _ = discover.sponsor_check(jobs, policy="balanced", lookup=fake)
    assert asked == ["Globex Data LLC", "Globex"]
    assert [j["sponsor_tier"] for j in kept] == ["strong", "not_found"]
