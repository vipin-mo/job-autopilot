"""run --url URL --account-only (Workday) and the "dry run required" gate.

A made-up Workday site served through Playwright routes (no network): job
page -> Apply -> sign-in / create-account form -> (email link) -> signed in.
The runner creates the account, records it, and stops; a Security Check or
CAPTCHA is handed to "you" (here: the fake page clears itself), never clicked,
reloaded or retried by the runner.
"""
import json
from urllib.parse import urlsplit

import pytest

from job_scout.runner import form, run, workday

HOST = "acme.wd5.myworkdayjobs.com"
JOB = f"https://{HOST}/en-US/External/job/Example-City/Software-Engineer_R1"
APPLY = JOB + "/apply"
EMAIL, PW = "sam@example.com", "pw-for-tests-only"

SECURITY = """<html><body><h1>Security Check</h1><p>Support ID: abc123</p>
<script>{clear}</script></body></html>"""
JOB_PAGE = f"""<html><body><h1>Software Engineer</h1>
<a data-automation-id="adventureButton" href="{APPLY}">Apply</a></body></html>"""
FLOW = """<html><body><div data-automation-id="progressBar">
<div data-automation-id="progressBarActiveStep">Step 1 of 5
{step}</div></div><label>First Name<input id="first"></label></body></html>"""
VERIFIED = "<html><body><p>Your account is verified.</p></body></html>"
AUTH = """<html><body><div id="box">
<input data-automation-id="email"><input type="password" data-automation-id="password">
<button data-automation-id="signInSubmitButton" id="signin">Sign In</button>
<button data-automation-id="createAccountLink" id="newacct">Create Account</button></div>
<script>
const post = (p, b) => fetch(p, {method: 'POST', body: b});
document.getElementById('signin').onclick = async () => {
  const r = await post('/signin', document.querySelector('[data-automation-id=email]').value);
  if ((await r.text()) === 'ok') location.href = location.href;
  else document.getElementById('box').insertAdjacentHTML('beforeend',
    '<div data-automation-id="errorMessage">Wrong email or password</div>');
};
document.getElementById('newacct').onclick = () => {
  document.getElementById('box').innerHTML = `
    <input data-automation-id="email"><input type="password" data-automation-id="password">
    <input type="password" data-automation-id="verifyPassword">
    <input type="checkbox" data-automation-id="createAccountCheckbox">
    %CAPTCHA%
    <button data-automation-id="createAccountSubmitButton" id="create">Create Account</button>`;
  document.getElementById('create').onclick = async () => {
    await post('/create', document.querySelector('[data-automation-id=email]').value + '|'
               + (window.byUser ? 'user' : 'runner'));
    location.href = location.href;
  };
  const cap = document.getElementById('cap');
  if (cap) {
    cap.onclick = () => post('/captcha-click', '');
    // "you": solve it and click Create Account yourself, a moment later
    setTimeout(() => { cap.remove(); window.byUser = true; document.getElementById('create').click(); }, 1500);
  }
};
</script></body></html>"""
CAPTCHA_DIV = '<div class="captcha-challenge" id="cap" style="width:300px;height:80px">not a robot (fake)</div>'


class Site:
    def __init__(self, checks=0, clears=True, captcha=False, need_verify=False, signed_in=False, step="My Information"):
        self.checks, self.clears, self.captcha, self.need_verify = checks, clears, captcha, need_verify
        self.signed_in, self.step = signed_in, step
        self.created, self.verified = None, False
        self.job_hits, self.creates, self.captcha_clicks, self.signins = 0, [], 0, 0

    def handle(self, route):
        req = route.request
        path = urlsplit(req.url).path

        def html(body):
            route.fulfill(status=200, content_type="text/html", body=body)
        if req.method == "POST":
            body = req.post_data or ""
            if path == "/create":
                self.creates.append(body)
                self.created = body.split("|")[0]
                self.signed_in = not self.need_verify
            elif path == "/signin":
                self.signins += 1
                ok = body == self.created and (self.verified or not self.need_verify)
                self.signed_in = self.signed_in or ok
                return route.fulfill(status=200, body="ok" if ok else "no")
            elif path == "/captcha-click":
                self.captcha_clicks += 1
            return route.fulfill(status=200, body="")
        if path == "/verify":
            self.verified = True
            return html(VERIFIED)
        if path.endswith("/apply"):
            return html(FLOW.format(step=self.step) if self.signed_in
                        else AUTH.replace("%CAPTCHA%", CAPTCHA_DIV if self.captcha else ""))
        self.job_hits += 1
        if self.checks:
            self.checks -= 1
            # "you" get past it in the window (the runner never reloads)
            return html(SECURITY.format(clear="setTimeout(() => location.reload(), 600);" if self.clears else ""))
        return html(JOB_PAGE)


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("ATS_EMAIL", EMAIL)
    monkeypatch.setenv("ATS_PASSWORD", PW)
    monkeypatch.setattr(workday, "ACCOUNTS", tmp_path / "workday_accounts.json")
    monkeypatch.setattr(workday, "_had_account", lambda tenant: False)
    return tmp_path


