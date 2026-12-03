"""The rules taken over from the daily task's search profile (Prompt 4c
rules sync). Company names are made up, except the AWS rule, which is about
Amazon by design."""
import pytest

import defense
import fetch_jobs
from job_scout.runner import config, run


@pytest.mark.parametrize("title,keep", [
    ("Software Engineer (Contract)", False), ("Backend Contractor", False), ("Python Developer - C2C", False),
    ("Data Engineer (W2)", False), ("ML Engineer 1099", False), ("Hourly Software Developer", False),
    ("Software Engineer L5", False), ("ML Engineer, L6", False),
    ("Software Engineer L4", True), ("Software Engineer II", True), ("Software Engineer, New Grad", True),
    ("Smart Contract Software Engineer", True), ("Software Engineer, Smart-Contract Security", True),   # not contract jobs
])
def test_contract_hourly_and_level_titles(title, keep):
    assert fetch_jobs.keep(title, "Austin, TX") is keep


def test_staffing_companies_are_skipped():
    names = ["Globex Staffing", "Initech Consulting Group"]
    assert defense.staffing("Globex Staffing, Inc.", names) == "staffing / contract company (search.json staffing_companies)"
    assert defense.staffing("Globex", names) is None
    assert defense.staffing("Initech Consulting Group", []) is None
    assert config.paths.search_config()["staffing_companies"] == []            # starts empty


def test_staffing_is_rechecked_before_the_form(monkeypatch):
    monkeypatch.setattr(defense, "staffing", lambda c, names_=None: "staffing / contract company (x)" if c == "Globex Staffing" else None)
    assert run.pre_form_reason({"company": "Globex Staffing", "title": "SWE"}).startswith("staffing")
    assert run.pre_form_reason({"company": "Globex", "title": "SWE"}) is None


@pytest.mark.parametrize("company,title,skip", [
    ("Globex", "Software Engineer, Secret Cloud", True),
    ("Globex", "PEET Program Engineer", True),
    ("Amazon Web Services", "Software Development Engineer, Dedicated Cloud", True),
    ("Amazon", "SDE I - ADC", True),
    ("AWS", "Cloud Support, Dedicated Cloud", True),
    ("Globex", "Dedicated Cloud Engineer", False),          # only at Amazon / AWS
    ("Globex", "ADC Firmware Engineer", False),             # analog-to-digital, not AWS
    ("Amazon", "SDE I, Adc tools", False),                  # ADC only as the acronym
])
def test_aws_classified_cloud_terms(company, title, skip):
    assert (defense.reason(company, title, names_=[]) is not None) is skip


def test_rubric_carries_the_new_scoring():
    rubric = (config.paths.PROFILE_DIR / "rubric.md").read_text()
    assert "research roles that need a PhD or publications (also flag requires_phd)" in rubric
    assert "framework not in your CV" in rubric
    assert "## Boosts" in rubric and "new grad, early career, or 0-3 years" in rubric
    assert "gets +5 in code after screening; don't add it here" in rubric       # no double count


def test_cap_exempt_boost_is_added_in_code():
    from job_scout.runner import discover
    e = discover.boost({"cap_exempt_maybe": True}, {"fit_score": 62})
    assert e["fit_score"] == 67 and e["boosts"] == ["cap_exempt_maybe +5"]
    assert discover.boost({"cap_exempt_maybe": True}, {"fit_score": 98})["fit_score"] == 100
    assert discover.boost({}, {"fit_score": 62})["fit_score"] == 62
    assert discover.boost({"cap_exempt_maybe": False}, {"fit_score": 39})["fit_score"] == 39
