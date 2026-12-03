#!/usr/bin/env python3
"""The daily Gmail picks (the JobSearch folder, .env JOBSEARCH_DIR) and
job-autopilot, which is the one record of what you found and applied to.
Each file has one writer:

  $JOBSEARCH_DIR/jobs-tracker.csv    the daily task (you: the status column)  -> read here
  $JOBSEARCH_DIR/daily/<date>.md     the daily task                           -> read here (employer links)
  data/picks.json                    here: every imported row and where it went
  data/manual_applications.json      here (import-picks, log-manual): jobs you applied to yourself
  data/manual_picks.md               here: picks with only a LinkedIn / Glassdoor / Jobright link

Import (`auto_apply.py import-picks`, also at the start of discover): each
tracker row is matched to its employer's own posting (the row's
employer_link, else a link in the daily report's tables) and routed:
  an ATS posting          -> the inbox: discover screens it like any new listing
                             (every gate, the live posting), source "daily-picks"
  ?gh_jid= on a company site, or any other employer site -> off_site.md
  only a job-board link   -> manual_picks.md (never opened)
  status "applied"        -> a manual application (counts for dedupe)
  status "skipped"        -> not imported (a later "new" brings it back, unless
                             job-autopilot itself skipped that job)
Rows job-autopilot already knows (queued, applied, screened) are not imported
again. Stdlib only.
"""
import csv
import datetime as dt
import json
import re
from pathlib import Path

import ats_hosts
import off_site
import paths
from apply_tracking import norm_url
from match_key import key as match_key
from paths import DATA_DIR

INBOX = DATA_DIR / "picks.json"
MANUAL_APPS = DATA_DIR / "manual_applications.json"
MANUAL_PICKS = DATA_DIR / "manual_picks.md"
TRACKER = "jobs-tracker.csv"
# job boards: their pages are never opened; a pick with only these goes to manual_picks.md
BOARD_HOSTS = ("linkedin.com", "glassdoor.com", "jobright.ai", "joinhandshake.com", "indeed.com", "ziprecruiter.com")
HEARD = {"linkedin.com": "LinkedIn", "glassdoor.com": "Glassdoor", "jobright.ai": "Jobright",
         "joinhandshake.com": "Handshake", "indeed.com": "Indeed"}
RESUME_TRACK = {"backend/swe": "swe", "ai/llm": "ai", "ml": "ml", "fde": "fde", "cloud/devops": "cloud"}
# where you applied by hand; search.json "manual_via" adds your own (e.g. a university portal)
VIA = ("linkedin", "handshake", "careers-site", "other", "daily-picks",
       *[str(v) for v in (paths.search_config().get("manual_via") or []) if str(v).strip()])
_LINK = re.compile(r"\[[^\]]*\]\((https?://[^)\s]+)\)")


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False))


def today():
    return dt.date.today().isoformat()


def board_host(url):
    """The job board a link is on (linkedin.com, ...), or None."""
    host = ats_hosts.hostname(url)
    return next((b for b in BOARD_HOSTS if ats_hosts.on_domain(host, b)), None)


# --- reading the daily task's files -------------------------------------------------

def read_tracker(root):
    path = Path(root) / TRACKER
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(fh)]


def daily_links(root):
    """match_key(company, role) -> employer links found in the tables of
    daily/*.md (newest report first; links to job boards left out)."""
    out = {}
    for report in sorted((Path(root) / "daily").glob("*.md"), reverse=True):
        cols = None
        for line in report.read_text(encoding="utf-8").splitlines():
            if not line.startswith("|"):
                cols = None
                continue
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            names = [c.lower() for c in cells]
            if "company" in names and "role" in names:
                cols = {n: i for i, n in enumerate(names)}
                continue
            if cols is None or set("".join(cells)) <= set("-: "):
                continue
            get = lambda n: cells[cols[n]] if n in cols and cols[n] < len(cells) else ""  # noqa: E731
            links = [u for u in _LINK.findall(get("link")) if not board_host(u)]
            if links:
                key = match_key(get("company"), re.sub(r"\*+", "", get("role")))
                out.setdefault(key, [])
                out[key] += [u for u in links if u not in out[key]]
    return out


def kind(url):
    """Where an employer link leads: ats | gh_jid | off_site_listed | off_site | board | unsafe."""
    if not url:
        return None
    if ats_hosts.suspicious(url):
        return "unsafe"
    if ats_hosts.ats_for(url):
        return "ats"
    if board_host(url):
        return "board"
    if off_site.gh_jid(url):
        return "gh_jid"
    return "off_site_listed" if off_site.allowed(url) else "off_site"


RANK = {"ats": 0, "gh_jid": 1, "off_site_listed": 2, "off_site": 3}


