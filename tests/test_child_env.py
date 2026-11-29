"""config.child_env(): child processes get the environment minus secrets,
and every subprocess / browser launch in the runner passes it."""
import ast
import json
import os
import subprocess
import sys
from pathlib import Path

from job_scout.runner import config

ROOT = Path(__file__).resolve().parents[1]
SECRETS = {"ATS_PASSWORD": "pw-ats", "GMAIL_APP_PASSWORD": "pw-gmail", "ANTHROPIC_API_KEY": "sk-test",
           "GMAIL_CLIENT_SECRET": "cs", "CLIENT_SECRET": "cs2", "WORKDAY_PW_ACME": "pw-acme",
           "WORKDAY_PW_GLOBEX": "pw-globex"}
KEEP = {"JOB_DAILY_CAP": "3", "RUNNER_MIN_PAY": "100000", "JOB_DATA_DIR": os.environ["JOB_DATA_DIR"],
        "ATS_EMAIL": "me@example.com", "CLAUDE_CODE_OAUTH_TOKEN": "cli-login"}


def test_strips_secrets_keeps_settings(monkeypatch):
    for k, v in {**SECRETS, **KEEP}.items():
        monkeypatch.setenv(k, v)
    env = config.child_env()
    assert not set(SECRETS) & set(env)
    assert {k: env[k] for k in KEEP} == KEEP   # the claude CLI keeps its own login
    assert "PATH" in env and os.environ["ATS_PASSWORD"] == "pw-ats"   # parent unchanged


def test_auto_apply_works_with_child_env_and_sees_no_secrets(monkeypatch):
    """auto_apply.py (run as a child by run.py) still gets JOB_DAILY_CAP."""
    for k, v in {**SECRETS, **KEEP}.items():
        monkeypatch.setenv(k, v)
    out = subprocess.run([sys.executable, str(ROOT / "job_scout" / "auto_apply.py"), "next"],
                         env=config.child_env(), capture_output=True, text=True, check=True).stdout
    assert json.loads(out)["budget_today"] == 3
    seen = subprocess.run([sys.executable, "-c", "import os, json; print(json.dumps(dict(os.environ)))"],
                          env=config.child_env(), capture_output=True, text=True, check=True).stdout
    assert not set(SECRETS) & set(json.loads(seen))


def _launch_calls(path):
    """(line, has env=) for each subprocess.run / chromium launch call."""
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            owner = ast.unparse(node.func.value)
            if (owner == "subprocess" and name in ("run", "Popen", "call", "check_call", "check_output")) \
                    or name in ("launch", "launch_persistent_context"):
                yield node.lineno, any(k.arg == "env" for k in node.keywords)


def test_every_subprocess_and_browser_launch_passes_env():
    files = sorted((ROOT / "job_scout").rglob("*.py"))
    missing = [f"{f.relative_to(ROOT)}:{line}" for f in files for line, ok in _launch_calls(f) if not ok]
    assert not missing, "pass env=config.child_env(): " + ", ".join(missing)
