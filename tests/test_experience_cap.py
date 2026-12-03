"""Postings that cap PRIOR experience ("less than 12 months") skip a candidate
who has more (profile.json years_experience). Text and names are made up."""
import pytest

import auto_apply
from job_scout.runner import answerer, run

CAPPED_POSTING = """Software Engineer 1 — Globex Early Career
Qualifications
- BS/MS in Computer Science or equivalent
- Less than 12 months of relevant professional work experience (internships don't count)
- Experience with Java or Python"""

OK = {"page_error": False, "posting_available": True, "role_match": True, "location_ok": True,
      "exceeds_experience": False, "explicitly_no_sponsorship": False, "pay_max_annual_usd": 200000,
      "max_experience_allowed_years": None, "max_experience_quote": "",
      "fit_score": 70, "evidence": "new grad SWE", "location": "Austin, TX", "red_flags": []}


@pytest.fixture
def three_years(monkeypatch):
    monkeypatch.setattr(run, "years_experience", lambda: 3)


def test_example_profile_has_years_experience():
    assert run.config.paths.profile()["years_experience"] == 3
    assert run.years_experience() == 3


@pytest.mark.parametrize("cap,skipped", [(1, True), (2, True), (2.5, True), (3, False), (5, False), (None, False)])
def test_gate_skips_a_cap_below_your_experience(three_years, cap, skipped):
    e = dict(OK, max_experience_allowed_years=cap, max_experience_quote="no more than N years", red_flags=[])
    why = run.gate(e)
    assert (why is not None) is skipped
    assert (run.EXP_CAP_FLAG in e["red_flags"]) is skipped


def test_no_years_in_profile_means_no_cap_check(monkeypatch):
    monkeypatch.setattr(run, "years_experience", lambda: None)
    assert run.gate(dict(OK, max_experience_allowed_years=1, red_flags=[])) is None


def test_capped_posting_end_to_end(three_years, monkeypatch, tmp_path):
    """The model reads the posting (faked here with the answer it is told to
    give); gate() then skips the job, quoting the posting."""
    seen = {}

    def fake_model(system, prompt, schema, model=None):
        seen.update(system=system, prompt=prompt, schema=schema)
        assert "Less than 12 months of relevant professional work experience" in prompt
        return dict(OK, max_experience_allowed_years=1, red_flags=[],
                    max_experience_quote="Less than 12 months of relevant professional work experience")
    monkeypatch.setattr(answerer.answer_api, "ask_structured", fake_model)
    e = answerer.eligibility(CAPPED_POSTING, "Globex", "Software Engineer 1")
    why = run.gate(e)
    assert why.startswith('posting allows at most 1 year(s) of experience, you have 3: '
                          '"Less than 12 months of relevant professional work experience"')
    assert e["red_flags"] == ["exp_cap_exceeded"]
    # the schema asks for the cap and its quote, and the prompt says how to read it
    assert {"max_experience_allowed_years", "max_experience_quote"} <= set(seen["schema"]["required"])
    assert seen["schema"]["properties"]["max_experience_allowed_years"]["type"] == ["number", "null"]
    for rule in ('"less than 12 months" -> 1', '"0-1 years" -> 1', '"no more than 2 years" -> 2',
                 "Internships"):
        assert rule in seen["system"]


def test_exp_cap_exceeded_is_a_gating_flag():
    assert run.EXP_CAP_FLAG in auto_apply.GATING_FLAGS


@pytest.mark.parametrize("need,skipped", [(2, False), (3, False), (4, True), (None, False)])
def test_minimum_years_is_compared_in_code(three_years, need, skipped):
    """'2–4 years with a Master's' -> 2, below the cap of 3: kept."""
    e = dict(OK, min_experience_required_years=need, min_experience_quote="plus N years of experience", red_flags=[])
    why = run.gate(e)
    assert (why is not None) is skipped
    if skipped:
        assert why.startswith("requires 4+ years of experience (your cap is 3)")


def test_senior_flag_is_about_level_only(three_years):
    assert run.gate(dict(OK, exceeds_experience=True, red_flags=[])).startswith("senior-level role")


def test_schema_and_prompt_ask_for_the_minimum():
    assert {"min_experience_required_years", "min_experience_quote"} <= set(answerer.ELIGIBILITY_SCHEMA["required"])
    assert "A range counts by its low end" in answerer.ELIGIBILITY_SYSTEM
    assert "<candidate_degree>" in answerer.ELIGIBILITY_SYSTEM


def test_screen_log_is_appended(tmp_path):
    from job_scout.runner import discover
    rows = [discover.screen_record({"company": "Globex", "title": "SWE", "url": "https://x"}, dict(OK), "why")]
    discover.save_screened(rows, tmp_path / "s.jsonl")
    import json
    got = [json.loads(line) for line in (tmp_path / "s.jsonl").read_text().splitlines()]
    assert got[0]["gate"] == "why" and got[0]["eligibility"]["fit_score"] == 70 and rows == []
