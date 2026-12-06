#!/usr/bin/env python3
"""Approval-gated auto-apply queue (the browser agent's bookkeeping).

Nothing is ever submitted unless that exact job was approved first (by you,
or by discovery when RUNNER_AUTO_APPROVE_DISCOVERED=1). Decisions live in
data/approvals.json and attempts in data/apply_log.json — separate from
data/to_apply.json so discovery, which rewrites the queue, can never drop an
approval.

  review [--write]                 numbered list of undecided queue jobs
                                   (--write also saves jobs/approval_list.md)
  approve 1 3 5-8 | --top N [--include-flagged] | --url URL ...
  skip    2 4 | --url URL ... [--note WHY]   hide from future reviews, never apply
  status                           approved/pending, today's submits, blocked
  next [--cap N] [--assist]        JSON work list for the browser agent (--assist: also CAPTCHA-blocked jobs)
  record URL --status S --note T   S: submitted | unverified | blocked | failed
  unblock URL                      make a blocked/unverified/failed job eligible again (resets retries)
  sponsor COMPANY [--json]         H-1B sponsor lookup: tier, evidence, legal names, top titles and
                                   cities in the filings, your jobs' boards, near misses
  sponsor-confirm COMPANY          the same report, then "Is this the right company? [y/N]"; y pins
                                   the name to the matched employer in profile/company_aliases.json
                                   (merged match: [a]ll keeps the whole group, [m]ain only, [n]o)
  sponsor-confirm --all-unconfirmed  the same, for each flagged company in the queue + latest fetch; q quits
  everify COMPANY yes|no|unknown   record what you found at e-verify.gov (shown in review)
  show N | URL | COMPANY            print a saved job description (data/postings; N = review number)
  companies                        per company: applications in the window (auto + manual), cap, last date
  export-sponsors                  write $JOBSEARCH_DIR/h1b-sponsors.csv from data/sponsors.json (no rebuild)
  import-picks                     import the daily Gmail picks ($JOBSEARCH_DIR/jobs-tracker.csv; see picks.py)
  log-manual "COMPANY" "TITLE" [--url U] [--date D] [--via V]  a job you applied to yourself
  resume-set URL ai|ml|swe|cloud|fde   upload that base résumé for this job (essays read its text)
  answer URL "LABEL PART" "VALUE"  this job's answer for any field whose label contains LABEL PART
                                   (used before the profile table and the model; banned claims still checked)
  pin URL [--run RUN] [--only "LABEL PART"]  lock in the model-written answers (essays, free text,
                                   chosen options, blanks, cover letter) of the job's latest dry run (or
                                   runs/RUN); a live run uses only pinned answers for those fields

"Numbers" are positions in the current `review` output.  Stdlib only.
"""
import argparse
import collections
import datetime as dt
import json
import re
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "job_scout"))
import ats_hosts  # noqa: E402
import company_cap  # noqa: E402
import job_choices  # noqa: E402
import manual_only  # noqa: E402
import picks  # noqa: E402
import postings  # noqa: E402
from apply_tracking import norm_url, record_applied  # noqa: E402
from company_key import aliases_path, company_key  # noqa: E402
from paths import DATA_DIR, resume_pdf  # noqa: E402
from sponsors import lookup as sponsors  # noqa: E402

TO_APPLY = DATA_DIR / "to_apply.json"
APPROVALS = DATA_DIR / "approvals.json"
APPLY_LOG = DATA_DIR / "apply_log.json"
APPLICATIONS = DATA_DIR / "applications.json"
APPROVAL_LIST = DATA_DIR / "approval_list.md"

DAILY_CAP = int(os.environ.get("JOB_DAILY_CAP", "10"))  # set JOB_DAILY_CAP high to uncap
MAX_FAILED_ATTEMPTS = 2
# Red flags that keep a job out of `approve --top N`; it can still be
# approved explicitly by number or URL.
GATING_FLAGS = {"requires_phd", "no_sponsorship", "requires_clearance", "us_citizen_only",
                "no_h1b_history", "no_opt", "defense_maybe", "exp_cap_exceeded",
                "itar_export_control", "export_control"}
# Statuses that stop the agent from touching a job again on its own.
# "unverified" = submit was clicked but no confirmation seen: retrying could
# file a duplicate application, so a human checks first.
STOP_STATUSES = {"submitted", "unverified", "blocked"}


