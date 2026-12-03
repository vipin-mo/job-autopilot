"""Pinned answers: `auto_apply.py pin` saves a reviewed dry run's model-written
answers; a live run uses only those and never asks the model. Made-up data."""
import json

import pytest

import job_choices
from job_scout.runner import answerer, run

JOB = {"company": "Globex", "title": "SWE, New Grad", "url": "https://jobs.lever.co/globex/abc"}
ESSAY = ("I built a key-value store and measured it against a simple baseline on the same machine, which "
         "taught me to report both numbers honestly.")
F_ESSAY = {"id": "f1", "label": "Hardest technical challenge?", "kind": "textarea", "options": [], "required": True}
F_SEL = {"id": "f2", "label": "Preferred team", "kind": "select", "options": ["Infra", "Apps"], "required": True}
F_OPT = {"id": "f3", "label": "Name pronunciation", "kind": "text", "options": [], "required": False}
F_NAME = {"id": "f4", "label": "First name", "kind": "text", "options": [], "required": True}


def answers_file(root, run, url=JOB["url"], name=None):
    d = root / run
    d.mkdir(parents=True)
    data = {"fields": [F_ESSAY, F_SEL, F_OPT, F_NAME],
            "answers": {"f1": {"value": ESSAY, "basis": "answer API (résumé)"},
                        "f2": {"value": "Infra", "basis": "answer API (résumé)"},
                        "f4": {"value": "Sam", "basis": "profile table"}},
            "needs": [], "model_blank": ["Name pronunciation"]}
    if url:
        data["url"] = url
    data["passes"] = [{k: data[k] for k in ("fields", "answers", "needs")}]
    (d / (name or f"{job_choices.slug(JOB['company'], JOB['title'])}-answers.json")).write_text(json.dumps(data))
    return d


def test_pin_saves_only_model_written_answers(tmp_path):
    answers_file(tmp_path, "2026-12-01_100000")
    d = answers_file(tmp_path, "2026-12-02_100000")
    (d / f"{job_choices.slug(JOB['company'], JOB['title'])}-cover-letter.txt").write_text("Dear Hiring Team, ...")
    got_dir, pinned = job_choices.pin(JOB, root=tmp_path)
    assert got_dir.name == "2026-12-02_100000"                       # the latest run
    assert dict(pinned) == {"Hardest technical challenge?": ESSAY, "Preferred team": "Infra",
                            "Name pronunciation": "", "cover letter": "Dear Hiring Team, ..."}
    saved = job_choices.answers_for(JOB["url"])
    assert all(a["exact"] for a in saved) and "First name" not in {a["label"] for a in saved}   # table: not pinned
    assert job_choices.pinned_cover_letter(JOB["url"]) == "Dear Hiring Team, ..."


def test_pin_one_field_from_a_named_older_run(tmp_path):
    answers_file(tmp_path, "2026-12-01_100000", url=None)            # an old run: matched by file name
    answers_file(tmp_path, "2026-12-02_100000")
    d, pinned = job_choices.pin(JOB, run="2026-12-01_100000", only="hardest", root=tmp_path)
    assert d.name == "2026-12-01_100000" and pinned == [("Hardest technical challenge?", ESSAY)]
    with pytest.raises(FileNotFoundError):                            # no run saved for this job
        job_choices.pin(dict(JOB, url="https://jobs.lever.co/other/1", title="Other"), root=tmp_path)


@pytest.fixture
def pinned(tmp_path):
    answers_file(tmp_path, "2026-12-02_100000")
    job_choices.pin(JOB, root=tmp_path)


def test_live_run_uses_pins_and_never_asks_the_model(pinned, monkeypatch):
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: pytest.fail("a live run asked the model"))
    monkeypatch.setattr(answerer.banned_claims, "check", lambda *a, **k: False)
    answers, needs = answerer.answer([F_ESSAY, F_SEL, F_OPT, F_NAME], "p", "Globex", "SWE",
                                     job={"url": JOB["url"], "live": True})
    assert answers["f1"]["value"] == ESSAY and answers["f2"]["value"] == "Infra"
    assert "f3" not in answers and needs == []                       # pinned blank: left blank
    assert answers["f4"]["basis"] == "profile table"


def test_live_run_blocks_an_unpinned_model_field(pinned, monkeypatch):
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: pytest.fail("a live run asked the model"))
    new = {"id": "f9", "label": "Why Globex?", "kind": "textarea", "options": [], "required": False}
    answers, needs = answerer.answer([F_ESSAY, new], "p", "Globex", "SWE", job={"url": JOB["url"], "live": True})
    assert needs[0]["why"] == "unreviewed answer: Why Globex?" and needs[0]["unreviewed"]
    assert run.needs_note(needs).startswith("unreviewed answer: Why Globex?")


def test_dry_run_uses_pins_and_asks_the_model_for_the_rest(pinned, monkeypatch):
    asked = []
    monkeypatch.setattr(answerer, "_ask_field", lambda f, *a, **k: asked.append(f["label"]) or "Apps")
    monkeypatch.setattr(answerer.banned_claims, "check", lambda *a, **k: False)
    other = {"id": "f8", "label": "Second team choice", "kind": "select", "options": ["Infra", "Apps"], "required": True}
    answers, needs = answerer.answer([F_ESSAY, other], "p", "Globex", "SWE", job={"url": JOB["url"]})
    assert answers["f1"]["value"] == ESSAY and asked == ["Second team choice"]


def test_a_pinned_essay_joins_the_story_log(pinned, monkeypatch):
    monkeypatch.setattr(answerer.banned_claims, "check", lambda *a, **k: False)
    monkeypatch.setattr(answerer, "fact_check", lambda text, log=(): {"untraced": [], "main_story": "KV store", "mentions": []})
    job = {"url": JOB["url"]}
    answerer.answer([F_ESSAY], "p", "Globex", "SWE", job=job)
    assert job["essay_log"][0]["main"] == "KV store" and job["essay_log"][0]["text"] == ESSAY
    live = {"url": JOB["url"], "live": True}
    monkeypatch.setattr(answerer, "fact_check", lambda *a: pytest.fail("no model calls in a live run"))
    answerer.answer([F_ESSAY], "p", "Globex", "SWE", job=live)
    assert live["essay_log"][0]["main"] == ""
