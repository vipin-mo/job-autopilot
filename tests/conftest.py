"""Test isolation: runs before any test module imports the code under test.

The tests never see the owner's real setup: the real .env (secrets) is never
loaded, profile/ (personal data) is never read, and nothing is written to
data/, runs/ or secrets/. Everything goes to a fresh temp directory.
"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="job-autopilot-tests-"))

os.environ["RUNNER_ENV_FILE"] = str(TMP / "no.env")          # does not exist: nothing loaded
os.environ["JOB_PROFILE_DIR"] = str(ROOT / "profile.example")
os.environ["JOB_DATA_DIR"] = str(TMP / "data")
os.environ["RUNNER_RUNS_DIR"] = str(TMP / "runs")
os.environ["JOB_SECRETS_DIR"] = str(TMP / "secrets")
os.environ["RUNNER_BROWSER_PROFILE"] = str(TMP / "browser-profile")
# secrets that might be set in the shell running pytest
for k in list(os.environ):
    if k in {"ATS_PASSWORD", "ATS_EMAIL", "ANTHROPIC_API_KEY", "CLIENT_SECRET"} \
            or k.startswith(("WORKDAY_PW_", "GMAIL_")):
        del os.environ[k]

sys.path[:0] = [str(ROOT), str(ROOT / "job_scout")]


@pytest.fixture(scope="session")
def chromium_page():
    """A blank Chromium page (no network needed), or skip if Playwright's
    browser isn't installed (`bash deploy/setup.sh` installs it)."""
    sync_api = pytest.importorskip("playwright.sync_api")
    with sync_api.sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True)
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium not available: {e}")
        page = browser.new_page()
        yield page
        browser.close()
