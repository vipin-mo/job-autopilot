"""workday._require_host: Workday credentials are typed only on https and
exactly the job's own Workday host; anything else blocks the job."""
import pytest

from job_scout.runner import workday

HOST = "acme.wd5.myworkdayjobs.com"
JOB = f"https://{HOST}/en-US/External/job/X_R1"


class FakeLocator:
    def __init__(self, page, sel):
        self.page, self.sel = page, sel

    @property
    def first(self):
        return self

    def is_visible(self):
        return False

    def wait_for(self, **_):
        pass

    def count(self):
        return 0

    def locator(self, sel):
        return FakeLocator(self.page, sel)

    def click(self, **_):
        pass

    def all_inner_texts(self):
        return []

    def fill(self, value):
        self.page.fills.append((self.sel, value))


class FakePage:
    def __init__(self, url):
        self.url, self.fills = url, []

    def locator(self, sel):
        return FakeLocator(self, sel)

    def wait_for_timeout(self, _ms):
        pass


def test_same_host_passes():
    workday._require_host(FakePage(JOB), HOST)
    workday._require_host(FakePage(f"https://{HOST}:443/en-US/External/login"), HOST)


@pytest.mark.parametrize("url", [
    f"http://{HOST}/en-US/External/login",                      # http
    "https://other.wd5.myworkdayjobs.com/en-US/External/login",  # another tenant
    f"https://{HOST}.evil.example/login",                         # lookalike
    "https://evil.example/login",
    "https://accounts.google.com/signin",                         # SSO-style redirect
    "about:blank",
])
def test_other_page_raises(url):
    with pytest.raises(workday.WrongHost):
        workday._require_host(FakePage(url), HOST)


SITE = "https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/job/X/apply/applyManually"
SITE_ACCOUNT = "wd3.myworkdaysite.com/acme"


def test_shared_host_same_company_passes():
    workday._require_host(FakePage(SITE), SITE_ACCOUNT)


@pytest.mark.parametrize("url", [
    "https://wd3.myworkdaysite.com/en-US/recruiting/other/Careers/login",   # another company, same host
    "https://wd3.myworkdaysite.com/en-US/login",                             # no company in the path
    "https://wd5.myworkdaysite.com/en-US/recruiting/acme/Careers/login",     # another shared host
])
def test_shared_host_other_company_raises(url):
    with pytest.raises(workday.WrongHost):
        workday._require_host(FakePage(url), SITE_ACCOUNT)


@pytest.mark.parametrize("fn", [workday._sign_in, workday._create])
def test_sign_in_and_create_type_nothing_on_the_wrong_host(fn):
    page = FakePage(f"https://{HOST}.evil.example/login")
    with pytest.raises(workday.WrongHost):
        fn(page, "me@example.com", "SECRET-PW", HOST)
    assert page.fills == []


def test_authenticate_turns_wrong_host_into_a_blocked_reason(monkeypatch):
    monkeypatch.setenv("ATS_EMAIL", "me@example.com")
    monkeypatch.setenv("ATS_PASSWORD", "SECRET-PW")
    page = FakePage(f"https://{HOST}.evil.example/login")
    monkeypatch.setattr(workday, "_signed_in", lambda p: False)
    monkeypatch.setattr(workday.form, "captcha_visible", lambda p: False)
    why = workday.authenticate(page, JOB, back_to_form=lambda: None)
    assert why.startswith("refused to type Workday credentials")
    assert "SECRET-PW" not in why and page.fills == []


def test_authenticate_blocks_a_myworkdaysite_link_without_a_tenant():
    why = workday.authenticate(FakePage("https://wd3.myworkdaysite.com/en-US/"),
                               "https://wd3.myworkdaysite.com/en-US/", back_to_form=lambda: None)
    assert "can't tell the Workday company" in why


def test_playwright_errors_do_not_contain_the_typed_value(chromium_page):
    """A failed fill's error text is written to the apply log (run.py records
    str(e)[:300]) and runs/*-error.txt, so it must not echo the password."""
    chromium_page.set_content("<p>no password field here</p>")
    with pytest.raises(Exception) as e:
        chromium_page.locator('[data-automation-id="password"]').fill("SECRET-PW", timeout=300)
    assert "SECRET-PW" not in str(e.value)


@pytest.fixture
def failed_sign_in(monkeypatch):
    """A sign-in attempt that fails on the right host, so the flow moves on to
    reset / account creation."""
    monkeypatch.setenv("ATS_EMAIL", "me@example.com")
    monkeypatch.setenv("ATS_PASSWORD", "SECRET-PW")
    monkeypatch.setattr(workday, "_signed_in", lambda p: False)
    monkeypatch.setattr(workday, "_sign_in", lambda *a: False)
    monkeypatch.setattr(workday.form, "captcha_visible", lambda p: False)
    monkeypatch.setattr(workday, "_accounts", lambda: {})

    def must_not(*a, **k):
        raise AssertionError("dry run created an account or reset a password")
    monkeypatch.setattr(workday, "_create", must_not)
    monkeypatch.setattr(workday, "_reset_password", must_not)


def test_dry_run_with_no_known_account_never_signs_in(failed_sign_in, monkeypatch):
    """No workday_accounts.json entry, no per-tenant password, no past emails:
    a dry run stops before typing anything (a failed sign-in on the
    employer's site counts against the email; repeats can lock it)."""
    monkeypatch.setattr(workday, "_had_account", lambda tenant: False)

    def no_sign_in(*a):
        raise AssertionError("dry run tried to sign in to an account that may not exist")
    monkeypatch.setattr(workday, "_sign_in", no_sign_in)
    page = FakePage(JOB)
    why = workday.authenticate(page, JOB, back_to_form=lambda: None, dry=True)
    assert why == workday.DRY_NO_ACCOUNT == "dry-run: no account, would create"
    assert page.fills == []


@pytest.mark.parametrize("known", ["runner", "emails"])
def test_dry_run_signs_in_to_a_known_account(failed_sign_in, monkeypatch, known):
    calls = []
    monkeypatch.setattr(workday, "_sign_in", lambda *a: calls.append(a) or True)
    monkeypatch.setattr(workday, "_remember", lambda account: None)
    monkeypatch.setattr(workday, "_had_account", lambda tenant: known == "emails")
    if known == "runner":
        monkeypatch.setattr(workday, "_accounts", lambda: {"acme.wd5.myworkdayjobs.com": {"created": "2026-11-01"}})
    assert workday.authenticate(FakePage(JOB), JOB, back_to_form=lambda: None, dry=True) is None
    assert len(calls) == 1


def test_dry_run_never_resets_a_password(failed_sign_in, monkeypatch):
    monkeypatch.setattr(workday, "_had_account", lambda tenant: True)
    monkeypatch.setenv("RUNNER_AUTO_RESET_PASSWORD", "1")
    why = workday.authenticate(FakePage(JOB), JOB, back_to_form=lambda: None, dry=True)
    assert why.startswith("dry-run: would reset the acme Workday password")
