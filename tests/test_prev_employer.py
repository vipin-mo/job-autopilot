"""'Have you worked at <company>?' -> Yes only for a past employer in
profile.json employment, matched by company_key. Made-up employers."""
import pytest

from job_scout.runner import answers_table as t


@pytest.fixture(autouse=True)
def employers(monkeypatch):
    monkeypatch.setattr(t, "PAST_EMPLOYERS", t._employer_names([
        {"company": "Initech Labs Pvt. Ltd. (Initech Learning)"}, {"company": "The University of Springfield"}]))


def Q(label):
    return {"id": "x", "label": label, "kind": "yesno", "options": ["Yes", "No"], "required": True}


def test_employer_names_include_the_brand_in_brackets():
    assert t.PAST_EMPLOYERS == ["Initech Labs Pvt. Ltd.", "Initech Learning", "The University of Springfield"]


@pytest.mark.parametrize("company,label,want", [
    ("University of Springfield", "Have you ever worked at the University of Springfield?", "Yes"),  # a past employer
    ("Globex", "Have you worked at Globex in the past in a Full-time, Part-time or Intern capacity?", "No"),
    ("Globex", "Have you ever been employed by Initech Learning?", "Yes"),      # names a past employer
    ("Initech Labs", "Have you previously worked for us?", "Yes"),               # 'Pvt. Ltd.' ignored
    ("Globex", "Are you a current or former employee of Globex?", "No"),
])
def test_prior_employment(company, label, want):
    assert t.resolve(Q(label), company=company) == want


def test_unknown_company_needs_you():
    assert isinstance(t.resolve(Q("Have you previously worked for us?")), t.NeedsHuman)


def test_other_employed_by_questions_keep_their_rules():
    v = t.resolve(Q("Have you ever been directly employed by any government or military entity?"), company="Globex")
    assert isinstance(v, t.NeedsHuman) and "government_employment" in v.why   # the government rule, not this one
    assert t.asked_employer("Have you ever been employed by any government entity?", "Globex") is None


def test_no_single_previously_employed_answer_left():
    assert "previously_employed" not in t.PROF.get("standing_answers", {})