def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def save(path, data):
    path.write_text(json.dumps(data, indent=1) + "\n")


def now():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def ats(url):
    return ats_hosts.ats_for(url) or "other"


def posting_id(url):
    """ATS-level identity of a posting, so two url forms of the same job
    (Workday /en-US/ vs bare, ?gh_jid= vs /jobs/<id>, tracker utm params)
    never get applied to twice."""
    u = urlparse(url)
    host, path = u.netloc.lower(), u.path.rstrip("/")
    m = re.search(r"gh_jid=(\d+)", u.query) or re.search(r"greenhouse\.io/.*?/jobs/(\d+)", host + path)
    if m:
        return f"gh:{m.group(1)}"
    if "myworkdayjobs" in host:
        m = re.search(r"_((?:J?R)?[-\w]*\d+(?:-\d+)?)$", path)
        if m:
            return f"wd:{host.split('.')[0]}:{m.group(1).lower()}"
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", path)
    if m:
        return f"uuid:{m.group(1)}"
    return norm_url(url)


CAPTCHA_NOTE_RX = re.compile(r"captcha|assist timed out", re.I)


def captcha_blocked(log, nu):
    """The job's last attempt was blocked by a CAPTCHA (or an assist run timed out)."""
    a = attempts(log, nu)
    return bool(a) and a[-1]["status"] == "blocked" and bool(CAPTCHA_NOTE_RX.search(a[-1].get("note") or ""))


def attempts(log, nu):
    return [a for a in log if a["key"] == nu]


def last_status(log, nu):
    a = attempts(log, nu)
    return a[-1]["status"] if a else None


def undecided(queue, approvals, log):
    """The `review` ordering — approve/skip resolve numbers against it."""
    return [j for j in queue
            if j.get("url", "").startswith("http")  # no link = nothing to apply to
            and norm_url(j["url"]) not in approvals
            and last_status(log, norm_url(j["url"])) not in STOP_STATUSES]


def sponsor_label(j):
    """"H1B:strong (USCIS init FY26=40 FY25=14, tech LCA FY25=120 FY26=40 ↓,
    entry I/II=30) E-Verify:?", plus "⚠ match unconfirmed" for a one-word
    common-English company name matched inexactly with no alias. Looked up
    live so new overrides and aliases show at once; the tier saved by
    discover if sponsors.json isn't built."""
    r = sponsors.lookup(sponsors.name_for(j))
    if r["match"] == "no_db" and j.get("sponsor_tier"):
        h1b = f'H1B:{j["sponsor_tier"]} ({j.get("sponsor_evidence") or "saved"})'
    else:  # who it is (match) and how much they sponsor (H1B) are separate scores
        h1b = f"{sponsors.match_label(r)} | {sponsors.short(r)}"
    if sponsors.unconfirmed(r):
        h1b += f" {sponsors.UNCONFIRMED} ({r['matched_name']})"
    if r.get("merged"):
        h1b += f" {sponsors.merged_label(r)}"
    if r.get("mixed_names"):
        h1b += f" {sponsors.mixed_label(r)}"
    if r.get("cap_exempt_maybe"):
        h1b += " cap_exempt_maybe: ask the employer"
    return h1b + ("" if r["everify"] == "yes" else f' E-Verify:{"no" if r["everify"] == "no" else "?"}')


def describe(j, sponsor=False):
    flags = ",".join(j.get("red_flags") or []) or "-"
    comp = (j.get("posting_details") or {}).get("comp") or j.get("comp") or ""
    return (f'{j["score"]:>3}  {j["company"]} — {j["title"]}  '
            f'[{ats(j["url"])} {ats_hosts.hostname(j["url"])}] flags:{flags}{"  " + comp if comp else ""}'
            + (f"  {sponsor_label(j)}" if sponsor else ""))


def parse_numbers(tokens, n):
    picked = set()
    for t in tokens:
        lo, _, hi = t.partition("-")
        rng = range(int(lo), int(hi or lo) + 1)
        for i in rng:
            if not 1 <= i <= n:
                sys.exit(f"number {i} is outside the review list (1-{n})")
            picked.add(i)
    return sorted(picked)


