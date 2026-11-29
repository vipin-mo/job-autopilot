"""Saved sign-in cookies live in secrets/; EEO answers stay out of model prompts."""
import json

from job_scout.runner import answerer, config, run


def test_session_lives_in_secrets():
    assert run.SESSION.parent == config.paths.SECRETS_DIR
    assert config.RUNS_DIR not in run.SESSION.parents


def test_old_session_is_moved_out_of_runs(tmp_path, monkeypatch):
    old, new = tmp_path / "runs" / "session.json", tmp_path / "secrets" / "browser_session.json"
    old.parent.mkdir()
    old.write_text('{"cookies": []}')
    monkeypatch.setattr(run, "OLD_SESSION", old)
    monkeypatch.setattr(run, "SESSION", new)
    run.move_old_session()
    assert not old.exists() and new.read_text() == '{"cookies": []}'
    assert (new.parent.stat().st_mode & 0o077) == 0
