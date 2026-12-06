"""Job discovery: fetch new listings, screen each live posting, queue the good ones.

  python -m job_scout.runner.discover            # fetch, screen, queue (+approve)
  python -m job_scout.runner.discover --dry-run  # screen and print, change nothing
  python -m job_scout.runner.discover --url URL [--dry-run]  # screen one posting, print everything

1. job_scout/fetch_jobs.py pulls new listings (company boards, GitHub
   new-grad trackers, Jobright), already filtered by profile/search.json
   regexes and the seen store.
2. Each new posting is opened in the browser and screened by
   answerer.eligibility + run.gate: target role, location, experience cap,
   sponsorship (if you need it), pay > RUNNER_MIN_PAY — plus a 0-100 fit
   score from profile/rubric.md.
3. Passing jobs (score >= RUNNER_MIN_SCORE) go into data/to_apply.json and, with
   RUNNER_AUTO_APPROVE_DISCOVERED=1, straight into approvals.json so the
   runner applies to them (never a job with a GATING_FLAGS red flag: those
   wait for your review). Everything screened is marked in seen.json.
   Before screening (no model call), each company is checked against public
   H-1B records (sponsors/lookup.py, data/sponsors.json) when you need
   sponsorship: SPONSOR_POLICY skips "deny" overrides (and, if strict,
   companies with no record) and flags no-record ones no_h1b_history.
   Screening order: sponsor tier (strong, some, not_found), then newest
   posting, then your hand-picked boards before trackers. A posting whose page fails to load 3 times (across
   runs) is listed in data/needs_you.md and marked seen.
   Also before screening: tracker short links (search.json
   "short_link_hosts") are resolved to the real job URL (short_links.py;
   only a known ATS page is opened; a link to any other host, or one
   unresolvable after 3 runs -> needs_you.md), and, if you need
   sponsorship, defense / clearance jobs are skipped and listed in
   data/defense.md, and titles with only a soft term ("Federal") get the
   gating flag defense_maybe (defense.py).
4. Jobs at manual_only_companies never enter the queue: fetch_jobs.py lists
   them in data/manual_only.md, and up to MANUAL_ONLY_SCREEN_MAX unscreened
   ones per run get a fit score and one-line evidence there (not saved with
   --dry-run). You apply to those by hand.
"""
import argparse
import datetime as dt
import json
import subprocess
import sys

from playwright.sync_api import sync_playwright

from . import answerer, config, form
from .run import NEEDS_SPONSOR, gate

sys.path.insert(0, str(config.ROOT / "job_scout"))
import ats_hosts  # noqa: E402
import auto_apply  # noqa: E402
import defense  # noqa: E402
import manual_only  # noqa: E402
import needs_you  # noqa: E402
import off_site  # noqa: E402
import picks  # noqa: E402
import postings  # noqa: E402
import job_choices  # noqa: E402
import seen_store  # noqa: E402
import short_links  # noqa: E402
from sponsors import lookup as sponsors  # noqa: E402
from apply_tracking import norm_url  # noqa: E402
from match_key import key as match_key  # noqa: E402

MAX_SCREEN = int(config.get("RUNNER_DISCOVER_MAX", "60"))
MIN_SCORE = int(config.get("RUNNER_MIN_SCORE", "40"))
AUTO_APPROVE = config.get("RUNNER_AUTO_APPROVE_DISCOVERED", "0") == "1"
MANUAL_MAX = int(config.get("MANUAL_ONLY_SCREEN_MAX", "15"))
MAX_LOAD_FAILS = int(config.get("RUNNER_MAX_LOAD_FAILS", "3"))
OFF_SITE_MAX = int(config.get("OFF_SITE_SCREEN_MAX", "10"))


