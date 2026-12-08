"""Apply to today's approved jobs headlessly.

  python -m job_scout.runner.run              # submit (respects the 10/day cap)
  python -m job_scout.runner.run --dry-run    # fill everything, never submit
  python -m job_scout.runner.run --url URL --dry-run   # one job (must be approved)
  python -m job_scout.runner.run --assist [--url URL]  # CAPTCHA-blocked jobs: it fills, YOU solve + Submit
  python -m job_scout.runner.run --url URL --account-only  # Workday: create + verify the account, then stop

Work list and bookkeeping go through job_scout/auto_apply.py (`next` /
`record`), the same path the Chrome agent uses. Jobs on ATSs without an
adapter are listed in jobs/needs_you.md instead of being touched.
"""
import argparse
import datetime as dt
import difflib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from playwright.sync_api import sync_playwright

from . import adapters, answerer, banned_claims, config, form, gmail, resume_file, workday
import ats_hosts  # noqa: E402 — on sys.path via config
import company_cap  # noqa: E402
import job_choices  # noqa: E402
import picks  # noqa: E402
import postings  # noqa: E402
import defense  # noqa: E402
import manual_only  # noqa: E402
import needs_you  # noqa: E402
from sponsors import lookup as sponsors  # noqa: E402

NEEDS_SPONSOR = str(config.paths.profile()["work_auth"].get("needs_sponsorship", "No")).lower() == "yes"
# work_auth.us_person_itar = "No": not a US citizen / green card holder /
# ITAR "U.S. person", so postings that require one are skipped.
NOT_US_PERSON = str(config.paths.profile()["work_auth"].get("us_person_itar", "")).strip().lower() == "no"

AUTO_APPLY = [sys.executable, str(config.ROOT / "job_scout" / "auto_apply.py")]
INFLIGHT = config.RUNS_DIR / "inflight.json"
# Saved sign-in cookies (Playwright storage_state) for RUNNER_NO_PASSWORD
# passes: a credential, so it lives in secrets/, not next to the run artifacts.
SESSION = config.paths.SECRETS_DIR / "browser_session.json"
OLD_SESSION = config.RUNS_DIR / "session.json"   # where earlier versions kept it


def move_old_session():
    """Move a session saved by an earlier version from runs/ to secrets/."""
    if OLD_SESSION.exists():
        SESSION.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if SESSION.exists():
            OLD_SESSION.unlink()
        else:
            OLD_SESSION.replace(SESSION)
NEEDS_YOU = needs_you.FILE


def sh(args):
    return subprocess.run(AUTO_APPLY + args, capture_output=True, text=True, check=True,
                          env=config.child_env()).stdout


def record(url, status, note, dry):
    if dry:
        print(f"  [dry-run] would record {status}: {note}")
        return status
    sh(["record", url, "--status", status, "--note", note[:900]])
    print(f"  recorded {status}: {note[:200]}")
    return status


def skip(url, reason, dry):
    """Ineligible job: flip its approval to skip so it never comes back; the
    reason is saved with it (approvals.json "note")."""
    print(f"  {'[dry-run] would skip' if dry else 'skipped'}: {reason}")
    if not dry:
        sh(["skip", "--url", url, "--note", reason[:300]])
    return "skipped"


def pre_form_reason(job):
    """Why this job must not be applied to now, or None. Checked right
    before its form opens, because the lists may have changed since it was
    approved: manual-only companies, and, if you need sponsorship, defense /
    clearance jobs (defense.reason), the sponsor "deny" override and
    SPONSOR_POLICY (a "skip" verdict; a no_h1b_history flag you approved
    over stays approved)."""
    company, title = job.get("company", ""), job.get("title", "")
    if manual_only.is_manual_only(company):
        return "manual-only company (apply by hand)"
    if defense.staffing(company):
        return defense.staffing(company)
    if not NEEDS_SPONSOR:
        return None
    why = defense.reason(company, title)
    if why:
        return f"defense/clearance: {why}"
    if sponsors.denied(company):
        return "sponsor override: deny"
    res = sponsors.lookup(sponsors.name_for(job))
    if sponsors.gate(res) == "skip":
        return f"H1B:{res['tier']} (SPONSOR_POLICY={sponsors.policy()})"
    return None


def cap_reason(job, usage=None):
    """'company cap reached (2/2 in 30d; next slot …)' if one more application
    at this company would go over its cap (company_cap.py), else None."""
    return (usage or company_cap.Usage()).reached(job.get("company", ""))


