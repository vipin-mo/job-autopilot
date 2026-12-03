#!/usr/bin/env python3
"""Job fetcher — pulls public job listings into data/raw/latest.json.

Sources (all public, no auth):
  - Greenhouse boards API   https://boards-api.greenhouse.io/v1/boards/{token}/jobs
  - Ashby job-board API     https://api.ashbyhq.com/posting-api/job-board/{org}
  - Lever postings API      https://api.lever.co/v0/postings/{org}?mode=json
  - GitHub job-tracker repos, markdown-pipe-table style (speedyapply, vanshb03, ...)
  - GitHub job-tracker repos, HTML-table style (SimplifyJobs/New-Grad-Positions, ...)
  - Jobright public search pages, resolved to the employer's own ATS posting
  - Jobright personalised recommendations (your session in secrets/, optional)

Which boards/pages, and the title/location filters, come from
profile/search.json. Jobs at manual_only_companies go to data/manual_only.md
(see manual_only.py) instead of the output. Jobs already recorded in data/seen.json (a prior run) are dropped before
writing output, so repeat runs only surface genuinely new listings.

Stdlib only. Failures per-source are tolerated and reported, never fatal.
"""
import json
import os
import re
import sys
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import ats_hosts
import manual_only
import paths
import seen_store

# Settings from .env, parsed the same way as the runner's config.py (the
# shell's environment wins), so a standalone run and a run from discover
# use the same limits. Only the settings read here are loaded: passwords
# and tokens in .env never enter this process.
FETCH_SETTINGS = ("MAX_POSTING_AGE_DAYS", "MAX_POSTING_AGE_DAYS_BOARDS")
for _k, _v in paths.read_env_file().items():
    if _k in FETCH_SETTINGS:
        os.environ.setdefault(_k, _v)

CFG = paths.search_config()
OUT_DIR = paths.DATA_DIR / "raw"
MAX_YEARS = CFG.get("max_years_experience", 3)
UA = {"User-Agent": "Mozilla/5.0 (job-autopilot personal script)"}

INCLUDE = re.compile(CFG["title_include_regex"])
EXCLUDE = re.compile(CFG["title_exclude_regex"])
US_LOC = re.compile(CFG["us_location_regex"])
EXCLUDED_COMPANIES = CFG.get("excluded_companies", [])
MANUAL_ONLY = CFG.get("manual_only_companies", [])
# posting age limits (days): your hand-picked boards keep long-running
# postings longer than the community trackers / Jobright do
MAX_AGE_BOARDS = int(os.environ.get("MAX_POSTING_AGE_DAYS_BOARDS", "60"))
MAX_AGE = int(os.environ.get("MAX_POSTING_AGE_DAYS", "30"))
# (reason, company) for every otherwise-kept job a filter below dropped;
# main() slices it per source for the report
DROPPED = []


def get(url, timeout=20):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def keep(title, location, company=""):
    # whole-word match, not equality — "TikTok USDS" / "TikTok Inc." must
    # count as TikTok (same matching as manual_only_companies)
    if manual_only.company_matches(company, EXCLUDED_COMPANIES):
        return False
    if not INCLUDE.search(title or ""):
        return False
    if EXCLUDE.search(title or ""):
        return False
    loc = (location or "").strip()
    # empty or bare "Remote" (no country/region qualifier): pass it through and
    # let the scoring step judge logistics — the tracker sources are US-scoped,
    # and a qualified non-US remote ("Remote - Canada") still fails below
    if not loc or loc.lower() == "remote":
        return True
    return bool(US_LOC.search(loc))


NO_SPONSOR_EMOJI = "\U0001F6C2"  # 🛂 — shared convention: "does NOT offer sponsorship"


def sponsorship_from_text(*texts):
    """H1B sponsorship is not exposed by any structured API here — only the
    community trackers annotate it (via the 🛂 emoji convention). We can only
    ever confirm "no"; absence of the marker doesn't mean sponsorship is offered."""
    return "no" if any(NO_SPONSOR_EMOJI in (t or "") for t in texts) else "unknown"


