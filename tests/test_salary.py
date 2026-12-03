"""Salary: the bottom of the posting's range, else preferences.salary
(profile.example: 150000). Cap-exempt employers skip the RUNNER_MIN_PAY rule."""
import pytest

from job_scout.runner import answerer, answers_table as t, run

SAL = {"id": "f1", "label": "Desired salary", "kind": "text", "options": [], "required": True}


def ctx(lo, hi):
    return answerer.table_context({"eligibility": {"pay_min_annual_usd": lo, "pay_max_annual_usd": hi}})


@pytest.mark.parametrize("lo,hi,want", [
    (130600, 192000, "130600"),     # a range: its bottom
    (107250, 177000, "107250"),     # even below preferences.salary
    (None, 192000, "150000"),       # one figure, no range
    (None, None, "150000"),         # nothing stated
    (180000, 180000, "150000"),     # "range" of one number
])
def test_salary_follows_the_posted_range(lo, hi, want):
    assert t.resolve(SAL, [SAL], ctx=ctx(lo, hi)) == want


def test_salary_buckets():
    f = dict(SAL, kind="select", options=["Under $100k", "$100,000 - $130,000", "$130,001 - $160,000", "$160k+"])
    assert t.resolve(f, [f], ctx=ctx(130600, 192000)) == "$130,001 - $160,000"
    assert t.resolve(f, [f], ctx=ctx(170000, 210000)) == "$160k+"
    odd = dict(f, options=["Competitive", "Negotiable"])
    assert isinstance(t.resolve(odd, [odd], ctx=ctx(130600, 192000)), t.NeedsHuman)


def test_no_context_means_no_range():
    assert t.resolve(SAL, [SAL]) == "150000"


OK = {"page_error": False, "posting_available": True, "role_match": True, "location_ok": True,
      "exceeds_experience": False, "explicitly_no_sponsorship": False, "requires_us_person": False,
      "pay_min_annual_usd": 60000, "pay_max_annual_usd": 80000, "max_experience_allowed_years": None,
      "min_experience_required_years": None, "fit_score": 70, "evidence": "research engineer",
      "location": "Boston, MA", "red_flags": []}


def test_cap_exempt_jobs_are_kept_whatever_the_pay(monkeypatch):
    monkeypatch.setattr(run, "years_experience", lambda: 3)
    assert run.gate(dict(OK, red_flags=[])).startswith("pay tops out at $80,000")
    e = dict(OK, red_flags=[])
    assert run.gate(e, cap_exempt=True) is None and run.PAY_FLAG in e["red_flags"]
    e2 = dict(OK, pay_max_annual_usd=200000, red_flags=[])
    assert run.gate(e2, cap_exempt=True) is None and run.PAY_FLAG not in e2["red_flags"]


def test_screening_asks_for_the_bottom_of_the_range():
    assert "pay_min_annual_usd" in answerer.ELIGIBILITY_SCHEMA["required"]
    assert "bottom of the stated base pay range" in answerer.ELIGIBILITY_SYSTEM