def employer_link(row, found):
    """The row's best employer posting: its employer_link column, else the
    daily-report links for that company + title; an ATS posting first."""
    cands = [row.get("employer_link", "")] + found.get(match_key(row.get("company", ""), row.get("title", "")), [])
    cands = [u for u in cands if kind(u) in RANK]
    return min(cands, key=lambda u: RANK[kind(u)]) if cands else ""


def applied_date(row):
    """applied_date column, else a date at the start of notes, else today."""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", row.get("applied_date", "")):
        return row["applied_date"]
    m = re.match(r"\s*(\d{4}-\d{2}-\d{2})", row.get("notes", ""))
    if m:
        return m.group(1)
    m = re.match(r"\s*(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", row.get("notes", ""))
    if m:
        y = int(m.group(3) or dt.date.today().year)
        y += 2000 if y < 100 else 0
        try:
            return dt.date(y, int(m.group(1)), int(m.group(2))).isoformat()
        except ValueError:
            pass
    return today()


# --- what job-autopilot already knows -------------------------------------------------

def known_jobs():
    """URLs and company+title keys job-autopilot already has: queued, decided
    (approved or skipped), attempted, applied (by the runner or by you), or
    screened (seen.json). Such a pick is not imported again, even if you set
    its tracker row back to "new"."""
    urls, keys = set(), set()
    for j in _load(DATA_DIR / "to_apply.json", []):
        urls.add(norm_url(j.get("url", "")))
        keys.add(match_key(j.get("company", ""), j.get("title", "")))
    urls |= set(_load(DATA_DIR / "approvals.json", {}))
    for a in _load(DATA_DIR / "apply_log.json", []):
        urls.add(a.get("key", ""))
        keys.add(match_key(a.get("company", ""), a.get("title", "")))
    keys |= set(_load(DATA_DIR / "applications.json", {})) | set(_load(MANUAL_APPS, {}))
    urls |= {norm_url(u) for u in _load(DATA_DIR / "seen.json", {}) if u.startswith("http")}
    return {"urls": urls - {""}, "keys": keys}


# --- manual applications (log-manual and imported "applied" rows) ----------------------

def log_manual(company, title, url="", date=None, via="other", source="log-manual"):
    """Record a job you applied to yourself: it counts for dedupe and
    job-status.csv, and leaves the queue so the runner never applies to it."""
    if via not in VIA:
        raise ValueError(f"via must be one of {', '.join(VIA)}")
    if not (company.strip() and title.strip()):
        raise ValueError("company and title are needed")
    apps = _load(MANUAL_APPS, {})
    k = match_key(company, title)
    new = k not in apps
    apps[k] = {"company": company.strip(), "title": title.strip(), "url": url, "date": date or today(),
               "via": via, "source": source}
    _save(MANUAL_APPS, apps)
    queue = _load(DATA_DIR / "to_apply.json", [])
    left = [j for j in queue if match_key(j.get("company", ""), j.get("title", "")) != k
            and not (url and norm_url(j.get("url", "")) == norm_url(url))]
    if len(left) != len(queue):
        _save(DATA_DIR / "to_apply.json", left)
    return new


# --- import ------------------------------------------------------------------------------

def import_picks(root=None, today_=None, save=True):
    """Import the tracker rows. Returns (summary {route: [rows]}, state).
    save=False (discover --dry-run): work it out, write nothing."""
    root = Path(root) if root else paths.jobsearch_dir()
    if root is None:
        raise FileNotFoundError("JOBSEARCH_DIR is not set in .env")
    rows, found, state = read_tracker(root), daily_links(root), _load(INBOX, {"rows": {}})
    known, done = known_jobs(), {}
    off_store, off_changed = off_site.load(), False
    for row in rows:
        company, title = row.get("company", ""), row.get("title", "")
        if not (company and title):
            continue
        key = match_key(company, title)
        status = row.get("status", "").strip().lower()
        prev = state["rows"].get(key)
        link = employer_link(row, found)
        entry = {"company": company, "title": title, "location": row.get("location", ""),
                 "date_found": row.get("date_found", ""), "link": row.get("link", ""), "employer_link": link,
                 "picks_score": row.get("fit_score", ""), "track": row.get("track", ""),
                 "resume": row.get("resume", ""), "sponsorship": row.get("sponsorship", ""),
                 "notes": row.get("notes", ""), "csv_status": status,
                 "how_heard": HEARD.get(board_host(row.get("link", "")) or "", "")}
        if status == "applied":
            if key not in _load(MANUAL_APPS, {}):
                if save:
                    log_manual(company, title, link or row.get("link", ""), applied_date(row), "daily-picks",
                               "jobs-tracker.csv")
                done.setdefault("manual_applied", []).append({**entry, "applied_date": applied_date(row)})
            state["rows"][key] = {**(prev or {}), **entry, "route": "manual_applied"}
            continue
        if status == "skipped":
            state["rows"][key] = {**(prev or {}), **entry, "route": "csv_skipped"}
            done.setdefault("csv_skipped", []).append(entry)
            continue
        if prev and prev.get("route") not in ("csv_skipped", None):
            state["rows"][key] = {**prev, "csv_status": status}       # imported before: keep its route
            continue
        url = norm_url(link) if link else ""
        if key in known["keys"] or (url and url in known["urls"]):
            route, why = "known", "job-autopilot already has it (queued, decided, applied or screened)"
        elif kind(link) == "ats":
            route, why = "inbox", ""
        elif kind(link) in ("gh_jid", "off_site_listed", "off_site"):
            route, why = "off_site", ""
            off_store.setdefault(link, {"found": today_ or today()})
            off_store[link].update(company=company, title=title, posted=row.get("date_found", ""),
                                   source="daily-picks", dest=link, host=ats_hosts.hostname(link))
            off_changed = True
        else:
            route, why = "manual_pick", ""
        state["rows"][key] = {**entry, "route": route, "why": why, "imported": today_ or today()}
        done.setdefault(route, []).append(entry)
    if save:
        _save(INBOX, state)
        if off_changed:
            off_site.save(off_store)
        write_manual_picks(state)
    return done, state


