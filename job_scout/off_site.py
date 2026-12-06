#!/usr/bin/env python3
"""Jobs whose tracker link leads off the known ATS sites (short_links.py
won't open those): company careers sites, iCIMS, Oracle and the like. The
runner never fills their forms; they are listed here, ranked, for you.

  data/off_site.json   {short link: {company, title, posted, found, dest, host,
                         source, score, evidence, gate, red_flags, screened}}
  data/off_site.md     the ranked list

Ranking (no network): jobs screening ruled out go last; then sponsor tier
(strong, some, not_found; h1b_declining counts one tier lower); then posted
date, newest first (the page's own date once screening read it, else the
tracker's); then fit score. Closed postings are dropped. Postings older than
MAX_POSTING_AGE_DAYS are left out of the list (kept in the store), except on
off_site_hosts hosts, which are kept whatever the tracker's date says.

Fit scores: discover scores up to OFF_SITE_SCREEN_MAX per run, and only on
hosts in search.json "off_site_hosts" (a host or its subdomains), read-only:
a fresh browser loads the page and reads its text; no form is touched.
Stdlib only.
"""
import json
import os
import re
import urllib.error
import urllib.request
from datetime import date
from urllib.parse import parse_qs, urlsplit

import ats_hosts
import paths
from paths import DATA_DIR, search_config

STORE = DATA_DIR / "off_site.json"
REPORT = DATA_DIR / "off_site.md"
TIERS = ("strong", "some", "not_found")


def load():
    return json.loads(STORE.read_text()) if STORE.exists() else {}


def save(store, lookup=None, today=None):
    STORE.write_text(json.dumps(store, indent=1, sort_keys=True, ensure_ascii=False))
    REPORT.write_text(render(store, lookup, today))


def hosts():
    return [h.lower().strip(".") for h in search_config().get("off_site_hosts", []) if h]


def allowed(url, hosts_=None):
    """True if the page may be read for a fit score: a safe https link on a
    host listed in off_site_hosts (exact host or a subdomain of it)."""
    if ats_hosts.suspicious(url):
        return False
    host = ats_hosts.hostname(url)
    return any(ats_hosts.on_domain(host, h) for h in (hosts() if hosts_ is None else hosts_))


def add(jobs, links, store, today=None):
    """Store each job whose short link ended on a non-ATS page (links[short]
    has "dest"). Returns how many were new. Scores already stored are kept."""
    today = today or date.today().isoformat()
    new = 0
    for j in jobs:
        short = j.get("short_url") or j.get("url")
        e = links.get(short) or {}
        if not e.get("dest"):
            continue
        if short not in store:
            new += 1
        row = store.setdefault(short, {"found": today})
        row.update(company=j.get("company", ""), title=j.get("title", ""), posted=j.get("posted") or "",
                   source=j.get("source", ""), dest=e["dest"], host=e.get("host") or ats_hosts.hostname(e["dest"]))
    return new


def setting(key, default):
    """A .env setting (the shell's environment wins); only this key is read."""
    return os.environ.get(key) or paths.read_env_file().get(key) or default


def max_age():
    return int(setting("MAX_POSTING_AGE_DAYS", "30"))


def posted(entry):
    """The page's own posted date when screening read one, else the tracker's."""
    return entry.get("page_posted") or entry.get("posted") or ""


def age_days(entry, today=None):
    p = posted(entry)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", p):
        return None
    return ((today or date.today()) - date.fromisoformat(p)).days


def closed(entry):
    return (entry.get("gate") or "").startswith("posting closed")


def current(entry, today=None, limit=None, hosts_=None):
    """Listed: not closed, and either on an off_site_hosts host (kept whatever
    the tracker's date says) or posted within MAX_POSTING_AGE_DAYS."""
    if closed(entry):
        return False
    if allowed(entry.get("dest", ""), hosts_):
        return True
    a = age_days(entry, today)
    return a is None or a <= (max_age() if limit is None else limit)


def pending(store, n, hosts_=None, today=None):
    """Up to n unscored, current entries on allowed hosts, newest first."""
    rows = [e for e in store.values() if e.get("score") is None and not e.get("gate")
            and current(e, today, hosts_=hosts_) and allowed(e.get("dest", ""), hosts_)]
    rows.sort(key=lambda e: (age_days(e, today) is None, age_days(e, today) or 0))
    return rows[:n]


