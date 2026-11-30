"""Placeholder values in profile.json block live runs and are listed by path."""
import subprocess

import pytest
from job_scout.runner import run

paths = run.config.paths   # the module the runner uses


SAMPLE = {
    "identity": {"first": "Sam", "zip": "TODO_OWNER", "website": ""},
    "work_auth": {"authorized_to_work": "TODO_OWNER", "needs_sponsorship": "No"},
    "educationEntries": [{"school": "Example State", "start": "TODO_OWNER", "gpa": "3.5"}],
    "eeo": {"race": ["TODO_OWNER"], "decline_all": False},
    "_comment": "Values like TODO_OWNER must be replaced",
}


def test_placeholder_paths_are_listed():
    assert paths.placeholder_fields(SAMPLE) == [
        "identity.zip", "work_auth.authorized_to_work", "educationEntries[0].start", "eeo.race[0]"]


def test_example_profile_has_no_placeholders():
    assert paths.placeholder_fields() == []


def test_lowercase_or_partial_text_is_not_a_placeholder():
    assert paths.placeholder_fields({"a": "todo_owner", "b": "see TODO_OWNER", "c": "TODO"}) == []


@pytest.fixture
def fake_checks(monkeypatch):
    calls = []

    def fake_run(cmd, env=None, **kw):
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, fake_run.rc)
    fake_run.rc = 0
    monkeypatch.setattr(run.subprocess, "run", fake_run)
    monkeypatch.setattr(paths, "profile", lambda: SAMPLE)
    return fake_run, calls


def test_live_run_refuses_with_placeholders(fake_checks, capsys):
    with pytest.raises(SystemExit) as e:
        run.startup_checks(dry=False)
    assert "work_auth.authorized_to_work" in str(e.value) and "educationEntries[0].start" in str(e.value)


def test_dry_run_only_warns(fake_checks, capsys):
    run.startup_checks(dry=True)
    assert "identity.zip" in capsys.readouterr().out


def test_resume_check_failure_stops_even_dry_runs(fake_checks):
    fake_run, calls = fake_checks
    fake_run.rc = 1
    with pytest.raises(SystemExit) as e:
        run.startup_checks(dry=True)
    assert "résumé source check failed" in str(e.value)
    cmd, env = calls[0]
    assert cmd[-1].endswith("check_resume_src.py")
    assert env is not None and "ATS_PASSWORD" not in env   # child_env()
