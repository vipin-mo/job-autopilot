"""fetch_jobs.py reads .env like the runner does (shell wins), so a
standalone run and a run from discover use the same limits; secrets in
.env never enter its process."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROBE = ("import json, os, sys; sys.path.insert(0, 'job_scout'); import fetch_jobs as F; "
         "print(json.dumps([F.MAX_AGE, F.MAX_AGE_BOARDS, 'ATS_PASSWORD' in os.environ]))")


def _probe(tmp_path, env_text, **extra):
    env_file = tmp_path / "test.env"
    env_file.write_text(env_text)
    env = {k: v for k, v in os.environ.items() if not k.startswith("MAX_POSTING_AGE")}
    env.update(RUNNER_ENV_FILE=str(env_file), JOB_DATA_DIR=str(tmp_path / "data"), **extra)
    out = subprocess.run([sys.executable, "-c", PROBE], cwd=ROOT, env=env,
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_reads_settings_from_env_file(tmp_path):
    text = "# comment\nMAX_POSTING_AGE_DAYS=7\nMAX_POSTING_AGE_DAYS_BOARDS='45'\nATS_PASSWORD=not-a-real-one\n"
    assert _probe(tmp_path, text) == [7, 45, False]     # secret never loaded


def test_shell_environment_wins(tmp_path):
    assert _probe(tmp_path, "MAX_POSTING_AGE_DAYS=7\n", MAX_POSTING_AGE_DAYS="12")[0] == 12


def test_defaults_without_env_file(tmp_path):
    assert _probe(tmp_path, "") == [30, 60, False]


def test_runner_config_uses_same_parser(tmp_path, monkeypatch):
    from job_scout.runner import config
    import paths
    f = tmp_path / "x.env"
    f.write_text('FOO_TEST_SETTING="quoted value"\n# x\n')
    assert paths.read_env_file(f) == {"FOO_TEST_SETTING": "quoted value"}
    monkeypatch.delenv("FOO_TEST_SETTING", raising=False)
    config._load_env_file(f)
    assert os.environ.pop("FOO_TEST_SETTING") == "quoted value"
