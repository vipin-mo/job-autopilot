#!/usr/bin/env python3
"""Defense / ITAR / clearance jobs: skipped before screening.

These roles almost always need US citizenship or a security clearance, so
for a candidate who needs sponsorship they are a waste of a screening call.
runner/discover.py, only if you need sponsorship:
  - SKIPS a job whose company is in search.json "defense_companies" (same
    matching as the manual-only list, aliases included) or whose title has
    a hard term (HARD_RX: clearance, TS/SCI, top secret, public trust,
    US person / citizen, ITAR, DoD, Secret Cloud, PEET; "Dedicated Cloud" and
    "ADC" only at Amazon / AWS). Skipped jobs are marked seen and
    listed in data/defense.md (newest first), so you can spot a wrong skip
    and apply by hand.
  - FLAGS a job whose title has only a soft term (SOFT_RX: defense, federal,
    government, gov cloud, national security...): "Fraud Defense" or
    "Federal Reserve Payments" are ordinary jobs. It is screened as usual
    and gets the gating flag defense_maybe, so it is never auto-approved;
    the flag itself never marks a job seen.
runner/run.py checks reason() again right before opening the form.
staffing(): search.json "staffing_companies" are skipped the same way
(always, not only when you need sponsorship).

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
FLAG = "defense_maybe"
HARD_RX = re.compile(
    r"(?i)\b(clearances?|ts\s*/?\s*sci|top[\s-]secret|public trust|"
    r"(u\.?s\.?|united states) (persons?|citizens?(hip)?)|itar|dod|department of defen[cs]e|"
    r"secret cloud|peet)\b")
# AWS's classified-cloud programs: these words mean defense only at Amazon / AWS
AMAZON_RX = re.compile(r"(?i)^\s*(amazon|aws)\b")
AMAZON_ONLY_RX = re.compile(r"\b((?i:dedicated cloud)|ADC)\b")
SOFT_RX = re.compile(
    r"(?i)\b(defen[cs]e|federal|government|gov\s*cloud|national security|public sector|"
    r"polygraph|intelligence community)\b")


def names():
    return search_config().get("defense_companies", [])


def reason(company, title, names_=None):
    """Why this job is skipped as a defense/clearance job, or None: a listed
    defense company or a hard title term."""
    if manual_only.matches_any(company or "", names() if names_ is None else names_):
        return "defense company (search.json defense_companies)"
    m = HARD_RX.search(title or "")
    if m:
        return f"title says {m.group(0)!r}"
    m = AMAZON_RX.search(company or "") and AMAZON_ONLY_RX.search(title or "")
    return f"title says {m.group(0)!r} (an AWS classified-cloud program)" if m else None


def staffing(company, names_=None):
    """Why the job is skipped as a staffing / contracting company
    (search.json "staffing_companies", same matching as defense), or None."""
    listed = search_config().get("staffing_companies", []) if names_ is None else names_
    return "staffing / contract company (search.json staffing_companies)" \
        if manual_only.matches_any(company or "", listed) else None


def maybe(title):
    """Why the job gets the defense_maybe flag (a soft title term), or None."""
    m = SOFT_RX.search(title or "")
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
           "or the title asks for a clearance, US citizenship or ITAR. Apply by hand if one is wrong.", "",
           "| Found | Company | Title | Why | Link |", "|---|---|---|---|---|"]
    for e in rows:
        url = (e.get("url") or "").replace("|", "%7C").replace(")", "%29").replace(" ", "%20")
        cells = [manual_only.one_line(str(e.get(k) or "")).replace("|", "\\|")
                 for k in ("found", "company", "title", "reason")]
        out.append("| " + " | ".join(cells + [f"[open]({url})" if url else ""]) + " |")
    return "\n".join(out) + "\n"