US_FLAG = "\U0001F1FA\U0001F1F8"  # 🇺🇸
# A U.S. citizen is always a "U.S. person", so a profile that says it is NOT
# one (work_auth.us_person_itar = "No") can't take citizenship-only jobs:
# those rows are dropped. Otherwise (yes / not set) they're kept and flagged.
NOT_US_PERSON = str(paths.profile().get("work_auth", {}).get("us_person_itar", "")).strip().lower() == "no"


def us_flag_means_citizenship(page):
    """True when the page's own legend says 🇺🇸 = requires U.S. citizenship
    (SimplifyJobs, vanshb03: "🇺🇸 - Requires U.S. Citizenship"). Checked per
    fetch, so a tracker that changes or drops its legend can't make us drop
    rows on a guess: unexplained 🇺🇸 rows are flagged, not dropped."""
    for line in page.splitlines():
        t = line.strip()
        if US_FLAG in t and not t.startswith(("|", "<td", "<tr")) and re.search(r"citizen", t, re.I):
            return True
    return False


def citizenship_check(row_text, company, flags, legend_says_citizen):
    """The row's red flags, or None to drop it. 🇺🇸 rows on a page whose
    legend says "requires U.S. citizenship" get "us_citizen_only" and are
    dropped when your profile says you're not a U.S. person; 🇺🇸 on a page
    that doesn't explain it gets "us_flag_unclear" and is kept."""
    if US_FLAG not in (row_text or ""):
        return flags
    if not legend_says_citizen:
        return flags + ["us_flag_unclear"]
    if NOT_US_PERSON:
        DROPPED.append(("us_citizen_only", company))
        return None
    return flags + ["us_citizen_only"]


# citizenship / clearance stated in the title itself; same rule as 🇺🇸 rows
CITIZEN_TITLE = re.compile(r"(?i)\bU\.?S\.? citizen|\bUS citizenship|citizenship required|clearance required|"
                           r"\bTS/SCI\b|secret clearance|public trust|\bU\.?S\.? persons?\b")


def citizenship_in_title(job):
    """False = drop (title requires U.S. citizenship / clearance and you're
    not a U.S. person); else True, with "us_citizen_only" added if it does."""
    if not CITIZEN_TITLE.search(job.get("title") or ""):
        return True
    if NOT_US_PERSON:
        DROPPED.append(("citizen_title", job.get("company", "")))
        return False
    job["red_flags"] = sorted(set((job.get("red_flags") or []) + ["us_citizen_only"]))
    return True


UUID_ISH = re.compile(r"[0-9a-f]{8}[\s-]?[0-9a-f]{4}[\s-]?[0-9a-f]{4}[\s-]?[0-9a-f]{4}[\s-]?[0-9a-f]{12}", re.I)


def bad_company_name(name):
    """A tracker company cell that isn't a name: empty, a UUID (vanshb03
    sometimes lists "F7d8749a 72d6 407c ..."), only digits, a link, or
    starting with an emoji/symbol."""
    n = (name or "").strip()
    if not n or n.isdigit() or UUID_ISH.fullmatch(n):
        return True
    if re.match(r"(?i)(https?:|www\.|\[|<a\b)", n):
        return True
    return not (n[0].isalnum() or n[0] in "&('\"")


SLUG_ATS = ("greenhouse", "ashby", "lever")


def company_from_link(url, timeout=10):
    """The company behind a tracker apply link, from the ATS it ends up on
    (one request; follows the tracker's short-link redirect):
    jobs.ashbyhq.com/shield/... -> "Shield". "" when it can't tell."""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            final = r.geturl()
    except Exception:  # noqa: BLE001 — unknown, not fatal
        return ""
    ats = ats_hosts.ats_for(final)
    slug = ""
    if ats in SLUG_ATS:
        m = re.match(r"https://[^/]+/(?:embed/job_app\?for=)?([\w-]+)", final)
        slug = m.group(1) if m else ""
    elif ats == "workday":
        slug = ats_hosts.workday_tenant(final) or ""
    if not slug or slug in ("jobs", "embed"):
        return ""
    return CFG.get("company_names", {}).get(slug) or slug.replace("-", " ").title()


def fix_company(company, link):
    """(company, extra red flags) for a tracker row."""
    if not bad_company_name(company):
        return company, []
    real = company_from_link(link) if link.startswith("https://") else ""
    return (real, []) if real else (company.strip() or "(unknown company)", ["company_name_unclear"])


