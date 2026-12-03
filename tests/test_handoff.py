"""Hand-off: the runner fills the form, you click Submit; it only watches
and records submitted / unverified / blocked. Fake page, no browser."""
import pytest

from job_scout.runner import run

URL = "https://jobs.lever.co/globex/abc"


class FakePage:
    """A page that shows the confirmation after `confirm_after` polls, and
    may see a POST to the job site or have its window closed."""
    def __init__(self, confirm_after=None, post=False, close_after=None):
        self.url, self.polls, self.handlers = "https://jobs.lever.co/globex/abc/apply", 0, []
        self.confirm_after, self.post, self.close_after = confirm_after, post, close_after

    def on(self, event, fn):
        self.handlers.append(fn)

    def wait_for_timeout(self, ms):
        self.polls += 1
        if self.close_after is not None and self.polls >= self.close_after:
            raise RuntimeError("Target page, context or browser has been closed")
        if self.post and self.polls == 1:
            for fn in self.handlers:
                fn(type("R", (), {"method": "POST", "url": "https://jobs.lever.co/globex/abc/apply"})())
                fn(type("R", (), {"method": "POST", "url": "https://api.hcaptcha.com/checkcaptcha"})())


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(run, "INFLIGHT", tmp_path / "inflight.json")
    monkeypatch.setattr(run, "record", lambda url, status, note, dry: got.append((status, note, dry)) or status)
    monkeypatch.setattr(run.form, "confirmed", lambda page: page.confirm_after is not None and page.polls >= page.confirm_after)
    return got


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        self.t += 1
        return self.t


def handoff(page, wait=10):
    return run.handoff_submit(page, {"url": URL}, shot=lambda tag: f"/runs/{tag}.png", wait=wait, poll_ms=1, clock=Clock())


def test_confirmation_means_submitted(recorded):
    assert handoff(FakePage(confirm_after=3)) == "submitted"
    status, note, dry = recorded[0]
    assert status == "submitted" and "confirmation seen" in note and dry is False
    assert not run.INFLIGHT.exists()                       # cleared after recording


def test_a_submit_sent_but_no_confirmation_is_unverified(recorded):
    assert handoff(FakePage(post=True)) == "unverified"
    assert "check your email" in recorded[0][1]


def test_nothing_sent_is_blocked(recorded):
    assert handoff(FakePage()) == "blocked"
    assert "not submitted" in recorded[0][1]


def test_window_closed(recorded):
    assert handoff(FakePage(close_after=2)) == "blocked"
    assert handoff(FakePage(post=True, close_after=2)) == "unverified"


def test_only_posts_to_the_job_site_count(recorded):
    page = FakePage()
    page.post = True
    page.url = "https://jobs.lever.co/globex/abc/apply"
    handoff(page)
    assert recorded[0][0] == "unverified"                    # the jobs.lever.co POST counted, not hcaptcha's


def test_inflight_marker_is_set_while_waiting(recorded, monkeypatch):
    seen = []

    class Watching(FakePage):
        def wait_for_timeout(self, ms):
            seen.append(run.INFLIGHT.exists())
            super().wait_for_timeout(ms)
    handoff(Watching(confirm_after=2))
    assert seen and all(seen)


def test_handoff_needs_one_job(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["run", "--handoff"])
    with pytest.raises(SystemExit, match="--handoff needs --url"):
        run.main()
