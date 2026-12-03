"""Answer guards: no catch-all guesses on required choice fields, essays that
know the uploaded résumé, placeholders never shown to the model. Made-up data."""
import pytest

from job_scout.runner import answerer

SEL = {"id": "f1", "kind": "select", "required": True, "label": "Year of High School Graduation",
       "options": ["2012", "2013", "Other"]}


@pytest.mark.parametrize("f,val,guess", [
    (SEL, "Other", True),
    (dict(SEL, required=False), "Other", False),
    (dict(SEL, label="How did you hear about this opportunity?"), "Other", False),
    (dict(SEL, label="Lead source"), "Other", False),
    (dict(SEL, label="Please tell us how you heard about this opportunity."), "Other", False),
    (SEL, "2013", False),
    (dict(SEL, kind="combobox"), "Select one", True),
    (dict(SEL, kind="radio"), "Other (please specify)", True),
    (dict(SEL, kind="checkbox_group"), ["Python", "Other"], True),
    (dict(SEL, kind="text"), "Other", False),
    (dict(SEL, kind="radio"), "None of the above; I am a citizen of a different country", False),
])
def test_is_guess(f, val, guess):
    assert answerer.is_guess(f, val) is guess


def test_model_guess_on_a_required_select_needs_you(monkeypatch):
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: "Other")
    answers, needs = answerer.answer([SEL], "posting", "Globex", "SWE")
    assert answers == {} and needs[0]["id"] == "f1" and "catch-all" in needs[0]["why"]


CV = """# CV
## 5. Projects
### 5.1 lantern-db — a key-value store ✅
### 5.2 Orbit Planner (OPL) — trip planner ✅
## 6. Coursework
### 6a. Compilers — a toy compiler
## 7. Skills
### Python
"""
RESUME = "Sam Example\nPROJECTS\nlantern-db: a key-value store in Go\n"
ESSAY = {"id": "f2", "kind": "textarea", "required": True,
         "label": "Tell us one thing that's not on your resume that you're proud of."}


@pytest.fixture
def cv(tmp_path, monkeypatch):
    (tmp_path / "cv.md").write_text(CV)
    monkeypatch.setattr(answerer.paths, "PROFILE_DIR", tmp_path)


def test_cv_items(cv):
    assert answerer.cv_items() == [["lantern-db"], ["Orbit Planner", "OPL"], ["Compilers"]]


def test_not_on_resume_answer_must_avoid_resume_items(cv, monkeypatch):
    seen = {}

    def ask(f, posting, company, title, resume_text=None, *rest):
        seen["resume"] = resume_text
        return "I'm proud of lantern-db, my key-value store."
    monkeypatch.setattr(answerer, "_ask_field", ask)
    answers, needs = answerer.answer([ESSAY], "posting", "Globex", "SWE", resume_text=RESUME)
    assert seen["resume"] == RESUME
    assert answers == {} and "lantern-db, already on the uploaded résumé" in needs[0]["why"]
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: "I'm proud of Orbit Planner (OPL), a trip planner.")
    answers, needs = answerer.answer([ESSAY], "posting", "Globex", "SWE", resume_text=RESUME)
    assert needs == [] and "Orbit Planner" in answers["f2"]["value"]


def test_not_on_resume_without_resume_text_needs_you(cv, monkeypatch):
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: pytest.fail("model must not be asked"))
    answers, needs = answerer.answer([ESSAY], "posting", "Globex", "SWE", resume_text=None)
    assert answers == {} and "not on your résumé" in needs[0]["why"]


def test_prompt_carries_the_uploaded_resume_and_location_order(monkeypatch):
    got = {}
    monkeypatch.setattr(answerer.answer_api, "ask", lambda prompt, **k: got.setdefault("p", prompt) and "Hello")
    answerer._ask_field(dict(ESSAY, label="Why Globex?"), "posting", "Globex", "SWE", resume_text=RESUME)
    p = got["p"]
    assert f"<uploaded_resume>\n{RESUME}" in p and "does not appear in <uploaded_resume>" in p
    assert "preferred_locations in that order" in p and "most_recent_employer" in p


def test_placeholders_never_reach_the_model():
    prof = {"a": "TODO_OWNER", "b": ["x", "TODO_OWNER"], "c": {"d": "TODO_OWNER", "e": "ok"}, "f": "see TODO_OWNER"}
    assert answerer._drop_placeholders(prof) == {"a": None, "b": ["x", None], "c": {"d": None, "e": "ok"},
                                                 "f": "see TODO_OWNER"}