def skip_before_form(job, dry):
    """"skipped" (and the reason recorded) if pre_form_reason() blocks the job;
    "held" (nothing recorded: it stays approved for when a slot frees) if the
    company cap is reached; else None."""
    why = pre_form_reason(job)
    if why:
        return skip(job["url"], f"apply-time check: {why}", dry)
    cap = cap_reason(job)
    if cap:
        print(f"  held: {cap} (stays approved)")
        return "held"
    return None


def cap_block_before_submit(job, dry):
    """Defense in depth, right before the submit click: blocked if the cap is reached."""
    cap = cap_reason(job)
    return record(job["url"], "blocked", "company cap reached", dry) if cap else None


def ineligible_reason(job, posting_text):
    """None if the job passes the gate (role, location, sponsorship, pay)."""
    if NEEDS_SPONSOR and "no_sponsorship" in (job.get("red_flags") or []):
        return "queue flag: no_sponsorship"
    e = answerer.eligibility(posting_text, job["company"], job["title"])
    if e.get("page_error") and not form.looks_like_outage(posting_text):
        e["page_error"] = False  # healthy posting the model mis-flagged
    job["eligibility"] = e   # the answer table uses the posted pay range (salary questions)
    return gate(e, cap_exempt=cap_exempt(job))


def cap_exempt(job):
    """True if the sponsor lookup labels the employer cap_exempt_maybe."""
    if job.get("cap_exempt_maybe"):
        return True
    try:
        return bool(sponsors.lookup(sponsors.name_for(job)).get("cap_exempt_maybe"))
    except Exception:  # noqa: BLE001 — no sponsors.json: the usual pay rule
        return False


EXP_CAP_FLAG = "exp_cap_exceeded"


