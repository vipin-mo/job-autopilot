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
