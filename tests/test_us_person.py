"""Postings that need a U.S. person (citizen, green card, ITAR/EAR export
control) skip a candidate whose profile says us_person_itar = "No"; the
model's red flags are limited to a fixed list. Text and names are made up."""
import pytest

import auto_apply
from job_scout.runner import answer_api, answerer, run

EXPORT_POSTING = """Software Engineer I — Globex Launch Systems
About You: 0-2 years of experience; new grads welcome.
To conform to U.S. Government export regulations (ITAR), applicant must
either be a 'U.S. person' or otherwise eligible for a federally issued
export control license."""

OK = {"page_error": False, "posting_available": True, "role_match": True, "location_ok": True,
      "exceeds_experience": False, "explicitly_no_sponsorship": False, "requires_us_person": False,
      "pay_max_annual_usd": 150000, "max_experience_allowed_years": None, "max_experience_quote": "",
      "fit_score": 70, "evidence": "new grad SWE", "location": "Austin, TX", "red_flags": []}


@pytest.fixture
def not_us_person(monkeypatch):
    monkeypatch.setattr(run, "NOT_US_PERSON", True)
    monkeypatch.setattr(run, "years_experience", lambda: 3)


def test_schema_and_prompt_ask_for_it():
    assert "requires_us_person" in answerer.ELIGIBILITY_SCHEMA["required"]
    assert answerer.ELIGIBILITY_SCHEMA["properties"]["requires_us_person"] == {"type": "boolean"}
    assert "eligible for an export control license" in answerer.ELIGIBILITY_SYSTEM
    for name in answerer.RED_FLAGS:
        assert f"  {name}: " in answerer.ELIGIBILITY_SYSTEM


def test_export_control_posting_is_skipped(not_us_person, monkeypatch, tmp_path):
    """The model's (faked) answer for the posting flows through eligibility() and gate()."""
    seen = {}

    def fake(system, prompt, schema, model=None):
        seen["prompt"] = prompt
        return dict(OK, requires_us_person=True, red_flags=["ITAR export control", "aerospace_domain"],
                    evidence="\"must either be a 'U.S. person' or otherwise eligible for ... license\"")
    monkeypatch.setattr(answer_api, "ask_structured", fake)
    e = answerer.eligibility(EXPORT_POSTING, "Globex Launch Systems", "Software Engineer I")
    assert "U.S. person" in seen["prompt"]
    assert e["red_flags"] == ["itar_export_control", "other:aerospace_domain"]
    why = run.gate(e)
    assert why.startswith("posting requires a U.S. person")


def test_a_us_person_is_not_skipped(monkeypatch):
    monkeypatch.setattr(run, "NOT_US_PERSON", False)
    assert run.gate(dict(OK, requires_us_person=True, red_flags=[])) is None


def test_no_requirement_passes(not_us_person):
    assert run.gate(dict(OK, red_flags=[])) is None
    assert run.gate({k: v for k, v in OK.items() if k != "requires_us_person"} | {"red_flags": []}) is None


@pytest.mark.parametrize("raw,want", [
    (["requires_phd", "Contract Role"], ["contract_role", "requires_phd"]),
    (["citizens_only", "onsite_five_days"], ["onsite_5_days", "us_citizen_only"]),
    (["other:heavy_infra", "requires_go_and_ruby"], ["other:heavy_infra", "other:requires_go_and_ruby"]),
    (["", None], []),
])
def test_unknown_flags_become_other(raw, want):
    assert answerer.normalize_flags(raw) == want


def test_export_flags_gate_auto_approve():
    assert {"itar_export_control", "export_control"} <= auto_apply.GATING_FLAGS


def test_gate_message_quotes_the_cap_once(not_us_person):
    quote = "0-1 years of professional experience; new grads welcome."
    e = dict(OK, max_experience_allowed_years=1, max_experience_quote=quote, red_flags=[],
             evidence='"0-1 years of professional experience; new grads welcome"; Python test automation')
    why = run.gate(e)
    assert why.count("0-1 years") == 1
    assert why.startswith("posting allows at most 1 year(s) of experience, you have 3 — ")
    e3 = dict(e, evidence='"0-1 years of professional experience"; ITAR')   # evidence quotes only the core
    assert run.gate(e3).count("0-1 years") == 1
    e2 = dict(e, evidence="Python test automation")   # evidence doesn't quote it: the cap reason does
    assert run.gate(e2).count("0-1 years") == 1 and '"0-1 years' in run.gate(e2)
