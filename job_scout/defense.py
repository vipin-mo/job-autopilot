#!/usr/bin/env python3
"""Defense / ITAR / clearance jobs: skipped before screening.

These roles almost always need US citizenship or a security clearance, so
for a candidate who needs sponsorship they are a waste of a screening call.
runner/discover.py skips a job when (only if you need sponsorship):
  - its company is in search.json "defense_companies" (same matching as the
    manual-only list, aliases included), or
  - its title mentions a clearance, government/federal work, or defense
    (TITLE_RX).
Skipped jobs are marked seen and listed in data/defense.md (newest first),
so you can spot a wrong skip and apply by hand.

  data/defense.json   {key: {company, title, url, found, reason}}
  data/defense.md     the same as a table

Stdlib only.
"""
import json
import re
from datetime import date

import manual_only
import seen_store
from paths import DATA_DIR, search_config

STORE = DATA_DIR / "defense.json"
REPORT = DATA_DIR / "defense.md"
TITLE_RX = re.compile(
    r"(?i)\b(security clearance|clearance|cleared|ts\s*/\s*sci|top secret|secret|polygraph|"
    r"u\.?s\.? (person|citizen(ship)?)|government|gov|usg|federal|public sector|dod|"
    r"department of defense|national security|defen[cs]e|itar|intelligence community|mission systems)\b")


def names():
    return search_config().get("defense_companies", [])


def reason(company, title, names_=None):
    """Why this job is a defense/clearance job, or None."""
    if manual_only.matches_any(company or "", names() if names_ is None else names_):
        return "defense company (search.json defense_companies)"
    m = TITLE_RX.search(title or "")
    return f"title says {m.group(0)!r}" if m else None


def load():
    return json.loads(STORE.read_text()) if STORE.exists() else {}


def add(jobs, store, today=None):
    """Record skipped jobs ((job, reason) pairs) not already listed."""
    today = today or date.today().isoformat()
    for j, why in jobs:
        store.setdefault(seen_store.key_for(j), {
            "company": j.get("company", ""), "title": j.get("title", ""), "url": j.get("url", ""),
            "found": today, "reason": why})
    return store


def save(store):
    STORE.write_text(json.dumps(store, indent=1, sort_keys=True, ensure_ascii=False))
    REPORT.write_text(render(store))


def render(store):
    rows = sorted(store.values(), key=lambda e: (e.get("found", ""), e.get("company", "")), reverse=True)
    out = ["# Defense / clearance jobs (skipped)", "",
           "discover skipped these before screening: the company is in search.json defense_companies, "
           "or the title mentions a clearance, government or defense work. Apply by hand if one is wrong.", "",
           "| Found | Company | Title | Why | Link |", "|---|---|---|---|---|"]
    for e in rows:
        url = (e.get("url") or "").replace("|", "%7C").replace(")", "%29").replace(" ", "%20")
        cells = [manual_only.one_line(str(e.get(k) or "")).replace("|", "\\|")
                 for k in ("found", "company", "title", "reason")]
        out.append("| " + " | ".join(cells + [f"[open]({url})" if url else ""]) + " |")
    return "\n".join(out) + "\n"
