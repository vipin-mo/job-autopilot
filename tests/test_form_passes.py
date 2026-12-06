"""Conditional questions answered in extra passes, and the final
required-field check that runs before submit on every ATS. Made-up forms."""
import zipfile

import pytest

from job_scout.runner import form, resume_file

CONDITIONAL = """<form>
<label for="h">Are you Hispanic/Latino? *</label>
<select id="h" required><option value="">Select...</option><option>Yes</option><option>No</option></select>
<div id="more"></div>
<button type="submit">Submit</button>
</form>
<script>
document.getElementById('h').addEventListener('change', () => {
  document.getElementById('more').innerHTML =
    '<label for="r">Please identify your race *</label>' +
    '<select id="r" required><option value="">Select...</option><option>Asian</option><option>White</option></select>';
});
</script>"""


def test_new_fields_after_an_answer_get_their_own_pass(chromium_page):
    page = chromium_page
    page.set_content(CONDITIONAL)
    fields = form.read_fields(page)
    assert [f["label"] for f in fields] == ["Are you Hispanic/Latino?"]
    form.fill_all(page, fields, {fields[0]["id"]: {"value": "No"}})
    asked = []

    def ask(new):
        asked.append([f["label"] for f in new])
        return {f["id"]: {"value": "Asian"} for f in new}, []
    passes = []
    assert form.fill_new_fields(page, fields, ask, passes) == []
    assert asked == [["Please identify your race"]] and len(passes) == 1
    assert page.locator("#r").evaluate("e => e.options[e.selectedIndex].text") == "Asian"
    assert form.unanswered_required(page) == []


def test_at_most_three_extra_passes(chromium_page):
    """A form that grows a new question after every answer: stop after 3."""
    page = chromium_page
    page.set_content("""<form><div id="box"></div></form><script>
      let n = 0; const add = () => { n++; const d = document.createElement('div');
        d.innerHTML = `<label for="q${n}">Question ${n} *</label><input id="q${n}" required>`;
        document.getElementById('box').appendChild(d);
        d.querySelector('input').addEventListener('change', add); };
      add();</script>""")
    fields = form.read_fields(page)
    form.fill_all(page, fields, {fields[0]["id"]: {"value": "a"}})
    passes = []
    form.fill_new_fields(page, fields, lambda new: ({f["id"]: {"value": "a"} for f in new}, []), passes)
    assert len(passes) == 3
    assert form.unanswered_required(page) == ["Question 5"]   # the check still catches the rest


REQUIRED = """<form>
<p>* indicates a required field</p>
<div class="field"><label for="a">First Name<span class="asterisk">*</span></label><input id="a" value="Sam"></div>
<div class="field"><label for="b">Last Name *</label><input id="b"></div>
<div class="field"><label for="c">Middle name</label><input id="c"></div>
<div class="field"><label for="d">Country</label><select id="d" aria-required="true"><option value="">Select...</option><option>US</option></select></div>
<fieldset><legend>Do you need sponsorship? *</legend>
  <label><input type="radio" name="s" value="y">Yes</label><label><input type="radio" name="s" value="n">No</label></fieldset>
<div class="field"><label class="label required">Office</label>
  <div class="select__control"><div class="select__single-value">New York</div><input role="combobox"></div></div>
<div class="field"><label for="f">Resume *</label><input type="file" id="f"><span>Sam_Example_Resume.pdf</span></div>
<div class="field"><label><input type="checkbox" id="g" required> I agree to the privacy notice</label></div>
<div class="field" style="display:none"><label for="h">Hidden question *</label><input id="h"></div>
<input type="text" name="hp_website" required style="position:absolute;left:-999px">
</form>"""


def test_required_check_lists_every_empty_required_question(chromium_page):
    page = chromium_page
    page.set_content(REQUIRED)
    assert form.unanswered_required(page) == [
        "Last Name", "Country", "Do you need sponsorship?", "I agree to the privacy notice"]
    page.fill("#b", "Example")
    page.select_option("#d", label="US")
    page.check("input[value=n]")
    page.check("#g")
    assert form.unanswered_required(page) == []


def test_required_check_fails_closed(monkeypatch):
    class Broken:
        def evaluate(self, js):
            raise RuntimeError("page gone")
    assert form.unanswered_required(Broken()) == ["(required-field check failed: RuntimeError)"]


def test_upload_copy_is_named_from_the_profile(tmp_path):
    src = tmp_path / "swe.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    prof = {"identity": {"first": "Sam", "last": "O'Example Lee"}}
    dst = resume_file.upload_copy(src, tmp_path / "up", prof)
    assert dst.name == "Sam_OExample-Lee_Resume.pdf" and dst.read_bytes() == src.read_bytes()
    assert src.exists()


def _docx(path, paras):
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paras)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="x"><w:body>{body}</w:body></w:document>')


def test_resume_text_from_a_matching_docx(tmp_path):
    base = tmp_path / "base" / "swe.pdf"
    base.parent.mkdir()
    base.write_bytes(b"%PDF same bytes")
    src = tmp_path / "src"
    src.mkdir()
    (src / "Sam_Resume_Backend.pdf").write_bytes(b"%PDF same bytes")
    _docx(src / "Sam_Resume_Backend.docx", ["SAM EXAMPLE", "lantern-db: a key-value store &amp; more"])
    (src / "Other.pdf").write_bytes(b"%PDF other")
    _docx(src / "Other.docx", ["WRONG"])
    assert resume_file.text(base, src) == "SAM EXAMPLE\nlantern-db: a key-value store & more"
    (base.with_suffix(".txt")).write_text("sidecar wins")
    assert resume_file.text(base, src) == "sidecar wins"
    assert resume_file.text(tmp_path / "none.pdf", src) is None