def cmd_review(args):
    queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
    todo = undecided(queue, approvals, log)
    for w in sponsors.health():
        print(w)
    usage = company_cap.Usage()
    lines = [f"{i:>3}. {describe(j, sponsor=True)} {usage.label(j['company'])}\n     {j['url']}"
             for i, j in enumerate(todo, 1)]
    print("\n".join(lines) or "Nothing awaiting a decision.")
    if args.write:
        APPROVAL_LIST.write_text(
            f"# Approval list ({dt.date.today()})\n\n"
            "Approve with `python3 job_scout/auto_apply.py approve <numbers>` "
            "(numbers match this list only while the queue is unchanged).\n\n"
            "```\n" + "\n".join(lines) + "\n```\n")
        print(f"\nwrote {APPROVAL_LIST}")


def decide(args, decision):
    queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
    todo = undecided(queue, approvals, log)
    chosen = [todo[i - 1] for i in parse_numbers(args.numbers, len(todo))]
    if getattr(args, "top", None):
        pool = [j for j in todo if args.include_flagged
                or not GATING_FLAGS & set(j.get("red_flags") or [])]
        chosen += pool[: args.top]
    for u in args.url or []:
        j = next((j for j in queue if norm_url(j["url"]) == norm_url(u)), None)
        if not j:
            sys.exit(f"not in to_apply.json: {u}")
        chosen.append(j)
    if not chosen:
        sys.exit("nothing selected")
    seen = set()
    for j in chosen:
        nu = norm_url(j["url"])
        if nu in seen:
            continue
        seen.add(nu)
        approvals[nu] = {"decision": decision, "date": now(), "url": j["url"],
                         "company": j["company"], "title": j["title"],
                         **({"note": args.note} if getattr(args, "note", None) else {})}
        print(f"{decision}: {describe(j)}")
    save(APPROVALS, approvals)
    if decision == "approve":
        warn_caps(queue, approvals, log)


def pending_approved(queue, approvals, log):
    """Approved jobs still waiting to be applied to, highest score first."""
    in_queue = {norm_url(j["url"]): j for j in queue}
    jobs = [in_queue[nu] for nu, a in approvals.items() if a["decision"] == "approve"
            and nu in in_queue and last_status(log, nu) not in STOP_STATUSES]
    return sorted(jobs, key=lambda j: -j.get("score", 0))


def warn_caps(queue, approvals, log, usage=None):
    """After approving: companies whose used + approved-and-pending count is
    over the cap, and which of their jobs `next` will hold (the lowest scores)."""
    usage = usage or company_cap.Usage()
    _, held = company_cap.hold(pending_approved(queue, approvals, log), usage)
    by_co = {}
    for h in held:
        by_co.setdefault(company_cap.key(h["company"], usage.aliases), []).append(h)
    for items in by_co.values():
        c = items[0]["company"]
        n = sum(company_cap.key(j["company"], usage.aliases) == company_cap.key(c, usage.aliases)
                for j in pending_approved(queue, approvals, log))
        print(f"warning: {c}: {usage.used(c)} used + {n} approved = {usage.used(c) + n} > cap {usage.cap(c)} "
              f"in {usage.window}d; held until a slot frees:")
        for h in items:
            print(f"    held  {h['company']} — {h['title']}" + (f" (frees {h['frees_on']})" if h["frees_on"] else ""))
    return held


def cmd_status(_args):
    queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
    in_queue = {norm_url(j["url"]) for j in queue}
    today = dt.date.today().isoformat()
    pending = [a for nu, a in approvals.items() if a["decision"] == "approve"
               and nu in in_queue and last_status(log, nu) not in STOP_STATUSES]
    print(f"queue: {len(queue)} | undecided: {len(undecided(queue, approvals, log))} | "
          f"approved & pending: {len(pending)} | "
          f"submitted today: {sum(a['status'] == 'submitted' and a['date'].startswith(today) for a in log)}")
    for a in pending:
        print(f"  pending  {a['company']} — {a['title']}")
    for nu in dict.fromkeys(a["key"] for a in log):
        att = attempts(log, nu)
        if att[-1]["status"] in ("blocked", "unverified"):
            print(f"  {att[-1]['status']:<9}{att[-1]['company']} — {att[-1]['title']}: {att[-1].get('note', '')}")
    usage = company_cap.Usage()
    near = [r for r in usage.companies() if r[2] >= r[3] - 1 and r[2] > 0]
    if near:
        print(f"companies at or near their cap ({usage.window}d window):")
    for k, name, used, cap, last in near:
        free = usage.frees_on(name)
        print(f"  {name:<28} {used}/{cap}" + ("  AT CAP" if used >= cap else "  1 left")
              + (f", next slot {free}" if used >= cap and free else ""))