class LoadFailures:
    """Postings whose page wouldn't load, across runs (data/load_failures.json).
    After MAX_LOAD_FAILS tries a job is given up on: listed in needs_you.md
    and marked seen (manual-only jobs get a flag in manual_only.md instead).
    Only load failures count; a model error is retried without counting.
    Nothing here tries to get around bot checks: a page that blocks the
    headless browser simply ends up on your list."""
    PATH = config.paths.DATA_DIR / "load_failures.json"

    def __init__(self, path=None):
        self.path = path or self.PATH
        self.data = json.loads(self.path.read_text()) if self.path.exists() else {}

    def failed(self, j, reason, today=None):
        """Count one failed load; True when the job should now be given up on."""
        e = self.data.setdefault(seen_store.key_for(j), {
            "company": j.get("company", ""), "title": j.get("title", ""), "url": j.get("url", ""), "count": 0})
        e.update(count=e["count"] + 1, reason=reason, last_try=today or dt.date.today().isoformat())
        if e["count"] >= MAX_LOAD_FAILS and not e.get("gave_up"):
            e["gave_up"] = e["last_try"]
            return True
        return False

    def loaded(self, j):
        self.data.pop(seen_store.key_for(j), None)

    def gave_up(self):
        return sorted((e for e in self.data.values() if e.get("gave_up")),
                      key=lambda e: e["gave_up"], reverse=True)

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=1, sort_keys=True, ensure_ascii=False))
        lines = [f"- [ ] **{e['company']}** — {e['title']} (gave up {e['gave_up']} after {e['count']} tries: "
                 f"{e['reason']})\n      {e['url']}" for e in self.gave_up()]
        needs_you.write_section(
            "page-failures", f"Postings that wouldn't load ({MAX_LOAD_FAILS} tries)",
            "discover stopped retrying these and marked them seen. Open them yourself; "
            "the site may block automated browsers.\n\n" + "\n".join(lines) if lines else "")


BOARD_SOURCES = ("greenhouse", "ashby", "lever")


def screen_order(jobs):
    """Sponsor tier first (strong, some, not_found; no lookup sorts with
    not_found), then newest posting, undated last; ties go to your hand-picked
    boards (search.json greenhouse/ashby/lever lists) before trackers and Jobright."""
    def key(j):
        tier = j.get("sponsor_tier", "not_found")
        posted = j.get("posted") or ""
        board = (j.get("source") or "").split("/")[0] in BOARD_SOURCES
        return (sponsors.TIERS.index(tier) if tier in sponsors.TIERS else len(sponsors.TIERS),
                not posted, -dt.date.fromisoformat(posted).toordinal() if posted else 0, not board)
    return sorted(jobs, key=key)


def sponsor_check(jobs, policy=None, lookup=None):
    """Look up each job's company in the H-1B records, in place: sets
    sponsor_tier / sponsor_evidence / sponsor_match and adds the
    no_h1b_history flag where SPONSOR_POLICY says so. Returns
    (kept jobs, [(job, reason)] skipped, [lookup results])."""
    policy = policy or sponsors.policy()
    lookup = lookup or sponsors.lookup
    kept, skipped, results, memo = [], [], [], {}
    for j in jobs:
        c = sponsors.name_for(j)  # the company, or a board_aliases legal name
        if c not in memo:
            memo[c] = lookup(c)
            results.append(memo[c])
        r = memo[c]
        j["sponsor_tier"], j["sponsor_evidence"] = r["tier"], r["evidence"]
        j["sponsor_match"] = {"name": r["matched_name"], "how": r["match"], "confidence": r["confidence"]}
        j["cap_exempt_maybe"] = bool(r.get("cap_exempt_maybe"))
        action = sponsors.gate(r, policy)
        if action == "skip":
            skipped.append((j, f"H1B:{r['tier']} (SPONSOR_POLICY={policy})"))
            continue
        extra = list(r.get("flags") or []) + ([sponsors.FLAG] if action == "flag" else [])
        if extra:
            j["red_flags"] = sorted(set((j.get("red_flags") or []) + extra))
        kept.append(j)
    return kept, skipped, results


def sponsor_report(jobs, results, dry_run, n=15):
    tiers, per_job = {}, {}
    for r in results:
        tiers[r["tier"]] = tiers.get(r["tier"], 0) + 1
    for j in jobs:
        per_job[j["sponsor_tier"]] = per_job.get(j["sponsor_tier"], 0) + 1
    if any(r["match"] == "no_db" for r in results):
        print("WARNING: data/sponsors.json not built (bash scripts/build_sponsors.sh): "
              "no sponsor tiers, nothing flagged")
    for w in sponsors.health():
        print(w)
    print("sponsor tiers, jobs (companies): " + ", ".join(
        f"{t} {per_job.get(t, 0)} ({tiers.get(t, 0)})" for t in (*sponsors.TIERS, "deny")))
    if dry_run:
        low = sorted((r for r in results if r["match"] and r["match"] != "no_db" and r["confidence"] < 1.0),
                     key=lambda r: r["confidence"])[:n]
        if low:
            print("matches with confidence < 1.0 (check with auto_apply.py sponsor NAME), lowest first:")
        for r in low:
            print(f"  {r['confidence']:.3f} {r['match']:<10} {r['company']!r} -> {r['matched_name']!r}: {r['tier']}")
        common = [r for r in results if sponsors.unconfirmed(r)]
        if common:
            print("one common English word, match not exact, no alias (check these first):")
        for r in sorted(common, key=lambda r: r["company"].lower()):
            print(f"  {r['confidence']:.3f} {r['match']:<10} {r['company']!r} -> {r['matched_name']!r}: {r['tier']}")
        down = [r for r in results if sponsors.DECLINE_FLAG in (r.get("flags") or [])]
        if down:
            print(f"{sponsors.DECLINE_FLAG}: " + "; ".join(f"{r['company']} ({r['evidence']})" for r in down))