def one_line(text, limit=200):
    return re.sub(r"\s+", " ", text or "").strip()[:limit]


def record_screen(entry, e, why, today=None):
    """Save a screening result (answerer.eligibility dict + gate reason)."""
    entry.update(score=e.get("fit_score"), evidence=one_line(e.get("evidence")),
                 gate=one_line(why, 160) if why else "", red_flags=e.get("red_flags") or [],
                 screened=today or date.today().isoformat())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", e.get("posted_date") or ""):
        entry["page_posted"] = e["posted_date"]


def record_error(entry, reason, today=None):
    entry.update(error=one_line(reason, 160), tried=today or date.today().isoformat())


def _sponsor(entry, lookup, memo):
    c = entry.get("company", "")
    if lookup is None:
        return {"tier": "not_found", "evidence": "", "flags": []}
    if c not in memo:
        try:
            memo[c] = lookup(c)
        except Exception:  # noqa: BLE001 — sponsors.json not built: rank without it
            memo[c] = {"tier": "not_found", "evidence": "", "flags": []}
    return memo[c]


def rank_key(entry, sp, today=None):
    """Skipped at screening last; then sponsor tier (h1b_declining one lower);
    then posted date (the page's own if read), newest first; then fit score."""
    tier = TIERS.index(sp["tier"]) if sp.get("tier") in TIERS else len(TIERS)
    if "h1b_declining" in (sp.get("flags") or []):
        tier += 1
    score = entry.get("score")
    a = age_days(entry, today)
    return (bool(entry.get("gate")), tier, a is None, a or 0, score is None, -(score or 0))


def _cell(s):
    return str(s if s is not None else "").replace("|", "/").replace("\n", " ")


def render(store, lookup=None, today=None):
    memo = {}
    rows = [(e, _sponsor(e, lookup, memo)) for e in store.values() if current(e, today) and not e.get("moved")]
    rows.sort(key=lambda r: rank_key(r[0], r[1], today))
    gone = sum(1 for e in store.values() if closed(e))
    old = sum(1 for e in store.values() if not current(e, today)) - gone
    out = ["# Off-site jobs (apply by hand)", "",
           "Tracker links that end on a careers site the runner doesn't open (not a known ATS). Ranked: "
           "sponsor tier (h1b_declining one lower), then posted date (the page's own when read; "
           "\"page\" marks it), then fit score; jobs screening ruled out come last. Scores only for "
           "hosts in search.json off_site_hosts (read-only); those are listed whatever their age.",
           f"{len(rows)} listed" + (f"; {old} older than {max_age()} days not shown" if old else "")
           + (f"; {gone} closed" if gone else "") + ".", "",
           "Cap = applications left at that company in the window (auto + manual).", "",
           "| # | H1B | Score | Company | Cap | Title | Posted | Host | Notes | Link |",
           "|---:|---|---:|---|---|---|---|---|---|---|"]
    import company_cap
    usage = company_cap.Usage()
    for i, (e, sp) in enumerate(rows, 1):
        h1b = sp.get("tier", "?") + (" ↓" if "h1b_declining" in (sp.get("flags") or []) else "")
        notes = e.get("gate") and f"skip: {e['gate']}" or e.get("evidence") or e.get("error") or ""
        url = (e.get("dest") or "").replace("|", "%7C").replace(")", "%29").replace(" ", "%20")
        out.append("| " + " | ".join([
            str(i), _cell(h1b), _cell("—" if e.get("score") is None else e["score"]), _cell(e.get("company")),
            _cell(usage.slots(e.get("company") or "")), _cell(e.get("title")), _cell((posted(e) or "?") + (" (page)" if e.get("page_posted") else "")), _cell(e.get("host")), _cell(notes[:160]),
            f"[open]({url})" if url else ""]) + " |")
    return "\n".join(out) + "\n"


# --- Greenhouse jobs shown on a company site (".../careers?gh_jid=123") ---
GH_JOB_API = "https://boards-api.greenhouse.io/v1/boards/{}/jobs/{}"
GH_MAX_TRIES = 5
_UA = {"User-Agent": "Mozilla/5.0 (job-autopilot personal script)"}