def cmd_next(args):
    queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
    today = dt.date.today().isoformat()
    done_today = sum(a["status"] == "submitted" and a["date"].startswith(today) for a in log)
    budget = max(0, (args.cap if args.cap is not None else DAILY_CAP) - done_today)
    work, dropped = [], []
    by_url = {norm_url(j["url"]): j for j in queue}
    # same posting under another url: done already, or already in this list
    latest = {}
    for x in log:
        latest[x["key"]] = x
    taken = {posting_id(x["url"]) for x in latest.values() if x["status"] in STOP_STATUSES}
    done_ids = {posting_id(x["url"]) for x in latest.values() if x["status"] in ("submitted", "unverified")}
    assist = getattr(args, "assist", False)
    for nu, a in sorted(approvals.items(), key=lambda kv: -by_url.get(kv[0], {}).get("score", 0)):
        blocked_by_captcha = assist and captcha_blocked(log, nu)
        if a["decision"] != "approve" or (last_status(log, nu) in STOP_STATUSES and not blocked_by_captcha):
            continue
        att = attempts(log, nu)
        since = max((i for i, x in enumerate(att) if x["status"] == "unblocked"), default=-1)
        if sum(x["status"] == "failed" for x in att[since + 1:]) >= MAX_FAILED_ATTEMPTS:
            continue
        j = by_url.get(nu)
        if not j:  # nightly liveness sweep removed it (posting closed)
            dropped.append(a["url"])
            continue
        pid = posting_id(j["url"])
        if pid in (done_ids if blocked_by_captcha else taken):
            continue
        taken.add(pid)
        work.append({
            "url": j["url"], "company": j["company"], "title": j["title"],
            "ats": ats(j["url"]), "score": j["score"],
            "red_flags": j.get("red_flags") or [],
            # what the answer rules need: where it was found, a row's own source
            "source": j.get("source", ""),
            **({"resume": job_choices.resume_for(j["url"])} if job_choices.resume_for(j["url"]) else {}),
            **{k: j[k] for k in ("how_heard", "cap_exempt_maybe") if j.get(k)},
            "previous_attempts": attempts(log, nu),
            **({"captcha_blocked": True} if blocked_by_captcha else {}),
        })
    work, held = company_cap.hold(work, company_cap.Usage())   # highest score first keeps the slot
    print(json.dumps({"budget_today": budget, "submitted_today": done_today,
                      "resume": str(resume_pdf()), "jobs": work[:budget],
                      "approved_but_closed": dropped, "held_for_company_cap": held}, indent=1))


def cmd_record(args):
    queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
    nu = norm_url(args.url)
    j = next((j for j in queue if norm_url(j["url"]) == nu), None) or approvals.get(nu)
    if not j:
        sys.exit(f"unknown job (not queued or approved): {args.url}")
    if args.status == "submitted" and approvals.get(nu, {}).get("decision") != "approve":
        sys.exit("refusing: this job was never approved")
    if last_status(log, nu) == "submitted":
        sys.exit("already recorded as submitted")
    entry = {"key": nu, "url": j["url"], "company": j["company"], "title": j["title"],
             "status": args.status, "note": args.note, "date": now()}
    log.append(entry)
    save(APPLY_LOG, log)
    print(f"recorded {args.status}: {j['company']} — {j['title']}")
    if args.status == "submitted":
        imported, pruned = record_applied({nu: {**entry, "via": "auto-apply agent"}})
        print(f"applications.json: {imported} update(s) | to_apply.json: {pruned} pruned")


def cmd_unblock(args):
    log = load(APPLY_LOG, [])
    nu = norm_url(args.url)
    if last_status(log, nu) not in ("blocked", "unverified", "failed"):
        sys.exit("job is not blocked/unverified/failed")
    a = attempts(log, nu)[-1]
    log.append({**a, "status": "unblocked", "note": "cleared by user", "date": now()})
    save(APPLY_LOG, log)
    print(f"unblocked: {a['company']} — {a['title']}")


