"""GPA is typed only into REQUIRED fields, from profile.json, never converted."""
import pytest

from job_scout.runner import answerer, answers_table as t, workday

NeedsHuman = t.NeedsHuman
MASTERS = {"school": "Example State", "degree": "Master of Science", "gpa": "3.6", "gpa_scale": "4.0"}
BACHELORS = {"school": "Sample College", "degree": "Bachelor of Science", "gpa": "3.4", "gpa_scale": "4.0"}


def F(label, required=True, kind="text", options=None, id_="g"):
    return {"id": id_, "label": label, "kind": kind, "required": required, "options": options or []}


@pytest.fixture
def two_degrees(monkeypatch):
    monkeypatch.setattr(t, "EDUCATION", [MASTERS, BACHELORS])


def test_required_gpa_uses_first_degree(two_degrees):
    f = F("GPA")
    assert t.resolve(f, [f]) == "3.6"
    f = F("Cumulative grade point average (4.0 scale)")
    assert t.resolve(f, [f]) == "3.6"


def test_optional_gpa_is_blank(two_degrees):
    for label in ("GPA", "Undergraduate GPA", "GPA (out of 4.0)"):
        f = F(label, required=False)
        assert t.resolve(f, [f]) == ""


def test_example_profile_required_and_optional():
    f, o = F("GPA"), F("GPA", required=False)
    assert t.resolve(f, [f]) == "3.7" and t.resolve(o, [o]) == ""


def test_undergrad_gpa_only_on_its_own_scale(two_degrees):
    f = F("Undergraduate GPA")
    assert t.resolve(f, [f]) == "3.4"
    f = F("Undergraduate GPA (4.0 scale)")
    assert t.resolve(f, [f]) == "3.4"
    for label in ("Bachelor's GPA (out of 5)", "Undergraduate GPA (100-point scale)"):
        f = F(label)
        assert isinstance(t.resolve(f, [f]), NeedsHuman)   # never converted


def test_undergrad_with_separate_scale_field(two_degrees):
    gpa, scale = F("Undergraduate GPA", id_="g"), F("GPA scale", required=False, id_="s")
    assert t.resolve(gpa, [gpa, scale]) == "3.4"
    assert t.resolve(scale, [gpa, scale]) == "4.0"         # filled because the GPA is
    scale_sel = F("GPA scale", kind="select", options=["5.0", "10"], id_="s")
    assert isinstance(t.resolve(scale_sel, [gpa, scale_sel]), NeedsHuman)   # no 4.0 option to pick


def test_scale_questions_come_from_the_table(two_degrees):
    f = F("GPA scale")
    assert t.resolve(f, [f]) == "4.0"
    f = F("What scale is your GPA on?", kind="select", options=["4", "5", "10", "100"])
    assert t.resolve(f, [f]) == "4"
    f = F("GPA scale", required=False)
    assert t.resolve(f, [f]) == ""                         # no GPA given -> no scale


def test_no_rounding_or_buckets(two_degrees):
    f = F("GPA", kind="select", options=["Below 3.0", "3.0 - 3.49", "3.5 - 4.0"])
    assert isinstance(t.resolve(f, [f]), NeedsHuman)
    f = F("GPA", kind="select", options=["3.5", "3.6", "3.7"])
    assert t.resolve(f, [f]) == "3.6"


def test_degree_not_on_file(two_degrees):
    for label in ("High school GPA", "PhD GPA"):
        f = F(label)
        assert isinstance(t.resolve(f, [f]), NeedsHuman)


def test_needs_human_never_goes_to_the_model(two_degrees, monkeypatch):
    def no_model(*a):
        raise AssertionError("GPA question was sent to the model")
    monkeypatch.setattr(answerer, "_ask_field", no_model)
    req = F("Undergraduate GPA (out of 5)", id_="r")
    optional = F("Undergraduate GPA (out of 5)", required=False, id_="o")
    answers, needs = answerer.answer([req, optional], "posting", "Acme", "Engineer")
    assert answers == {} and [n["id"] for n in needs] == ["r"] and "5-point" in needs[0]["why"]


# --- Workday education panel ------------------------------------------------------

