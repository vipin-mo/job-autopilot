"""gmail.find_link: only a link whose real host is exactly the tenant's
Workday host is ever opened (the runner may type the password there)."""
from job_scout.runner import gmail

HOST = "acme.wd5.myworkdayjobs.com"
GOOD = "https://acme.wd5.myworkdayjobs.com/en-US/External/activate?token=abc&id=1"


def test_picks_the_tenant_link():
    mail = (f'<a href="https://www.workday.com/privacy">privacy</a> '
            f'<a href="{GOOD.replace("&", "&amp;")}">Verify your account</a>')
    assert gmail.find_link(mail, HOST) == GOOD


def test_prefers_the_matching_link_over_other_tenant_links():
    mail = f"https://{HOST}/en-US/External  {GOOD}"
    assert gmail.find_link(mail, HOST) == GOOD


def test_refuses_tenant_host_only_in_the_query_string():
    mail = f"https://click.tracker.example/c?u=https%3A%2F%2F{HOST}%2Fverify&r={HOST}/verify"
    assert gmail.find_link(mail, HOST) is None


def test_refuses_other_hosts():
    for link in (f"https://{HOST}.evil.example/verify?token=1",
                 "https://other.wd5.myworkdayjobs.com/verify?token=1",
                 f"https://evil.example\\.{HOST}/verify?token=1",
                 f"https://user@{HOST}/verify?token=1"):
        assert gmail.find_link(link, HOST) is None, link


def test_refuses_http():
    assert gmail.find_link(f"http://{HOST}/verify?token=1", HOST) is None


def test_reset_link_requires_the_pattern_when_fallback_is_off():
    assert gmail.find_link(f"https://{HOST}/en-US/External", HOST,
                           r"reset|password", fallback=False) is None
    reset = f"https://{HOST}/en-US/External/passwordreset?token=1"
    assert gmail.find_link(f"https://{HOST}/x {reset}", HOST, r"reset|password", fallback=False) == reset


def test_myworkdaysite_link_on_the_shared_host():
    host = "wd3.myworkdaysite.com"
    link = "https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/activate?token=1"
    assert gmail.find_link(link, host) == link


def test_no_link_reason_tells_missing_email_from_tracked_link():
    assert gmail.no_link_reason(None, HOST, "verification") == "no verification email arrived within 5 min"
    tracked = "Verify: https://click.tracker.example/ls/click?upn=SECRET-TOKEN-123 https://www.workday.com/privacy"
    why = gmail.no_link_reason(tracked, HOST, "verification")
    assert "arrived but has no link on " + HOST in why
    assert "click.tracker.example" in why and "www.workday.com" in why
    assert "SECRET-TOKEN-123" not in why       # hosts only: links carry one-time tokens