def board_of(url):
    """Where a job link points: "greenhouse:globex", "workday:globex", or the host."""
    name = ats_hosts.ats_for(url)
    if name == "workday":
        return f"workday:{ats_hosts.workday_tenant(url)}"
    if name in ("greenhouse", "ashby", "lever"):
        u = urlparse(url)
        m = re.search(r"(?:^|&)for=([\w-]+)", u.query)  # greenhouse embed links
        parts = [x for x in u.path.split("/") if x]
        slug = m.group(1) if m else (parts[0] if parts and parts[0] != "embed" else "")
        return f"{name}:{slug.lower()}" if slug else name
    return ats_hosts.hostname(url) or "no link"


def jobs_for(key, jobs):
    """Jobs whose company has this company_key (aliases applied)."""
    return [j for j in jobs if company_key(j.get("company", "")) == key]


def _counted(pairs):
    return ", ".join(f"{a} ({n})" for a, n in pairs) or "-"


def cmd_sponsor(args):
    name = " ".join(args.company)
    r = sponsors.lookup(name)
    db = sponsors.load_db()
    queue = load(TO_APPLY, [])
    latest = load(DATA_DIR / "raw" / "latest.json", {}).get("jobs", [])
    r["your_jobs"] = {src: dict(collections.Counter(board_of(j.get("url", "")) for j in jobs_for(r["key"], jobs)))
                      for src, jobs in (("queue", queue), ("latest_fetch", latest))}
    if db is not None:
        r["names"] = {k: db.records[k].get("names", []) for k in r["records"]}
        r["near_misses"] = [{"key": k, "ratio": round(x, 3), "names": db.records[db.by_key[k][0]].get("names", [])[:3]}
                            for k, x in sponsors.fuzzy_candidates(db, r["key"], 5, floor=0.75)]
    r["common_word"] = sponsors.common_word(name)
    r["policy"] = sponsors.policy()
    r["policy_action"] = sponsors.gate(r) or "keep"
    if args.json:
        print(json.dumps(r, indent=1, ensure_ascii=False))
        return
    if db is None:
        print("data/sponsors.json not built yet: run bash scripts/build_sponsors.sh")
    t = r["totals"] or {}
    print(f"{name}  (key {r['key']!r})")
    print(f"  match      {sponsors.match_label(r).split(':', 1)[1]}   (how sure we are who this is)")
    print(f"  tier       {r['tier']}   (how much they sponsor)  policy {r['policy']} -> {r['policy_action']}")
    print(f"  evidence   {r['evidence']}")
    if r["flags"]:
        print(f"  flags      {', '.join(r['flags'])}")
    if sponsors.unconfirmed(r):
        print(f"  {sponsors.UNCONFIRMED}: one common English word with no alias; check the names below, "
              f"then: auto_apply.py sponsor-confirm {name}")
    if r["merged"]:
        print(f"  {sponsors.merged_label(r).split(' (')[0]}: this match adds up different employers")
        for e in r["merged"]:
            print(f"    - {'; '.join(e['names'][:4])}  ({e['fein_count']} FEIN(s))")
    if r.get("mixed_names"):
        print(f"  ⚠ FEIN names differ: filed under the same FEIN as {r['matched_name']} "
              f"(a rename, or a filing error): {'; '.join(r['mixed_names'])}")
    if r.get("cap_exempt_maybe"):
        print("  cap_exempt_maybe: may be cap-exempt (no lottery), going by its name or industry; "
              "only the employer can confirm")
    if db is not None and r["records"]:
        legal = [n for k in r["records"] for n in db.records[k].get("names", [])]
        print(f"  legal names ({len(r['records'])} record(s), {t.get('fein_count', 0)} FEIN(s)): {'; '.join(legal[:8])}"
              + (f"; +{len(legal) - 8} more" if len(legal) > 8 else ""))
        print(f"  top titles {_counted(t.get('top_titles', []))}")
        print(f"  top cities {_counted(t.get('top_cities', []))}")
        u = t.get("uscis_initial_by_fy", {})
        print("  USCIS init " + (" ".join(f"FY{fy[-2:]}={u[fy]['approved']}/{u[fy]['denied']} denied"
                                         for fy in sorted(u)) or "-"))
    print(f"  E-Verify   {r['everify']}")
    for src, label in (("queue", "your queue"), ("latest_fetch", "latest fetch")):
        boards = r["your_jobs"][src]
        print(f"  {label:<10} {sum(boards.values())} job(s): {_counted(sorted(boards.items(), key=lambda x: -x[1]))}")
    if r.get("near_misses"):
        print("  near misses " + "; ".join(f"{m['names'][0] if m['names'] else m['key']} ({m['ratio']})"
                                         for m in r["near_misses"]))


