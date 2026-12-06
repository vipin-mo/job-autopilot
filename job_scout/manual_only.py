#!/usr/bin/env python3
"""Jobs at companies you apply to by hand (search.json "manual_only_companies").

fetch_jobs.py diverts them here instead of into the auto-apply list, and
runner/discover.py screens up to MANUAL_ONLY_SCREEN_MAX of them per run for a
fit score. They are never queued or approved.

  data/manual_only.json   {key: {company, title, url, found, score, flags, evidence, ...}}
  data/manual_only.md     the same list as a table, best fit first

key is the job URL, or "company::title" when a source has no URL (same as
seen_store). Stdlib only.
"""
import json
import re
from datetime import date

import seen_store
from company_key import company_key
from paths import DATA_DIR, search_config

STORE = DATA_DIR / "manual_only.json"
REPORT = DATA_DIR / "manual_only.md"


def _words(s):
    return re.findall(r"[a-z0-9]+", (s or "").lower())


def company_matches(company, names):
    """True if `company` is one of `names`: case- and punctuation-blind,
    whole words only ("Globex LLC", "Globex Web Services" and "Globex,
    Inc." match Globex; "Globexia" doesn't), plus spacing variants ("Open
    Thing" matches "OpenThing")."""
    words = _words(company)
    if not words:
        return False
    padded, flat = f" {' '.join(words)} ", "".join(words)
    for n in names:
        nw = _words(n)
        if nw and (f" {' '.join(nw)} " in padded or "".join(nw) == flat):
            return True
    return False


def matches_any(company, names_):
    """company_matches on the name as written or on its company_key() after
    profile/company_aliases.json ("IT" -> "initech labs" is Initech's), or
    the same company_key() as a listed name."""
    if company_matches(company, names_):
        return True
    k = company_key(company)
    return bool(k) and (company_matches(k, names_) or k in {company_key(n) for n in names_})


def names():
    return search_config().get("manual_only_companies", [])


def is_manual_only(company):
    return matches_any(company, names())


def load():
    return json.loads(STORE.read_text()) if STORE.exists() else {}


def save(store):
    STORE.write_text(json.dumps(store, indent=1, sort_keys=True, ensure_ascii=False))
    REPORT.write_text(render(store))


def add_found(jobs, store, today=None):
    """Add jobs not already listed; returns the new ones. Existing entries
    (and their scores and found dates) are left untouched."""
    today = today or date.today().isoformat()
    new = []
    for j in jobs:
        k = seen_store.key_for(j)
        if k in store:
            continue
        store[k] = {"company": j.get("company", ""), "title": j.get("title", ""),
                    "url": j.get("url", ""), "location": j.get("location", ""),
                    "source": j.get("source", ""), "found": today,
                    "red_flags": list(j.get("red_flags") or []),
                    "score": None, "flags": "", "evidence": "", "screened": None}
        new.append(store[k])
    return new


def pending(store, n):
    """Up to n unscreened entries that have a link, newest first."""
    rows = [e for e in store.values() if not e.get("screened") and (e.get("url") or "").startswith("http")]
    rows.sort(key=lambda e: e.get("found", ""), reverse=True)
    return rows[:max(n, 0)]


def one_line(text, limit=200):
    s = re.sub(r"\s+", " ", text or "").strip()
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def record_screen(entry, score, evidence, flags="", today=None):
    entry.update(score=score, evidence=one_line(evidence), flags=flags,
                 screened=today or date.today().isoformat())


def _cell(s):
    return one_line(str(s if s is not None else "")).replace("|", "\\|")


def render(store):
    rows = sorted(store.values(), key=lambda e: (e.get("score") is None, -(e.get("score") or 0),
                                                 e.get("found", ""), e.get("company", "")))
    out = ["# Manual-only jobs (apply by hand)", "",
           "Found by fetch_jobs.py at companies in manual_only_companies; never applied to by the tool.",
           "Best fit first; unscreened rows (score —) at the end.", "",
           "Cap = applications left at that company in the window (auto + manual).", "",
           "| Score | Company | Cap | Title | Found | Flags | Evidence | Link |",
           "|---:|---|---|---|---|---|---|---|"]
    import company_cap
    usage = company_cap.Usage()
    for e in rows:
        flags = "; ".join(x for x in [e.get("flags", "")] + (e.get("red_flags") or []) if x)
        url = (e.get("url") or "").replace("|", "%7C").replace(")", "%29").replace(" ", "%20")
        link = f"[apply]({url})" if url else ""
        out.append("| " + " | ".join([
            _cell("—" if e.get("score") is None else e["score"]), _cell(e.get("company")),
            _cell(usage.slots(e.get("company") or "")), _cell(e.get("title")), _cell(e.get("found")), _cell(flags),
            _cell(e.get("evidence")), link]) + " |")
    return "\n".join(out) + "\n"