def inbox_jobs(state=None):
    """ATS picks waiting for discover, as new-listing job dicts."""
    state = _load(INBOX, {"rows": {}}) if state is None else state
    out = []
    for key, r in state["rows"].items():
        if r.get("route") != "inbox":
            continue
        out.append({"company": r["company"], "title": r["title"], "url": r["employer_link"],
                    "location": r.get("location", ""), "posted": r.get("date_found", ""),
                    "source": "daily-picks", "h1b_sponsorship": "unknown", "red_flags": [],
                    "picks_score": r.get("picks_score", ""), "how_heard": r.get("how_heard", ""),
                    "resume_track": RESUME_TRACK.get((r.get("resume") or r.get("track") or "").lower(), ""),
                    "picks_key": key})
    return out


def mark_screened(jobs, today_=None):
    """discover handed these inbox jobs to screening (not with --dry-run)."""
    state = _load(INBOX, {"rows": {}})
    for j in jobs:
        r = state["rows"].get(j.get("picks_key"))
        if r and r.get("route") == "inbox":
            r.update(route="screened", screened=today_ or today())
    _save(INBOX, state)


TIER_ORDER = {"strong": 0, "some": 1, "not_found": 2}


def write_manual_picks(state, lookup=None):
    """data/manual_picks.md: picks with only a job-board link, ranked by
    sponsor tier, then newest, then the daily fit score."""
    if lookup is None:
        try:
            from sponsors import lookup as sp
            lookup = sp.lookup
        except Exception:  # noqa: BLE001
            lookup = None
    import manual_only
    rows, memo = [], {}
    for r in state["rows"].values():
        if r.get("route") != "manual_pick":
            continue
        c = r["company"]
        if c not in memo:
            try:
                memo[c] = lookup(c)["tier"] if lookup else "?"
            except Exception:  # noqa: BLE001
                memo[c] = "?"
        rows.append((r, memo[c]))
    score = lambda r: float(r.get("picks_score") or 0) if re.fullmatch(r"\d+(\.\d+)?", r.get("picks_score") or "") else 0  # noqa: E731
    rows.sort(key=lambda x: (TIER_ORDER.get(x[1], 3), -dt.date.fromisoformat(x[0]["date_found"]).toordinal()
                             if re.fullmatch(r"\d{4}-\d{2}-\d{2}", x[0].get("date_found", "")) else 0, -score(x[0])))
    cell = lambda s: str(s or "").replace("|", "/").replace("\n", " ")  # noqa: E731
    out = ["# Daily picks with only a job-board link (apply by hand)", "",
           "From jobs-tracker.csv: no employer posting was found, only LinkedIn / Glassdoor / Jobright. "
           "job-autopilot never opens those pages. Ranked: sponsor tier, then newest, then the daily fit score.", "",
           "| # | H1B | Fit | Found | Company | Title | Location | Notes | Link |", "|---:|---|---:|---|---|---|---|---|---|"]
    for i, (r, tier) in enumerate(rows, 1):
        tag = " (manual-only)" if manual_only.is_manual_only(r["company"]) else ""
        out.append("| " + " | ".join(cell(x) for x in [i, tier, r.get("picks_score"), r.get("date_found"),
                                                          r["company"] + tag, r["title"], r.get("location"),
                                                          (r.get("notes") or "")[:140]]) + f" | [open]({r.get('link', '')}) |")
    MANUAL_PICKS.write_text("\n".join(out) + "\n")
    return len(rows)
