"""discover --url: one posting screened with the same rules as a run.
Names and text are made up; the model and sponsor lookup are faked."""
import pytest

from job_scout.runner import discover, run

OK = {"page_error": False, "posting_available": True, "role_match": True, "location_ok": True,
      "exceeds_experience": False, "explicitly_no_sponsorship": False, "pay_max_annual_usd": 150000,
      "max_experience_allowed_years": None, "max_experience_quote": "",
      "fit_score": 70, "evidence": "new grad SWE", "location": "Austin, TX", "red_flags": []}
STRONG = {"company": "Globex", "tier": "strong", "evidence": "FY25–FY26: ...", "matched_name": "Globex Inc",
          "match": "exact", "confidence": 1.0, "flags": [], "record": {"names": ["GLOBEX INC"]}}


def job(company="Globex", title="Software Engineer, New Grad"):
    return {"company": company, "title": title, "url": "https://boards.greenhouse.io/globex/jobs/1",
            "source": "greenhouse/globex", "red_flags": []}


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(run, "years_experience", lambda: 3)
    monkeypatch.setattr(discover, "NEEDS_SPONSOR", True)
    monkeypatch.setattr(discover.manual_only, "is_manual_only", lambda c: c == "Initech")


def verdict(j, **e):
    return discover.url_verdict(j, "posting text", eligibility=lambda *a: dict(OK, red_flags=[], **e),
                                lookup=lambda c: dict(STRONG, company=c), policy="balanced")


def test_capped_posting_is_skipped_with_the_quote_and_flag():
    rep = verdict(job(), max_experience_allowed_years=1,
                  max_experience_quote="Less than 12 months of professional experience")
    assert not rep["queue"]
    assert "at most 1 year(s)" in rep["gate"] and "Less than 12 months" in rep["gate"]
    assert run.EXP_CAP_FLAG in rep["red_flags"]
    assert "record" not in rep["sponsor"]


@pytest.mark.parametrize("cap", [None, 5])
def test_no_cap_or_a_higher_one_passes(cap):
    rep = verdict(job(), max_experience_allowed_years=cap)
    assert rep["queue"] and rep["gate"] is None and rep["blocked"] == []
    assert run.EXP_CAP_FLAG not in rep["red_flags"]


def test_manual_only_defense_and_low_score_block():
    assert verdict(job("Initech"))["blocked"] == ["manual-only company (apply by hand)"]
    assert verdict(job(title="Engineer, TS/SCI Clearance"))["blocked"] == ["defense/clearance: title says 'TS/SCI'"]
    assert verdict(job(), fit_score=10)["blocked"][0].startswith("fit score 10")


def test_soft_defense_term_flags_only():
    rep = verdict(job(title="Federal Solutions Engineer"))
    assert rep["queue"] and "defense_maybe" in rep["red_flags"]


def test_deny_override_blocks():
    rep = discover.url_verdict(job(), "t", eligibility=lambda *a: dict(OK, red_flags=[]),
                               lookup=lambda c: dict(STRONG, company=c, tier="deny"), policy="balanced")
    assert any(b.startswith("H1B:deny") for b in rep["blocked"])


def test_job_for_url_uses_the_fetched_listing():
    listed = [job(), {"company": "Other", "title": "x", "url": "https://jobs.lever.co/other/2"}]
    assert discover.job_for_url("https://boards.greenhouse.io/globex/jobs/1", listed)["company"] == "Globex"
    bare = discover.job_for_url("https://jobs.ashbyhq.com/nobody/3", listed)
    assert bare["company"] == "" and bare["source"] == "url"


@pytest.mark.parametrize("url", ["http://boards.greenhouse.io/x/jobs/1", "https://user@jobs.lever.co/x",
                                 "https://globex.greenhouse.io.evil.example/jobs/1"])
def test_screen_url_refuses_bad_links(url):
    with pytest.raises(SystemExit, match="refusing"):
        discover.screen_url(url, dry_run=True)


def test_cap_exempt_boost_counts_toward_the_min_score(monkeypatch):
    monkeypatch.setattr(discover, "MIN_SCORE", 40)
    exempt = dict(STRONG, cap_exempt_maybe=True)
    rep = discover.url_verdict(job(), "t", eligibility=lambda *a: dict(OK, fit_score=37, red_flags=[]),
                               lookup=lambda c: dict(exempt, company=c), policy="balanced")
    assert rep["eligibility"]["fit_score"] == 42 and rep["queue"]          # 37 + 5 passes 40
    rep = discover.url_verdict(job(), "t", eligibility=lambda *a: dict(OK, fit_score=37, red_flags=[]),
                               lookup=lambda c: dict(STRONG, company=c), policy="balanced")
    assert rep["eligibility"]["fit_score"] == 37 and not rep["queue"]