def iso_day(s):
    """'2026-11-19T12:12:24-05:00' / '2026-11-30 05:55:57' -> '2026-11-19'."""
    m = re.match(r"(\d{4}-\d{2}-\d{2})", s or "")
    return m.group(1) if m else ""


def epoch_ms_day(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def tracker_day(cell, today=None):
    """A tracker's age/date cell -> ISO day, or "" if it isn't one.
      "5d" / "3w" / "2h" -> that long ago.  "1mo": SimplifyJobs shows days only
      up to 29, so "Nmo" is past 30*N days — counted as 30*N + 1.
      "Nov 26" (vanshb03, no year) -> this year, or last year if that's ahead."""
    today = today or date.today()
    c = re.sub(r"<[^>]+>", "", cell or "").strip().lower()
    m = re.fullmatch(r"(\d+)\s*(h|d|w|mo)", c)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        days = {"h": 0, "d": n, "w": 7 * n, "mo": 30 * n + 1}[unit]
        return (today - timedelta(days=days)).isoformat()
    m = re.fullmatch(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})", c)
    if m and m.group(1) in MONTHS:
        try:
            d = date(today.year, MONTHS[m.group(1)], int(m.group(2)))
        except ValueError:
            return ""
        return (d.replace(year=d.year - 1) if d > today else d).isoformat()
    return ""


def too_old(posted, limit, company, today=None):
    """True (and counted) when `posted` is more than `limit` days ago. No date: keep."""
    if not posted:
        return False
    if ((today or date.today()) - date.fromisoformat(posted)).days > limit:
        DROPPED.append(("too_old", company))
        return True
    return False


def red_flags_for(h1b_sponsorship):
    """Deterministic red flags derivable at fetch time. The scoring agent
    appends to this list (e.g. "requires_phd") — never removes from it, and
    never lets these lower the score (see job_scout/profile.md)."""
    return ["no_sponsorship"] if h1b_sponsorship == "no" else []


GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{}/jobs"
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{}"
LEVER_URL = "https://api.lever.co/v0/postings/{}?mode=json"


def company_name(token):
    return CFG.get("company_names", {}).get(token, token)


def fetch_greenhouse(token):
    data = json.loads(get(GREENHOUSE_URL.format(token)))
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        # first_published = when it went up; updated_at is bumped for whole
        # boards at once, so it's only the fallback
        posted = iso_day(j.get("first_published") or j.get("updated_at"))
        if keep(j.get("title", ""), loc, company_name(token)) and not too_old(posted, MAX_AGE_BOARDS, company_name(token)):
            url = j.get("absolute_url", "")
            if ats_hosts.ats_for(url) != "greenhouse" and j.get("id"):
                # absolute_url is the company's own careers site (no form the
                # runner can fill): keep the Greenhouse posting URL instead;
                # the Greenhouse adapter opens its embed form if it redirects
                url = f"https://job-boards.greenhouse.io/{token}/jobs/{j['id']}"
            out.append({"source": f"greenhouse/{token}", "company": company_name(token),
                        "title": j["title"], "location": loc, "posted": posted,
                        "url": url, "h1b_sponsorship": "unknown",
                        "red_flags": red_flags_for("unknown")})
    return out


def fetch_ashby(org):
    data = json.loads(get(ASHBY_URL.format(org)))
    out = []
    for j in data.get("jobs", []):
        # the bare "location" is just a city ("San Francisco") which the US
        # filter can't judge — fold in the region/country from the address
        addr = (j.get("address") or {}).get("postalAddress") or {}
        loc = ", ".join(p for p in (j.get("location", ""),
                                    addr.get("addressRegion", ""),
                                    addr.get("addressCountry", "")) if p)
        if j.get("isRemote"):
            loc = f"Remote — {loc}" if loc else "Remote"
        posted = iso_day(j.get("publishedAt"))
        if keep(j.get("title", ""), loc, company_name(org)) and not too_old(posted, MAX_AGE_BOARDS, company_name(org)):
            out.append({"source": f"ashby/{org}", "company": company_name(org),
                        "title": j["title"], "location": loc, "posted": posted,
                        "url": j.get("jobUrl", ""), "h1b_sponsorship": "unknown",
                        "red_flags": red_flags_for("unknown")})
    return out


