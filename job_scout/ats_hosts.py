"""Which hosts belong to which ATS (stdlib only).

Matching is exact: a URL is on an ATS only if it is https and its host IS one
of the domains below or a subdomain of one. A substring test ("myworkdayjobs"
in host) would also accept lookalikes such as
acme.myworkdayjobs.com.evil.example or https://acme.myworkdayjobs.com@evil.example,
and the runner types your Workday password into whatever it treats as Workday.
"""
import re
from urllib.parse import parse_qs, urlsplit

ATS_DOMAINS = {
    "workday": ("myworkdayjobs.com", "myworkdaysite.com"),
    "ashby": ("ashbyhq.com",),
    "greenhouse": ("greenhouse.io",),
    "lever": ("lever.co",),
    "rippling": ("rippling.com",),
    "workable": ("workable.com",),
    "smartrecruiters": ("smartrecruiters.com",),
    "jobright": ("jobright.ai",),
}
# A host containing one of these but not on the real domain is a lookalike.
# ("lever.co" only at a label start: clever.com is not a lookalike.)
LOOKALIKE = re.compile(r"myworkday|ashbyhq|greenhouse|(?:^|[.-])lever\.co|rippling|workable|smartrecruiters", re.I)


# A hostname is ASCII letters, digits, hyphens and dots only. Anything else
# can parse one way here and another way in Chrome. Example:
# https://evil.example\.jobs.ashbyhq.com/ has host "evil.example\.jobs.ashbyhq.com"
# for Python (which would call it Ashby) but "evil.example" for the browser,
# which reads "\" as "/". The same goes for %-escapes, Unicode look-alike
# letters and full-width dots, so all of them are refused.
_HOST_OK = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)*")


def _netloc_problem(s):
    """Why the host part of a split URL can't be trusted, or None."""
    if "@" in s.netloc:
        return "credentials in the URL"
    if "\\" in s.netloc:
        return "backslash in the host"
    try:
        s.port
    except ValueError:
        return "invalid port"
    host = (s.hostname or "").rstrip(".")
    if not host:
        return "no host"
    if not _HOST_OK.fullmatch(host):
        return f"invalid characters in host {host!r}"
    return None


def hostname(url):
    """Lower-case host of a URL, without port, credentials or trailing dot."""
    try:
        return (urlsplit(url or "").hostname or "").rstrip(".")
    except ValueError:
        return ""


def on_domain(host, domain):
    return host == domain or host.endswith("." + domain)


def ats_for(url):
    """The ATS name for an https URL on a real ATS host, else None."""
    try:
        s = urlsplit(url or "")
    except ValueError:
        return None
    if s.scheme != "https" or _netloc_problem(s):
        return None
    host = hostname(url)
    for name, domains in ATS_DOMAINS.items():
        if any(on_domain(host, d) for d in domains):
            return name
    return None


def workday_tenant(url):
    """The company's Workday account space for a Workday job URL, else None.
    Workday accounts and passwords are per tenant:
      https://acme.wd5.myworkdayjobs.com/en-US/External/job/...  -> "acme"
      https://wd3.myworkdaysite.com/en-US/recruiting/globex/Jobs/... -> "globex"
    (on myworkdaysite.com the host is shared, the tenant is in the path)."""
    if ats_for(url) != "workday":
        return None
    host = hostname(url)
    if on_domain(host, "myworkdaysite.com"):
        parts = [p for p in urlsplit(url).path.split("/") if p]
        i = parts.index("recruiting") + 1 if "recruiting" in parts else len(parts)
        return parts[i].lower() if i < len(parts) else None
    return host.split(".")[0]


def workday_account(url):
    """Key for one Workday account: the host, plus the tenant when the host
    is shared by many companies (myworkdaysite.com)."""
    host, tenant = hostname(url), workday_tenant(url)
    if not tenant:
        return None
    return f"{host}/{tenant}" if on_domain(host, "myworkdaysite.com") else host


def suspicious(url):
    """Why a job link should not be followed at all, or None if it's fine.
    Non-ATS employer sites are fine (they go to the "needs you" list)."""
    try:
        s = urlsplit(url or "")
    except ValueError:
        return "unparseable URL"
    if s.scheme != "https":
        return f"not https ({s.scheme or 'no scheme'})"
    problem = _netloc_problem(s)
    if problem:
        return problem
    host = hostname(url)
    if LOOKALIKE.search(host) and not ats_for(url):
        return f"lookalike ATS host {host}"
    if any(label.startswith("xn--") for label in host.split(".")):
        # internationalised (punycode) name: the usual way to spell a real
        # brand with look-alike letters; employer job links don't use them
        return f"punycode host {host}"
    return None


def board(url):
    """The employer's own job board a URL is on, as "ats/slug", else None:
      https://boards.greenhouse.io/globex/jobs/1        -> "greenhouse/globex"
      https://jobs.ashbyhq.com/globex/...                -> "ashby/globex"
      https://jobs.lever.co/globex/...                   -> "lever/globex"
      https://globex.wd5.myworkdayjobs.com/en-US/X/...   -> "workday/globex.wd5.myworkdayjobs.com"
    Only on a real ATS host (ats_for), so a look-alike never names a board."""
    ats = ats_for(url)
    if ats == "workday":
        acct = workday_account(url)
        return f"workday/{acct}" if acct else None
    if ats not in ("greenhouse", "ashby", "lever"):
        return None
    s = urlsplit(url)
    parts = [p for p in s.path.split("/") if p]
    if ats == "greenhouse" and parts[:1] == ["embed"]:
        slug = parse_qs(s.query).get("for", [""])[0]
    else:
        slug = parts[0] if parts else ""
    slug = slug.lower()
    return f"{ats}/{slug}" if re.fullmatch(r"[a-z0-9_-]+", slug) else None
