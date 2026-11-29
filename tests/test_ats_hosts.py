"""ats_hosts: a URL is an ATS only if it's https on the exact domain (or a
subdomain), with a plain ASCII host. Everything else is rejected, and
fetch-time `suspicious()` drops links that imitate an ATS."""
import pytest

import ats_hosts as H

# Greek omicron in place of the "o" in "jobs": looks identical in most fonts
HOMOGLYPH = "acme.wd5.myworkdayjοbs.com"
PUNYCODE = ".".join(label.encode("idna").decode() for label in HOMOGLYPH.split("."))
# Cyrillic "о" in "greenhouse": the encoded form no longer contains "greenhouse"
PUNY_GH = "job-boards." + "greenh\u043euse".encode("idna").decode() + ".io"

REAL = [
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/X_R1", "workday"),
    ("https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/job/X_R1", "workday"),
    ("https://job-boards.greenhouse.io/acme/jobs/123", "greenhouse"),
    ("https://boards.greenhouse.io/acme/jobs/123", "greenhouse"),
    ("https://jobs.ashbyhq.com/acme/0f1e", "ashby"),
    ("https://jobs.lever.co/acme/0f1e", "lever"),
    ("https://ats.rippling.com/acme/jobs/1", "rippling"),
    # same real site written differently: browsers normalise these identically
    ("https://ACME.WD5.MYWORKDAYJOBS.COM/en-US/External/job/X_R1", "workday"),
    ("https://acme.wd5.myworkdayjobs.com:443/en-US/External/job/X_R1", "workday"),
    ("https://acme.wd5.myworkdayjobs.com./en-US/External/job/X_R1", "workday"),
]

LOOKALIKES = [
    "https://acme.myworkdayjobs.com.evil.example/job/1",          # real domain as a prefix
    "https://evilmyworkdayjobs.com/job/1",                         # no dot boundary
    "https://acme.myworkdayjobs.com@evil.example/job/1",           # userinfo: browser goes to evil.example
    "https://evil.example\\@acme.myworkdayjobs.com/job/1",         # backslash + userinfo
    "https://evil.example\\.jobs.ashbyhq.com/acme/1",              # Chrome reads "\" as "/": host evil.example
    "https://evil.example\\.acme.wd5.myworkdayjobs.com/job/1",
    "https://evil.example%2f.jobs.lever.co/acme/1",                # %-escape in the host
    "http://acme.wd5.myworkdayjobs.com/job/1",                     # not https
    f"https://{PUNYCODE}/job/1",                                   # xn-- homoglyph, encoded
    f"https://{HOMOGLYPH}/job/1",                                  # same homoglyph, raw Unicode
    f"https://{PUNY_GH}/acme/jobs/1",                              # xn-- homoglyph without the brand name
    "https://jobs．ashbyhq.com/acme/1",                        # full-width dot
    "https://jobs.ashbyhq.com:abc/acme/1",                         # invalid port
    "https://job-boards.greenhouse.io.evil.example/acme/jobs/1",
    "https://ats.rippling.com.evil.example/acme/jobs/1",
]


@pytest.mark.parametrize("url,ats", REAL)
def test_real_ats_hosts_are_recognised(url, ats):
    assert H.ats_for(url) == ats
    assert H.suspicious(url) is None


@pytest.mark.parametrize("url", LOOKALIKES)
def test_lookalikes_are_not_an_ats_and_are_dropped(url):
    assert H.ats_for(url) is None
    assert H.suspicious(url), "fetch must drop it, not send it to needs_you.md"


def test_punycode_homoglyph_is_really_punycode():
    assert PUNYCODE.split(".")[2].startswith("xn--")


@pytest.mark.parametrize("url", [
    "https://www.clever.com/careers",        # contains "lever.co" as a substring
    "https://careers.acme.com/jobs/123",     # ordinary employer site -> needs_you.md
    "https://acme.com/careers?gh_jid=123",
])
def test_ordinary_sites_are_kept(url):
    assert H.ats_for(url) is None
    assert H.suspicious(url) is None


@pytest.mark.parametrize("url", [
    "https://careers.greenhouse-supply.com/jobs/1",
    "https://jobs.ripplingcoffee.com/barista",
])
def test_known_false_positives_are_dropped(url):
    """Accepted trade-off: an employer whose own domain contains an ATS name
    is dropped as a lookalike. Rare, and the safe direction to be wrong in."""
    assert H.suspicious(url).startswith("lookalike ATS host")


@pytest.mark.parametrize("url,tenant,account", [
    ("https://globex.wd5.myworkdayjobs.com/en-US/x/job/1", "globex", "globex.wd5.myworkdayjobs.com"),
    ("https://wd3.myworkdaysite.com/en-US/recruiting/acme/Careers/job/1", "acme", "wd3.myworkdaysite.com/acme"),
    ("https://wd3.myworkdaysite.com/recruiting/ACME/Careers/details/1", "acme", "wd3.myworkdaysite.com/acme"),
    ("https://wd3.myworkdaysite.com/recruiting/other/Jobs/job/1", "other", "wd3.myworkdaysite.com/other"),
    ("https://wd3.myworkdaysite.com/en-US/", None, None),
    ("https://wd3.myworkdaysite.com.evil.example/recruiting/acme/x", None, None),
    ("https://jobs.lever.co/acme/1", None, None),
])
def test_workday_tenant_and_account(url, tenant, account):
    assert H.workday_tenant(url) == tenant
    assert H.workday_account(url) == account


def test_chrome_agrees_on_the_host_of_every_accepted_url(chromium_page):
    """Differential check against the browser's own URL parser (WHATWG): any
    URL we accept as an ATS must have the same host in Chrome, or the runner
    would fill a form on a different site than the one it checked."""
    for url in [u for u, _ in REAL] + LOOKALIKES:
        if H.ats_for(url) is None:
            continue
        chrome_host = chromium_page.evaluate("u => new URL(u).hostname", url)
        assert chrome_host.rstrip(".") == H.hostname(url), url


def test_chrome_sends_the_backslash_url_to_the_attacker(chromium_page):
    """Documents why backslashes are refused."""
    url = "https://evil.example\\.jobs.ashbyhq.com/acme/1"
    assert chromium_page.evaluate("u => new URL(u).hostname", url) == "evil.example"
    assert H.ats_for(url) is None