def _ask(prompt, allow_quit):
    """The lower-cased answer; no input (EOF) means "n", or "q" when quitting is allowed."""
    try:
        return input(prompt).strip().lower()
    except EOFError:
        return "q" if allow_quit else "n"


def confirm_one(name, allow_quit=False):
    """List the matched legal names, show the sponsor report, ask, and save an
    alias on yes. Returns "saved", "skipped", "quit" or "nothing"."""
    r = sponsors.lookup(name)
    db = sponsors.load_db()
    if db is None or not r["pin"]:
        print(f"nothing to confirm: {name!r} has no H-1B match ({r['evidence']})")
        return "nothing"
    print(f"Matched legal names for {name!r} ({len(r['records'])} record(s)):")
    for k in r["records"]:
        rec = db.records[k]
        print(f"  - {'; '.join(rec.get('names', [])[:6]) or k}  ({rec.get('fein_count', len(rec.get('fein') or []))} FEIN(s))")
    main_name = db.records[max(r["records"], key=lambda k: db.records[k].get("lca_total", 0))]["names"][0]
    if r["merged"]:
        print(f"  {sponsors.merged_label(r).split(' (')[0]}: [a]ll keeps every one of them as one group, "
              f"[m]ain keeps only {main_name}")
    print()
    cmd_sponsor(argparse.Namespace(company=[name], json=False))
    print()
    quit_opt = " / [q]uit" if allow_quit else ""
    if r["merged"]:
        answer = _ask(f"Is this the right company? [a]ll / [m]ain only / [n]o{quit_opt} ", allow_quit)
        mode = {"a": "all", "all": "all", "m": "main", "main": "main"}.get(answer)
    else:
        answer = _ask(f"Is this the right company? [y/N]{quit_opt} ", allow_quit)
        mode = "main" if answer in ("y", "yes") else None
    if allow_quit and answer in ("q", "quit"):
        return "quit"
    if mode is None:
        print("not changed")
        return "skipped"
    for variant, canonical in sponsors.confirm(r, mode).items():
        print(f"alias saved: {variant!r} -> {canonical!r} in {aliases_path()}")
    return "saved"


def needs_confirm():
    """[(posting name, job count)] in the queue and latest fetch whose match shows
    "⚠ match unconfirmed", "⚠ merged" or "⚠ FEIN names differ", most jobs first. Manual-only companies
    are left out: the tool never applies to them."""
    jobs = load(TO_APPLY, []) + load(DATA_DIR / "raw" / "latest.json", {}).get("jobs", [])
    counts, names = collections.Counter(), {}
    for j in jobs:
        c = (j.get("company") or "").strip()
        if not c or manual_only.is_manual_only(c):
            continue
        k = c.casefold()
        names.setdefault(k, c)
        counts[k] += 1
    out = []
    for k, n in counts.items():
        r = sponsors.lookup(names[k])
        if sponsors.unconfirmed(r) or r["merged"] or r.get("mixed_names"):
            out.append((names[k], n))
    return sorted(out, key=lambda x: (-x[1], x[0].casefold()))


def cmd_sponsor_confirm(args):
    """Confirm one company's match, or (--all-unconfirmed) each flagged one in turn."""
    if not getattr(args, "all_unconfirmed", False):
        if not args.company:
            sys.exit("give a company name, or --all-unconfirmed")
        if confirm_one(" ".join(args.company)) == "nothing":
            sys.exit(1)
        return
    todo = needs_confirm()
    if not todo:
        print("Nothing to confirm: no unconfirmed or merged matches in the queue or latest fetch.")
        return
    done = collections.Counter()
    for i, (name, n) in enumerate(todo, 1):
        print(f"\n===== {i} of {len(todo)}: {name} ({n} job(s)) =====")
        r = sponsors.lookup(name)  # an earlier answer may have settled it
        if not (sponsors.unconfirmed(r) or r["merged"] or r.get("mixed_names")):
            print("already settled by an earlier answer")
            done["settled"] += 1
            continue
        got = confirm_one(name, allow_quit=True)
        if got == "quit":
            print(f"quit at {i} of {len(todo)}; answers so far are saved")
            break
        done[got] += 1
    print(f"\nconfirmed {done['saved']}, skipped {done['skipped']}, already settled {done['settled']}, "
          f"of {len(todo)}")


