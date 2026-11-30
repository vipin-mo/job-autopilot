"""Settings from the environment / a .env file at the repo root.

Secrets (passwords, tokens) are read here and handed only to the code that
types them into a page; they are never logged, written to run artifacts,
or passed to the answer model.
"""
import contextlib
import fcntl
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "job_scout"))
import paths  # noqa: E402
ENV_FILE = Path(os.environ.get("RUNNER_ENV_FILE", ROOT / ".env"))


def _load_env_file(path):
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        os.environ.setdefault(k.strip(), v)


_load_env_file(ENV_FILE)


def get(name, default=None):
    return os.environ.get(name, default)


SECRET_KEYS = {"ATS_PASSWORD", "GMAIL_APP_PASSWORD", "GMAIL_CLIENT_SECRET", "CLIENT_SECRET",
               "ANTHROPIC_API_KEY"}


def child_env():
    """The environment minus the secrets above (and WORKDAY_PW_*), for every
    child process: the claude CLI, the helper scripts and the browser. Only
    this process ever holds a password; the CLI keeps its own login."""
    return {k: v for k, v in os.environ.items()
            if k not in SECRET_KEYS and not k.startswith("WORKDAY_PW_")}


def workday_pw_key(tenant):
    """The .env key for one tenant's password: "acme" -> WORKDAY_PW_ACME."""
    return "WORKDAY_PW_" + "".join(c if c.isalnum() else "_" for c in tenant.upper())


def workday_password(tenant):
    """Password for one Workday tenant (ats_hosts.workday_tenant). A per-company
    key wins (set by you for accounts that already exist with a different
    password), else ATS_PASSWORD.
      acme.wd5.myworkdayjobs.com/...         -> WORKDAY_PW_ACME, then ATS_PASSWORD
      wd3.myworkdaysite.com/recruiting/globex/... -> WORKDAY_PW_GLOBEX, then ATS_PASSWORD
    One password per account: the runner only ever tries this one, so it can't
    lock the account out."""
    return get(workday_pw_key(tenant)) or get("ATS_PASSWORD")


@contextlib.contextmanager
def run_lock():
    """One discover/run process at a time: two runs applying from the same
    work list could submit the same job twice. A second process prints a
    note and exits 0. Python's fcntl lock works on macOS and Linux, unlike
    the flock(1) command; the OS drops it if the process dies."""
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    with open(RUNS_DIR / "apply.lock", "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"another job-autopilot run holds {RUNS_DIR / 'apply.lock'}; skipping")
            raise SystemExit(0)
        yield


RESUME = paths.resume_pdf()
RUNS_DIR = Path(get("RUNNER_RUNS_DIR", ROOT / "runs"))
PROFILE_DIR = Path(get("RUNNER_BROWSER_PROFILE", ROOT / ".browser-profile"))
HEADLESS = get("RUNNER_HEADLESS", "1") != "0"
# Answer model: the Anthropic API when ANTHROPIC_API_KEY is set, else the
# `claude` CLI (Claude Code, uses its own login), run with every tool disabled.
CLAUDE_BIN = get("RUNNER_CLAUDE_BIN", "claude")
CLAUDE_MODEL = get("RUNNER_CLAUDE_MODEL", "claude-opus-5-5")
# Eligibility screening (one call per posting, the high-volume step) runs on
# this model; answers, essays, cover letters and tailoring stay on CLAUDE_MODEL.
SCREEN_MODEL = get("RUNNER_SCREEN_MODEL", "claude-sonnet-5-5")
# Eligibility gate (checked on the live posting before any form is touched):
# target role (rubric.md), in-country, experience cap, sponsorship if you need
# it, pay above MIN_PAY.
MIN_PAY = int(get("RUNNER_MIN_PAY", "120000"))
# Many postings state no pay at all: 1 = still apply, 0 = skip them.
ALLOW_UNKNOWN_PAY = get("RUNNER_ALLOW_UNKNOWN_PAY", "1") != "0"
# Optional: approve the top-N unflagged queue jobs at the start of each run
# (same as `auto_apply.py approve --top N`). 0 = only jobs you approved.
AUTO_APPROVE_TOP = int(get("RUNNER_AUTO_APPROVE_TOP", "0"))
