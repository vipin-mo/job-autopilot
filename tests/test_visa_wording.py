"""Free-text answers mention visa / immigration status only where the
question is about work authorization. Made-up notes."""
import pytest

from job_scout.runner import answerer

NOTES = """# Notes
## Earliest start date
- March 3, 2027, or the start date on my work permit if later. The card is pending.

## Other
- Something else.
"""


@pytest.fixture(autouse=True)
def notes(tmp_path, monkeypatch):
    (tmp_path / "notes.md").write_text(NOTES)
    monkeypatch.setattr(answerer.paths, "PROFILE_DIR", tmp_path)


def F(label, kind="textarea"):
    return {"id": "f1", "label": label, "kind": kind, "options": [], "required": True}


def test_availability_sentences_are_read_verbatim():
    assert answerer.availability_sentences() == [
        "March 3, 2027, or the start date on my work permit if later.", "The card is pending."]


@pytest.mark.parametrize("label,text,ok", [
    ("Why Globex?", "I like distributed systems. I am on OPT and need H-1B sponsorship later.", False),
    ("Why Globex?", "I like databases and want to opt in to on-call.", True),      # 'opt in' is not OPT
    ("Why Globex?", "My F-1 status lets me start soon.", False),
    ("Will you require visa sponsorship? Please explain.", "Yes: I will need H-1B sponsorship after OPT.", True),
    ("Describe your work authorization", "I am on F-1 OPT.", True),
    ("When can you start?", "March 3, 2027, or the start date on my work permit if later.", True),
    ("Additional information", "I build data tools. The card is pending.", True),
    ("When can you start?", "In March, once my OPT EAD arrives.", False),              # edited: not allowed
    ("Additional information", "March 3, 2027, or the start date on my work permit, if later.", False),
])
def test_visa_check(label, text, ok):
    assert (answerer.visa_problem(F(label), text) is None) is ok


def test_answer_rejects_it(monkeypatch):
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: "I want to build compilers. I need sponsorship.")
    answers, needs = answerer.answer([F("Why Globex?")], "posting", "Globex", "SWE")
    assert answers == {} and "visa / immigration" in needs[0]["why"]


def test_prompt_carries_the_rule_and_the_sentence(monkeypatch):
    got = {}
    monkeypatch.setattr(answerer.answer_api, "ask", lambda p, **k: got.setdefault("p", p) and "ok")
    answerer._ask_field(F("Why Globex?"), "posting", "Globex", "SWE")
    assert "Never mention visa, OPT" in got["p"] and "The card is pending." in got["p"]