def _known_job(url):
    queue = load(TO_APPLY, [])
    j = next((j for j in queue if norm_url(j["url"]) == norm_url(url)), None)
    if not j:
        sys.exit(f"not in the queue: {url}")
    return j


def cmd_resume_set(args):
    j = _known_job(args.url)
    try:
        job_choices.set_resume(j["url"], args.track)
    except (ValueError, FileNotFoundError) as e:
        sys.exit(str(e))
    print(f"{j['company']} — {j['title']}: upload resumes/base/{args.track}.pdf "
          f"(saved in {job_choices.RESUME_CHOICE})")


def cmd_answer(args):
    j = _known_job(args.url)
    path = job_choices.set_answer(j["url"], args.label, args.value)
    print(f"{j['company']} — {j['title']}: fields containing {args.label!r} -> {args.value!r} (saved in {path})")


def cmd_pin(args):
    j = _known_job(args.url)
    try:
        run, pinned = job_choices.pin(j, args.run, args.only)
    except FileNotFoundError as e:
        sys.exit(str(e))
    print(f"{j['company']} — {j['title']}: pinned {len(pinned)} answer(s) from {run.name} "
          f"(saved in {job_choices.overrides_path(j['url'])})")
    for label, value in pinned:
        v = "(leave blank)" if value == "" else value if not isinstance(value, str) or len(value) < 90 \
            else value[:87] + "..."
        print(f"  {label[:70]!r}: {v!r}" if not isinstance(v, str) or not v.startswith("(") else f"  {label[:70]!r}: {v}")


ROUTE_LABEL = {"inbox": "to screening (ATS posting)", "off_site": "off_site.md (employer site)",
               "manual_pick": "manual_picks.md (job-board link only)", "manual_applied": "manual applications",
               "csv_skipped": "skipped in the tracker", "known": "already in job-autopilot"}


def cmd_show(args):
    q = " ".join(args.query)
    if q.isdigit():   # a number in the current review list
        queue, approvals, log = load(TO_APPLY, []), load(APPROVALS, {}), load(APPLY_LOG, [])
        todo = undecided(queue, approvals, log)
        if not 1 <= int(q) <= len(todo):
            sys.exit(f"review has {len(todo)} job(s)")
        q = todo[int(q) - 1]["url"]
    found = postings.find(q)
    if not found:
        sys.exit(f"no saved description for {q!r} (descriptions are saved when a job is queued or applied to)")
    if len(found) > 1:
        print(f"{len(found)} saved descriptions match {q!r}:")
        for e in found:
            print(f"  {e['company']} — {e['title']} ({e['saved']}, {e['kind']})\n      {e['url']}")
        return
    print(postings.text_of(found[0]) or f"(file missing: {found[0]['file']})")


def cmd_companies(_args):
    usage = company_cap.Usage()
    rows = usage.companies()
    if not rows:
        print("no applications on file yet")
        return
    w = max(len(r[1]) for r in rows)
    print(f"{'company':<{w}}  used ({usage.window}d)  cap  last applied  next slot")
    for k, name, used, cap, last in rows:
        print(f"{name:<{w}}  {used:>11}  {cap:>3}  {last:<12}  {usage.frees_on(name) or '-' if used >= cap else '-'}")


def cmd_export_sponsors(_args):
    import paths
    js = paths.jobsearch_dir()
    if not (js and js.is_dir()):
        sys.exit("JOBSEARCH_DIR is not set in .env (or is not a folder)")
    if sponsors.load_db() is None:
        sys.exit("data/sponsors.json not built (bash scripts/build_sponsors.sh)")
    n = sponsors.export_csv(js / "h1b-sponsors.csv")
    print(f"wrote h1b-sponsors.csv: {n:,} employers")


def cmd_import_picks(_args):
    try:
        done, _ = picks.import_picks()
    except FileNotFoundError as e:
        sys.exit(str(e))
    total = sum(len(v) for v in done.values())
    print(f"import-picks: {total} new or changed row(s)")
    for route, rows in done.items():
        print(f"  {ROUTE_LABEL.get(route, route)}: {len(rows)}")
    for r in done.get("manual_applied", []):
        print(f"    applied: {r['company']} — {r['title']} ({r.get('applied_date', '?')})")