def gh_jid(url):
    """The Greenhouse job id in a company-site link (?gh_jid=123), or None."""
    try:
        v = parse_qs(urlsplit(url or "").query).get("gh_jid", [""])[0]
    except ValueError:
        return None
    return v if v.isdigit() else None


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def board_candidates(entry, boards=()):
    """Board names to try, at most GH_MAX_TRIES: your configured
    greenhouse_boards that match the company or the site, then names derived
    from the company ("Globex Systems" -> globexsystems, globex) and the host
    (careers.globex.com -> globex)."""
    company = entry.get("company", "")
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if w not in ("inc", "llc", "the", "co", "corp")]
    host = ats_hosts.hostname(entry.get("dest", ""))
    labels = [x for x in host.split(".")[:-1] if x not in ("www", "careers", "jobs", "job", "boards", "apply")]
    derived = [_slug(company), "".join(words), *(words[:1]), *labels, "-".join(words)]
    keys = {_slug(company), "".join(words), *(words[:1]), *labels}
    picked = [b for b in boards if _slug(b) in keys or any(_slug(b).startswith(k) for k in keys if len(k) >= 4)]
    out = []
    for c in picked + derived:
        c = (c or "").strip("-").lower()
        if c and re.fullmatch(r"[a-z0-9-]+", c) and c not in out:
            out.append(c)
    return out[:GH_MAX_TRIES]


def _get_json(url, timeout=15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=timeout) as r:
        return json.load(r)


def find_greenhouse(entry, boards=(), get=None, first=()):
    """The job's own Greenhouse posting URL, only if a candidate board's API
    lists exactly this job id; else None. At most GH_MAX_TRIES requests.
    first: boards to try before the usual candidates (learned for the host)."""
    jid = gh_jid(entry.get("dest", ""))
    if not jid:
        return None
    get = get or _get_json
    tried = entry.setdefault("gh_tried", [])
    order = list(dict.fromkeys([*first, *board_candidates(entry, boards)]))[:GH_MAX_TRIES]
    for slug in [x for x in order if x not in tried]:
        tried.append(slug)
        try:
            job = get(GH_JOB_API.format(slug, jid))
        except (urllib.error.URLError, ValueError, OSError):
            continue
        if str((job or {}).get("id")) == jid:
            url = f"https://job-boards.greenhouse.io/{slug}/jobs/{jid}"
            return url if ats_hosts.ats_for(url) == "greenhouse" else None
    return None


def _learned(store):
    """host -> board name, from jobs already matched (one company site, one board)."""
    out = {}
    for e in store.values():
        m = re.match(r"https://job-boards\.greenhouse\.io/([a-z0-9-]+)/jobs/", e.get("greenhouse_url") or "")
        if m:
            out.setdefault(ats_hosts.hostname(e.get("dest", "")), m.group(1))
    return out


def convert_gh(store, boards=(), get=None, today=None):
    """Try each gh_jid entry once (again only when a board learned for its
    host from another match hasn't been tried yet); a match is stored as
    "greenhouse_url" and screened by the next discover run (to_screen)."""
    done = []
    for _ in range(2):   # a match on one job can unlock the others on the same site
        learned = _learned(store)
        for e in store.values():
            if not gh_jid(e.get("dest", "")) or e.get("greenhouse_url"):
                continue
            hint = learned.get(ats_hosts.hostname(e.get("dest", "")))
            if e.get("gh_checked") and not (hint and hint not in e.get("gh_tried", [])):
                continue
            e["gh_checked"] = today or date.today().isoformat()
            url = find_greenhouse(e, boards, get, first=[hint] if hint else ())
            if url:
                e["greenhouse_url"] = url
                done.append(e)
    return done


def to_screen(store):
    """Converted jobs not yet handed to screening: normal job dicts."""
    return [{"company": e["company"], "title": e["title"], "url": e["greenhouse_url"],
             "posted": e.get("posted", ""), "source": e.get("source") or "tracker",
             "red_flags": [], "from_off_site": key}
            for key, e in store.items() if e.get("greenhouse_url") and not e.get("moved")]
