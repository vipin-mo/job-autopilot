# job-autopilot

Finds job postings that fit you, screens each one against your own rubric,
and fills in the application forms with a headless browser. It answers only
from a profile you write. It never makes anything up, never solves CAPTCHAs,
and anything it can't answer truthfully goes back to you.

```
 fetch listings ──► screen live posting ──► queue + approve ──► fill form ──► submit ──► log
 (boards, trackers,  (role, location, years,  (you, or auto)      (profile table    (or block
  Jobright)           sponsorship, pay, score)                     + grounded model)  with a reason)
```

## What it does

- **Discovery.** Pulls listings from public Greenhouse / Ashby / Lever boards,
  GitHub new-grad tracker repos (markdown and HTML tables), Jobright public
  search pages, and optionally your personalised Jobright feed. Title and
  location regexes and a seen-store remove noise and repeats.
- **Screening.** Each new posting is opened and read by Claude against your
  `rubric.md`. It checks for a target role, an acceptable location, the
  experience cap, explicit "no visa sponsorship" (only when you need
  sponsorship) and pay above your floor, then scores fit from 0 to 100.
- **H-1B sponsor history.** If you need sponsorship, each company is checked
  against public DOL and USCIS H-1B records before any model call (see
  [H-1B sponsor history](#h-1b-sponsor-history)).
- **Applying.** Supports Greenhouse, Ashby and Lever forms, and Workday
  (sign-in or account creation, My Experience panels, multi-step flow).
  - Standard fields (contact details, work authorization, EEO, consents,
    salary, how-you-heard) are answered by deterministic rules from
    `profile.json`, with no model call.
  - The leftover fields, essays ("Why us?") and required cover letters are
    written by Claude, grounded only in your `cv.md` and `notes.md`.
- **Bookkeeping.** An approval-gated queue with a daily cap. A posting is
  deduplicated across URL variants. Results are recorded as
  submitted / unverified / blocked / failed, with a retry limit and
  screenshots of every step.

## Safety rails (by design)

- **Never fabricates.** Answers come from your profile files. A required
  question they can't answer *blocks* the job with the question listed for
  you, instead of guessing.
- **Never solves CAPTCHAs or "are you a bot" questions.** Those jobs are
  marked blocked for you to finish by hand.
- **Respects employer AI policies.** If a form states an AI-use policy for
  applications, no essay on it is model-written.
- **The model has no tools.** API calls carry no tools. The Claude Code CLI
  fallback runs with every tool, MCP server and connector disabled, from an
  empty directory, and this is checked at startup. So a prompt injection
  hidden in a job posting can at worst produce a bad answer, and every answer
  is validated against the field's options before it's typed.
- **Never double-submits.** A crash after the submit click is recorded as
  `unverified` and never retried automatically.
- **Your data stays local.** `profile/`, `data/`, `secrets/`, `runs/` and
  `.env` are git-ignored and created readable by you only (umask 077).
  Passwords, App Passwords and tokens are never sent to the model, logged,
  screenshotted, or passed to child processes (the `claude` CLI, helper
  scripts, the browser).
- **Credentials only go to the real site.** A job link counts as Workday,
  Greenhouse, Ashby, Lever or Rippling only if it's https on that exact
  domain (or a subdomain), and the Workday password is typed only after
  checking the page is on the job's own Workday host. Links from emails are
  held to the same exact-host rule. Job links that imitate an ATS host
  (`acme.myworkdayjobs.com.example.net`) are dropped at fetch time, and the
  review list shows each job's real host.

You are responsible for what gets submitted in your name. Read your profile
carefully, start with `--dry-run`, and check the employer's and site's terms.

## Quick start

```bash
git clone https://github.com/<you>/job-autopilot && cd job-autopilot
bash deploy/setup.sh            # venv, Playwright Chromium, .env, profile/ from the template
```

1. **Fill in `profile/`** (copied from `profile.example/`):

   | File | What goes in it |
   |---|---|
   | `profile.json` | Contact details, work authorization, EEO answers, salary, start date, standing answers, employment and education entries (for Workday panels). Every value is typed into real forms. |
   | `cv.md` | Everything real about your experience. The model grounds essays and cover letters in this. |
   | `notes.md` | Optional extra facts and reusable answers. |
   | `rubric.md` | Your target roles, experience gate and how to score fit. |
   | `search.json` | Which company boards, trackers and Jobright pages to pull, plus the title and location filters. |
   | `resume.pdf` | Your résumé (or set `resume_pdf` in `profile.json`). |
   | `banned_claims.txt` | Phrases and numbers you must never claim, one per line (`phrase @ scope` limits one to paragraphs that mention `scope`). Any model-written answer or cover letter containing one is rejected in code: a required field becomes "needs you", an optional one is left blank, and each rejection is logged to `data/banned_claims_log.jsonl`. Never sent to the model. |

   Your GPA (`gpa` and `gpa_scale` in each `educationEntries` item) is typed
   only into required GPA fields, and only on a matching scale. It is never
   converted between scales or sent to the model. For a degree graded on
   another scale, `gpa_4` (an official 4.0-scale GPA, e.g. from a credential
   evaluation, typed by you) goes into Workday's scale-less GPA box.

   Any `profile.json` value of the form `TODO_<NAME>` (capitals) marks a fact
   you still have to fill in: the runner lists those fields and refuses to run
   without `--dry-run` until none are left.

   If you keep your résumés in a folder of their own, copy them in with
   `.venv/bin/python scripts/check_resume_src.py --init <folder>`. That copies
   the files to `profile/resume_src/` and records their hashes. The runner and
   `deploy/run_once.sh` then check, at every start, that the originals are unchanged,
   and stop if they aren't. Run `--init` again after you update them on purpose.

2. **Set up a model.** Either put `ANTHROPIC_API_KEY=...` in `.env`, or
   install [Claude Code](https://claude.com/claude-code) and log in once
   (`claude`).

3. **Try it without submitting anything:**

   ```bash
   .venv/bin/python job_scout/fetch_jobs.py                      # what would be found
   .venv/bin/python -m job_scout.runner.discover --dry-run       # what would pass screening
   .venv/bin/python -m job_scout.runner.discover                 # screen + queue for real
   .venv/bin/python -m job_scout.runner.discover --url URL --dry-run  # one posting: full screening result
   .venv/bin/python job_scout/auto_apply.py review               # numbered list of queued jobs
   .venv/bin/python job_scout/auto_apply.py approve 1 3 5-7      # approve some
   .venv/bin/python -m job_scout.runner.run --dry-run            # fill forms, never submit
   .venv/bin/python -m job_scout.runner.run --assist [--url URL]  # CAPTCHA-blocked jobs: it fills, YOU solve + Submit
   .venv/bin/python -m job_scout.runner.run --url URL --account-only  # Workday: create + verify the account, stop
   ```

   Look at the screenshots and `*-answers.json` files in `runs/<timestamp>/`.

4. **Go live:** `.venv/bin/python -m job_scout.runner.run`

### CAPTCHAs: assist mode

The runner never solves or clicks a CAPTCHA. A job blocked by one is
recorded `blocked` ("captcha …"). `run --assist` (or `--assist --url URL`
for one approved job) opens a visible browser, fills the form exactly like a
live run (pinned and profile answers only), runs the required-field check,
checks the page is still on the job's ATS, and hands over: you solve the
CAPTCHA and click Submit. The runner only watches for the confirmation page;
it never clicks Submit, never changes an answer after the hand-off and calls
no CAPTCHA service. Not available for Workday yet.

## Running unattended

```bash
deploy/run_once.sh                          # one pass: discover, then apply
nohup deploy/run_loop.sh >/dev/null 2>&1 &  # a pass every RUNNER_LOOP_HOURS (default 2)
kill "$(cat runs/loop.pid)"                 # stop the loop (and a pass in progress)
```

These work on macOS and Linux. The loop never types a password. It reuses
the saved browser session. Schedule `deploy/run_once.sh` from cron (see
`deploy/crontab.txt`) for a daily pass that can sign in to Workday. Discover
and run each take a lock (`runs/apply.lock`), so passes never overlap: a
second one logs "skipping". Log: `runs/run.log`.

On a Mac, cron only fires while the machine is awake, so a sleeping laptop
skips that day's pass.

By default, jobs that pass screening still wait for your approval
(`RUNNER_AUTO_APPROVE_DISCOVERED=0`). Set it to `1` to let discovery approve
them, up to `JOB_DAILY_CAP` submissions per day. A job with a gating red
flag (`no_h1b_history`, `defense_maybe`, `no_opt`, `requires_clearance`,
`itar_export_control`, ...) is never auto-approved; it waits for you in `review`.
The screening model uses only the flag names in `answerer.RED_FLAGS`; any
other comes out as `other:<text>`. Screening also skips a posting that caps
experience below your `years_experience` (`exp_cap_exceeded`), and, when
`work_auth.us_person_itar` is `"No"`, one that requires a U.S. citizen,
green card holder or ITAR/EAR "U.S. person".

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest tests      # never reads .env or profile/
```

## Queue commands

```bash
python3 job_scout/auto_apply.py status            # pending, today's submits, blocked jobs + why
python3 job_scout/auto_apply.py skip 2 4          # never apply to these
python3 job_scout/auto_apply.py unblock URL       # retry a blocked/failed job after fixing the cause
python3 job_scout/auto_apply.py record URL --status submitted --note "applied by hand"
```

Jobs on sites without a form adapter are listed in `data/needs_you.md`.

## Saved job descriptions

Postings change and disappear, so the text is kept in
`data/postings/<company>--<title>--<id>.md` (with a header: link, location,
pay, source, H1B tier, fit score, dates): when discover adds a job to the
queue, and again each time the runner opens it to apply (dry runs too), so
you have the version you applied to. Jobs you applied to (submitted /
unverified) are kept for good; the rest (skipped, closed, never approved)
are deleted after `POSTINGS_KEEP_DAYS` (60) at the end of each discover.
`auto_apply.py show <review number | URL | company>` prints one;
`job-status.csv` has a `posting_file` column.

## Per-company cap

At most `JOB_COMPANY_CAP` applications (default 2) per company in
`JOB_COMPANY_WINDOW_DAYS` (default 30); `search.json` `"company_caps"`
overrides it per company (e.g. `{"BigCo": 3}`). Company names are compared
with `company_key()` (aliases included), so "Globex" and "Globex, Inc." are
one company. Used = `submitted` / `unverified` runner applications plus the
ones you made yourself (`log-manual`, and tracker rows imported as "applied").

- `next` hands out the highest-scoring jobs first and holds the rest
  (`held_for_company_cap`: company, title, url, used, cap, frees_on); held
  jobs stay approved.
- `approve` warns when approved-and-pending + used is over a company's cap.
- The runner re-checks before the form opens (held, nothing recorded) and
  right before the submit click (`blocked`: "company cap reached").
- `review` shows `[Globex 1/2 in 30d]`; `status` lists companies at or near
  their cap with the next free date; `auto_apply.py companies` prints the
  table; `manual_only.md`, `manual_picks.md` and `off_site.md` show the slots left.

## H-1B sponsor history

When `profile.json` says you need sponsorship, discover looks up every
company in `data/sponsors.json` before screening. It skips or flags
companies by `SPONSOR_POLICY` and screens the strongest sponsors first.

**Build the data (rebuild every quarter when DOL publishes new data):**

1. DOL LCA disclosure data: [DOL OFLC Performance Data](https://www.dol.gov/agencies/eta/foreign-labor/performance),
   "LCA Programs (H-1B, H-1B1, E-3)". Each file covers one quarter, so put
   every quarter you want (e.g. the last 4–8) in `data/sponsor_raw/dol/` as `.xlsx`.
2. USCIS [H-1B Employer Data Hub](https://www.uscis.gov/tools/reports-and-studies/h-1b-employer-data-hub):
   the yearly CSV files go in `data/sponsor_raw/uscis/`.
3. `bash scripts/build_sponsors.sh`. Stdlib only; about 20 s per DOL file.
   It prints each file's columns, the top 30 employers by tech LCAs, and the
   rows it couldn't parse. Files are read newest data first, by the latest
   decision date inside each file (not its name), so a case listed in two
   quarters keeps its latest status. It stops if a file has no `CASE_NUMBER`
   column (needed to count such a case once).

`discover` and `review` warn when `sponsors.json` is more than 120 days old
(time to add the next quarter), and when `/usr/share/dict/words` is missing
(the `⚠ match unconfirmed` check below needs it).

**Tiers** (thresholds in `.env`):
- `strong`: in the same window, the latest 2 fiscal years of USCIS data
  (e.g. FY25–FY26), at least `SPONSOR_STRONG_USCIS` USCIS initial approvals
  **and** at least `SPONSOR_STRONG_LCA` certified tech LCAs (SOC 15-*). Both
  signals are needed. Tech LCAs only count window years with all 4 DOL
  quarters loaded; a partial year shows as `FY26 partial, not counted`.
- `some`: at least one initial approval or one tech LCA.
- `not_found`: no confident match. That means **no evidence**, not proof the
  company doesn't sponsor. New startups land here; add them to `allow`.

An LCA is cheap paperwork, so USCIS initial approvals (new hires, including
change of status) count for more. Past sponsorship doesn't promise a company
sponsors new grads today.

**Name matching**, in order:
1. Alias or exact `company_key()`.
2. Same name without spaces.
3. Another name under the same FEIN.
4. Brand: "Globex" matches "Globex Technologies, Inc." only if exactly one
   such employer exists.
5. Fuzzy: ratio ≥ 0.92 with the same first word, never on one short word.

Add aliases (`"variant": "canonical"`) in `profile/company_aliases.json`;
the manual-only check uses them too. Force a tier in
`profile/sponsor_overrides.json`: `{"allow": [...], "deny": [...], "everify": {...}}`.
When two employers share a short name, don't alias it globally: pin it for
jobs on one employer's own board only, with `"board_aliases":
{"workday/globex.wd1.myworkdayjobs.com": "Globex Data LLC"}` (keys are
`greenhouse/slug`, `ashby/slug`, `lever/slug` or `workday/host`; see
`ats_hosts.board`). The same name on any other board is looked up as is.

The tier (how much they sponsor) and the match (how sure we are who this
is) are separate: review lines read `match:exact 1.00 | H1B:strong (...)`.
A one-word common-English name matched exactly shows `exact_common 0.90`
until you confirm it ("Lantern Co." and "Lantern Corporation" both reduce
to `lantern`). A name on file with no filings at all shows `empty 0.00`.
Evidence ends with `wage I=.. II=..` (DOL prevailing-wage levels) and
`titles entry=.. senior=.. unmarked=..` from the tech LCA titles. A title
counts as entry only if it says I, 1, Associate, New Grad, Junior or
similar; "II" and titles with no level are unmarked.

`h1b_declining` (info only) means a signal fell to under half
(`SPONSOR_DECLINE_RATIO`) of the year before, which had at least 10: tech
LCAs in the latest full DOL fiscal year, or USCIS initial approvals in the
latest USCIS fiscal year. The evidence marks the signal that fell, e.g.
`FY25–FY26: USCIS init 70 (FY25=66 FY26=4 ↓), tech LCA 244 (FY25=164 FY26=80 ↓)`. Evidence also shows
entry-level (wage level I/II) tech LCAs. `discover --dry-run` lists
matches below confidence 1.0, one-word common-English company names whose
match isn't exact, and declining companies.

Two warnings in `review` and `sponsor NAME`:
- `⚠ match unconfirmed`: the posting company is one common English word
  ("Lantern") with no alias. Shown at any confidence, because an exact
  match can still be an unrelated filer with the same name.
- `⚠ merged N employers`: the match adds up filings from 2+ FEINs whose
  names differ beyond legal suffixes and d.b.a. text.
- `⚠ FEIN names differ`: under the employer's FEIN there is also a legal
  name that shares no main word with it (a rename, or a filing error). A
  name that is another FEIN's main name is treated as a filing under the
  wrong FEIN, and those filings move to that employer at build time.
  Names with no letters (an industry code typed into the trade-name
  field) are dropped.

`cap_exempt_maybe` (info only): a university, nonprofit research
organization or lab, going by the name or USCIS industry sector 61, or
listed in `sponsor_overrides.json` `"cap_exempt_maybe"`. Such employers may
not need the H-1B lottery. Only the employer can confirm.

Aliases suppress both. `sponsor-confirm NAME` lists the matched legal
names, shows the report, asks "Is this the right company? [y/N]", and on
`y` pins the name to the matched employer in `profile/company_aliases.json`.
For a merged match it asks `[a]ll / [m]ain only / [n]o`: `a` aliases every
matched employer to one group (all their names and FEINs count), `m` keeps
only the main one. `sponsor-confirm --all-unconfirmed` goes through every
flagged company in your queue and latest fetch, most jobs first ("3 of 29");
`q` stops and keeps the answers so far.

```bash
python3 job_scout/auto_apply.py sponsor Globex        # legal names, FEINs, top titles/cities, your jobs' boards
python3 job_scout/auto_apply.py sponsor-confirm Globex # check the match, then save it as an alias
python3 job_scout/auto_apply.py sponsor-confirm --all-unconfirmed   # every flagged company, one by one
python3 job_scout/auto_apply.py sponsor Globex --json # the full lookup result
python3 job_scout/auto_apply.py everify Globex yes    # after checking e-verify.gov/e-verify-employer-search
```

**Before screening**, discover also resolves tracker short links
(`search.json` `"short_link_hosts"`) to the real job URL with one HTTP
request each (no browser). A link that won't resolve is retried on the next
run; after 3 runs it goes to `data/needs_you.md`. If you need sponsorship,
it skips defense / clearance jobs: companies in `"defense_companies"`, or
titles that mention a clearance, government or defense work. Those are
listed in `data/defense.md`.

A short link that ends on a careers site that isn't a known ATS (a company
site, iCIMS, Oracle, ...) is never opened for applying. Those jobs are ranked
in `data/off_site.md` for you: sponsor tier (h1b_declining one step lower),
then posted date (the page's own date once screening has read it), then fit
score; jobs screening ruled out come last and closed postings drop out.
Postings older than `MAX_POSTING_AGE_DAYS` are left out, except on your
`off_site_hosts`, which stay listed whatever the tracker's date says. Up to
`OFF_SITE_SCREEN_MAX` per run get a fit score, only on hosts you list in
`search.json` `"off_site_hosts"` (e.g. a company's own careers domain):
read-only, in a fresh browser, page text only, never a form.

Every screening result (eligibility fields and the gate reason) is appended
to `data/screened.jsonl`, so a skip can be checked later.

**Before submit** (every ATS, and every Workday step), a check that doesn't
depend on the form reader finds each question the page marks required
(`*`, a required class, `required` / `aria-required`) and blocks the job if
any has no value: `required field unanswered: <label>`. Questions that only
appear after an answer get up to 3 more passes. The résumé is uploaded as
`<First>_<Last>_Resume.pdf`, and essay prompts see its text, so "something
not on your résumé" answers use something that isn't on it.

`review` shows `H1B:<tier> (evidence)` on each line, plus `E-Verify:?` until
you record `yes` (STEM OPT extensions need an E-Verify employer).
`no_h1b_history` and `no_opt` (the posting rejects OPT/CPT/F-1) are gating
flags: `approve --top` skips them, but you can still approve by number.

## Daily Gmail picks (optional)

If a separate daily task turns your job-alert emails into a folder with
`jobs-tracker.csv` and `daily/<date>.md` reports, set `JOBSEARCH_DIR` in
`.env` and job-autopilot becomes the one record of what you found and applied
to. Each file has one writer:

| File | Written by | Read by |
|---|---|---|
| `jobs-tracker.csv`, `daily/*.md` | the daily task (you: the tracker's `status` column) | job-autopilot |
| `job-status.csv` | job-autopilot (after discover, runs, `record`, `skip`, `import-picks`, `log-manual`) | the daily task |
| `h1b-sponsors.csv` | job-autopilot (each sponsor rebuild, or `export-sponsors`) | the daily task |
| `master-career-bank.md` (copy) | job-autopilot (from your résumé folder's master) | the daily task |

- `auto_apply.py import-picks` (also at the start of discover) routes each
  tracker row: an employer posting on a known ATS is screened like any new
  listing (every gate, never auto-approved); an employer site goes to
  `data/off_site.md`; a row with only a LinkedIn / Glassdoor / Jobright link
  goes to `data/manual_picks.md` (those pages are never opened); "applied"
  rows become manual applications; "skipped" rows wait until you set them
  back to "new" (unless job-autopilot itself skipped the job).
- `auto_apply.py log-manual "COMPANY" "TITLE" [--url U] [--date YYYY-MM-DD] [--via V]`
  records a job you applied to yourself (`data/manual_applications.json`):
  it is never auto-applied and counts as applied everywhere.
- If the master copy in `JOBSEARCH_DIR` was edited, it is not overwritten:
  every run warns and writes `MASTER_CONFLICT.md` there until the copies match.

## Optional integrations

- **Workday:** set `ATS_EMAIL` / `ATS_PASSWORD` in `.env`. The runner signs
  in to accounts it knows. **New tenant:** `run --url URL --account-only`
  (an approved job) opens a visible browser, creates the account, confirms
  it by email, signs in, records it in `runs/workday_accounts.json` and
  stops: no form, no submit. A Security Check or CAPTCHA is handed to you
  as in assist mode (it waits `ASSIST_TIMEOUT_MIN`; it never clicks it,
  reloads, retries, or switches between hidden and visible). **A live run
  submits a Workday job only after a `--dry-run` of that job reached Review
  since its account was created**; otherwise it stops with "Workday: dry run
  required" (nothing recorded; the job stays approved). Per-tenant passwords go in
  `WORKDAY_PW_<TENANT>`: the first part of the host
  (`acme.wd5.myworkdayjobs.com` → `WORKDAY_PW_ACME`), or for
  `myworkdaysite.com` links the part after `/recruiting/`
  (`wd3.myworkdaysite.com/recruiting/globex/...` → `WORKDAY_PW_GLOBEX`).
  **Accounts you already have:** after a failed sign-in the runner checks
  Gmail for past mail from `<tenant>@myworkday.com` to decide whether an
  account exists. A code-only inbox (see Gmail below) has no old mail, so it
  will try to create the account instead. Workday refuses ("already
  exists") and the job is blocked, so no second account is made as long as
  `ATS_EMAIL` is the address the old account uses. To avoid that, either
  reset each old account's password to `ATS_PASSWORD` ("Forgot password" on
  that company's Workday site), or set `WORKDAY_PW_<TENANT>=<its password>`.
  `--dry-run` still signs in to an existing Workday account (to reach the
  form) but never creates an account or resets a password, and stops
  before the final Submit.
- **Gmail:** lets the runner read emailed security codes (Greenhouse
  "confirm you're human" codes) and Workday verification links. It only
  searches and reads; nothing is marked read, moved, deleted or sent. It
  never looks in Spam or Trash (where forged "Workday" emails land), so if
  real Workday mail goes to Spam, add a Gmail filter for
  `from:myworkday.com` with "Never send it to Spam". Two ways to connect:
  - **App Password (easiest, 2 minutes).** Turn on 2-Step Verification for
    the Google account, create a password at
    [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords),
    and set `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` in `.env`. Google can't
    limit an App Password to reading, so anyone who gets it has your whole
    mailbox. Safest: create a separate Gmail account for this, forward only
    code emails to it with a filter in your main inbox (for example
    `from:(greenhouse.io OR myworkday.com OR ashbyhq.com) OR subject:("security code" OR "verification code")`),
    and use that account's App Password. The address on your applications
    stays your main one.
  - **OAuth token (read-only, enforced by Google).** Create a Google Cloud
    project, enable the Gmail API, and make an OAuth client of type
    "Desktop app". Then run `python3 deploy/gmail_auth.py CLIENT_ID CLIENT_SECRET`
    on a machine with a browser. It writes `secrets/gmail_token.json`
    (scope `gmail.readonly`). Publish the consent screen ("In production")
    before creating the token: while the app is in Testing, Google expires
    the token after 7 days. Used when `GMAIL_APP_PASSWORD` is empty.
- **Jobright recommendations:** log in at jobright.ai, copy the `SESSION_ID`
  cookie, and save it as one line `SESSION_ID=<value>` in
  `secrets/jobright_session.txt` (`chmod 600`). The fetcher then reads your
  personalised feed and keeps only real employer links. When the session
  expires, the fetch report says so.

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Use the Anthropic API (otherwise the `claude` CLI) |
| `RUNNER_CLAUDE_MODEL` | `claude-opus-5-5` | Model for answers, essays and cover letters |
| `RUNNER_SCREEN_MODEL` | `claude-sonnet-5-5` | Model for eligibility screening (one call per posting) |
| `RUNNER_EFFORT` | `medium` | API effort level |
| `JOB_DAILY_CAP` | `10` | Max submissions per day |
| `RUNNER_MIN_PAY` | `100000` | Skip postings whose stated pay tops out at or below this (not cap_exempt_maybe employers: those are kept, flagged pay_below_min) |
| `RUNNER_ALLOW_UNKNOWN_PAY` | `1` | Apply when no pay is stated |
| `RUNNER_MIN_SCORE` | `40` | Minimum fit score to queue |
| `RUNNER_DISCOVER_MAX` | `60` | Postings screened per pass |
| `MANUAL_ONLY_SCREEN_MAX` | `15` | Manual-only postings fit-scored per pass (listed in `data/manual_only.md`, never applied to) |
| `MAX_POSTING_AGE_DAYS` | `30` | Drop tracker/Jobright postings older than this (undated ones are kept) |
| `MAX_POSTING_AGE_DAYS_BOARDS` | `60` | Same for your own Greenhouse/Ashby/Lever boards |
| `RUNNER_MAX_LOAD_FAILS` | `3` | Runs a posting's page may fail to load before it goes to `data/needs_you.md` |
| `SHORT_LINK_MAX_FAILS` | `3` | Runs a tracker short link may fail to resolve before it goes to `data/needs_you.md` |
| `ASSIST_TIMEOUT_MIN` | `10` | `run --assist`: minutes it waits for you to solve the CAPTCHA and click Submit (confirmation -> submitted "submitted by you (assist)"; timeout or closed window -> stays blocked "assist timed out"; a submit sent but no confirmation -> unverified) |
| `OFF_SITE_SCREEN_MAX` | `10` | Off-site jobs (hosts in `off_site_hosts`) fit-scored per run, read-only |
| `RUNNER_AUTO_APPROVE_DISCOVERED` | `0` | `1` = approve what passes screening automatically (never a job with a gating flag) |
| `SPONSOR_POLICY` | `balanced` | `strict`: skip no-record and `deny` companies; `balanced`: skip `deny`, flag no-record ones `no_h1b_history`; `off`: info only |
| `SPONSOR_STRONG_USCIS` / `SPONSOR_STRONG_LCA` | `5` / `10` | `strong` needs both, in the same latest-2-FY window: this many USCIS initial approvals and tech LCAs |
| `SPONSOR_FUZZY_MIN` | `0.92` | Lowest name-similarity ratio a fuzzy company match accepts |
| `SPONSOR_DECLINE_RATIO` | `0.5` | `h1b_declining` when the last FY's tech LCAs or USCIS initial approvals are below this share of the FY before |
| `RUNNER_HEADLESS` | `1` | `0` shows the browser |
| `GMAIL_ADDRESS` / `GMAIL_APP_PASSWORD` | — | Gmail via App Password (see above) |
| `JOB_PROFILE_DIR` / `JOB_DATA_DIR` | `profile/` / `data/` | Move your profile or state elsewhere |

## Layout

```
job_scout/fetch_jobs.py      listing sources + filters
job_scout/manual_only.py     companies you apply to by hand -> data/manual_only.md
job_scout/company_key.py     one key per company name (+ profile/company_aliases.json)
job_scout/sponsors/          H-1B records -> data/sponsors.json (build_db.py), lookup.py
job_scout/short_links.py     tracker short links -> real job URLs (data/short_links.json)
job_scout/defense.py         defense / clearance jobs skipped -> data/defense.md
job_scout/auto_apply.py      approval queue / apply log CLI
job_scout/runner/discover.py screen new postings -> queue
job_scout/runner/run.py      apply to approved jobs (Greenhouse/Ashby/Lever)
job_scout/runner/workday.py  Workday flow
job_scout/runner/answers_table.py  deterministic profile answers
job_scout/runner/answerer.py screening + grounded model answers, essays, cover letters
job_scout/runner/form.py     generic form reading/filling (extract.js)
profile.example/             template profile (fictional person)
deploy/                      setup, run_once, run_loop, cron, Gmail auth
```

## Limitations

- The runner applies on Greenhouse, Ashby, Lever and Workday only. Custom
  careers sites go to `needs_you.md`.
- Forms change. Expect some `failed` / `blocked` results, and check
  `auto_apply.py status` now and then.
- The filters in `profile.example/search.json` are tuned for early-career
  ML/AI roles in the US. Edit the regexes and `rubric.md` for anything else.

## License

MIT
