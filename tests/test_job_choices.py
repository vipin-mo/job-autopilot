"""Per-job résumé choice and answer overrides (data/ in the test temp dir)."""
import json
import subprocess
import sys

import pytest

import job_choices
from job_scout.runner import config, run

URL = "https://jobs.ashbyhq.com/globex/1234?utm_source=x"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    import auto_apply
    q = [{"company": "Globex", "title": "SWE", "url": URL, "score": 70, "source": "ashby/globex"}]
    auto_apply.TO_APPLY.parent.mkdir(parents=True, exist_ok=True)
    auto_apply.TO_APPLY.write_text(json.dumps(q))
    yield auto_apply
    auto_apply.TO_APPLY.unlink()


def cli(*args):
    return subprocess.run([sys.executable, str(config.ROOT / "job_scout" / "auto_apply.py"), *args],
                          capture_output=True, text=True, env=config.child_env())


def test_resume_set_is_stored_by_job_and_read_back(queue, tmp_path, monkeypatch):
    monkeypatch.setattr(job_choices, "base_resume", lambda t: tmp_path / f"{t}.pdf")
    (tmp_path / "cloud.pdf").write_bytes(b"%PDF")
    job_choices.set_resume(URL, "cloud")
    assert job_choices.resume_for("https://jobs.ashbyhq.com/globex/1234") == "cloud"
    with pytest.raises(ValueError):
        job_choices.set_resume(URL, "design")
    with pytest.raises(FileNotFoundError):
        job_choices.set_resume(URL, "ml")


def test_resume_set_cli_needs_a_queued_job(queue):
    r = cli("resume-set", "https://jobs.ashbyhq.com/other/9", "swe")
    assert r.returncode != 0 and "not in the queue" in r.stderr


def test_runner_picks_the_chosen_base_resume(tmp_path, monkeypatch):
    base = tmp_path / "base"
    base.mkdir()
    (base / "cloud.pdf").write_bytes(b"%PDF cloud")
    (base / "cloud.txt").write_text("CLOUD RESUME TEXT")
    monkeypatch.setattr(job_choices, "base_resume", lambda t: base / f"{t}.pdf")
    path, text = run.pick_resume({"resume": "cloud"}, tmp_path / "up")
    assert path.endswith("_Resume.pdf") and open(path, "rb").read() == b"%PDF cloud"
    assert text == "CLOUD RESUME TEXT"


def test_override_file_per_job():
    p = job_choices.set_answer(URL, "Year of graduation", "2026", "2026-12-03")
    job_choices.set_answer(URL, "year of GRADUATION", "2027")             # same label: replaced
    job_choices.set_answer(URL, "Pronouns", "he/him")
    assert [(a["label"], a["value"], a["exact"]) for a in job_choices.answers_for("https://jobs.ashbyhq.com/globex/1234")] == [
        ("year of GRADUATION", "2027", False), ("Pronouns", "he/him", False)]
    assert p.parent == job_choices.OVERRIDES_DIR and p.suffix == ".json"
    assert job_choices.answers_for("https://jobs.ashbyhq.com/other/1") == []


def test_overrides_come_first_and_are_checked(monkeypatch):
    from job_scout.runner import answerer
    url = "https://jobs.lever.co/globex/77"
    job_choices.set_answer(url, "graduation", "2026")
    job_choices.set_answer(url, "Why Globex", "Because of the 99% uptime team.")
    job_choices.set_answer(url, "relocate", "Maybe")
    job_choices.set_answer(url, "privacy", "yes")
    fields = [
        {"id": "a", "label": "Year of graduation", "kind": "select", "options": ["2025", "2026"], "required": True},
        {"id": "b", "label": "Why Globex?", "kind": "textarea", "options": [], "required": True},
        {"id": "c", "label": "Are you willing to relocate?", "kind": "radio", "options": ["Yes", "No"], "required": True},
        {"id": "d", "label": "I agree to the privacy notice", "kind": "checkbox", "options": [], "required": True},
        {"id": "e", "label": "First name", "kind": "text", "options": [], "required": True},
    ]
    monkeypatch.setattr(answerer, "_ask_field", lambda *a, **k: pytest.fail("model must not be asked"))
    banned = []
    monkeypatch.setattr(answerer.banned_claims, "check",
                        lambda text, *a, **k: banned.append(text) or "99%" in text)
    answers, needs = answerer.answer(fields, "posting", "Globex", "SWE", job={"url": url})
    assert answers["a"]["value"] == "2026" and answers["a"]["basis"].startswith("your override")
    assert answers["d"]["value"] is True
    assert answers["e"]["basis"] == "profile table"                     # no override: the table as usual
    whys = {n["id"]: n["why"] for n in needs}
    assert "banned claim" in whys["b"] and "not among the options" in whys["c"]
    assert banned == ["Because of the 99% uptime team."]
