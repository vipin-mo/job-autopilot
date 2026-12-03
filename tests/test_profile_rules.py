"""Table rules for the employer, offer deadlines, high school and office
location questions (values from profile.example)."""
import pytest

from job_scout.runner import answers_table as t


def F(label, kind="text", options=(), required=True):
    return {"id": "f1", "label": label, "kind": kind, "options": list(options), "required": required}


@pytest.mark.parametrize("label", [
    "Where have you most recently worked?", "Current company", "Who is your current or previous employer?",
    "Current employer", "Most recent employer", "What is your previous employer?"])
def test_employer_questions_use_most_recent_employer(label):
    assert t.resolve(F(label)) == "Example Corp"


def test_any_kind_of_job_is_left_to_the_model():
    assert t.resolve(F("Most recent job of any kind (including part-time or student work)")) is None


def test_offer_deadlines():
    f = F("Do you have any, or anticipate any upcoming offer deadlines?", "radio", ["Yes", "No"])
    assert t.resolve(f) == "No"


def test_high_school_fields(monkeypatch):
    assert t.resolve(F("High School Name", "textarea")) == "Example High School"
    years = F("Year of High School Graduation", "select", ["2014", "2015", "2016", "Other"])
    assert t.resolve(years) == "2016"
    old = F("Year of High School Graduation", "select", ["2020", "2021", "Other"])
    assert t.resolve(old) == "Other"                       # 2016 isn't listed: "Other" is the true answer
    assert isinstance(t.resolve(F("High school graduation year", "select", ["2020", "2021"])), t.NeedsHuman)
    monkeypatch.setitem(t._HS, "high_school_grad_year", "TODO_OWNER")
    v = t.resolve(years)
    assert isinstance(v, t.NeedsHuman) and "high_school_grad_year" in v.why
    assert t.resolve(F("Tell us about your high school years and what shaped you", "textarea")) is None


OFFICES = ["Denver, CO", "New York, NY", "Palo Alto, CA", "Seattle, WA", "Washington, DC"]


def test_office_choice_follows_preference_order():
    # profile.example order: Seattle, SF Bay Area, New York, Remote (US)
    assert t.resolve(F("Preferred office location", "select", OFFICES)) == "Seattle, WA"
    assert t.resolve(F("Preferred office location", "select", ["Denver, CO", "New York, NY", "Palo Alto, CA"])) \
        == "Palo Alto, CA"
    group = F("What are your preferred office location(s) to work from in addition to the location you are "
              "applying to?", "checkbox_group", OFFICES)
    assert t.resolve(group) == ["Seattle, WA", "Palo Alto, CA", "New York, NY"]
    assert t.resolve(F("Preferred office location", "select", ["Denver, CO", "Washington, DC"])) is None
    assert t.resolve(F("Preferred work location")) == "Seattle, SF Bay Area, New York, Remote (US)"