def open_site(chromium_page, site):
    page = chromium_page.context.browser.new_context().new_page()
    real_wait = page.wait_for_timeout
    page.wait_for_timeout = lambda ms: real_wait(min(ms, 300))   # the runner's long waits, shortened
    page.route(f"https://{HOST}/**", site.handle)
    return page


def handoff(wait=8):
    return lambda pg, where, then="", done=None: run.handoff_check(pg, JOB, where, then, done, wait=wait, poll_ms=150)


def accounts(env):
    return json.loads((env / "workday_accounts.json").read_text())


def test_creates_the_account_records_it_and_stops(chromium_page, env, capsys):
    site = Site()
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff())
    assert ok, msg
    assert site.creates == [f"{EMAIL}|runner"]
    e = accounts(env)[HOST]
    assert e["how"] == "account-only" and e["created_at"].startswith(e["created"])
    assert page.locator("#first").input_value() == ""          # no application field touched
    assert PW not in capsys.readouterr().out                    # the password is never printed
    page.context.close()


def test_email_verification_then_sign_in(chromium_page, env, monkeypatch):
    site = Site(need_verify=True)
    page = open_site(chromium_page, site)
    monkeypatch.setattr(workday.gmail, "wait_for_message",
                        lambda q, since, timeout=300: f"Confirm your account: https://{HOST}/verify?token=1")
    ok, msg = workday.account_only(page, JOB, check=handoff())
    assert ok, msg
    assert site.verified and site.signed_in
    assert "verified" in accounts(env)[HOST]
    page.context.close()


def test_a_security_check_is_handed_over_and_never_reloaded(chromium_page, env, capsys):
    site = Site(checks=1)
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff())
    out = capsys.readouterr().out
    assert ok, msg
    assert "Security Check on the job page: clear it yourself" in out
    assert site.job_hits == 2      # the check page, then the reload "you" did; nothing more
    page.context.close()


def test_a_security_check_not_cleared_stops_without_retrying(chromium_page, env):
    site = Site(checks=5, clears=False)
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff(wait=1))
    assert not ok and "Security Check on the job page not cleared" in msg and "nothing retried" in msg
    assert site.job_hits == 1 and site.creates == []
    assert not (env / "workday_accounts.json").exists()
    page.context.close()


def test_a_captcha_in_the_form_is_yours_to_solve_and_submit(chromium_page, env, capsys):
    site = Site(captcha=True)
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff())
    assert ok, msg
    assert site.creates == [f"{EMAIL}|user"]   # only "you" clicked Create Account
    assert site.captcha_clicks == 0
    assert "click Create Account yourself" in capsys.readouterr().out
    page.context.close()


def test_a_known_account_is_left_alone(chromium_page, env):
    workday._remember(HOST)
    site = Site()
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff())
    assert ok and "already on file" in msg and site.job_hits == 0
    page.context.close()


def test_an_account_seen_in_email_is_not_created_again(chromium_page, env, monkeypatch):
    monkeypatch.setattr(workday, "_had_account", lambda tenant: True)
    site = Site()
    page = open_site(chromium_page, site)
    ok, msg = workday.account_only(page, JOB, check=handoff())
    assert not ok and "not creating another" in msg and site.job_hits == 0
    page.context.close()


def test_only_workday_links():
    ok, msg = workday.account_only(None, "https://jobs.lever.co/acme/abc", check=handoff())
    assert not ok and "not a Workday job link" in msg


def test_handoff_only_on_the_jobs_ats(chromium_page):
    page = chromium_page.context.browser.new_context().new_page()
    page.route("https://evil.example/**", lambda r: r.fulfill(status=200, content_type="text/html",
                                                               body=SECURITY.format(clear="")))
    page.goto("https://evil.example/x")
    why = run.handoff_check(page, JOB, "the job page", wait=5, poll_ms=100)
    assert "not on the job's ATS" in why and "not handed over" in why
    page.context.close()


def test_security_check_page_is_recognised(chromium_page):
    page = chromium_page.context.browser.new_context().new_page()
    page.set_content(SECURITY.format(clear=""))
    assert form.bot_check(page) == "Security Check"
    page.set_content("<p>We build security checks for payments. " + "Lots of posting text. " * 120 + "</p>")
    assert form.bot_check(page) is None
    page.context.close()


