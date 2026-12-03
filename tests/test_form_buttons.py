"""Toggle-button questions (Ashby-style Yes/No): read with label, options and
required flag, filled, and verified as pressed. Fixture is made up."""
import os
import re
from pathlib import Path

import pytest

from job_scout.runner import form

FIXTURE = Path(__file__).parent / "fixtures" / "ashby_buttons.html"


@pytest.fixture
def page(chromium_page):
    chromium_page.set_content(FIXTURE.read_text())
    return chromium_page


def by_label(fields, text):
    return next(f for f in fields if text in f["label"])


def test_button_groups_are_read(page):
    fields = page.evaluate(form.EXTRACT_JS)
    yn = [f for f in fields if f["kind"] == "yesno"]
    assert [f["label"] for f in yn] == [
        "Will you require company sponsorship now or in the future?",
        "Have you worked at Globex in the past?",
        "Would you like to join our talent newsletter?",
        "Preferred team size"]
    assert [f["required"] for f in yn] == [True, True, False, True]
    assert yn[0]["options"] == ["Yes", "No"]          # textContent, not the CSS-upper-cased "YES"
    assert yn[3]["options"] == ["Small", "Medium", "Large"]
    assert all(f["value"] == "" for f in yn)
    assert by_label(fields, "Full Name")["required"]   # "*" drawn by CSS ::after counts


def test_fill_and_verify_a_button_group(page):
    fields = page.evaluate(form.EXTRACT_JS)
    q = by_label(fields, "sponsorship")
    assert not form.verify(page, q, "Yes")
    form.fill(page, q, "Yes")
    assert form.verify(page, q, "Yes") and not form.verify(page, q, "No")
    form.fill(page, q, "No")
    assert form.verify(page, q, "No")
    again = by_label(page.evaluate(form.EXTRACT_JS), "sponsorship")
    assert again["value"] == "No"


def test_fill_all_reports_a_button_that_did_not_stick(page):
    fields = page.evaluate(form.EXTRACT_JS)
    q = by_label(fields, "worked at Globex")
    page.evaluate("() => document.querySelectorAll('button[aria-pressed]').forEach(b => "
                  "b.replaceWith(Object.assign(b.cloneNode(true))))")   # drop the click handlers
    assert form.fill_all(page, [q], {q["id"]: {"value": "No"}}) == [
        "Have you worked at Globex in the past? (did not stick)"]


@pytest.mark.skipif(not os.environ.get("JOB_FORM_FIXTURE"), reason="set JOB_FORM_FIXTURE=<saved real form.html>")
def test_saved_real_form(chromium_page):
    """Opt-in: a form saved from a real posting (kept out of the repo). Its
    scripts are stripped: they would re-render the page from scratch."""
    html = re.sub(r"(?is)<script\b.*?</script>", "", Path(os.environ["JOB_FORM_FIXTURE"]).read_text())
    chromium_page.set_content(html)
    yn = [f for f in chromium_page.evaluate(form.EXTRACT_JS) if f["kind"] == "yesno"]
    assert yn and all(f["required"] for f in yn)


def test_table_answers_prior_employment_at_this_company():
    from job_scout.runner import answers_table as t
    f = {"id": "f1", "kind": "yesno", "options": ["Yes", "No"], "required": True,
         "label": "Have you worked at Globex in the past in a Full-time, Part-time or Intern capacity?"}
    assert t.resolve(f, [f], company="Globex") == "No"          # profile.example previously_employed = No
    assert t.resolve(f, [f], company="Initech") is None          # another company's name: not this rule


def test_government_employment_is_never_guessed():
    from job_scout.runner import answers_table as t
    f = {"id": "f2", "kind": "yesno", "options": ["Yes", "No"], "required": True,
         "label": "Have you ever been directly employed by any government or military entity, "
                  "state-owned enterprise, or publicly-funded institution?"}
    v = t.resolve(f, [f])
    assert isinstance(v, t.NeedsHuman) and "government_employment" in v.why


def test_a_lone_yes_checkbox_gets_its_question(chromium_page):
    chromium_page.set_content("""<ul><li><div class="text">The two roles have different applications. Please
      confirm that your answer above matches the role you are applying for.</div>
      <ul><li><label><input type="checkbox" name="c1">Yes</label></li></ul></li></ul>""")
    f = chromium_page.evaluate(form.EXTRACT_JS)[0]
    assert f["kind"] == "checkbox" and f["label"].startswith("The two roles have different applications.")
    assert f["label"].endswith(" — Yes")
