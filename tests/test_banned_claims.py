"""Banned claims are rejected in code: free-text answers, cover letters, tailored résumés."""
import json
import shutil

import pytest

from job_scout.runner import answer_api, answerer, banned_claims, config

RULES = banned_claims.parse("""
# a comment, then a blank line

350K+ users
97.5% uptime
$1.25 a month
fully-fault-tolerant
bespoke @ queue
patented @ Widget Search
""")


def hit(text):
    return [h["phrase"] + (f" @ {h['scope']}" if h["scope"] else "") for h in banned_claims.find(text, RULES)]


@pytest.mark.parametrize("text", ["Grew it to 350K+ users.", "grew to 350,000 users", "350k users",
                                  "350000 users", "350 K users", "350K users!"])
def test_number_variants_match(text):
    assert hit(text) == ["350K+ users"]


@pytest.mark.parametrize("text", ["97.5% uptime", "97.5 uptime", "97.5 percent uptime", "97.5 % Uptime"])
def test_percent_is_optional(text):
    assert hit(text) == ["97.5% uptime"]


@pytest.mark.parametrize("text", ["3500 users", "1350K users", "197.5% uptime", "97.55% uptime",
                                  "a bespokeness queue", "Widget Search is fast", "35 users"])
def test_whole_numbers_and_words_only(text):
    assert hit(text) == []


@pytest.mark.parametrize("text", ["$1.25 a month", "$1.25/month", "$1.25 per month", "$1.25 / month"])
def test_per_unit_variants(text):
    assert hit(text) == ["$1.25 a month"]


def test_hyphens_dashes_and_case():
    assert hit("The design is FULLY FAULT TOLERANT.") == ["fully-fault-tolerant"]
    assert hit("fully‑fault‑tolerant") == ["fully-fault-tolerant"]   # non-breaking hyphens


def test_scope_is_per_paragraph():
    assert hit("Widget Search is patented, they said.") == ["patented @ Widget Search"]
    assert hit("Widget Search ranks results.\nIts ranking is patented.") == ["patented @ Widget Search"]
    assert hit("Widget Search ranks results.\n\nMy other service is patented.") == []
    assert hit("I wrote a bespoke lock-free queue.") == ["bespoke @ queue"]


def test_check_logs_phrase_scope_field_and_action(monkeypatch, tmp_path, capsys):
    log = tmp_path / "log.jsonl"
    monkeypatch.setattr(banned_claims, "LOG", log)
    hits = banned_claims.check("Widget Search is patented.", "Why us?", "left blank", RULES, company="Acme")
    assert len(hits) == 1
    rec = json.loads(log.read_text())
    assert (rec["phrase"], rec["scope"], rec["field"], rec["action"], rec["company"]) == \
        ("patented", "Widget Search", "Why us?", "left blank", "Acme")
    assert "'patented' @ Widget Search" in capsys.readouterr().out


def test_tailored_resume_falls_back_to_base(tmp_path, monkeypatch):
    monkeypatch.setattr(banned_claims, "LOG", tmp_path / "log.jsonl")
    base, tailored = tmp_path / "base.pdf", tmp_path / "tailored.pdf"
    assert banned_claims.resume_or_base("Built a parser.\nServed 350k users.", tailored, base, RULES) == base
    assert banned_claims.resume_or_base("Built a parser.", tailored, base, RULES) == tailored


def test_missing_file_means_no_rules(tmp_path):
    assert banned_claims.load(tmp_path / "none.txt") == []


def test_example_list_loads():
    assert any(r.phrase == "350K+ users" for r in banned_claims.load())


# --- wired into the answerer ---------------------------------------------------

def _fields():
    return [
        {"id": "a", "label": "Why do you want to work here?", "kind": "textarea", "required": True},
        {"id": "b", "label": "Anything else we should know?", "kind": "textarea", "required": False},
        {"id": "c", "label": "Describe a project", "kind": "textarea", "required": True},
    ]