def fetch_lever(org):
    data = json.loads(get(LEVER_URL.format(org)))
    out = []
    for j in data:
        loc = (j.get("categories") or {}).get("location", "")
        posted = epoch_ms_day(j.get("createdAt"))
        if keep(j.get("text", ""), loc, company_name(org)) and not too_old(posted, MAX_AGE_BOARDS, company_name(org)):
            out.append({"source": f"lever/{org}", "company": company_name(org),
                        "title": j["text"], "location": loc, "posted": posted,
                        "url": j.get("hostedUrl", ""), "h1b_sponsorship": "unknown",
                        "red_flags": red_flags_for("unknown")})
    return out


NEXT_DATA = re.compile(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)


def _slugs(company):
    base = re.sub(r"\b(inc|llc|ltd|corp(oration)?|co|technologies|labs?|ai|group)\b\.?", "", company.lower())
    words = re.findall(r"[a-z0-9]+", base) or re.findall(r"[a-z0-9]+", company.lower())
    full = re.findall(r"[a-z0-9]+", company.lower())
    out = []
    for w in ("".join(words), "-".join(words), "".join(full), "-".join(full), words[0] if words else ""):
        if w and w not in out:
            out.append(w)
    return out


def _norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def resolve_on_board(company, title):
    """Jobright hides the employer link behind a login, so look the same
    posting up on the company's own public Greenhouse/Ashby/Lever board.
    Returns the ATS posting url, or None when no exact-title match exists."""
    want = _norm_title(title)
    for slug in _slugs(company):
        for url, rows, t_key, u_key in (
                (GREENHOUSE_URL.format(slug), lambda d: d.get("jobs", []), "title", "absolute_url"),
                (ASHBY_URL.format(slug), lambda d: d.get("jobs", []), "title", "jobUrl"),
                (LEVER_URL.format(slug), lambda d: d if isinstance(d, list) else [], "text", "hostedUrl")):
            try:
                data = json.loads(get(url, timeout=12))
            except Exception:  # noqa: BLE001 — 404 = not this ATS/slug
                continue
            for j in rows(data):
                if _norm_title(j.get(t_key)) == want and j.get(u_key):
                    if t_key == "title" and "greenhouse" in url and j.get("id"):
                        # canonical board url — absolute_url is often a custom careers domain
                        return f"https://job-boards.greenhouse.io/{slug}/jobs/{j['id']}"
                    return j[u_key]
    return None


def fetch_jobright(url):
    """Jobright public search page: listings come from the page's __NEXT_DATA__;
    each kept one is resolved to its employer ATS posting (unresolvable ones
    are dropped — the runner can't apply through Jobright without a login)."""
    data = json.loads(NEXT_DATA.search(get(url)).group(1))
    out = []
    for item in data["props"]["pageProps"].get("jobList", []):
        j, c = item.get("jobResult") or {}, item.get("companyResult") or {}
        company, title = c.get("companyName", ""), j.get("jobTitle", "")
        if (j.get("minYearsOfExperience") or 0) > MAX_YEARS or not keep(title, j.get("jobLocation", ""), company):
            continue
        posted = iso_day(j.get("publishTime"))
        if too_old(posted, MAX_AGE, company):  # before the board lookups below
            continue
        ats = resolve_on_board(company, title)
        if ats:
            out.append({"source": "jobright", "company": company, "title": title,
                        "location": j.get("jobLocation", ""), "url": ats, "posted": posted,
                        "h1b_sponsorship": "unknown", "red_flags": red_flags_for("unknown")})
    return out


JOBRIGHT_SESSION = paths.SECRETS_DIR / "jobright_session.txt"
# reposting sites, not the employer's own form (often duplicates of jobs we already have)
AGGREGATORS = re.compile(r"linkedin\.com|jobright\.ai|dice\.com|ziprecruiter\.|indeed\.|glassdoor\.|monster\.com|simplyhired|talent\.com|builtin\.com", re.I)
JOBRIGHT_RECS = "https://jobright.ai/swan/recommend/list/jobs?refresh=false&sortCondition=0&position={}&count=20"