def years_experience():
    """profile.json "years_experience" (your professional experience), or None."""
    v = config.paths.profile().get("years_experience")
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _squash(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _quoted_in(quote, text):
    """True if text already quotes most (60%+) of quote in one stretch:
    the evidence often quotes just the core of the phrase."""
    q, t = _squash(quote), _squash(text)
    m = difflib.SequenceMatcher(None, q, t, autojunk=False).find_longest_match(0, len(q), 0, len(t))
    return bool(q) and m.size >= 0.6 * len(q)


def experience_cap(e, years=None):
    """The skip reason if the posting caps prior experience below yours
    ("less than 12 months" when you have 3 years), quoting the posting
    unless e["evidence"] already quotes it, else None. Adds the gating red
    flag exp_cap_exceeded to e."""
    cap = e.get("max_experience_allowed_years")
    years = years_experience() if years is None else years
    if not isinstance(cap, (int, float)) or isinstance(cap, bool) or years is None or cap >= years:
        return None
    e["red_flags"] = sorted(set((e.get("red_flags") or []) + [EXP_CAP_FLAG]))
    quote = (e.get("max_experience_quote") or "").strip()
    if quote and _quoted_in(quote, e.get("evidence")):
        quote = ""  # gate() appends the evidence; don't say it twice
    return (f"posting allows at most {cap:g} year(s) of experience, you have {years:g}"
            + (f': "{quote[:150]}"' if quote else ""))


def max_years():
    """search.json max_years_experience: the most experience a posting may ask for."""
    return config.paths.search_config().get("max_years_experience", 3)


def experience_minimum(e, cap=None):
    """The skip reason if the posting's minimum required experience (as a
    number, compared here, not by the model) is above max_years_experience."""
    need = e.get("min_experience_required_years")
    cap = max_years() if cap is None else cap
    if not isinstance(need, (int, float)) or isinstance(need, bool) or need <= cap:
        return None
    quote = (e.get("min_experience_quote") or "").strip()
    if quote and _quoted_in(quote, e.get("evidence")):
        quote = ""
    return f"requires {need:g}+ years of experience (your cap is {cap:g})" + (f': "{quote[:150]}"' if quote else "")


PAY_FLAG = "pay_below_min"


def gate(e, cap_exempt=False):
    """Your rules over an eligibility() result: None = apply,
    "CLOSED" = posting gone, else the human-readable reason to skip.
    cap_exempt (sponsor lookup cap_exempt_maybe): RUNNER_MIN_PAY doesn't
    apply; low or unstated pay only adds the pay_below_min flag."""
    if e.get("page_error"):
        return "PAGE_ERROR"
    if not e.get("posting_available", True):
        return "CLOSED"
    pay = e["pay_max_annual_usd"]
    pay_ok = pay is None and config.ALLOW_UNKNOWN_PAY or pay is not None and pay > config.MIN_PAY
    if cap_exempt and not pay_ok:
        e["red_flags"] = sorted(set((e.get("red_flags") or []) + [PAY_FLAG]))
    cap_why = experience_cap(e)
    min_why = experience_minimum(e)
    why = [r for ok, r in (
        (e["role_match"], "not a target role"),
        (e["location_ok"], "location outside your country"),
        (not e.get("exceeds_experience"), "senior-level role"),
        (min_why is None, min_why),
        (cap_why is None, cap_why),
        (not (NOT_US_PERSON and e.get("requires_us_person")),
         "posting requires a U.S. person (citizen / green card / ITAR-EAR export control)"),
        (not (NEEDS_SPONSOR and e["explicitly_no_sponsorship"]), "posting says no visa sponsorship"),
        (pay_ok or cap_exempt,
         f"pay {'not stated' if pay is None else f'tops out at ${pay:,.0f}'} (need > ${config.MIN_PAY:,})"),
    ) if not ok]
    return f"{'; '.join(why)} — {e['evidence'][:200]}" if why else None


def recover_inflight(dry):
    """A crash after clicking submit must never lead to a second submit: the
    job is recorded "unverified" (never retried on its own). The marker is
    only removed once that's recorded, and never by a dry run."""
    if not INFLIGHT.exists():
        return
    if dry:
        print(f"  [dry-run] {INFLIGHT} holds a job submitted by a crashed run; a real run records it")
        return
    left = []
    for url in json.loads(INFLIGHT.read_text()):
        try:
            record(url, "unverified", "runner stopped right after clicking submit; check email", dry)
        except subprocess.CalledProcessError as e:
            if "already recorded as submitted" not in (e.stderr or ""):
                left.append(url)
    if left:
        sys.exit(f"could not record the job(s) a crashed run had just submitted: {left}. "
                 f"Record them with auto_apply.py record, then delete {INFLIGHT}.")
    INFLIGHT.unlink()


def after_submit(url, status, note, dry):
    """Record a post-submit outcome, then clear the in-flight marker. In that
    order: if recording fails, the marker survives, so the next run records
    the job as unverified instead of applying to it again."""
    out = record(url, status, note, dry)
    INFLIGHT.unlink(missing_ok=True)
    return out


CODE_MAIL_QUERY = ('(subject:"security code" OR subject:"verification" OR subject:"verify" '
                   'OR subject:"validation code") -from:jobright.ai')


def _enter_emailed_code(page, since):
    """None on success, else the reason it couldn't be done."""
    try:
        text = gmail.wait_for_message(CODE_MAIL_QUERY, since, timeout=240, poll=15)
    except Exception as e:  # noqa: BLE001 — token missing / Gmail down
        return f"Gmail unavailable ({type(e).__name__})"
    if not text:
        return "no code email within 4 min"
    code = gmail.find_security_code(text)
    if not code:
        return "code email found but no code parsed"
    if not form.enter_security_code(page, code):
        return "no code field / verify button on the page"
    return None


def left_ats(page, ad):
    """Reason to stop if the form page isn't on the job's ATS (a redirect
    took it elsewhere), else None: answers are only ever typed on the ATS."""
    if ats_hosts.ats_for(page.url) != ad.name:
        return f"form page left {ad.name}: now on {ats_hosts.hostname(page.url) or page.url[:80]}"
    return None


ASSIST_TIMEOUT_MIN = int(config.get("ASSIST_TIMEOUT_MIN", "10"))   # minutes you have to finish by hand
ASSIST_NOTE = "submitted by you (assist)"
ASSIST_TIMED_OUT = "assist timed out"
SECURITY_CHECK_NOTE = ("Security Check (bot protection) on the job page: not retried; apply by hand, "
                       "or decide yourself how to run it")


def assist_submit(page, job, shot, wait=None, poll_ms=2000, clock=time.time):
    """Assist (run --assist): the form is filled with pinned / profile answers
    and checked; YOU solve the CAPTCHA and click Submit in the open window.
    The runner never touches the CAPTCHA, never clicks Submit, never changes
    an answer after this point, and calls no CAPTCHA service; it only reads
    the page to see whether the confirmation appeared:
      confirmation page seen         -> submitted, "submitted by you (assist)" (+ screenshot)
      a POST went to the job site    -> unverified (never retried on its own: no double submit)
      otherwise (timeout / window closed) -> stays blocked: "assist timed out"
    The page must still be on the job's ATS host before it is handed over."""
    want, now_on = ats_hosts.ats_for(job["url"]), ats_hosts.ats_for(page.url)
    if not want or now_on != want:
        return record(job["url"], "blocked", f"assist: the form page is no longer on {want or 'the ATS'} "
                      f"({ats_hosts.hostname(page.url) or page.url[:80]}); not handed over", False)
    wait = ASSIST_TIMEOUT_MIN * 60 if wait is None else wait
    host = ats_hosts.hostname(page.url)
    sent = []
    page.on("request", lambda r: r.method == "POST" and ats_hosts.hostname(r.url) == host and sent.append(r.url))
    INFLIGHT.write_text(json.dumps([job["url"]]))
    print(f"  >>> Solve the CAPTCHA and click Submit yourself. Waiting up to {wait // 60:g} min for the "
          "confirmation page…")
    deadline = clock() + wait
    while clock() < deadline:
        try:
            if form.confirmed(page):
                after = shot("confirmation")
                print(f"  confirmation seen; screenshot {after}")
                return after_submit(job["url"], "submitted", ASSIST_NOTE, False)
            page.wait_for_timeout(poll_ms)
        except Exception:  # noqa: BLE001 — window closed
            break
    if sent:
        return after_submit(job["url"], "unverified", f"{ASSIST_TIMED_OUT}, but a submit was sent: check your "
                            "email before retrying", False)
    return after_submit(job["url"], "blocked", ASSIST_TIMED_OUT, False)


def handoff_check(page, url, where, then="", done=None, wait=None, poll_ms=2000, clock=time.time):
    """--account-only: a CAPTCHA or Security Check on the page is handed to
    you, the way assist mode hands over a CAPTCHA. The runner prints what to
    do and waits up to ASSIST_TIMEOUT_MIN for done() (default: the check is
    gone). It never clicks inside it, reloads, retries, switches the browser
    between hidden and visible, or calls a CAPTCHA service. None when the
    page is clear (or you cleared it), else why it stopped. Handed over only
    while the page is on the job's own ATS host."""
    kind = form.bot_check(page)
    if not kind:
        return None
    want = ats_hosts.ats_for(url)
    if not want or ats_hosts.ats_for(page.url) != want:
        return (f"{kind} on {where}, but the page is not on the job's ATS "
                f"({ats_hosts.hostname(page.url) or page.url[:80]}); not handed over")
    wait = ASSIST_TIMEOUT_MIN * 60 if wait is None else wait
    done = done or (lambda: not form.bot_check(page))
    print(f"  >>> {kind} on {where}: clear it yourself in the browser window{then}. "
          f"Waiting up to {wait / 60:g} min…")
    deadline, clear = clock() + wait, 0
    while clock() < deadline:
        try:
            clear = clear + 1 if done() else 0
            if clear >= 2:   # two reads in a row: a page mid-reload reads as empty, not as cleared
                print("  cleared; continuing")
                return None
            page.wait_for_timeout(poll_ms)
        except Exception:  # noqa: BLE001 — window closed
            break
    return f"{kind} on {where} not cleared within {wait / 60:g} min; stopped (nothing retried)"


def same_job(a, b):
    return a.split("?")[0].rstrip("/") == b.split("?")[0].rstrip("/")


def account_only(url):
    """run --url URL --account-only (Workday): one visible browser, create
    and verify the account, record it, stop. The job must be approved and
    pass the apply-time checks; nothing is recorded for the job itself."""
    if ats_hosts.suspicious(url):
        sys.exit(f"unsafe link, not opened: {ats_hosts.suspicious(url)}")
    if ats_hosts.ats_for(url) != "workday":
        sys.exit("--account-only is for Workday job links only")
    jobs = json.loads(sh(["next", "--cap", "100000"]))["jobs"]
    job = next((j for j in jobs if same_job(j["url"], url)), None)
    if not job:
        sys.exit("that URL is not in today's approved work list (approve it first)")
    why = pre_form_reason(job)
    if why:
        sys.exit(f"not creating an account: {why}")
    run_dir = config.RUNS_DIR / dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    run_dir.mkdir(parents=True)
    slug = "".join(c if c.isalnum() else "-" for c in f"{job['company']}-account")[:80]
    print(f"- {job['company']} — {job['title']}: Workday account only (visible browser); artifacts in {run_dir}")
    with sync_playwright() as pw:
        # visible from the start, for the whole run: never relaunched hidden or visible to get past a check
        ctx = pw.chromium.launch_persistent_context(str(config.PROFILE_DIR), headless=False,
                                                    viewport={"width": 1400, "height": 1000},
                                                    env=config.child_env())
        page = ctx.new_page()

        def shot(tag):
            path = run_dir / f"{slug}-{tag}.png"
            page.screenshot(path=str(path), full_page=True)
            return str(path)
        try:
            ok, msg = workday.account_only(
                page, job["url"], shot=shot,
                check=lambda pg, where, then="", done=None: handoff_check(pg, job["url"], where, then, done))
        except Exception as e:  # noqa: BLE001
            (run_dir / f"{slug}-error.txt").write_text(traceback.format_exc())
            ok, msg = False, f"runner error: {type(e).__name__}: {str(e)[:300]}"
        try:
            SESSION.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            ctx.storage_state(path=str(SESSION))
        except Exception:
            pass
        ctx.close()
    print(f"  {'done' if ok else 'stopped'}: {msg}")
    if ok:
        print("  next: run --url URL --dry-run (a live Workday run needs one since the account was created)")
    return ok


def needs_note(needs):
    """The blocked note: unpinned model-written fields first ("unreviewed answer: ...")."""
    unrev = [n["question"][:120] for n in needs if n.get("unreviewed")]
    if unrev:
        return "unreviewed answer: " + "; ".join(unrev[:8]) + " (review a dry run, then auto_apply.py pin URL)"
    return "needs you: " + "; ".join(n["question"][:120] for n in needs[:5])


def pick_resume(job, dest_dir):
    """(upload path, text) of this job's résumé: the base PDF chosen with
    `auto_apply.py resume-set` (job["resume"]), else profile.json resume_pdf.
    TODO(Prompt 6): a tailored résumé goes through banned_claims.resume_or_base."""
    src = job_choices.base_resume(job["resume"]) if job.get("resume") else config.RESUME
    if not src.exists():
        raise FileNotFoundError(f"résumé not found: {src}")
    text = resume_file.text(src)
    print(f"  résumé: {src.name}" + ("" if text else " (no text found: 'not on your résumé' questions need you)"))
    return str(resume_file.upload_copy(src, dest_dir)), text


def apply_one(page, job, run_dir, dry):
    ad = adapters.for_url(job["url"])
    def shot(tag):
        path = run_dir / f"{job['slug']}-{tag}.png"
        page.screenshot(path=str(path), full_page=True)
        return str(path)

    if NEEDS_SPONSOR and "no_sponsorship" in (job.get("red_flags") or []):
        return skip(job["url"], "queue flag: no_sponsorship", dry)
    page.goto(job["url"], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(3000)
    if form.security_check_visible(page):   # bot protection, not an outage: never retried or worked around
        return record(job["url"], "blocked", SECURITY_CHECK_NOTE, dry)
    text = form.page_text(page, 30000)
    if form.looks_like_outage(text):  # often just a slow load: give it one more chance
        page.wait_for_timeout(8000)
        text = form.page_text(page, 30000)
    reason = ineligible_reason(job, text)
    if reason == "CLOSED":
        return record(job["url"], "blocked", "posting closed", dry)
    if reason == "PAGE_ERROR":  # site outage: retry on a later run, record nothing
        print("  page error / outage; will retry next run")
        return "retry"
    if reason:
        return skip(job["url"], reason, dry)
    # the description as of this application (data/postings; dry runs too)
    loc = (job.get("eligibility") or {}).get("location")
    src = job_choices.base_resume(job["resume"]) if job.get("resume") else config.RESUME
    postings.save(job, text, "applying", meta={"location": loc} if loc else {},
                  resume=(src.name, job.get("resume_text")))   # the résumé the employer gets

    if ad is adapters.WORKDAY:
        if job.get("assist") and not dry:   # Workday's own flow clicks Submit on its Review step
            print("  assist is not supported for Workday jobs yet; nothing done")
            return "assist-unsupported"
        job["posting_text"] = form.page_text(page, 20000)

        def inflight(on):
            INFLIGHT.write_text(json.dumps([job["url"]])) if on else INFLIGHT.unlink(missing_ok=True)

        def dump(tag, data):  # per-step fields/answers (auto_apply.py pin reads these)
            (run_dir / f"{job['slug']}-{tag}.json").write_text(json.dumps(
                {"url": job["url"], "model_blank": job.get("model_blank", []), **data}, indent=1))
        return workday.apply(page, job, dry, record, shot, inflight, dump,
                             recheck=lambda: skip_before_form(job, dry),
                             cap_check=lambda: cap_block_before_submit(job, dry))

    skipped = skip_before_form(job, dry)
    if skipped:
        return skipped
    ad.open_form(page, job["url"])
    why = left_ats(page, ad)
    if why:
        return record(job["url"], "blocked", why, dry)
    if form.captcha_visible(page):
        if not job.get("assist"):
            return record(job["url"], "blocked", "captcha on load", dry)
        print("  CAPTCHA on the page: filling anyway; you solve it at the end (assist)")

    fields = form.read_fields(page)
    has_form = any(f["kind"] == "email" or "email" in f["label"].lower() for f in fields)
    if not has_form:
        return record(job["url"], "blocked", f"no application form found (posting closed?) at {page.url}", dry)

    bot_q = [f["label"] for f in fields if form.BOT_CHECK_RX.search(f["label"])]
    if bot_q:  # anti-automation question: never answered by the runner
        return record(job["url"], "blocked", f"form asks a bot/human check, apply by hand: {bot_q[0][:150]}", dry)

    resume = form.resume_inputs(fields)
    if not resume:
        return record(job["url"], "blocked", "no résumé upload field found", dry)
    # TODO(Prompt 6): when this uploads a per-job tailored résumé, first call
    # banned_claims.resume_or_base(tailored_text, tailored_pdf, base_pdf) and upload
    # what it returns (the base résumé if any tailored line repeats a banned claim).
    form.loc(page, resume[0]["id"]).set_input_files(job["resume_file"])
    page.wait_for_timeout(4000)  # ATS résumé parsers prefill fields; re-read after
    covers = form.cover_letter_inputs(page, fields, resume[0]["id"])
    if covers:
        letter = job_choices.pinned_cover_letter(job["url"])
        if letter is None and not dry:   # a live run never writes a new letter
            return record(job["url"], "blocked", "unreviewed answer: cover letter", dry)
        letter = letter or answerer.cover_letter(form.page_text(page), job["company"], job["title"])
        if not letter:
            return record(job["url"], "blocked", "needs you: required cover letter (model draft rejected)", dry)
        pdf = run_dir / f"{job['slug']}-cover-letter.pdf"
        (run_dir / f"{job['slug']}-cover-letter.txt").write_text(letter)
        form.write_pdf(page.context, letter, pdf)
        form.loc(page, covers[0]["id"]).set_input_files(str(pdf))
        page.wait_for_timeout(2500)
    fields = [f for f in form.read_fields(page) if f["kind"] != "file"]

    posting = form.page_text(page)
    ask = lambda fs: answerer.answer(fs, posting, job["company"], job["title"],  # noqa: E731
                                     resume_text=job.get("resume_text"), job=job)
    answers, needs = ask(fields)
    passes = [{"fields": fields, "answers": answers, "needs": needs}]
    save = lambda: (run_dir / f"{job['slug']}-answers.json").write_text(json.dumps(  # noqa: E731
        {"url": job["url"], "fields": fields, "answers": answers, "needs": needs, "passes": passes,
         "model_blank": job.get("model_blank", [])}, indent=1))
    save()
    if needs and not dry:  # a dry run fills what it can, to show the whole form
        return record(job["url"], "blocked", needs_note(needs), dry)

    why = left_ats(page, ad)
    if why:
        return record(job["url"], "blocked", why, dry)
    unfilled = form.fill_all(page, fields, answers)
    unfilled += form.fill_new_fields(page, fields, ask, passes)
    save()
    all_needs = [n for ps in passes for n in ps["needs"]]
    missing = form.unanswered_required(page)   # final check, whatever extract.js read
    problems = ([("blocked", needs_note(all_needs))] if all_needs else []) + \
        ([("failed", "could not fill: " + "; ".join(unfilled))] if unfilled else []) + \
        ([("blocked", "required field unanswered: " + "; ".join(m[:120] for m in missing))] if missing else [])
    print(f"  required-field check: {'OK, every required question has a value' if not missing else missing}")
    if problems:
        shot("prefill")
        if not dry:
            return record(job["url"], *problems[0], dry)
        for status, note in problems:
            record(job["url"], status, note, dry)
        before = shot("before-submit")
        print(f"  [dry-run] filled {sum(len(ps['answers']) for ps in passes)} field(s); screenshot {before}")
        return problems[0][0]

    before = shot("before-submit")
    if dry:
        print(f"  [dry-run] filled {sum(len(ps['answers']) for ps in passes)} field(s); screenshot {before}")
        if job.get("assist"):
            print("  [dry-run] assist: a live run would now wait for you to solve the CAPTCHA and click Submit")
        return "dry-run"
    capped = cap_block_before_submit(job, dry)   # re-checked right before the click
    if capped:
        return capped
    if job.get("assist"):   # you solve the CAPTCHA and click Submit; the runner only watches
        return assist_submit(page, job, shot)
    if form.captcha_visible(page):
        return record(job["url"], "blocked", "captcha before submit", dry)

    INFLIGHT.write_text(json.dumps([job["url"]]))
    submitted_at = time.time()
    ad.submit_button(page).click()
    page.wait_for_timeout(6000)
    if form.confirmed(page):
        after = shot("confirmation")
        return after_submit(job["url"], "submitted", f"confirmation seen; screenshot {after}", dry)
    if form.captcha_visible(page):
        shot("captcha")
        return after_submit(job["url"], "blocked", "captcha after submit (not solved; finish by hand)", dry)
    if form.SECURITY_CODE_RX.search(form.page_text(page, 60000)):
        # emailed one-time code: read it from your inbox (Gmail App
        # Password or OAuth token, optional) and enter it. CAPTCHAs are never solved.
        shot("security-code")
        why = _enter_emailed_code(page, submitted_at)
        if why is None:
            page.wait_for_timeout(6000)
            if form.confirmed(page):
                after = shot("confirmation")
                return after_submit(job["url"], "submitted",
                                    f"emailed code entered; confirmation seen; screenshot {after}", dry)
            if form.captcha_visible(page):
                shot("captcha")
                return after_submit(job["url"], "blocked",
                                    "captcha after security code (not solved; finish by hand)", dry)
            why = "code entered but no confirmation seen"
        after = shot("after-code")
        status = "unverified" if why.startswith("code entered") else "blocked"
        return after_submit(job["url"], status, f"emailed security code: {why}; screenshot {after}", dry)
    errs = form.validation_errors(page)
    after = shot("after-submit")
    still_on_form = ad.submit_button(page).is_visible()
    if errs and still_on_form:  # the ATS rejected the form client-side: nothing was filed
        return after_submit(job["url"], "failed", "validation errors: " + " | ".join(errs), dry)
    return after_submit(job["url"], "unverified", f"no confirmation seen; screenshot {after}", dry)


CHECK_RESUME_SRC = config.ROOT / "scripts" / "check_resume_src.py"


def startup_checks(dry):
    """Stop before any browser opens if your résumé folder changed since its
    manifest (even for --dry-run), or, for a live run, if profile.json still
    has placeholders or the banned-claims list is missing."""
    rc = subprocess.run([sys.executable, str(CHECK_RESUME_SRC)], env=config.child_env()).returncode
    if rc != 0:
        sys.exit("WARNING: résumé source check failed (see above); stopping")
    todo = config.paths.placeholder_fields()
    if todo:
        msg = "profile.json still has placeholder values:\n  " + "\n  ".join(todo)
        if not dry:
            sys.exit(msg + "\nFill them in (or use --dry-run).")
        print(f"[dry-run] {msg}")
    if not banned_claims.FILE.exists():
        msg = f"banned-claims list not found: {banned_claims.FILE}"
        if not dry:
            sys.exit(msg + " (create it, even if empty)")
        print(f"[dry-run] {msg}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dry-run", action="store_true", help="fill forms but never click submit or record")
    p.add_argument("--url", help="only this approved job")
    p.add_argument("--cap", type=int, help="override today's remaining budget (lower only)")
    p.add_argument("--assist", "--handoff", dest="assist", action="store_true",
                   help="visible browser: fill CAPTCHA-blocked approved jobs (or --url), then YOU solve the "
                        "CAPTCHA and click Submit; the runner never touches either")
    p.add_argument("--account-only", action="store_true",
                   help="Workday, with --url: visible browser, create the account and verify it by email, then "
                        "stop (no form, no submit); a CAPTCHA / Security Check is handed to you")
    args = p.parse_args()
    if args.account_only:
        if not args.url or args.dry_run or args.assist:
            sys.exit("--account-only needs --url URL, and no --dry-run / --assist")
        if config.paths.using_example():
            sys.exit("profile/ not found: --account-only needs your own profile")
        config.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        sys.exit(0 if account_only(args.url) else 1)

    config.RUNS_DIR.mkdir(parents=True, exist_ok=True)
    if config.paths.using_example() and not args.dry_run:
        sys.exit("profile/ not found: copy profile.example/ to profile/ and fill in your details "
                 "(the example profile can only be used with --dry-run)")
    startup_checks(args.dry_run)
    if not config.RESUME.exists():
        sys.exit(f"résumé not found: {config.RESUME} (set resume_pdf in profile.json)")
    answerer.assert_sandboxed()
    picks.sync_master(dry=args.dry_run)   # your master -> $JOBSEARCH_DIR (warns on a conflict, never stops)
    recover_inflight(args.dry_run)
    if config.AUTO_APPROVE_TOP and not args.dry_run:
        subprocess.run(AUTO_APPLY + ["approve", "--top", str(config.AUTO_APPROVE_TOP)], check=False,
                       env=config.child_env())

    budget = json.loads(sh(["next"]))["budget_today"]
    if args.cap is not None:
        budget = min(budget, args.cap)
    # Pull every approved job: ineligible ones are skipped without using budget.
    jobs = json.loads(sh(["next", "--cap", "100000"] + (["--assist"] if args.assist else [])))["jobs"]
    if args.assist and not args.url:   # only the jobs a CAPTCHA blocked
        jobs = [j for j in jobs if j.get("captcha_blocked")]
    if args.url:
        jobs = [j for j in jobs if same_job(j["url"], args.url)]
        if not jobs:
            sys.exit("that URL is not in today's approved work list (approve it first)")
    for j in [j for j in jobs if ats_hosts.suspicious(j["url"])]:
        skip(j["url"], f"unsafe link, not opened: {ats_hosts.suspicious(j['url'])}", args.dry_run)
    jobs = [j for j in jobs if not ats_hosts.suspicious(j["url"])]
    supported = [j for j in jobs if adapters.for_url(j["url"])]
    manual = [j for j in jobs if not adapters.for_url(j["url"])]

    run_dir = config.RUNS_DIR / dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")
    run_dir.mkdir(parents=True)
    print(f"{len(supported)} job(s) to run, {len(manual)} need you; artifacts in {run_dir}")
    # the uploaded copy is named "<First>_<Last>_Resume.pdf" (never "swe.pdf");
    # its text goes to the essay prompts, so they know what the employer has
    upload_root = Path(tempfile.mkdtemp(prefix="resume-"))

    move_old_session()
    no_pw = config.get("RUNNER_NO_PASSWORD") == "1"
    with sync_playwright() as pw:
        if no_pw and SESSION.exists():  # reuse a saved sign-in; never type the password
            browser = pw.chromium.launch(headless=config.HEADLESS and not args.assist, env=config.child_env())
            ctx = browser.new_context(storage_state=str(SESSION),
                                      viewport={"width": 1400, "height": 1000})
        else:
            ctx = pw.chromium.launch_persistent_context(str(config.PROFILE_DIR), headless=config.HEADLESS and not args.assist,
                                                        viewport={"width": 1400, "height": 1000},
                                                        env=config.child_env())
        submitted = 0
        for job in supported:
            if submitted >= budget and not args.dry_run:
                print(f"daily budget reached ({budget})")
                break
            job["slug"] = "".join(c if c.isalnum() else "-" for c in f"{job['company']}-{job['title']}")[:80]
            job["form_url"] = adapters.for_url(job["url"]).form_url(job["url"])
            print(f"- {job['company']} — {job['title']}")
            job["resume_file"], job["resume_text"] = pick_resume(job, upload_root / job["slug"])
            job["live"] = not args.dry_run   # live: only pinned answers for model-written fields
            job["assist"] = args.assist
            page = ctx.new_page()
            try:
                if apply_one(page, job, run_dir, args.dry_run) == "submitted":
                    submitted += 1
            except Exception as e:  # noqa: BLE001
                (run_dir / f"{job['slug']}-error.txt").write_text(traceback.format_exc())
                if INFLIGHT.exists():
                    after_submit(job["url"], "unverified", f"error after submit click: {type(e).__name__}",
                                 args.dry_run)
                else:
                    record(job["url"], "failed", f"runner error: {type(e).__name__}: {str(e)[:300]}", args.dry_run)
            finally:
                page.close()
        try:  # persist the authenticated session so a no-password pass can reuse it
            SESSION.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            ctx.storage_state(path=str(SESSION))
        except Exception:
            pass
        ctx.close()
    shutil.rmtree(upload_root, ignore_errors=True)

    if manual:
        lines = [f"- [ ] **{j['company']}** — {j['title']} [{j['ats']}]\n      {j['url']}" for j in manual]
        needs_you.write_section(
            "unsupported-ats", "Approved jobs on ATSs the runner can't do yet",
            "Apply by hand, then "
            "`python3 job_scout/auto_apply.py record URL --status submitted --note ...`.\n\n"
            + "\n".join(lines), NEEDS_YOU)
        print(f"wrote {NEEDS_YOU} ({len(manual)} job(s))")
    n = picks.export_status(quiet=True)   # the daily task reads it
    if n is not None:
        print(f"job-status.csv: {n} job(s)")


if __name__ == "__main__":
    with config.run_lock():
        main()
