"""Languages from profile.json (profile.example: English = Native, Spanish =
Professional working proficiency)."""
import pytest

from job_scout.runner import answers_table as t


def F(label, kind="checkbox_group", options=()):
    return {"id": "f1", "label": label, "kind": kind, "options": list(options), "required": True}


def test_which_languages_checkboxes():
    f = F("Language Skill(s) (Check all that apply)", options=["English (ENG)", "French (FRE)", "Spanish (SPA)"])
    assert t.resolve(f) == ["English (ENG)", "Spanish (SPA)"]


@pytest.mark.parametrize("options,want", [
    (["Elementary", "Limited working", "Professional working", "Full professional", "Native or bilingual"],
     "Professional working"),                      # same level
    (["Basic", "Conversational", "Fluent", "Native"], "Conversational"),   # one step either way: the lower
    (["Beginner", "Native"], None),                # nothing within one step -> needs you
])
def test_level_maps_to_the_nearest_option(options, want):
    v = t.resolve(F("Spanish proficiency level", "select", options))
    if want is None:
        assert isinstance(v, t.NeedsHuman) and "no close option" in v.why
    else:
        assert v == want


def test_placeholder_level_needs_you(monkeypatch):
    monkeypatch.setattr(t, "LANGUAGES", [{"name": "Spanish", "level": "TODO_OWNER"}])
    v = t.resolve(F("Spanish proficiency level", "select", ["Basic", "Fluent"]))
    assert isinstance(v, t.NeedsHuman) and "no level for Spanish" in v.why
    assert t.resolve(F("Languages spoken", options=["Spanish", "German"])) == ["Spanish"]  # no level needed
