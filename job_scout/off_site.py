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
from datetime import date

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
    rows = [(e, _sponsor(e, lookup, memo)) for e in store.values() if current(e, today)]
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
           "| # | H1B | Score | Company | Title | Posted | Host | Notes | Link |",
           "|---:|---|---:|---|---|---|---|---|---|"]
    for i, (e, sp) in enumerate(rows, 1):
        h1b = sp.get("tier", "?") + (" ↓" if "h1b_declining" in (sp.get("flags") or []) else "")
        notes = e.get("gate") and f"skip: {e['gate']}" or e.get("evidence") or e.get("error") or ""
        url = (e.get("dest") or "").replace("|", "%7C").replace(")", "%29").replace(" ", "%20")
        out.append("| " + " | ".join([
            str(i), _cell(h1b), _cell("—" if e.get("score") is None else e["score"]), _cell(e.get("company")),
            _cell(e.get("title")), _cell((posted(e) or "?") + (" (page)" if e.get("page_posted") else "")), _cell(e.get("host")), _cell(notes[:160]),
            f"[open]({url})" if url else ""]) + " |")
    return "\n".join(out) + "\n"