LEVER_LIKE = """<form><ul>
<li class="application-question"><div class="application-label"><div class="text">Are you legally authorized to work here?<span class="required">✱</span></div></div>
  <div class="application-field"><ul>
    <li><label><input type="radio" name="cards[abc][field0]" value="Yes" required>Yes</label></li>
    <li><label><input type="radio" name="cards[abc][field0]" value="No" required>No</label></li></ul></div></li>
<li class="application-question"><div class="application-label"><div class="text">Describe a project<span class="required">✱</span></div></div>
  <div class="application-field"><textarea name="cards[abc][field1]" required></textarea></div></li>
<li class="application-question"><div class="text">Year of graduation<span class="required">✱</span></div>
  <select name="cards[abc][field2]" required><option value="">Select...</option><option>2016</option></select></li>
<li><label for="loc">Current location <span class="required">✱</span>
  <div class="dropdown-results">No location found. Try entering a different location</div></label>
  <input id="loc" name="location" required></li>
</ul></form>"""


def test_required_check_reads_groups_and_question_text(chromium_page):
    page = chromium_page
    page.set_content(LEVER_LIKE)
    assert form.unanswered_required(page) == [
        "Are you legally authorized to work here?", "Describe a project", "Year of graduation", "Current location"]
    page.check("input[value=No]")
    page.fill("textarea", "A key-value store.")
    page.fill("#loc", "Springfield, IL, USA")
    page.select_option("select", label="2016")
    assert form.unanswered_required(page) == []    # the unpicked "Yes" is not a question of its own


TYPEAHEAD = """<label for="city">Current location</label><input id="city">
<div id="dd"></div>
<script>
  // suggestions only on real key presses, like Lever's location search
  document.getElementById('city').addEventListener('keyup', (e) => {
    const v = e.target.value;
    document.getElementById('dd').innerHTML = v.length > 3
      ? '<div class="dropdown-location" onclick="document.getElementById(\\'city\\').value=this.textContent">'
        + v + ', IL, USA</div>' : '';
  });
</script>"""


def test_typeahead_that_needs_keystrokes(chromium_page):
    page = chromium_page
    page.set_content(TYPEAHEAD)
    f = form.read_fields(page)[0]
    form.fill(page, f, "Springfield")
    assert page.locator("#city").input_value() == "Springfield, IL, USA"


def test_long_answers_are_never_retyped_key_by_key(chromium_page):
    page = chromium_page
    page.set_content('<label for="e">What kind of company would you work at?</label><textarea id="e"></textarea>')
    f = form.read_fields(page)[0]
    form.fill(page, f, "word " * 300)      # fill() once; a keystroke retype would take minutes
    assert len(page.locator("#e").input_value()) == 1500


REACT_SELECT = """<form><div class="select__container">
  <label id="q1-label" for="q1" class="label select__label">Can you work onsite 5 days a week?<span aria-hidden="true">*</span></label>
  <div class="select-shell"><span class="a11y"></span><div>
    <div class="select__control"><div class="select__value-container">{value}
      <div class="select__input-container" data-value=""><input class="select__input" id="q1" type="text"
        aria-required="true" style="opacity:0"></div></div></div></div></div>
</div></form>"""


def test_required_check_sees_a_deeply_nested_react_select_value(chromium_page):
    """Greenhouse's react-select: the required input sits 6 levels below its
    label's box and stays empty; the chosen value is a separate single-value div."""
    page = chromium_page
    page.set_content(REACT_SELECT.format(value='<div class="select__single-value">Yes</div>'))
    assert form.unanswered_required(page) == []
    page.set_content(REACT_SELECT.format(value='<div class="select__placeholder">Select...</div>'))
    assert form.unanswered_required(page) == ["Can you work onsite 5 days a week?"]


def test_combobox_placeholder_is_not_a_value(chromium_page):
    page = chromium_page
    page.set_content(REACT_SELECT.format(value='<div class="select__placeholder">Select...</div>'))
    f = {"id": "x", "kind": "combobox", "label": "Onsite?"}
    page.evaluate("() => document.getElementById('q1').setAttribute('data-jr-id', 'x')")
    assert form.verify(page, f, "Yes") is False
    page.set_content(REACT_SELECT.format(value='<div class="select__single-value">Yes</div>'))
    page.evaluate("() => document.getElementById('q1').setAttribute('data-jr-id', 'x')")
    assert form.verify(page, f, "Yes") is True


def test_unanswered_dropdown_is_named_by_its_label_not_its_placeholder(chromium_page):
    page = chromium_page
    page.set_content("""<form><div class="field"><label>Pronouns<span>*</span></label>
      <div><div class="select__control"><div class="select__placeholder">Select...</div>
      <input aria-required="true" style="opacity:0"></div></div></div></form>""")
    assert form.unanswered_required(page) == ["Pronouns"]