def employer_url(u):
    """Normalise an ATS link: Greenhouse embed form -> its public posting."""
    m = re.search(r"greenhouse\.io/embed/job_app\?(?=.*\bfor=([\w-]+))(?=.*\btoken=(\d+))", u or "")
    if m:
        return f"https://job-boards.greenhouse.io/{m.group(1)}/jobs/{m.group(2)}"
    return (u or "").replace("?source=jobright", "").rstrip("?")


def fetch_jobright_recs(pages=10):
    """Your personalised Jobright recommendations (your own logged-in session:
    secrets/jobright_session.txt holding `SESSION_ID=...`, never committed).
    Uses the employer link Jobright shows signed-in users; LinkedIn-only and
    aggregator listings are dropped (no employer form to fill)."""
    cookie = JOBRIGHT_SESSION.read_text().strip()
    out, ids = [], set()
    for page in range(pages):
        req = urllib.request.Request(JOBRIGHT_RECS.format(page * 20), headers={
            **UA, "Cookie": cookie, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
        if not data.get("success"):
            raise RuntimeError(f"session rejected ({data.get('errorMsg') or data.get('errorCode')}) — re-export SESSION_ID")
        rows = (data.get("result") or {}).get("jobList") or []
        if not rows:
            break
        for item in rows:
            j, c = item.get("jobResult") or {}, item.get("companyResult") or {}
            if j.get("jobId") in ids:
                continue
            ids.add(j.get("jobId"))
            company, title = c.get("companyName", ""), j.get("jobTitle", "")
            url = employer_url(j.get("originalUrl") or j.get("applyLink"))
            if (not url.startswith("http") or AGGREGATORS.search(url)
                    or (j.get("minYearsOfExperience") or 0) > MAX_YEARS
                    or not keep(title, j.get("jobLocation", ""), company)):
                continue
            posted = iso_day(j.get("publishTime"))
            if too_old(posted, MAX_AGE, company):
                continue
            out.append({"source": "jobright_recs", "company": company, "title": title,
                        "location": j.get("jobLocation", ""), "url": url, "posted": posted,
                        "h1b_sponsorship": "unknown", "red_flags": red_flags_for("unknown")})
    return out


MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
HTML_LINK = re.compile(r'<a\s+href="(https?://[^"]+)"')
TAG = re.compile(r"<[^>]+>")


def strip_tags(s):
    return re.sub(r"\s+", " ", TAG.sub(" ", s)).strip()


def clean_cell(s):
    """Reduce a tracker table cell to plain text: resolve markdown links to
    their text (never blanket-strip parens — titles like "Research Engineer
    (Machine Learning)" must keep the part the filters match on), then drop
    leftover markdown emphasis/brackets and HTML tags."""
    s = MD_LINK.sub(r"\1", s)
    s = re.sub(r"[\[\]*]", "", s)
    return strip_tags(s)


def fetch_tracker(url):
    """Parse markdown pipe tables: | company | role | location | ... | link |
    Link may be a markdown [text](url) or an HTML <a href="url"> (vanshb03-style).
    A 🔒 where the link would be means the listing is closed: skipped, like
    the HTML tables do (it used to come through with no URL and get marked seen)."""
    out = []
    page = get(url)
    citizen = us_flag_means_citizenship(page)
    date_col = None
    for line in page.splitlines():
        if not line.startswith("|") or line.count("|") < 4:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if cells and cells[0].lower() == "company":  # header: find this table's age/date column
            names = [clean_cell(c).lower() for c in cells]
            date_col = next((i for i, n in enumerate(names) if n in ("age", "date posted", "date", "posted")), None)
            continue
        if len(cells) < 3 or cells[0].lower() in (":-", "---", ""):
            continue
        if "\U0001F512" in "|".join(cells[3:]):  # 🔒 instead of a link: closed, skip (never marked seen)
            continue
        company = clean_cell(cells[0])
        title_cell, loc = cells[1], cells[2]
        # search only the non-company cells for the apply link — the company
        # name itself is often also a hyperlink (to the company homepage),
        # which would otherwise get picked up instead of the real posting link
        rest = "|".join(cells[1:])
        links = [(m.start(), m.group(2)) for m in MD_LINK.finditer(rest)]
        links += [(m.start(), m.group(1)) for m in HTML_LINK.finditer(rest)]
        link = max(links)[1] if links else ""
        title = clean_cell(title_cell)
        loc = strip_tags(loc)
        posted = tracker_day(cells[date_col]) if date_col is not None and date_col < len(cells) else ""
        if title and keep(title, loc, company) and not too_old(posted, MAX_AGE, company):
            company, fixed = fix_company(company, link)
            if manual_only.company_matches(company, EXCLUDED_COMPANIES):
                continue
            # 🛂 / 🇺🇸 may sit in their own column rather than the title cell — scan the row
            h1b = sponsorship_from_text(line)
            flags = citizenship_check(line, company, red_flags_for(h1b) + fixed, citizen)
            if flags is None:
                continue
            out.append({"source": "tracker", "company": company, "title": title,
                        "location": loc, "url": link, "posted": posted,
                        "h1b_sponsorship": h1b, "red_flags": flags})
    return out


ROW = re.compile(r"<tr>(.*?)</tr>", re.DOTALL)
CELL = re.compile(r"<td>(.*?)</td>", re.DOTALL)
HEAD = re.compile(r"<th[^>]*>(.*?)</th>", re.DOTALL)


def fetch_html_table(url):
    """Parse HTML-table job lists (SimplifyJobs-style):
    <tr><td>company</td><td>role</td><td>location</td><td><a href=...>apply</a></td>...</tr>
    Rows for a second role at the same company repeat the company cell as "↳"
    (ditto) instead of the name — carry the last real company name forward.
    A 🔒 in the application cell means the listing is closed — skip it."""
    out = []
    html = get(url)
    citizen = us_flag_means_citizenship(html)
    last_company, date_col = "", None
    for row in ROW.findall(html):
        heads = [strip_tags(h).lower() for h in HEAD.findall(row)]
        if heads:  # header row: find this table's age/date column
            date_col = next((i for i, n in enumerate(heads) if n in ("age", "date posted", "date", "posted")), None)
            continue
        cells = CELL.findall(row)
        if len(cells) < 4:
            continue
        company = strip_tags(cells[0]).lstrip("\U0001F525 ")  # drop leading 🔥 (FAANG+ marker)
        if company in ("", "↳"):
            company = last_company
        else:
            last_company = company
        if "\U0001F512" in cells[3]:  # 🔒 closed
            continue
        title = strip_tags(cells[1])
        loc = strip_tags(re.sub(r"(?i)<\s*/?\s*br\s*/?\s*>", ", ", cells[2]))
        m = HTML_LINK.search(cells[3])
        link = m.group(1) if m else ""
        posted = tracker_day(cells[date_col]) if date_col is not None and date_col < len(cells) else ""
        if title and link and keep(title, loc, company) and not too_old(posted, MAX_AGE, company):
            company, fixed = fix_company(company, link)
            if manual_only.company_matches(company, EXCLUDED_COMPANIES):
                continue
            # 🛂 / 🇺🇸 may sit in their own column rather than the title cell — scan the row
            h1b = sponsorship_from_text(row)
            flags = citizenship_check(row, company, red_flags_for(h1b) + fixed, citizen)
            if flags is None:
                continue
            out.append({"source": "html_table", "company": company, "title": title,
                        "location": loc, "url": link, "posted": posted,
                        "h1b_sponsorship": h1b, "red_flags": flags})
    return out


def _drop_note(dropped):
    c = Counter(r for r, _ in dropped)
    parts = [f"-{c['us_citizen_only']} \U0001F1FA\U0001F1F8" if c["us_citizen_only"] else "",
             f"-{c['citizen_title']} citizenship/clearance in title" if c["citizen_title"] else "",
             f"-{c['too_old']} older than limit" if c["too_old"] else ""]
    parts = [x for x in parts if x]
    return f" ({', '.join(parts)})" if parts else ""


def main():
    results, report = [], []
    DROPPED.clear()

    def run(label, fn, arg, hint=""):
        """One source: its kept count, and what the 🇺🇸 / age filters dropped."""
        nonlocal results
        before = len(DROPPED)
        try:
            got = fn(arg)
        except Exception as e:  # noqa: BLE001 — one source failing never stops the rest
            report.append(f"{label}: FAILED ({e}){hint}")
            return
        got = [j for j in got if citizenship_in_title(j)]
        results += got
        report.append(f"{label}: {len(got)}{_drop_note(DROPPED[before:])}")

    # include the API URL so a blocked-egress run can WebFetch it instead
    for tok in CFG.get("greenhouse_boards", []):
        run(f"greenhouse/{tok}", fetch_greenhouse, tok, f" [{GREENHOUSE_URL.format(tok)}]")
    for org in CFG.get("ashby_orgs", []):
        run(f"ashby/{org}", fetch_ashby, org, f" [{ASHBY_URL.format(org)}]")
    for org in CFG.get("lever_orgs", []):
        run(f"lever/{org}", fetch_lever, org, f" [{LEVER_URL.format(org)}]")
    for url in CFG.get("tracker_pages", []):
        run(f"tracker {url.split('/')[-3]}", fetch_tracker, url)
    for url in CFG.get("html_table_pages", []):
        run(f"html_table {url.split('/')[-3]}", fetch_html_table, url)
    if JOBRIGHT_SESSION.exists():
        run("jobright recommendations (your account)", lambda _: fetch_jobright_recs(), None)
    for url in CFG.get("jobright_public_pages", []):
        run(f"jobright {url.rsplit('/', 1)[-1]}", fetch_jobright, url)

    by_reason = Counter(r for r, _ in DROPPED)
    report.append(f"filters: dropped {by_reason['us_citizen_only']} requiring U.S. citizenship (\U0001F1FA\U0001F1F8), "
                  f"{by_reason['citizen_title']} with citizenship/clearance in the title, "
                  f"{by_reason['too_old']} older than {MAX_AGE_BOARDS}d (your boards) / {MAX_AGE}d (trackers, Jobright); "
                  "age-dropped jobs are not marked seen, so a repost can come back")
    for reason, label in (("us_citizen_only", "\U0001F1FA\U0001F1F8 drops"), ("citizen_title", "citizenship-in-title drops")):
        by_co = Counter(c for r, c in DROPPED if r == reason)
        if by_co:
            report.append(f"{label} by company: " + ", ".join(f"{c} ({n})" for c, n in by_co.most_common()))

    # dedupe by url (or company+title when url missing)
    seen_keys, deduped = set(), []
    for r in results:
        key = r["url"] or (r["company"] + "::" + r["title"])
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(r)

    # Links come from third parties (community trackers, Jobright): drop any
    # that isn't plain https or that imitates an ATS host, so a lookalike can
    # never reach the runner or your "needs you" list.
    safe = []
    for r in deduped:
        why = ats_hosts.suspicious(r["url"]) if r["url"] else None
        if why:
            report.append(f"DROPPED {r['company']} — {r['title']}: {why} [{r['url'][:120]}]")
        else:
            safe.append(r)
    deduped = safe

    # manual-only companies (you apply by hand): listed in data/manual_only.md,
    # never written to latest.json, so they can't reach the queue
    manual = [r for r in deduped if manual_only.matches_any(r["company"], MANUAL_ONLY)]
    deduped = [r for r in deduped if not manual_only.matches_any(r["company"], MANUAL_ONLY)]
    listed = manual_only.load()
    new_manual = manual_only.add_found(manual, listed)
    manual_only.save(listed)
    report.append(f"manual-only (apply by hand): {len(manual)} found, {len(new_manual)} new, "
                  f"{len(listed)} listed in {manual_only.REPORT}")

    # drop anything already processed in a previous run
    seen_store_data = seen_store.load()
    fresh = [r for r in deduped if not seen_store.is_seen(r, seen_store_data)]
    already_seen = len(deduped) - len(fresh)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {"fetched": date.today().isoformat(), "report": report, "jobs": fresh}
    (OUT_DIR / "latest.json").write_text(json.dumps(payload, indent=1))
    (OUT_DIR / f"{date.today().isoformat()}.json").write_text(json.dumps(payload, indent=1))
    print("\n".join(report))
    print(f"TOTAL after filter+dedupe: {len(deduped)} ({already_seen} already seen, {len(fresh)} new)")


if __name__ == "__main__":
    sys.exit(main())
