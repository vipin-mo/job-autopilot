"""Assist mode (run --assist): the runner fills the form, YOU solve the
CAPTCHA and click Submit; it only watches for the confirmation page.
A made-up form with a fake CAPTCHA, served at a fake ATS URL (no network)."""
import pytest

from job_scout.runner import form, run

URL = "https://jobs.lever.co/globex/abc"
FORM = """<html><body>
<form id="app" onsubmit="event.preventDefault(); window.submits++;">
  <label for="n">Full name *</label><input id="n" value="Sam Example">
  <div class="captcha-challenge" id="cap" style="width:300px;height:80px">I'm not a robot (fake)</div>
  <button type="submit" id="submit">Submit application</button>
</form>
<script>
  window.submits = 0; window.captchaClicks = 0; window.submitClicks = 0;
  document.getElementById('cap').addEventListener('click', () => window.captchaClicks++);
  document.getElementById('submit').addEventListener('click', () => window.submitClicks++);
</script></body></html>"""
THANKS = "<html><body><h1>Thank you for applying!</h1><p>Your application has been submitted.</p></body></html>"


def new_page(chromium_page):
    """A fresh context per test (routes and window state don't leak)."""
    return chromium_page.context.browser.new_context().new_page()


@pytest.fixture
def ats_page(chromium_page):
    page = new_page(chromium_page)
    page.route("https://jobs.lever.co/**", lambda route: route.fulfill(
        status=200, content_type="text/html", body=THANKS if route.request.url.endswith("/thanks") else FORM))
    page.route("https://evil.example/**", lambda route: route.fulfill(status=200, content_type="text/html", body=FORM))
    page.goto(URL + "/apply")
    yield page
    page.context.close()


@pytest.fixture
def recorded(monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(run, "INFLIGHT", tmp_path / "inflight.json")
    monkeypatch.setattr(run, "record", lambda url, status, note, dry: got.append((status, note)) or status)
    return got


def counters(page):
    return page.evaluate("() => [window.submits, window.submitClicks, window.captchaClicks]")


def test_the_fake_captcha_is_seen(ats_page):
    assert form.captcha_visible(ats_page)                     # the runner notices it, and fills anyway in assist


def test_confirmation_means_submitted_by_you(ats_page, recorded, tmp_path):
    # "you" solve the CAPTCHA and submit: here the page just moves to the thank-you page by itself
    ats_page.evaluate("() => setTimeout(() => { location.href = location.href.replace('/apply', '/thanks'); }, 300)")
    shots = []
    status = run.assist_submit(ats_page, {"url": URL}, shot=lambda tag: shots.append(tag) or str(tmp_path / f"{tag}.png"),
                               wait=10, poll_ms=200)
    assert status == "submitted" and recorded == [("submitted", "submitted by you (assist)")]
    assert shots == ["confirmation"] and not run.INFLIGHT.exists()


def test_timeout_keeps_it_blocked_and_never_clicks(ats_page, recorded):
    status = run.assist_submit(ats_page, {"url": URL}, shot=lambda tag: "x", wait=1, poll_ms=200)
    assert status == "blocked" and recorded == [("blocked", "assist timed out")]
    assert counters(ats_page) == [0, 0, 0]                     # never clicked Submit or the CAPTCHA, nothing sent
    assert ats_page.locator("#n").input_value() == "Sam Example"   # answers untouched after the hand-off


def test_a_closed_window_is_a_timeout_too(recorded):
    class Closed(FakePage):
        def wait_for_timeout(self, ms):
            raise RuntimeError("Target page, context or browser has been closed")
    status = run.assist_submit(Closed(), {"url": URL}, shot=lambda tag: "x", wait=5, poll_ms=1)
    assert status == "blocked" and recorded == [("blocked", "assist timed out")]


def test_must_still_be_on_the_ats(chromium_page, recorded):
    page = new_page(chromium_page)
    page.route("https://evil.example/**", lambda route: route.fulfill(status=200, content_type="text/html", body=FORM))
    page.goto("https://evil.example/apply")
    status = run.assist_submit(page, {"url": URL}, shot=lambda tag: "x", wait=5, poll_ms=200)
    page.context.close()
    assert status == "blocked" and "no longer on lever" in recorded[0][1] and "not handed over" in recorded[0][1]
    assert not run.INFLIGHT.exists()


class FakePage:
    """No browser: a POST to the job site arrives, then no confirmation."""
    url = URL + "/apply"

    def __init__(self):
        self.handlers, self.polls = [], 0

    def on(self, event, fn):
        self.handlers.append(fn)

    def wait_for_timeout(self, ms):
        self.polls += 1
        if self.polls == 1:
            for fn in self.handlers:
                fn(type("R", (), {"method": "POST", "url": "https://jobs.lever.co/globex/abc/apply"})())
                fn(type("R", (), {"method": "POST", "url": "https://api.hcaptcha.com/checkcaptcha"})())

    def click(self, *a, **k):
        raise AssertionError("assist mode must never click")


def test_a_submit_without_confirmation_is_unverified(recorded, monkeypatch):
    monkeypatch.setattr(run.form, "confirmed", lambda page: False)
    t = iter(range(1000))
    status = run.assist_submit(FakePage(), {"url": URL}, shot=lambda tag: "x", wait=5, poll_ms=1, clock=lambda: next(t))
    assert status == "unverified" and "check your email" in recorded[0][1]     # no double submit later


def test_assist_code_never_clicks_or_fills():
    """The hand-off code calls nothing that could click, type, select, touch a
    frame or reach a CAPTCHA service: checked on the code's own names (the
    messages it prints may say "CAPTCHA")."""
    import ast
    import inspect
    import textwrap
    fn = ast.parse(textwrap.dedent(inspect.getsource(run.assist_submit))).body[0]
    names = {n.attr for n in ast.walk(fn) if isinstance(n, ast.Attribute)} | \
        {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
    forbidden = {"click", "dblclick", "fill", "check", "type", "press", "select_option", "set_input_files",
                 "dispatch_event", "tap", "frame", "frame_locator", "frames", "mouse", "keyboard", "urlopen",
                 "submit_button", "evaluate"}
    assert not names & forbidden, names & forbidden
    assert not [n for n in names if "captcha" in n.lower()]


def test_which_jobs_assist_picks_up():
    import auto_apply
    k = "https://jobs.lever.co/globex/abc"
    log = lambda status, note: [{"key": k, "status": status, "note": note}]  # noqa: E731
    assert auto_apply.captcha_blocked(log("blocked", "captcha after submit (not solved; finish by hand)"), k)
    assert auto_apply.captcha_blocked(log("blocked", "captcha on load"), k)
    assert auto_apply.captcha_blocked(log("blocked", "assist timed out"), k)
    assert not auto_apply.captcha_blocked(log("blocked", "needs you: Why Globex?"), k)
    assert not auto_apply.captcha_blocked(log("unverified", "captcha after submit"), k)   # a submit may have gone out
    assert not auto_apply.captcha_blocked([], k)
