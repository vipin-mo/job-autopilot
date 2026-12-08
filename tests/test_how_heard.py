"""'How did you hear' by where the job was found. Made-up options."""
import pytest

from job_scout.runner import answerer, answers_table as t

OPTS = ["LinkedIn", "Company Website", "Online Job Board", "Employee Referral", "Other"]


def F(options=OPTS, label="How did you hear about this opportunity?"):
    return {"id": "f1", "label": label, "kind": "select", "options": list(options), "required": True}


def ctx(source, how_heard=""):
    return answerer.table_context({"source": source, "how_heard": how_heard})


@pytest.mark.parametrize("source,want", [
    ("greenhouse/globex", "Company Website"),
    ("lever/globex", "Company Website"),
    ("tracker", "Online Job Board"),
    ("html_table", "Online Job Board"),
    ("jobright", "Online Job Board"),
    ("url", "LinkedIn"),                       # unknown: preferences.how_did_you_hear
])
def test_source_decides(source, want):
    assert t.resolve(F(), ctx=ctx(source)) == want


def test_a_row_naming_its_own_source_wins():
    assert t.resolve(F(OPTS + ["Glassdoor"]), ctx=ctx("tracker", "Glassdoor")) == "Glassdoor"
    assert t.resolve(F(), ctx=ctx("tracker", "Handshake")) == "Online Job Board"   # not offered: fall back


def test_closest_option_and_free_text():
    assert t.resolve(F(["Careers Page", "Search Engine", "Other"]), ctx=ctx("ashby/globex")) == "Careers Page"
    assert t.resolve(F(["Careers Page", "Search Engine", "Other"]), ctx=ctx("tracker")) == "Search Engine"
    text = {"id": "f1", "label": "Please tell us how you heard about this opportunity.", "kind": "text",
            "options": [], "required": True}
    assert t.resolve(text, ctx=ctx("greenhouse/globex")) == "Company website"
    assert t.resolve(text, ctx=ctx("jobright")) == "Job board"


def test_first_learn_wording():
    f = {"id": "f1", "label": "How did you first learn about Globex as an employer?", "kind": "select",
         "options": ["Globex blog", "Globex’s Career Site", "Built In", "Other"], "required": True}
    assert t.resolve(f, ctx=ctx("greenhouse/globex")) == "Globex’s Career Site"


def test_pronouns_from_the_profile_or_you(monkeypatch):
    f = {"id": "f1", "label": "Pronouns", "kind": "select", "required": True,
         "options": ["He/him/his", "She/her/hers", "They/them/theirs", "I prefer not to say"]}
    assert isinstance(t.resolve(f), t.NeedsHuman)                              # not in profile.example
    monkeypatch.setitem(t._I, "pronouns", "He/him")
    assert t.resolve(f) == "He/him/his"
    monkeypatch.setitem(t._I, "pronouns", ["He", "Him", "His"])                # a list works too
    assert t.resolve(f) == "He/him/his"
    assert t.resolve(dict(f, label="Name Pronunciation", kind="text", options=[])) is None   # pronunciation: not this rule