def test_banned_answer_required_needs_you_optional_left_blank(monkeypatch, tmp_path):
    log = tmp_path / "log.jsonl"
    monkeypatch.setattr(banned_claims, "LOG", log)
    replies = {"a": "My app reached 350,000 users.", "b": "It has 97.5 percent uptime.",
               "c": "I built a small parser in Go."}
    monkeypatch.setattr(answerer, "_ask_field", lambda f, *a: replies[f["id"]])
    answers, needs = answerer.answer(_fields(), "posting", "Acme", "Engineer")
    assert set(answers) == {"c"}
    assert [n["id"] for n in needs] == ["a"] and "banned claim" in needs[0]["why"]
    actions = [json.loads(line)["action"] for line in log.read_text().splitlines()]
    assert actions == ["needs_human", "left blank"]


def test_choice_answers_are_not_checked(monkeypatch, tmp_path):
    monkeypatch.setattr(banned_claims, "LOG", tmp_path / "log.jsonl")
    f = {"id": "s", "label": "Team size you managed", "kind": "select", "required": True,
         "options": ["350K+ users", "none"]}
    monkeypatch.setattr(answerer, "_ask_field", lambda f, *a: "350K+ users")
    answers, needs = answerer.answer([f], "posting", "Acme", "Engineer")
    assert answers["s"]["value"] == "350K+ users" and needs == []


def test_cover_letter_with_banned_claim_is_dropped(monkeypatch, tmp_path):
    monkeypatch.setattr(banned_claims, "LOG", tmp_path / "log.jsonl")
    body = "Dear Hiring Team,\n\n" + "I build reliable services. " * 40
    monkeypatch.setattr(answer_api, "ask", lambda prompt: body + "\n\nOne grew to 350K users.\n\nSincerely,\nAlex")
    assert answerer.cover_letter("posting", "Acme", "Engineer") is None
    monkeypatch.setattr(answer_api, "ask", lambda prompt: body + "\n\nSincerely,\nAlex")
    assert answerer.cover_letter("posting", "Acme", "Engineer") is not None


# --- what the model is (not) sent ------------------------------------------------

def test_excluded_cv_lines_and_banned_list_never_reach_the_model(tmp_path, monkeypatch):
    for name in ("profile.json", "cv.md", "notes.md"):
        shutil.copy(config.paths.EXAMPLE_DIR / name, tmp_path / name)
    (tmp_path / "cv_excluded.md").write_text("EXCLUDED-MARKER-1")
    (tmp_path / "banned_claims.txt").write_text("BANNED-MARKER-2")
    monkeypatch.setattr(config.paths, "PROFILE_DIR", tmp_path)
    src = answerer._sources()
    assert "EXCLUDED-MARKER-1" not in src and "BANNED-MARKER-2" not in src
    assert "cv_excluded.md" not in answerer.SOURCES and "banned_claims.txt" not in answerer.SOURCES
    assert answerer.SOURCES == ["profile.json", "cv.md", "notes.md"]


def test_gpa_never_reaches_the_model():
    src = answerer._sources()
    assert '"gpa"' not in src and '"gpa_scale"' not in src
    assert '"school"' in src            # the rest of the education entry still goes


SCORE_RULES = banned_claims.parse("""
17 of 17 @ LOCKSTEP
17/17 @ LOCKSTEP
17 out of 17 @ LOCKSTEP
17 of 17 @ retry loop
17/17 @ retry loop
17 out of 17 @ retry loop
""")


@pytest.mark.parametrize("text,banned", [
    ("After the LOCKSTEP change the bot passed 17 of 17.", True),
    ("After the LOCKSTEP change the bot passed 17/17.", True),
    ("It went 17 out of 17 once the retry loop shipped.", True),
    ("The earlier standard run passed 17/17.", False),                          # true where no scope is named
    ("It passed 17 of 17 in March.\n\nLater I added a retry loop.", False),     # different paragraphs
])
def test_score_written_three_ways_each_needs_its_own_rule(text, banned):
    assert bool(banned_claims.find(text, SCORE_RULES)) is banned


def test_one_spelling_does_not_cover_the_others():
    only = banned_claims.parse("17 of 17 @ LOCKSTEP")
    assert banned_claims.find("passed 17 of 17 after LOCKSTEP", only)
    assert not banned_claims.find("passed 17/17 after LOCKSTEP", only)
    assert not banned_claims.find("passed 17 out of 17 after LOCKSTEP", only)