def cmd_log_manual(args):
    try:
        new = picks.log_manual(args.company, args.title, args.url or "", args.date, args.via)
    except ValueError as e:
        sys.exit(str(e))
    print(f"{'recorded' if new else 'updated'} manual application: {args.company} — {args.title} "
          f"({args.date or picks.today()}, via {args.via}) in {picks.MANUAL_APPS}")


def cmd_everify(args):
    sponsors.set_everify(args.company, args.value)
    print(f"E-Verify for {args.company}: {args.value} (saved in {sponsors.overrides_path()})")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("review"); r.add_argument("--write", action="store_true")
    r.set_defaults(fn=cmd_review)
    for name, decision in (("approve", "approve"), ("skip", "skip")):
        s = sub.add_parser(name)
        s.add_argument("numbers", nargs="*")
        s.add_argument("--url", action="append")
        if name == "approve":
            s.add_argument("--top", type=int)
            s.add_argument("--include-flagged", action="store_true")
        else:
            s.add_argument("--note", help="why (saved in approvals.json)")
        fn = lambda a, d=decision: decide(a, d)  # noqa: E731
        fn.decides = True
        s.set_defaults(fn=fn)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    n = sub.add_parser("next"); n.add_argument("--cap", type=int)
    n.add_argument("--assist", action="store_true", help="also approved jobs blocked by a CAPTCHA (run --assist)")
    n.set_defaults(fn=cmd_next)
    rc = sub.add_parser("record")
    rc.add_argument("url")
    rc.add_argument("--status", required=True, choices=["submitted", "unverified", "blocked", "failed"])
    rc.add_argument("--note", required=True)
    rc.set_defaults(fn=cmd_record)
    u = sub.add_parser("unblock"); u.add_argument("url"); u.set_defaults(fn=cmd_unblock)
    sp = sub.add_parser("sponsor")
    sp.add_argument("company", nargs="+")
    sp.add_argument("--json", action="store_true", help="the full lookup result")
    sp.set_defaults(fn=cmd_sponsor)
    sc = sub.add_parser("sponsor-confirm")
    sc.add_argument("company", nargs="*")
    sc.add_argument("--all-unconfirmed", action="store_true",
                    help="go through every unconfirmed / merged match in the queue and latest fetch")
    sc.set_defaults(fn=cmd_sponsor_confirm)
    ev = sub.add_parser("everify")
    ev.add_argument("company")
    ev.add_argument("value", choices=sponsors.EVERIFY_VALUES)
    ev.set_defaults(fn=cmd_everify)
    rs = sub.add_parser("resume-set")
    rs.add_argument("url")
    rs.add_argument("track", choices=job_choices.TRACKS)
    rs.set_defaults(fn=cmd_resume_set)
    an = sub.add_parser("answer")
    an.add_argument("url")
    an.add_argument("label", help="part of the field's label (any case)")
    an.add_argument("value")
    an.set_defaults(fn=cmd_answer)
    sub.add_parser("companies").set_defaults(fn=cmd_companies)
    sh = sub.add_parser("show")
    sh.add_argument("query", nargs="+", help="review number, job URL, or company / title words")
    sh.set_defaults(fn=cmd_show)
    sub.add_parser("import-picks").set_defaults(fn=cmd_import_picks)
    sub.add_parser("export-sponsors").set_defaults(fn=cmd_export_sponsors)
    lm = sub.add_parser("log-manual")
    lm.add_argument("company")
    lm.add_argument("title")
    lm.add_argument("--url", default="")
    lm.add_argument("--date", help="YYYY-MM-DD (default today)")
    lm.add_argument("--via", default="other", choices=[v for v in picks.VIA if v != "daily-picks"])
    lm.set_defaults(fn=cmd_log_manual)
    pn = sub.add_parser("pin")
    pn.add_argument("url")
    pn.add_argument("--run", help="a runs/ folder name (default: the job's latest run)")
    pn.add_argument("--only", help="pin only fields whose label contains this")
    pn.set_defaults(fn=cmd_pin)
    args = p.parse_args()
    args.fn(args)
    if args.fn in (cmd_record, cmd_import_picks, cmd_log_manual) or getattr(args.fn, "decides", False):
        picks.export_status(quiet=True)   # $JOBSEARCH_DIR/job-status.csv for the daily task


if __name__ == "__main__":
    main()