PANEL = """
<div id="p-req"><div data-automation-id="formField-gpa"><label>Overall Result (GPA)<abbr title="required">*</abbr></label>
  <input id="e1--gradeAverage" value="prefilled"></div></div>
<div id="p-aria"><input id="e2--gradeAverage" aria-required="true"></div>
<div id="p-optional"><div data-automation-id="formField-gpa"><label>Overall Result (GPA)</label>
  <input id="e3--gradeAverage" value="prefilled"></div></div>
<div id="p-unclear"><input id="e4--gradeAverage" value="prefilled"></div>
<div id="p-none"></div>
"""


def test_workday_gpa_only_when_required(chromium_page):
    page = chromium_page
    page.set_content(PANEL)
    val = lambda i: page.locator(f"#e{i}--gradeAverage").input_value()  # noqa: E731
    assert workday._fill_gpa(page.locator("#p-req"), MASTERS) is None and val(1) == "3.6"
    assert workday._fill_gpa(page.locator("#p-aria"), MASTERS) is None and val(2) == "3.6"
    assert workday._fill_gpa(page.locator("#p-optional"), MASTERS) is None and val(3) == ""
    assert workday._fill_gpa(page.locator("#p-unclear"), MASTERS) == "GPA field: required status unclear"
    assert val(4) == ""
    assert workday._fill_gpa(page.locator("#p-none"), MASTERS) is None


def test_workday_never_types_a_gpa_on_another_scale(chromium_page):
    # Workday's GPA box has no scale: only a 4-point GPA goes in, never converted
    page = chromium_page
    page.set_content(PANEL)
    other = {**BACHELORS, "gpa": "4.5", "gpa_scale": "5.0"}
    problem = workday._fill_gpa(page.locator("#p-req"), other)
    assert "5.0-point" in problem and page.locator("#e1--gradeAverage").input_value() != "4.5"


def test_workday_uses_your_official_4_point_gpa_when_given(chromium_page):
    page = chromium_page
    page.set_content(PANEL)
    other = {**BACHELORS, "gpa": "8.5", "gpa_scale": "10", "gpa_4": "3.6"}
    assert workday._fill_gpa(page.locator("#p-req"), other) is None
    assert page.locator("#e1--gradeAverage").input_value() == "3.6"      # as given, not computed
    assert workday._fill_gpa(page.locator("#p-optional"), other) is None
    assert page.locator("#e3--gradeAverage").input_value() == ""         # optional: still blank


HISTORY_STEP = """
<div aria-labelledby="Work-Experience-section"><label>Job Title<input data-jr-id="a"></label></div>
<div aria-labelledby="Education-section"><label>School or University<input data-jr-id="b"></label></div>
<div><label>Overall Result (GPA)<input data-jr-id="c"></label></div>
<div><label>Type to Add Skills<input data-jr-id="d"></label></div>
"""


def test_history_panel_fields_are_never_answered_by_the_table(chromium_page):
    page = chromium_page
    page.set_content(HISTORY_STEP)
    fields = [{"id": i, "label": label, "kind": "text"} for i, label in
              (("a", "Job Title"), ("b", "School or University"), ("c", "Overall Result (GPA)"),
               ("d", "Type to Add Skills"))]
    assert [f["id"] for f in workday.not_history(page, fields)] == ["d"]   # the stray GPA box too


EDU = """<div aria-labelledby="Education-section">
<div role="group" aria-labelledby="e1-panel"><div data-automation-id="formField-fieldOfStudy">
  <input id="education-1--fieldOfStudy"><ul><li data-automation-id="selectedItem">Computer Science</li>
  <li data-automation-id="selectedItem">Information Technology</li></ul></div></div>
<div role="group" aria-labelledby="e2-panel"><div data-automation-id="formField-fieldOfStudy">
  <input id="education-2--fieldOfStudy"><ul></ul></div></div></div>"""


def test_a_pick_that_landed_in_another_degree_blocks(chromium_page):
    page = chromium_page
    page.set_content(EDU)
    panels = page.locator('[aria-labelledby="Education-section"]').locator("[role=group][aria-labelledby$='-panel']")
    entries = [{"field": "Computer Science"}, {"field": "Information Technology"}]
    got = workday._fields_of_study_problems(panels, entries)
    assert got == ["Education-section #1: fieldOfStudy holds ['Information Technology'], not this degree's"]
