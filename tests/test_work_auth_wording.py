"""'Currently authorized' wording uses work_auth.currently_authorized; other
wording uses authorized_to_work."""
import pytest

from job_scout.runner import answers_table as t


@pytest.fixture
def not_yet(monkeypatch):
    monkeypatch.setitem(t.P, "authorized", "Yes")
    monkeypatch.setitem(t.P, "authorized_now", "No")


@pytest.mark.parametrize("label,want", [
    ("Are you legally authorized to work in the United States?", "Yes"),
    ("Are you authorized to work in the country for which you are applying?", "Yes"),
    ("Are you currently authorized to work in the US?", "No"),
    ("Could you confirm you are currently authorized to work in the country to which you are applying?", "No"),
    ("Are you authorized to work in the US at this time?", "No"),
    ("Are you authorised to work here right now?", "No"),
    ("As of today, are you authorized to work in the U.S.?", "No"),
])
def test_wording_picks_the_profile_key(not_yet, label, want):
    f = {"id": "f1", "label": label, "kind": "yesno", "options": ["Yes", "No"], "required": True}
    assert t.resolve(f, [f]) == want


def test_sponsorship_wording_is_unaffected(not_yet):
    f = {"id": "f1", "label": "Are you currently authorized to work without sponsorship?", "kind": "radio",
         "options": ["Yes", "No"], "required": True}
    assert t.resolve(f, [f]) == "No"          # profile.example needs_sponsorship = Yes


def test_example_profile_has_the_key():
    assert t.PROF["work_auth"]["currently_authorized"] == "Yes"
