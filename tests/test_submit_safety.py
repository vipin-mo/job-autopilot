"""No double submit: the in-flight marker outlives a failed record, a dry run
never consumes it, and only one discover/run process runs at a time."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from job_scout.runner import config, run, workday

ROOT = Path(__file__).resolve().parents[1]
URL = "https://jobs.ashbyhq.com/acme/0f1e"


@pytest.fixture
def inflight():
    run.INFLIGHT.parent.mkdir(parents=True, exist_ok=True)
    run.INFLIGHT.write_text(json.dumps([URL]))
    yield run.INFLIGHT
    run.INFLIGHT.unlink(missing_ok=True)


def failing_record(stderr="disk full"):
    def rec(*a, **k):
        raise subprocess.CalledProcessError(1, "auto_apply.py record", stderr=stderr)
    return rec


def test_marker_survives_a_failed_record(monkeypatch, inflight):
    monkeypatch.setattr(run, "record", failing_record())
    with pytest.raises(subprocess.CalledProcessError):
        run.after_submit(URL, "submitted", "confirmation seen", dry=False)
    assert inflight.exists(), "next run must record this job as unverified, not apply again"


def test_marker_cleared_after_a_successful_record(monkeypatch, inflight):
    calls = []
    monkeypatch.setattr(run, "record", lambda *a: calls.append(a) or a[1])
    assert run.after_submit(URL, "submitted", "ok", dry=False) == "submitted"
    assert calls and not inflight.exists()


def test_workday_records_before_clearing(monkeypatch):
    order = []
    workday._after_submit(lambda *a: order.append("record"), lambda on: order.append(("inflight", on)),
                          URL, "submitted", "ok", False)
    assert order == ["record", ("inflight", False)]


def test_dry_run_never_consumes_the_marker(monkeypatch, inflight):
    monkeypatch.setattr(run, "record", failing_record())   # must not even be called
    run.recover_inflight(dry=True)
    assert inflight.exists()


def test_recovery_keeps_the_marker_if_it_cannot_record(monkeypatch, inflight):
    monkeypatch.setattr(run, "record", failing_record("disk full"))
    with pytest.raises(SystemExit):
        run.recover_inflight(dry=False)
    assert inflight.exists()


def test_recovery_clears_a_job_already_recorded_as_submitted(monkeypatch, inflight):
    monkeypatch.setattr(run, "record", failing_record("already recorded as submitted"))
    run.recover_inflight(dry=False)
    assert not inflight.exists()


def test_recovery_records_unverified(monkeypatch, inflight):
    calls = []
    monkeypatch.setattr(run, "record", lambda *a: calls.append(a))
    run.recover_inflight(dry=False)
    assert calls[0][:2] == (URL, "unverified") and not inflight.exists()


def test_second_run_skips_while_one_holds_the_lock():
    probe = ("from job_scout.runner import config\n"
             "with config.run_lock():\n    print('GOT LOCK')\n")
    with config.run_lock():
        out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=dict(os.environ),
                             capture_output=True, text=True, timeout=60)
    assert out.returncode == 0 and "GOT LOCK" not in out.stdout and "skipping" in out.stdout
    out = subprocess.run([sys.executable, "-c", probe], cwd=ROOT, env=dict(os.environ),
                         capture_output=True, text=True, timeout=60)
    assert "GOT LOCK" in out.stdout   # released when the first run ends