SCREEN_LOG = config.paths.DATA_DIR / "screened.jsonl"
SCREENED = []   # this run's screening results; appended to SCREEN_LOG unless --dry-run


def screen_record(j, e, why):
    return {"date": dt.date.today().isoformat(), "company": j.get("company"), "title": j.get("title"),
            "url": j.get("url"), "gate": why, "eligibility": e}


def save_screened(rows=None, path=None):
    """Append screening results (eligibility fields + gate reason) to data/screened.jsonl."""
    rows = SCREENED if rows is None else rows
    if rows:
        with open(path or SCREEN_LOG, "a") as fh:
            fh.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
        rows.clear()


CAP_EXEMPT_BOOST = 5   # fit-score points for a maybe cap-exempt employer (sponsor data), added after screening


def boost(j, e):
    """+CAP_EXEMPT_BOOST to the fit score (max 100) when the sponsor data
    labels the employer cap_exempt_maybe. Done here, not by the model."""
    if j.get("cap_exempt_maybe") and isinstance(e.get("fit_score"), (int, float)):
        e["fit_score"] = min(100, e["fit_score"] + CAP_EXEMPT_BOOST)
        e["boosts"] = e.get("boosts", []) + [f"cap_exempt_maybe +{CAP_EXEMPT_BOOST}"]
    return e


