"""answers_table.pick_option: a canonical value onto a choice field's options."""
from job_scout.runner.answers_table import pick_option

COUNTRIES = ["United States of America (+1)", "United States Minor Outlying Islands", "United States of America"]


def test_a_country_field_gets_the_country_not_the_phone_code():
    assert pick_option("United States", COUNTRIES) == "United States of America"


def test_a_phone_code_list_still_matches():
    assert pick_option("United States", ["Canada (+1)", "United States of America (+1)"]) == "United States of America (+1)"


def test_exact_and_yes_no_unchanged():
    assert pick_option("united states of america", COUNTRIES) == "United States of America"
    assert pick_option("Yes", ["Yes, I agree", "No"]) == "Yes, I agree"
    assert pick_option("Mars", COUNTRIES) is None
    assert pick_option("Springfield", []) == "Springfield"


from job_scout.runner import answers_table as t  # noqa: E402


def test_need_any_immigration_support_is_a_sponsorship_question(monkeypatch):
    monkeypatch.setitem(t.P, "sponsor", "Yes")
    monkeypatch.setitem(t.P, "authorized_now", "No")
    label = ("Do you currently need – or will you need in the future – any immigration support or sponsorship "
             "from Globex to work here? This includes (1) F-1 (CPT or STEM OPT); (2) EAD holders who will need "
             "long-term work authorization.")
    f = {"id": "x", "label": label, "kind": "yesno", "required": True, "options": ["Yes", "No"]}
    assert t.resolve(f, [f]) == "Yes"


def test_not_a_veteran_never_picks_identify_as_a_veteran(monkeypatch):
    monkeypatch.setitem(t.EEO, "veteran", "No")
    opts = ["I IDENTIFY AS ONE OR MORE OF THE CLASSIFICATIONS OF PROTECTED VETERANS LISTED ABOVE",
            "I IDENTIFY AS A VETERAN, JUST NOT A PROTECTED VETERAN", "I AM NOT A VETERAN", "I DO NOT WISH TO SELF-IDENTIFY"]
    assert t._veteran({"label": "Protected Veteran:", "options": opts}) == "I AM NOT A VETERAN"
    opts2 = ["I identify as a protected veteran", "I am not a protected veteran", "I decline"]
    assert t._veteran({"label": "Veteran Status", "options": opts2}) == "I am not a protected veteran"
