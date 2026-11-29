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


def test_eeo_answers_never_reach_the_model():
    src = answerer._sources()
    prof = json.loads((config.paths.PROFILE_DIR / "profile.json").read_text())
    assert '"eeo"' not in src
    for key in ("sexual_orientation", "transgender", "decline_all"):
        assert key not in src
    assert prof["identity"]["email"] in src          # the rest of the profile still goes


def test_eeo_questions_are_still_answered_from_the_profile():
    from job_scout.runner import answers_table
    gender = {"id": "f1", "label": "Gender", "kind": "select", "options": ["Female", "Male", "Decline"]}
    assert answers_table.resolve(gender) == "Male"   # profile.example: gender ["Male", "Man"]
