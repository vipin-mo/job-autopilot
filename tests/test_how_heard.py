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