# --- "Workday: dry run required" -------------------------------------------

def test_dry_run_required_until_one_after_the_account(env):
    assert workday.dry_run_missing(JOB).startswith(workday.DRY_RUN_REQUIRED)        # no account yet
    workday._save_accounts({HOST: {"created": "2026-12-05", "created_at": "2026-12-05T10:00:00"}})
    assert workday.dry_run_missing(JOB).startswith(workday.DRY_RUN_REQUIRED)        # no dry run
    workday.note_dry_run(JOB, when="2026-12-04T09:00:00")                           # before the account
    assert workday.dry_run_missing(JOB).startswith(workday.DRY_RUN_REQUIRED)
    workday.note_dry_run(JOB + "?utm_source=x", when="2026-12-05T11:00:00")         # same job, after
    assert workday.dry_run_missing(JOB) is None
    other = f"https://{HOST}/en-US/External/job/Example-City/Data-Engineer_R2"
    assert workday.dry_run_missing(other).startswith(workday.DRY_RUN_REQUIRED)      # per job, not per account


def test_legacy_account_with_only_a_date(env):
    workday._save_accounts({HOST: {"created": "2026-12-05"}})
    workday.note_dry_run(JOB, when="2026-12-05T08:00:00")
    assert workday.dry_run_missing(JOB) is None


def test_note_dry_run_ignores_unknown_accounts(env):
    workday.note_dry_run(JOB)
    assert not (env / "workday_accounts.json").exists()


def test_live_run_without_a_dry_run_is_stopped_before_anything(env, capsys):
    calls = []
    out = workday.apply(None, {"url": JOB, "company": "Acme"}, False,
                        record=lambda *a: calls.append(a), shot=None, inflight=None,
                        recheck=lambda: calls.append("recheck"))
    assert out == "dry-run-required" and calls == []      # nothing recorded: stays approved
    assert "Workday: dry run required" in capsys.readouterr().out


def test_a_dry_run_reaching_review_is_remembered(chromium_page, env):
    workday._remember(HOST)
    site = Site(signed_in=True, step="Review")
    page = open_site(chromium_page, site)
    out = workday.apply(page, {"url": JOB, "company": "Acme", "title": "Software Engineer"}, True,
                        record=lambda url, status, note, dry: status, shot=lambda tag: tag,
                        inflight=lambda on: None)
    assert out == "dry-run"
    assert workday.dry_run_missing(JOB) is None
    page.context.close()


@pytest.mark.parametrize("argv", [["--account-only"], ["--account-only", "--url", JOB, "--dry-run"],
                                  ["--account-only", "--url", JOB, "--assist"]])
def test_account_only_flag_rules(monkeypatch, argv):
    monkeypatch.setattr("sys.argv", ["run"] + argv)
    with pytest.raises(SystemExit) as e:
        run.main()
    assert "--account-only needs --url URL" in str(e.value)


def test_a_security_check_on_a_normal_run_is_blocked_not_retried(chromium_page, monkeypatch):
    got = []
    monkeypatch.setattr(run, "record", lambda url, status, note, dry: got.append((status, note)) or status)
    site = Site(checks=5, clears=False)
    page = open_site(chromium_page, site)
    out = run.apply_one(page, {"url": JOB, "company": "Acme", "title": "Software Engineer", "slug": "x"},
                        None, True)
    assert out == "blocked" and got == [("blocked", run.SECURITY_CHECK_NOTE)]
    assert site.job_hits == 1                 # loaded once, no second chance
    page.context.close()


BAR = """<div data-automation-id="progressBar"><ol>
<li>completed step 1 of 5<br>My Information</li><li>completed step 2 of 5<br>My Experience</li>
<li>completed step 3 of 5<br>Application Questions 1 of 2</li><li>completed step 4 of 5<br>Voluntary Disclosures</li>
<li>current step 5 of 5<br>Review</li></ol></div>"""


def test_review_needs_every_step_checked(chromium_page):
    page = chromium_page.context.browser.new_context().new_page()
    page.set_content(BAR)
    all_seen = ["My Information", "My Experience", "Application Questions 1 of 2", "Voluntary Disclosures", "Review"]
    assert workday.steps_not_checked(page, all_seen) == []
    skipped = [s for s in all_seen if s != "Application Questions 1 of 2"]
    assert workday.steps_not_checked(page, skipped) == ["Application Questions 1 of 2"]
    page.set_content("<p>no bar</p>")
    assert workday.steps_not_checked(page, all_seen) == ["(progress bar unreadable)"]   # fail closed
    page.context.close()