def screen(page, j, failures):
    """Open the live posting and screen it. Returns (eligibility, gate reason);
    "GAVE_UP" when its page has now failed to load MAX_LOAD_FAILS times; or
    None to leave it for a later run (load failure below the limit, model error)."""
    label = f"{j['company']} — {j['title']}"
    try:
        page.goto(j["url"], wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(2500)
        txt = form.page_text(page, 30000)
    except Exception as ex:  # noqa: BLE001 — page didn't load
        return _load_failed(j, failures, f"{type(ex).__name__}: {str(ex).splitlines()[0][:120] if str(ex) else ''}")
    j["_posting_text"] = txt   # saved (data/postings) if the job reaches the queue
    try:
        e = answerer.eligibility(txt, j["company"], j["title"])
    except Exception as ex:  # noqa: BLE001 — model error: not the page's fault, retry next run
        print(f"error {label}: {type(ex).__name__} (model; retried next run)")
        return None
    if e.get("page_error") and not form.looks_like_outage(txt):
        e["page_error"] = False
    boost(j, e)
    why = gate(e, cap_exempt=j.get("cap_exempt_maybe", False))
    if why == "PAGE_ERROR":  # outage page
        return _load_failed(j, failures, "page error / outage")
    failures.loaded(j)
    SCREENED.append(screen_record(j, e, why))
    return e, why


def _load_failed(j, failures, reason):
    label = f"{j['company']} — {j['title']}"
    if failures.failed(j, reason):
        print(f"gave up {label}: page didn't load {MAX_LOAD_FAILS} times ({reason}) -> needs_you.md")
        return "GAVE_UP"
    print(f"retry {label}: {reason} (try {failures.data[seen_store.key_for(j)]['count']}/{MAX_LOAD_FAILS})")
    return None


def screen_manual_only(page, store, n, failures):
    """Fit-score up to n unscreened manual-only jobs, in place. Never queues."""
    done = 0
    for m in manual_only.pending(store, n):
        why = NEEDS_SPONSOR and defense.reason(m.get("company", ""), m.get("title", ""))
        if why:   # no model call for a defense / clearance job
            manual_only.record_screen(m, None, "", f"defense/clearance: {why}")
            done += 1
            print(f"MANUAL  -- {m['company']} — {m['title']} [defense/clearance: {why}]")
            continue
        got = screen(page, m, failures)
        if got is None:
            continue
        if got == "GAVE_UP":
            manual_only.record_screen(m, None, "", f"page didn't load ({MAX_LOAD_FAILS} tries)")
            done += 1
            continue
        e, why = got
        flags = "posting closed" if why == "CLOSED" else (why or "").split(" — ")[0]
        manual_only.record_screen(m, e["fit_score"], e["evidence"], flags)
        m["red_flags"] = sorted(set((m.get("red_flags") or []) + (e.get("red_flags") or [])))
        done += 1
        print(f"MANUAL {e['fit_score']:>3} {m['company']} — {m['title']}{f' [{flags}]' if flags else ''}")
    return done


def resolve_short_links(todo, known, screened, links, follow=None):
    """Replace tracker short links in `todo` with the real job URL (see
    short_links.py). Returns (todo, counts). Jobs whose link won't resolve
    wait for the next run; after short_links.MAX_FAILS runs they are marked
    seen (listed in needs_you.md). A resolved job already in the queue, or
    twice in this batch, is marked seen instead of screened again."""
    short = [j for j in todo if short_links.is_short(j["url"])]
    if not short:
        return todo, {"resolved": 0, "retry": 0, "gave_up": 0}
    resolved, retry, lost = short_links.resolve_jobs(short, links, follow=follow)
    out, taken = [], set(known)
    for j in todo:
        if j in retry:
            continue
        if j in lost:
            screened.append(j)
            print(f"gave up {j['company']} — {j['title']}: short link not opened "
                  f"({j['short_link_error']}) -> needs_you.md")
            continue
        nu = norm_url(j["url"])
        if nu in taken:  # same job as one already queued or in this batch
            screened.append(j)
            continue
        taken.add(nu)
        out.append(j)
    for j in retry:
        print(f"retry {j['company']} — {j['title']}: short link not resolved ({j['short_link_error']})")
    return out, {"resolved": len(resolved), "retry": len(retry), "gave_up": len(lost)}


def short_link_section(links, n_off_site=0):
    """needs_you.md: tracker links that never resolved. Links that resolved
    to a non-ATS careers page are ranked in data/off_site.md instead."""
    lines = [f"- [ ] {u}  ({e.get('reason')}; {e['fails']} tries, last {e.get('last_try')})"
             for u, e in sorted(links.items()) if short_links.given_up(e) and not e.get("dest")]
    note = (f"{n_off_site} tracker job(s) on careers sites the runner doesn't open are ranked in "
            f"{off_site.REPORT}.\n\n" if n_off_site else "")
    needs_you.write_section(
        "short-links", "Short links discover didn't open",
        note + (f"These tracker links wouldn't resolve in {short_links.MAX_FAILS} runs. "
                "Open them yourself if they look right.\n\n" + "\n".join(lines) if lines else "")
        if (lines or note) else "")


def screen_off_site(pw, store, n):
    """Fit-score up to n off-site jobs (off_site.pending: only hosts in
    search.json off_site_hosts). Read-only, in a fresh browser of its own:
    the page is loaded and its text read; no form is touched."""
    todo = off_site.pending(store, n)
    if not todo:
        return 0
    browser = pw.chromium.launch(headless=True, env=config.child_env())
    page = browser.new_context().new_page()
    done = 0
    try:
        for e in todo:
            label = f"{e['company']} — {e['title']}"
            try:
                page.goto(e["dest"], wait_until="domcontentloaded", timeout=45000)
                page.wait_for_timeout(3000)
                txt = form.page_text(page, 30000)
            except Exception as ex:  # noqa: BLE001 — page didn't load
                off_site.record_error(e, f"didn't load: {type(ex).__name__}")
                print(f"OFFSITE  -- {label}: page didn't load ({type(ex).__name__})")
                continue
            if not off_site.allowed(page.url):
                off_site.record_error(e, f"redirected to {ats_hosts.hostname(page.url)} (not in off_site_hosts)")
                print(f"OFFSITE  -- {label}: redirected off the listed hosts, not scored")
                continue
            try:
                el = answerer.eligibility(txt, e["company"], e["title"])
            except Exception as ex:  # noqa: BLE001 — model error: retried next run
                print(f"OFFSITE  -- {label}: {type(ex).__name__} (model; retried next run)")
                continue
            if el.get("page_error") and not form.looks_like_outage(txt):
                el["page_error"] = False
            try:
                exempt = bool(sponsors.lookup(e["company"]).get("cap_exempt_maybe"))
            except Exception:  # noqa: BLE001
                exempt = False
            boost({"cap_exempt_maybe": exempt}, el)
            why = gate(el, cap_exempt=exempt)
            if why == "PAGE_ERROR":
                off_site.record_error(e, "page error / outage")
                continue
            why = "posting closed" if why == "CLOSED" else why
            if why is None and el["fit_score"] < MIN_SCORE:
                why = f"fit score {el['fit_score']} < {MIN_SCORE}"
            off_site.record_screen(e, el, why)
            SCREENED.append(screen_record({"company": e["company"], "title": e["title"], "url": e["dest"]}, el, why))
            done += 1
            print(f"OFFSITE {el['fit_score']:>3} {label}{f' [skip: {why[:100]}]' if why else ''}")
    finally:
        browser.close()
    return done


def flag_defense_maybe(j):
    """Add the defense_maybe flag if the title has a soft defense term
    ("Federal", "Government"); the job is still screened. True if flagged."""
    why = defense.maybe(j.get("title", ""))
    if why:
        j["red_flags"] = sorted(set((j.get("red_flags") or []) + [defense.FLAG]))
        print(f"flag  {j['company']} — {j['title']}: {defense.FLAG} ({why}; screened as usual)")
    return bool(why)


def auto_approve(added, approvals):
    """RUNNER_AUTO_APPROVE_DISCOVERED=1: approve the new jobs, in place,
    except any with a GATING_FLAGS red flag (no_h1b_history, defense_maybe,
    ...): those wait in `auto_apply.py review` for you. Returns the held jobs."""
    held = []
    for a in added:
        gating = sorted(auto_apply.GATING_FLAGS & set(a.get("red_flags") or []))
        if gating:
            held.append(a)
            print(f"hold  {a['company']} — {a['title']}: not auto-approved ({', '.join(gating)}); review it")
            continue
        approvals[norm_url(a["url"])] = {"decision": "approve", "date": auto_apply.now(),
                                         "url": a["url"], "company": a["company"],
                                         "title": a["title"], "by": "discover (auto)"}
    return held


def queue_entry(j, e):
    """The to_apply.json entry for a job that passed screening."""
    return {
        "company": j["company"], "title": j["title"],
        "location": e["location"] or j.get("location", ""),
        "comp": f"up to ${e['pay_max_annual_usd']:,.0f}" if e["pay_max_annual_usd"] else "",
        "score": e["fit_score"], "h1b_sponsorship": j.get("h1b_sponsorship", "unknown"),
        "sponsor_tier": j.get("sponsor_tier"), "sponsor_evidence": j.get("sponsor_evidence"),
        "sponsor_match": j.get("sponsor_match"),
        **({"cap_exempt_maybe": True} if j.get("cap_exempt_maybe") else {}),
        **({"how_heard": j["how_heard"]} if j.get("how_heard") else {}),   # a row that names its own source
        **({"picks_score": j["picks_score"]} if j.get("picks_score") else {}),   # the daily task's 1-10 fit
        "red_flags": sorted(set((j.get("red_flags") or []) + e["red_flags"])),
        "source": j.get("source", ""), "url": j["url"],
        **({"short_url": j["short_url"]} if j.get("short_url") else {}),
        "first_seen": dt.date.today().isoformat(),
        "posting_details": {"checked": dt.date.today().isoformat(), "evidence": e["evidence"]},
    }


def job_for_url(url, listings=None):
    """The fetched listing for url (data/raw/latest.json, then the queue),
    else a bare job (company/title filled in from the page later)."""
    if listings is None:
        latest = config.paths.DATA_DIR / "raw" / "latest.json"
        listings = (json.loads(latest.read_text())["jobs"] if latest.exists() else []) \
            + auto_apply.load(auto_apply.TO_APPLY, [])
    nu = norm_url(url)
    for j in listings:
        if j.get("url") and norm_url(j["url"]) == nu:
            return {**j, "url": url}
    return {"company": "", "title": "", "url": url, "source": "url", "red_flags": []}


def url_verdict(j, txt, eligibility=None, lookup=None, policy=None):
    """Screen one posting's text with the same rules as a discover run.
    Returns a report dict; "queue" is True only if discover would add it."""
    eligibility = eligibility or answerer.eligibility
    rep = {"job": {k: j.get(k) for k in ("company", "title", "url", "source", "posted", "red_flags")},
           "manual_only": manual_only.is_manual_only(j["company"]), "defense": None, "sponsor": None,
           "sponsor_action": None}
    if NEEDS_SPONSOR:
        d = defense.reason(j["company"], j["title"])
        rep["defense"] = f"defense/clearance: {d}" if d else None
        if defense.maybe(j["title"]):
            j["red_flags"] = sorted(set((j.get("red_flags") or []) + [defense.FLAG]))
        kept, skipped, results = sponsor_check([j], policy=policy, lookup=lookup)
        rep["sponsor"] = {k: v for k, v in results[0].items() if k != "record"}
        rep["sponsor_action"] = skipped[0][1] if skipped else sponsors.gate(results[0], policy or sponsors.policy())
    e = eligibility(txt, j["company"], j["title"])
    if e.get("page_error") and not form.looks_like_outage(txt):
        e["page_error"] = False
    boost(j, e)
    why = gate(e, cap_exempt=j.get("cap_exempt_maybe", False))
    if why is None and e["fit_score"] < MIN_SCORE:
        why = f"fit score {e['fit_score']} < {MIN_SCORE}"
    rep["eligibility"], rep["gate"] = e, why
    blockers = [b for b in (
        "manual-only company (apply by hand)" if rep["manual_only"] else None,
        rep["defense"], rep["sponsor_action"] if (rep["sponsor_action"] or "").startswith("H1B:") else None,
        "posting closed" if why == "CLOSED" else why) if b]
    rep["blocked"], rep["queue"] = blockers, not blockers
    rep["red_flags"] = sorted(set((j.get("red_flags") or []) + (e.get("red_flags") or [])))
    return rep


def screen_url(url, dry_run):
    """discover --url: screen one posting and print everything. Without
    --dry-run a passing posting is added to to_apply.json (never approved)
    and the posting is marked seen."""
    bad = ats_hosts.suspicious(url)
    if bad:
        sys.exit(f"refusing {url}: {bad}")
    j = job_for_url(url)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, env=config.child_env())
        page = browser.new_page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(2500)
            txt = form.page_text(page, 30000)
            final, title = page.url, page.title()
        except Exception as ex:  # noqa: BLE001 — page didn't load
            sys.exit(f"{url} didn't load: {type(ex).__name__}: {str(ex).splitlines()[0][:160] if str(ex) else ''}")
        finally:
            browser.close()
    bad = ats_hosts.suspicious(final)
    if bad:
        sys.exit(f"refusing {url}: redirected to {final} ({bad})")
    if not j["company"]:
        j["company"] = ats_hosts.hostname(final)
        j["title"] = title.strip()
    rep = url_verdict(j, txt)
    e = rep["eligibility"]
    print(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
    print(f"\nmax_experience_allowed_years: {e.get('max_experience_allowed_years')!r}"
          f"  quote: {e.get('max_experience_quote')!r}")
    print(f"gate(): {rep['gate']!r}")
    print(f"red flags: {', '.join(rep['red_flags']) or 'none'}")
    print("verdict: " + ("would ADD to the queue" if rep["queue"] else "skip — " + "; ".join(rep["blocked"])))
    if dry_run:
        print("[dry-run] nothing saved")
        return rep
    save_screened([screen_record(j, e, rep["gate"])])
    if rep["queue"]:
        queue = auto_apply.load(auto_apply.TO_APPLY, [])
        if norm_url(url) not in {norm_url(q["url"]) for q in queue if q.get("url")}:
            j["red_flags"] = rep["red_flags"]
            entry = queue_entry(j, e)
            saved = postings.save(entry, txt, "queued")
            if saved:
                entry["posting_file"] = saved.name
            queue = sorted(queue + [entry], key=lambda x: -x.get("score", 0))
            auto_apply.save(auto_apply.TO_APPLY, queue)
            print(f"added to {auto_apply.TO_APPLY.name} (not approved)")
    if not rep["manual_only"]:  # manual-only jobs stay listed in manual_only.md
        seen_store.mark([j])
    return rep


def to_mark_seen(screened, pending):
    """seen_keys(screened) minus every key a job still waiting to be screened
    uses. A duplicate (say a tracker short link that resolves to the URL of a
    board listing kept for screening) is marked seen, but must not hide the
    copy that is kept: seen.json is keyed by URL, so marking the duplicate's
    URL would mark that job too, and fetch_jobs would never return it."""
    waiting = {seen_store.key_for(x) for x in seen_keys(pending)}
    return [x for x in seen_keys(screened) if seen_store.key_for(x) not in waiting]


def seen_keys(jobs):
    """The jobs plus, for resolved short links, a copy under the short URL:
    fetch_jobs sees the short link again next run and must find it seen."""
    return jobs + [{**j, "url": j["short_url"]} for j in jobs if j.get("short_url")]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--max", type=int, default=MAX_SCREEN, help="postings to screen this run")
    p.add_argument("--manual-max", type=int, default=MANUAL_MAX,
                   help="manual-only postings to fit-score this run (never queued)")
    p.add_argument("--off-site-max", type=int, default=OFF_SITE_MAX,
                   help="off-site jobs (search.json off_site_hosts) to fit-score this run, read-only")
    p.add_argument("--url", help="screen just this posting (https), print the full result; no fetch")
    args = p.parse_args()

    answerer.assert_sandboxed()
    picks.sync_master(dry=args.dry_run)   # your master -> $JOBSEARCH_DIR (warns on a conflict, never stops)
    if args.url:
        screen_url(args.url, args.dry_run)
        return
    subprocess.run([sys.executable, str(config.ROOT / "job_scout" / "fetch_jobs.py")], check=True,
                   env=config.child_env())
    fresh = json.loads((config.paths.DATA_DIR / "raw" / "latest.json").read_text())["jobs"]
    inbox = []
    if config.paths.jobsearch_dir():   # the daily Gmail picks (picks.py)
        done, state = picks.import_picks(save=not args.dry_run)
        inbox = picks.inbox_jobs(state)
        print(f"daily picks: {sum(len(v) for v in done.values())} new row(s); {len(inbox)} ATS posting(s) to screen"
              + "".join(f"; {k} {len(v)}" for k, v in done.items() if k != "inbox"))
        seen_now = seen_store.load()
        fresh += [j for j in inbox if not seen_store.is_seen(j, seen_now)]

    queue = auto_apply.load(auto_apply.TO_APPLY, [])
    approvals = auto_apply.load(auto_apply.APPROVALS, {})
    apps = auto_apply.load(auto_apply.APPLICATIONS, {})
    known = {norm_url(j["url"]) for j in queue if j.get("url")}
    applied = set(apps) | set(auto_apply.load(picks.MANUAL_APPS, {}))   # incl. jobs you applied to yourself

    todo, screened, added, defense_skipped, defense_flagged = [], [], [], [], []
    for j in fresh:
        why_defense = NEEDS_SPONSOR and defense.reason(j.get("company", ""), j.get("title", ""))
        if manual_only.is_manual_only(j.get("company", "")):
            print(f"skip  {j['company']} — {j['title']}: manual-only company (apply by hand)")
        elif why_defense:
            screened.append(j)
            defense_skipped.append((j, why_defense))
            print(f"skip  {j['company']} — {j['title']}: {why_defense} (-> defense.md)")
        elif defense.staffing(j.get("company", "")):
            screened.append(j)
            print(f"skip  {j['company']} — {j['title']}: {defense.staffing(j['company'])}")
        elif not (j.get("url") or "").startswith("http"):
            screened.append(j)  # nothing to apply to
        elif norm_url(j["url"]) in known or match_key(j["company"], j["title"]) in applied:
            screened.append(j)
        elif NEEDS_SPONSOR and "no_sponsorship" in (j.get("red_flags") or []):
            screened.append(j)
            print(f"skip  {j['company']} — {j['title']}: tracker marks no sponsorship")
        else:
            if NEEDS_SPONSOR and flag_defense_maybe(j):
                defense_flagged.append(j)
            todo.append(j)
    links = short_links.load()
    todo, link_counts = resolve_short_links(todo, known, screened, links)
    off_store = off_site.load()
    n_off_new = off_site.add([j for j in screened if j.get("short_link_error")], links, off_store)
    # company-site links to a Greenhouse job (?gh_jid=): converted ones are
    # screened like any board job, from the run after they were found
    moved = []
    for j in off_site.to_screen(off_store):
        off_store[j["from_off_site"]]["moved"] = dt.date.today().isoformat()
        why = ("manual-only company" if manual_only.is_manual_only(j["company"]) else
               NEEDS_SPONSOR and defense.reason(j["company"], j["title"]) or
               ("already queued" if norm_url(j["url"]) in known else None))
        print(f"from off-site: {j['company']} — {j['title']} -> {j['url']}" + (f" (not screened: {why})" if why else ""))
        if not why:
            moved.append(j)
    todo += moved
    for e in off_site.convert_gh(off_store, config.paths.search_config().get("greenhouse_boards", [])):
        print(f"gh_jid: {e['company']} — {e['title']} is {e['greenhouse_url']} (screened next run)")
    print(f"short links: {link_counts['resolved']} resolved, {link_counts['retry']} retry next run, "
          f"{link_counts['gave_up']} given up; defense/clearance skipped: {len(defense_skipped)}, "
          f"flagged {defense.FLAG}: {len(defense_flagged)}")
    if NEEDS_SPONSOR:
        checked = list(todo)
        todo, sponsor_skipped, results = sponsor_check(todo)
        for j, why in sponsor_skipped:
            screened.append(j)
            print(f"skip  {j['company']} — {j['title']}: {why}")
        sponsor_report(checked, results, args.dry_run)
    todo = screen_order(todo)
    print(f"{len(fresh)} new listing(s); screening {min(len(todo), args.max)} of {len(todo)}")

    failures = LoadFailures()
    gave_up = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, env=config.child_env())
        page = browser.new_page()
        for j in todo[: args.max]:
            got = screen(page, j, failures)
            if got is None:
                continue
            if got == "GAVE_UP":  # listed in needs_you.md, never retried
                screened.append(j)
                gave_up += 1
                continue
            e, why = got
            screened.append(j)
            if why == "CLOSED":
                why = "posting closed"
            elif why is None and e["fit_score"] < MIN_SCORE:
                why = f"fit score {e['fit_score']} < {MIN_SCORE}"
            if why:
                print(f"skip  {j['company']} — {j['title']}: {why[:160]}")
                continue
            entry = queue_entry(j, e)
            if not args.dry_run:
                saved = postings.save(entry, j.get("_posting_text", ""), "queued")
                if saved:
                    entry["posting_file"] = saved.name
            added.append(entry)
            if j.get("resume_track") and not args.dry_run:   # the daily pick's résumé
                job_choices.set_resume(j["url"], j["resume_track"])
            print(f"ADD   {e['fit_score']:>3} {j['company']} — {j['title']} ({entry['location']}, {entry['comp'] or 'pay n/a'})")
        manual = manual_only.load()
        n_manual = screen_manual_only(page, manual, args.manual_max, failures)
        browser.close()
        n_off = screen_off_site(pw, off_store, args.off_site_max)

    done = {id(j) for j in screened}
    mark = to_mark_seen(screened, [j for j in todo if id(j) not in done])
    if args.dry_run:
        print(f"[dry-run] would add {len(added)}, mark {len(mark)} seen, "
              f"list {len(defense_skipped)} in {defense.REPORT.name}, "
              f"save {n_manual} manual-only score(s) to {manual_only.REPORT}, "
              f"give up on {gave_up} page(s) that failed to load {MAX_LOAD_FAILS} times, "
              f"add {n_off_new} off-site job(s) and {n_off} off-site score(s) to {off_site.REPORT.name}")
        return
    failures.save()
    save_screened()
    picks.mark_screened([j for j in screened if j.get("picks_key")])
    gone = postings.prune()
    if gone:
        print(f"postings: deleted {len(gone)} saved description(s) older than {postings.keep_days()} days "
              "(not applied to)")
    short_links.save(links)
    off_site.save(off_store, sponsors.lookup)
    short_link_section(links, sum(1 for e in off_store.values() if off_site.current(e)))
    if defense_skipped:
        defense.save(defense.add(defense_skipped, defense.load()))
    if n_manual:
        manual_only.save(manual)
    queue = sorted(queue + added, key=lambda x: -x.get("score", 0))
    auto_apply.save(auto_apply.TO_APPLY, queue)
    if AUTO_APPROVE:
        auto_approve(added, approvals)
        auto_apply.save(auto_apply.APPROVALS, approvals)
    seen_store.mark(mark)
    print(f"added {len(added)} job(s){' (approved unless flagged)' if AUTO_APPROVE else ''}; "
          f"marked {len(mark)} seen")
    n = picks.export_status(quiet=True)
    if n is not None:
        print(f"job-status.csv: {n} job(s)")


if __name__ == "__main__":
    with config.run_lock():
        main()
