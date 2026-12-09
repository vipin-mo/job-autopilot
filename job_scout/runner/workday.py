"""Workday applications: sign in (or create the account) with ATS_EMAIL /
ATS_PASSWORD from .env, confirm a new account through Gmail, then
walk the multi-step flow — upload résumé, answer each step, Next — and submit
once at Review.

The password is only ever passed to page.fill() on Workday's own password
inputs, and only after checking that the page is https on the job's own
Workday account (_require_host: the host, and on shared myworkdaysite.com
hosts also the company in the path); it is not logged, screenshotted (fields are masked), or sent to the
answer model. A visible CAPTCHA, a verification step we can't complete by
email, or a sign-in failure on an existing account -> blocked.

New accounts: `run --url URL --account-only` (visible browser) creates and
verifies one and stops; a CAPTCHA / Security Check is handed to you there.
A live run submits only a job whose dry run reached Review after its account
was created (dry_run_missing -> "Workday: dry run required").
"""
import json
import re
import time

from . import answerer, config, form, gmail
import ats_hosts  # noqa: E402 — on sys.path via config
from apply_tracking import norm_url  # noqa: E402

NO_CREDS = "Workday sign-in needed and ATS_EMAIL/ATS_PASSWORD are not set in .env"
NO_LOGIN = "no live Workday session (RUNNER_NO_PASSWORD on) — do one normal sign-in pass to refresh it"
DRY_NO_ACCOUNT = "dry-run: no account, would create"
# account (ats_hosts.workday_account: host, or host/tenant) -> {"created": date}; no secrets
ACCOUNTS = config.RUNS_DIR / "workday_accounts.json"
A = lambda aid: f'[data-automation-id="{aid}"]'  # noqa: E731
# Gmail's default search already skips Spam and Trash; say so explicitly, since
# a forged "from:acme@myworkday.com" mail lands in Spam.
NOT_SPAM = "-in:spam -in:trash"


class WrongHost(Exception):
    """The page left the job's Workday host: credentials are never typed there."""


def _require_host(page, account):
    """Raise WrongHost unless the page belongs to exactly this Workday account
    (ats_hosts.workday_account): https on the job's own Workday host, and on
    a shared myworkdaysite.com host also the same /recruiting/<company>/.
    Checked right before every email/password fill, because a redirect or a
    reset/verification link could have moved the page."""
    got = ats_hosts.workday_account(page.url)
    if got != account:
        raise WrongHost(f"refused to type Workday credentials: page is on "
                        f"{got or ats_hosts.hostname(page.url) or page.url[:80]!r}, expected {account}")


def _visible(page, sel, timeout=0):
    try:
        if timeout:
            page.locator(sel).first.wait_for(state="visible", timeout=timeout)
        return page.locator(sel).first.is_visible()
    except Exception:
        return False


def _click(page, aid):
    """Workday puts a transparent click_filter div over its buttons."""
    btn = page.locator(A(aid)).first
    overlay = btn.locator("xpath=preceding-sibling::*[@data-automation-id='click_filter'][1]")
    (overlay if overlay.count() else btn).click(timeout=10000)


def _errors(page):
    msgs = page.locator(f'{A("errorMessage")}, {A("errorBanner")}, {A("inputAlert")}').all_inner_texts()
    return [m.strip() for m in msgs if m.strip()]


def _step(page):
    try:
        return page.locator(A("progressBarActiveStep")).first.inner_text().split("\n")[-1].strip()
    except Exception:
        return ""


def steps_not_checked(page, seen):
    """Steps in the progress bar (before Review) that the runner never filled
    and checked; ["(progress bar unreadable)"] if it can't be read (fail closed)."""
    try:
        text = page.locator(A("progressBar")).first.inner_text()
    except Exception:  # noqa: BLE001
        return ["(progress bar unreadable)"]
    strip = lambda ln: re.sub(r"(?i)\b((not )?completed|current)?\s*step \d+ of \d+\b", "", ln).strip()  # noqa: E731
    names = [strip(ln) for ln in text.split("\n") if strip(ln)]
    if not names:
        return ["(progress bar unreadable)"]
    names = [n for n in names if not re.fullmatch(r"review", n, re.I)]
    done = {re.sub(r"\s+", " ", x).strip().lower() for x in seen}
    return [n for n in names if re.sub(r"\s+", " ", n).strip().lower() not in done
            and not re.search(r"autofill with resume|^quick apply", n, re.I)]


def _accounts():
    return json.loads(ACCOUNTS.read_text()) if ACCOUNTS.exists() else {}


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _save_accounts(acc):
    ACCOUNTS.parent.mkdir(parents=True, exist_ok=True)
    ACCOUNTS.write_text(json.dumps(acc, indent=1))


def _remember(account, **extra):
    """First sign-in / creation of an account: {"created": date, "created_at":
    time, …extra}. Later calls keep the first time (extra fields are updated)."""
    acc, now = _accounts(), _now()
    acc.setdefault(account, {"created": now[:10], "created_at": now}).update(extra)
    _save_accounts(acc)


DRY_RUN_REQUIRED = "Workday: dry run required"


def note_dry_run(url, when=None):
    """A --dry-run of this job reached Review on its account: remembered per
    job ("dry_runs": {job URL: time}), so a live run can check for it."""
    acc, account = _accounts(), ats_hosts.workday_account(url)
    if account in acc:
        acc[account].setdefault("dry_runs", {})[norm_url(url)] = when or _now()
        _save_accounts(acc)


def dry_run_missing(url):
    """DRY_RUN_REQUIRED (+ what to do) unless this job had a dry run that
    reached Review after its Workday account was created; else None. A live
    Workday run never goes ahead without one, even when every answer comes
    from the profile. Legacy entries without created_at use the date."""
    e = _accounts().get(ats_hosts.workday_account(url))
    if not e:
        return f"{DRY_RUN_REQUIRED} (no account on file: run --url URL --account-only, then --dry-run)"
    ran = (e.get("dry_runs") or {}).get(norm_url(url))
    since = e.get("created_at") or e.get("created") or ""
    if not ran or ran < since:
        return f"{DRY_RUN_REQUIRED} (none since the account was created on {since[:10]}: run --url URL --dry-run)"
    return None


def no_handoff(page, where, then="", done=None):
    """Default check (normal runs): a CAPTCHA / Security Check -> blocked."""
    kind = form.bot_check(page)
    return f"{kind.lower()} on {where}" if kind else None


AUTH_SEL = ", ".join(A(x) for x in ("SignInWithEmailButton", "email", "signInSubmitButton",
                                     "createAccountSubmitButton"))
READY_SEL = ", ".join([AUTH_SEL] + [A(x) for x in ("autofillWithResume", "applyManually",
                                                   "progressBar", "pageFooterNextButton")])


def _wait_ready(page, timeout=25000):
    try:
        page.locator(READY_SEL).first.wait_for(state="visible", timeout=timeout)
    except Exception:
        pass
    page.wait_for_timeout(1500)


def _had_account(tenant):
    """Past email from this tenant's Workday (e.g. acme@myworkday.com) means
    an account already exists for ATS_EMAIL."""
    try:
        return gmail.count(f"from:{tenant}@myworkday.com {NOT_SPAM}") > 0
    except Exception:  # no token / API error: fall back to trying account creation
        return False


def _signed_in(page):
    """In the application flow with no auth form showing."""
    _wait_ready(page)
    if _visible(page, AUTH_SEL):
        return False
    step = _step(page)
    return bool(step) and not re.search(r"sign in|create account", step, re.I)


def _sign_in(page, email, pw, account):
    if _visible(page, A("signInLink")) and not _visible(page, A("signInSubmitButton")):
        _click(page, "signInLink")
        page.wait_for_timeout(1500)
    _require_host(page, account)
    page.locator(A("email")).fill(email)
    page.locator(A("password")).fill(pw)
    _click(page, "signInSubmitButton")
    page.wait_for_timeout(6000)
    return _signed_in(page)


def _fill_create(page, email, pw, account):
    if not _visible(page, A("createAccountSubmitButton")):
        _click(page, "createAccountLink")
        page.wait_for_timeout(1500)
    _require_host(page, account)
    page.locator(A("email")).fill(email)
    page.locator(A("password")).fill(pw)
    page.locator(A("verifyPassword")).fill(pw)
    box = page.locator(A("createAccountCheckbox"))
    if box.count() and not box.is_checked():
        box.check(force=True)  # the account T&C consent (standing_answers.agree_to_consents in profile.json)


def _create(page, email, pw, account):
    _fill_create(page, email, pw, account)
    _click(page, "createAccountSubmitButton")
    page.wait_for_timeout(7000)


HISTORY_SECTIONS = ("Work-Experience-section", "Education-section")


def _panels(page, section):
    sec = page.locator(f'[aria-labelledby="{section}"]')
    return sec, sec.locator("[role=group][aria-labelledby$='-panel']")


def _resize(page, section, n):
    """Delete extra panels / add missing ones until the section has exactly n."""
    sec, panels = _panels(page, section)
    if not sec.count():
        return False
    for _ in range(15):
        have = panels.count()
        if have == n:
            return True
        if have > n:
            delete = panels.nth(have - 1).get_by_role("button", name="Delete", exact=True)
            if not delete.count():  # some tenants pin the first panel: that's the floor
                return n == 0
            delete.click(timeout=4000)
        else:
            _close_popups(page)
            sec.locator(A("add-button")).last.click(timeout=4000)
        page.wait_for_timeout(1200)
    return panels.count() == n


def _by_suffix(panel, suffix):
    return panel.locator(f'[id$="--{suffix}"]').first


def _type_date(page, el, digits):
    """Workday month/year sections auto-advance: type MMYYYY (or YYYY) into the
    first section in one go, as a person would."""
    el.evaluate("e => e.focus()")
    page.keyboard.press("Control+a")
    page.keyboard.press("Delete")
    page.keyboard.type(digits, delay=110)
    el.evaluate("e => e.blur()")
    page.wait_for_timeout(300)


def _set_text(panel, suffix, value):
    el = _by_suffix(panel, suffix)
    if el.count() and value is not None:
        el.fill(str(value))
        return True
    return False


_REQUIRED_JS = """e => {
    const ar = e.getAttribute('aria-required');
    if (ar === 'true' || e.required) return true;
    if (ar === 'false') return false;
    const box = e.closest("[data-automation-id^='formField']");
    const lab = (box && box.querySelector('label')) ||
                (e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]'));
    if (!lab) return null;
    return /\\*/.test(lab.textContent) || !!lab.querySelector('abbr[title="required" i]');
}"""


def field_required(el):
    """True / False for a Workday input, or None when the page doesn't say."""
    return el.evaluate(_REQUIRED_JS)


def _wrong_fields(box, wanted):
    """Selected field-of-study items that aren't one of the wanted names (any case)."""
    want = {w.strip().lower() for w in wanted}
    got = [t.strip().split("\n")[0].strip() for t in box.locator("[data-automation-id='selectedItem']").all_inner_texts()]
    return [g for g in got if g.lower() not in want]


def _fields_of_study_problems(panels, entries):
    """After every education panel is filled: each panel's field of study holds
    only that entry's own names (seen: the bachelor's pick added to the master's)."""
    out = []
    for i, e in enumerate(entries):
        try:
            fos = _by_suffix(panels.nth(i), "fieldOfStudy")
            if not (fos.count() and e.get("field")):
                continue
            box = fos.locator("xpath=ancestor::*[starts-with(@data-automation-id,'formField')][1]")
            wrong = _wrong_fields(box, [e["field"], *e.get("fieldOptions", [])])
        except Exception as ex:  # noqa: BLE001 — can't check it: fail closed
            wrong = [f"(unreadable: {type(ex).__name__})"]
        if wrong:
            out.append(f"Education-section #{i + 1}: fieldOfStudy holds {wrong}, not this degree's")
    return out


def _fill_gpa(panel, e):
    """GPA goes only into a REQUIRED field, only on a 4-point scale (Workday's
    GPA box has no scale; never converted): the degree's gpa if its scale is
    4.0, else its gpa_4 (an official 4.0-scale GPA you entered), else a
    problem. Optional or unclear -> left blank.
    Returns a problem string, or None."""
    el = _by_suffix(panel, "gradeAverage")
    if not el.count():
        return None
    req = field_required(el)
    if not req:
        el.fill("")
        return "GPA field: required status unclear" if req is None else None
    if not e.get("gpa"):
        return "GPA field: required, but profile.json has no gpa for this degree"
    scale = str(e.get("gpa_scale") or "4.0")
    if float(scale) != 4.0:
        if e.get("gpa_4"):   # your official 4.0-scale GPA (e.g. a credential evaluation), typed as given
            el.fill(str(e["gpa_4"]))
            return None
        return (f"GPA field: required, but this degree's GPA is on a {scale}-point scale (never converted; "
                "add gpa_4 to the entry if you have an official 4.0-scale GPA)")
    el.fill(str(e["gpa"]))
    return None


SEEN = []  # option lists seen on misses, dumped with the history problems


def _visible_options(page):
    try:
        return [t.strip() for t in page.locator(
            "[data-automation-id='promptOption']:visible, [role=listbox] [role=option]:visible").all_inner_texts()][:40]
    except Exception:  # noqa: BLE001
        return []


def _close_popups(page):
    """Multiselect prompts stay open after a pick and cover the next panel's
    buttons (seen as click timeouts on several tenants): Escape and click neutral page space."""
    for _ in range(2):
        page.keyboard.press("Escape")
        page.wait_for_timeout(150)
    try:
        page.locator("h2, h3").first.click(timeout=1500, position={"x": 2, "y": 2})
    except Exception:  # noqa: BLE001
        pass
    page.wait_for_timeout(300)


def _pick(page, button, rx):
    """Workday listbox button: open, choose the first option matching rx.
    rx may be a list: tried in order (most specific first), so "master" can
    never land on "Master of Education" when "Master of Science" exists."""
    _close_popups(page)
    button.click(timeout=4000)
    page.wait_for_timeout(700)
    for one in ([rx] if isinstance(rx, str) else rx):
        opt = page.locator("[role=listbox] [role=option]:visible").filter(has_text=re.compile(one, re.I))
        if opt.count():
            opt.first.click(timeout=4000)
            page.wait_for_timeout(400)
            return True
    SEEN.append({"listbox": _visible_options(page)})
    page.keyboard.press("Escape")
    return False


def _norm(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def _set_school(page, panel, e):
    """School is plain text on some tenants and a search prompt on others
    (some tenants). Prompt: exact (punctuation-insensitive) match against
    the profile's school name or its schoolOptions — never a nearest guess."""
    el = _by_suffix(panel, "schoolName")
    if not el.count():
        el = _by_suffix(panel, "school")  # prompt tenants: education-N--school
    if not el.count():
        return False
    box = el.locator("xpath=ancestor::*[starts-with(@data-automation-id,'formField')][1]")
    is_prompt = box.locator("[data-automation-id='multiselectInputContainer'], [data-automation-id='promptIcon']").count() > 0
    if not is_prompt:
        el.fill(e["school"])
        page.keyboard.press("Escape")  # close any suggestion list so it can't cover Degree
        el.evaluate("e => e.blur()")
        page.wait_for_timeout(300)
        return True
    if box.locator("[data-automation-id='selectedItem']").count():
        cur = _norm(box.locator("[data-automation-id='selectedItem']").first.inner_text())
        if cur in {_norm(n) for n in [e["school"], *e.get("schoolOptions", [])]}:
            return True
        for x in box.locator("[data-automation-id='DELETE_charm']").all():
            x.click()
    for name in [e["school"], *e.get("schoolOptions", [])]:
        el.click()
        el.fill(name)
        page.keyboard.press("Enter")
        want = _norm(name)
        hits = page.locator("[data-automation-id='promptOption']:visible, [role=option]:visible")
        for _ in range(8):  # search results can take a few seconds
            page.wait_for_timeout(700)
            if hits.count():
                break
        page.wait_for_timeout(500)
        for i in range(hits.count()):
            # an option can carry extra lines (location, a checkbox label): any line matching counts
            if want in {_norm(line) for line in hits.nth(i).inner_text().splitlines()} | {_norm(hits.nth(i).inner_text())}:
                hits.nth(i).click()
                page.wait_for_timeout(600)
                return True
        SEEN.append({"school_search": name, "options": _visible_options(page)})
        page.keyboard.press("Escape")
        el.fill("")
    return False


def _fill_job(page, panel, j):
    bad = []
    for suffix, key in (("jobTitle", "title"), ("companyName", "company"), ("location", "location"),
                        ("roleDescription", "description")):
        if not _set_text(panel, suffix, j.get(key)) and suffix in ("jobTitle", "companyName"):
            bad.append(suffix)
    cur = _by_suffix(panel, "currentlyWorkHere")
    if cur.count() and cur.is_checked() != bool(j.get("current")):
        cur.evaluate("e => (e.labels && e.labels[0] || e).click()")
        page.wait_for_timeout(500)
    for part, key in (("startDate", "start"), ("endDate", "end")):
        el = _by_suffix(panel, f"{part}-dateSectionMonth-input")
        if part == "endDate" and j.get("current"):
            continue
        if el.count() and j.get(key):
            mm, yyyy = j[key].split("/")
            yr = _by_suffix(panel, f"{part}-dateSectionYear-input")
            for _ in range(2):
                _type_date(page, el, f"{int(mm):02d}{yyyy}")
                if el.input_value().lstrip("0") == mm.lstrip("0") and yr.input_value() == yyyy:
                    break
            else:
                bad.append(f"{part} (got {el.input_value()}/{yr.input_value()}, want {j[key]})")
        elif el.count():
            bad.append(part)
    return bad


def _fill_school(page, panel, e):
    bad = []
    if not _set_school(page, panel, e):
        bad.append(f"schoolName (no option named {e['school']!r}; add schoolOptions in profile.json)")
    deg = _by_suffix(panel, "degree")
    if deg.count() and not _pick(page, deg, e.get("degreeRx") or re.escape(e["degree"])):
        bad.append("degree (no acceptable option; see degreeRx in profile.json)")
    fos = _by_suffix(panel, "fieldOfStudy")
    if fos.count() and e.get("field"):
        box = fos.locator("xpath=ancestor::*[starts-with(@data-automation-id,'formField')][1]")
        wanted = [e["field"], *e.get("fieldOptions", [])]
        # a choice that isn't one of yours (e.g. left in the saved draft) is removed, never kept
        for _ in range(3):
            if not _wrong_fields(box, wanted):
                break
            charm = box.locator("[data-automation-id='selectedItem'] [data-automation-id='DELETE_charm']")
            if not charm.count():
                break
            charm.first.click()
            page.wait_for_timeout(600)
        # tenants name majors differently: try the profile's field, then its listed
        # alternatives (fieldOptions), exact match only — never a nearest guess
        for name in wanted:
            if box.locator("[data-automation-id='selectedItem']").count():
                break
            fos.click()
            fos.fill(name)
            page.keyboard.press("Enter")
            page.wait_for_timeout(1500)
            hit = page.locator("[data-automation-id='promptOption']:visible, [role=option]:visible").filter(
                has_text=re.compile(rf"^\s*{re.escape(name)}\s*$", re.I))
            if hit.count():
                # the same name can be listed more than once (one in lower case that doesn't
                # select): exact-case entries first, then the rest, until one sticks
                texts = [t.strip() for t in hit.all_inner_texts()]
                order = sorted(range(len(texts)), key=lambda i: texts[i] != name)[:6]
                for i in order:
                    try:
                        hit.nth(i).click(timeout=3000)
                    except Exception:  # noqa: BLE001 — a duplicate hidden by the last click
                        continue
                    page.wait_for_timeout(800)
                    if box.locator("[data-automation-id='selectedItem']").count():
                        break
            else:
                SEEN.append({"field_search": name, "options": _visible_options(page)})
                page.keyboard.press("Escape")
                fos.fill("")
        if not box.locator("[data-automation-id='selectedItem']").count():   # what the prompt shows now
            SEEN.append({"field_unselected": e["field"], "options": _visible_options(page),
                         "box": re.sub(r"\s+", " ", box.inner_text())[:600]})
        _close_popups(page)
        if not box.locator("[data-automation-id='selectedItem']").count():
            bad.append(f"fieldOfStudy (no option named {e['field']!r}; add fieldOptions in profile.json)")
        elif _wrong_fields(box, wanted):
            bad.append(f"fieldOfStudy holds {_wrong_fields(box, wanted)} (not one of yours, could not remove it)")
    gpa_problem = _fill_gpa(panel, e)
    if gpa_problem:
        bad.append(gpa_problem)
    for suffix, key in (("firstYearAttended", "start"), ("lastYearAttended", "end")):
        el = _by_suffix(panel, f"{suffix}-dateSectionYear-input")
        if el.count() and e.get(key):
            want = e[key].split("/")[-1]
            _type_date(page, el, want)
            if el.input_value() != want:
                _type_date(page, el, want)
            if el.input_value() != want:
                bad.append(f"{suffix} (got {el.input_value()!r}, want {want})")
    return bad


def fill_history(page, dump):
    """My Experience: make Work Experience / Education match profile.json's
    employment / educationEntries exactly — delete whatever the résumé parser injected (it turns
    projects into fake jobs), add the real entries, fill each panel by its field
    ids. Never goes to the model: per-field model answers can't tell panels apart
    (they once wrote one employer into all six job panels). Returns problems."""
    from .answers_table import EDUCATION, EMPLOYMENT
    problems = []
    SEEN.clear()
    for section, entries, filler in (("Work-Experience-section", EMPLOYMENT, _fill_job),
                                     ("Education-section", EDUCATION, _fill_school)):
        if not page.locator(f'[aria-labelledby="{section}"]').count():
            continue
        # start from empty panels: clearing résumé-parsed values in place is unreliable
        # (a parsed month "4" survived and became 04/2026)
        _close_popups(page)
        try:
            sized = _resize(page, section, 0) and _resize(page, section, len(entries))
        except Exception as ex:  # noqa: BLE001
            sized = False
            SEEN.append({"error": str(ex)[:400]})
        if not sized:
            problems.append(f"{section}: could not set {len(entries)} panels")
            continue
        _, panels = _panels(page, section)
        for i, entry in enumerate(entries):
            try:
                bad = filler(page, panels.nth(i), entry)
            except Exception as ex:  # noqa: BLE001
                bad = [type(ex).__name__]
                SEEN.append({"error": str(ex)[:400]})
            if bad:
                problems.append(f"{section} #{i + 1}: {', '.join(bad)}")
                try:  # field ids + labels of the failing panel, to fix selectors from the dump
                    SEEN.append({"panel": f"{section} #{i + 1}", "fields": panels.nth(i).evaluate(
                        """p => [...p.querySelectorAll('input,button,textarea,[data-automation-id]')].slice(0, 60)
                            .map(e => [e.tagName, e.id, e.getAttribute('data-automation-id'),
                                       (e.getAttribute('aria-label') || e.innerText || '').slice(0, 60)].join(' | '))""")})
                except Exception:  # noqa: BLE001
                    pass
        if section == "Education-section":   # a later panel's pick can land in an earlier one: re-check all
            problems += _fields_of_study_problems(panels, entries)
    dump("history", {"employment": len(EMPLOYMENT), "education": len(EDUCATION), "problems": problems,
                    "seen_options": SEEN})
    return problems


def in_history_sections(page, fields):
    """Ids of extracted fields that live inside the history sections (handled by
    fill_history, so they must not be re-answered by the table/model)."""
    ids = [f["id"] for f in fields]
    return set(page.evaluate(
        """([ids, secs]) => ids.filter(id => { const e = document.querySelector(`[data-jr-id="${id}"]`);
             return e && secs.some(s => e.closest(`[aria-labelledby="${s}"]`)); })""",
        [ids, list(HISTORY_SECTIONS)]))


# The labels of fields inside a work / education panel: a backstop for fields
# in_history_sections misses (seen: a panel's GPA box outside its section).
HISTORY_LABEL_RX = re.compile(r"^\s*(job title|company|location|work experience|i currently work here|from\b|to\b|"
                              r"role description|school or university|degree|field of study|overall result|gpa\b)",
                              re.I)


def not_history(page, fields):
    """On the My Experience step: the fields the table / model may answer, i.e.
    all but those of the history panels (fill_history types those from
    profile.json; answering them again overwrote one panel with another's)."""
    skip = in_history_sections(page, fields)
    return [f for f in fields if f["id"] not in skip and not HISTORY_LABEL_RX.match(f.get("label") or "")]


def _reset_password(page, host, tenant, account, email, pw, back_to_form, shot):
    """Forgot-password -> Gmail reset link -> set password to ATS_PASSWORD ->
    sign in. Returns None on success, else a reason string. Opt-in (the caller
    checks RUNNER_AUTO_RESET_PASSWORD); this actually changes the account password."""
    if not _visible(page, A("forgotPasswordLink")):
        back_to_form()
        if _visible(page, A("SignInWithEmailButton")):
            _click(page, "SignInWithEmailButton")
            page.wait_for_timeout(1500)
    if not _visible(page, A("forgotPasswordLink")):
        return f"auto-reset: no 'Forgot password' link on {tenant}"
    since = time.time()
    _click(page, "forgotPasswordLink")
    page.wait_for_timeout(2000)
    if _visible(page, A("email")):
        _require_host(page, account)
        page.locator(A("email")).fill(email)
    for aid in ("resetPasswordSubmitButton", "submitButton", "forgotPasswordSubmitButton"):
        if _visible(page, A(aid)):
            _click(page, aid)
            break
    else:
        page.keyboard.press("Enter")
    page.wait_for_timeout(4000)
    if form.captcha_visible(page):
        return "captcha on Workday password-reset request"
    try:
        msg = gmail.wait_for_message(
            f"from:{tenant}@myworkday.com (reset OR password) {NOT_SPAM}", since, timeout=300)
    except FileNotFoundError as e:
        return f"auto-reset needs Gmail: {e}"
    link = gmail.find_link(msg, host, r"reset|password|token|forgot", fallback=False)
    if not link:
        return "auto-reset: " + gmail.no_link_reason(msg, host, "password-reset")
    page.goto(link, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    shot("reset-1-page")
    if not _visible(page, A("password")):
        return "auto-reset: reset page has no password field (expired link?)"
    _require_host(page, account)
    page.locator(A("password")).fill(pw)
    if _visible(page, A("verifyPassword")):
        page.locator(A("verifyPassword")).fill(pw)
    for aid in ("submitButton", "changePasswordSubmitButton", "resetPasswordSubmitButton", "signInSubmitButton"):
        if _visible(page, A(aid)):
            _click(page, aid)
            break
    page.wait_for_timeout(5000)
    errs = " ".join(_errors(page))
    if errs:
        shot("reset-2-error")
        return f"auto-reset failed setting new password: {errs[:150]}"
    # back to the job and sign in with the new password
    back_to_form()
    if _visible(page, A("SignInWithEmailButton")):
        _click(page, "SignInWithEmailButton")
        page.wait_for_timeout(1500)
    if _signed_in(page) or _sign_in(page, email, pw, account):
        print(f"  auto-reset: {tenant} password reset to ATS_PASSWORD and signed in")
        return None
    shot("reset-3-signin")
    return f"auto-reset: password changed but sign-in still failed ({' '.join(_errors(page))[:120]})"


def authenticate(page, url, back_to_form, shot=lambda tag: None, dry=False):
    """Sign in for the Workday job at `url`. Returns None when signed in, else
    a reason string (-> blocked). shot(tag) screenshots each stage (password
    inputs render masked). dry=True (--dry-run) still signs in to an existing
    account, the only way to reach the form, but never creates an account or
    resets a password."""
    host, tenant = ats_hosts.hostname(url), ats_hosts.workday_tenant(url)
    if not tenant:
        return f"can't tell the Workday company from this link: {url[:120]}"
    try:
        return _authenticate(page, host, tenant, ats_hosts.workday_account(url), back_to_form, shot, dry)
    except WrongHost as e:
        return str(e)


def _authenticate(page, host, tenant, account, back_to_form, shot, dry=False):
    email, pw = config.get("ATS_EMAIL"), config.workday_password(tenant)
    pw_key = config.workday_pw_key(tenant)
    per_tenant = bool(config.get(pw_key))
    if _signed_in(page):
        return None
    # No-password mode (used when iterating on the flow): never type the
    # password or create an account — only a session restored from an earlier
    # real sign-in counts. If that session is gone, stop and ask for one pass.
    if config.get("RUNNER_NO_PASSWORD") == "1":
        return NO_LOGIN
    if not (email and pw):
        return NO_CREDS
    # A dry run signs in only to an account we know exists (created by the
    # runner, a per-tenant password, or past emails from this tenant): an
    # attempt on a missing account is a real failed sign-in on the employer's
    # site, and repeated ones can lock the email out.
    if dry and not (account in _accounts() or per_tenant or _had_account(tenant)):
        return DRY_NO_ACCOUNT
    if _visible(page, A("SignInWithEmailButton")):
        _click(page, "SignInWithEmailButton")
        page.wait_for_timeout(2000)
    if form.captcha_visible(page):
        return "captcha on Workday sign-in"
    if _sign_in(page, email, pw, account):
        _remember(account)
        return None
    shot("auth-1-signin")
    err = " ".join(_errors(page))[:200]
    if account in _accounts():
        return f"Workday sign-in failed on an account the runner set up: {err}"
    # Sign-in failed on an existing account (we have past emails or a per-tenant
    # password that didn't work). With auto-reset enabled, reset the password to
    # ATS_PASSWORD via "Forgot password" + the Gmail reset link; else report.
    existing = per_tenant or _had_account(tenant)
    if existing and config.get("RUNNER_AUTO_RESET_PASSWORD") == "1" :
        if dry:
            return f"dry-run: would reset the {tenant} Workday password to ATS_PASSWORD (not done in a dry run)"
        rr = _reset_password(page, host, tenant, account, email, pw, back_to_form, shot)
        if rr is None:
            _remember(account)
            return None
        return rr
    if per_tenant:
        return (f"sign-in failed for existing {tenant} account with {pw_key} "
                f"— wrong password or account locked; fix it and unblock. ({err[:80]})")
    if existing:
        return (f"existing {tenant} Workday account (past emails found) — set "
                f"{pw_key} in .env, reset it to ATS_PASSWORD, or enable "
                f"RUNNER_AUTO_RESET_PASSWORD. ({err[:80]})")

    if dry:  # (not reached: a dry run with no known account stops before signing in)
        return f"dry-run: would create a {tenant} Workday account for ATS_EMAIL (not done in a dry run)"
    since = time.time()
    _create(page, email, pw, account)
    return _finish_create(page, host, account, email, pw, back_to_form, shot, since, no_handoff)


def _finish_create(page, host, account, email, pw, back_to_form, shot, since, check, **how):
    """After Create Account was clicked: errors, sign in, or confirm the
    account through the emailed link and then sign in. None once signed in
    (the account is recorded), else why not. check(page, where): the
    CAPTCHA / Security Check gate (blocked, or handed to you)."""
    shot("auth-2-created")
    why = check(page, "Workday account creation")
    if why:
        return why
    errs = " ".join(_errors(page))
    if re.search(r"already|exists|in use", errs, re.I):
        return ("a Workday account already exists for this email with a different password "
                "(sign in once by hand, or reset it to ATS_PASSWORD): " + errs[:150])
    if errs:
        return f"Workday account creation failed: {errs[:200]}"
    if _signed_in(page):
        _remember(account, **how)
        return None

    # Some tenants just need a sign-in after creating; others email a link first.
    why = back_to_form()
    if why and why != "closed":
        return why
    if _visible(page, A("SignInWithEmailButton")):
        _click(page, "SignInWithEmailButton")
        page.wait_for_timeout(2000)
    if _visible(page, A("email")) and _sign_in(page, email, pw, account):
        _remember(account, **how)
        return None
    shot("auth-3-signin-after-create")
    try:
        msg = gmail.wait_for_message(f"from:(myworkday.com OR workday.com OR myworkdayjobs.com) {NOT_SPAM}", since)
    except FileNotFoundError as e:
        return f"account may need email verification: {e}"
    link = gmail.find_link(msg, host) if msg else None
    if not link:
        return ("Workday account not usable yet: sign-in after creating it failed "
                f"({' '.join(_errors(page))[:150]}) and " + gmail.no_link_reason(msg, host, "verification"))
    page.goto(link, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    shot("auth-4-verified")
    why = check(page, "the Workday verification page") or back_to_form()
    if why and why != "closed":
        return why
    if _visible(page, A("SignInWithEmailButton")):
        _click(page, "SignInWithEmailButton")
        page.wait_for_timeout(2000)
    if not _signed_in(page) and not _sign_in(page, email, pw, account):
        shot("auth-5-signin-after-verify")
        return f"sign-in after verification failed: {' '.join(_errors(page))[:200]}"
    _remember(account, verified=_now(), **how)
    return None


def account_only(page, url, check, shot=lambda tag: None):
    """run --url URL --account-only: open the job, create the Workday account
    for ATS_EMAIL, confirm it by email, sign in, record it in
    workday_accounts.json, and stop. No application form is filled and
    nothing is submitted. check(page, where, then, done) is the hand-off for
    a CAPTCHA / Security Check (run.handoff_check: you clear it; nothing is
    clicked, reloaded or retried for you). Returns (ok, message)."""
    if ats_hosts.ats_for(url) != "workday":
        return False, f"not a Workday job link: {ats_hosts.hostname(url)}"
    host, tenant, account = ats_hosts.hostname(url), ats_hosts.workday_tenant(url), ats_hosts.workday_account(url)
    if not (tenant and account):
        return False, f"can't tell the Workday company from this link: {url[:120]}"
    known = _accounts().get(account)
    if known:
        return True, f"{account} is already on file (since {known.get('created')}); nothing done"
    email, pw = config.get("ATS_EMAIL"), config.workday_password(tenant)
    if not (email and pw):
        return False, NO_CREDS
    if config.get(config.workday_pw_key(tenant)) or _had_account(tenant):
        return False, (f"{tenant} already has a Workday account for ATS_EMAIL (past emails or a per-tenant "
                       "password): not creating another; a --dry-run signs in to it and records it")
    back = lambda: open_apply(page, url, check=check)  # noqa: E731
    try:
        why = back()
        if why:
            return False, "posting closed" if why == "closed" else why
        if _signed_in(page):
            _remember(account, how="account-only (already signed in)")
            return True, f"already signed in on {account}; recorded it"
        if _visible(page, A("SignInWithEmailButton")):
            _click(page, "SignInWithEmailButton")
            page.wait_for_timeout(2000)
        since = time.time()
        _fill_create(page, email, pw, account)
        shot("account-1-filled")
        if form.bot_check(page):   # in the form: you clear it and click Create Account yourself
            why = check(page, "the create-account form", then=", then click Create Account yourself",
                        done=lambda: not _visible(page, A("createAccountSubmitButton")))
            if why:
                return False, why
        else:
            _click(page, "createAccountSubmitButton")
        page.wait_for_timeout(7000)
        why = _finish_create(page, host, account, email, pw, back, shot, since, check, how="account-only")
    except WrongHost as e:
        return False, str(e)
    if why:
        return False, why
    shot("account-2-done")
    how = ("confirmed through the emailed link" if _accounts().get(account, {}).get("verified")
           else "Workday signed it in right away, no email confirmation asked")
    return True, f"created the {tenant} Workday account ({account}; {how}); signed in, nothing filled or submitted"


def open_apply(page, url, check=None):
    """Job page -> Apply -> 'Autofill with Resume' (falls back to manual).
    None, "closed", or check()'s reason (a CAPTCHA / Security Check that
    wasn't cleared) when check is given."""
    page.goto(url.split("?")[0], wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    why = check and check(page, "the job page")
    if why:
        return why
    if _visible(page, A("legalNoticeDeclineButton")):
        page.locator(A("legalNoticeDeclineButton")).click()  # decline non-essential cookies
    if _visible(page, A("invalid-content")):
        return "closed"
    # "Apply" on a fresh posting, "Continue Application" when a draft exists
    # (already signed in). Either resumes the flow.
    start = "adventureButton" if _visible(page, A("adventureButton"), timeout=8000) else (
        "continueButton" if _visible(page, A("continueButton")) else None)
    if not start:
        return "closed"
    page.locator(A(start)).first.click()
    _wait_ready(page)
    for choice in ("autofillWithResume", "applyManually"):
        if _visible(page, A(choice)):
            page.locator(A(choice)).first.click()
            _wait_ready(page)
            break
    return None


def apply(page, job, dry, record, shot, inflight, dump=lambda tag, data: None, recheck=lambda: None,
          cap_check=lambda: None):
    """recheck(): run.skip_before_form, the manual-only / defense / sponsor
    checks redone right before the form opens; a non-None result (the job
    was skipped and why recorded) is returned as is."""
    host = ats_hosts.hostname(job["url"])
    if ats_hosts.ats_for(job["url"]) != "workday":
        return record(job["url"], "blocked", f"not a Workday host: {host}", dry)
    if not dry:
        need = dry_run_missing(job["url"])
        if need:   # not recorded: the job stays approved, so the dry run can still pick it up
            print(f"  blocked: {need} (not recorded; stays approved)")
            return "dry-run-required"
    skipped = recheck()
    if skipped:
        return skipped
    if open_apply(page, job["url"]) == "closed":
        return record(job["url"], "blocked", "posting closed", dry)
    why = authenticate(page, job["url"], lambda: open_apply(page, job["url"]), shot, dry=dry)
    if why in (NO_CREDS, NO_LOGIN):  # not the job's fault: leave it approved
        print(f"  left pending: {why}")
        return "needs-creds"
    if why:
        shot("auth")
        return record(job["url"], "blocked", why, dry)

    posting = job.get("posting_text", "")
    seen_steps, uploaded = [], False
    for _ in range(12):
        page.wait_for_timeout(3000)
        if _visible(page, "text=Something went wrong"):
            page.reload(wait_until="domcontentloaded")
            page.wait_for_timeout(6000)
            if _visible(page, "text=Something went wrong"):
                shot("wd-error")
                return record(job["url"], "failed", f"Workday error page at step {_step(page)!r}", dry)
        if form.captcha_visible(page):
            return record(job["url"], "blocked", "captcha in Workday flow", dry)
        # résumé-source choice screen (appears first, and again when resuming a
        # draft): take the manual form so we control every field.
        if _visible(page, A("applyManually")) or _visible(page, A("autofillWithResume")):
            choice = "applyManually" if _visible(page, A("applyManually")) else "autofillWithResume"
            page.locator(A(choice)).first.click()
            _wait_ready(page)
            continue

        step = _step(page)
        seen_steps.append(step)
        if seen_steps.count(step) > 2:
            shot("stuck")
            return record(job["url"], "failed", f"stuck on step {step!r}: {' | '.join(_errors(page))[:300]}", dry)

        if re.search(r"review", step, re.I):
            break
        if not uploaded:
            attached = page.locator(A("file-upload-successful")).count()
            if attached == 0 and page.locator(A("file-upload-input-ref")).count():
                # TODO(Prompt 6): when this uploads a per-job tailored résumé, first call
                # banned_claims.resume_or_base(tailored_text, tailored_pdf, base_pdf) and upload
                # what it returns (the base résumé if any tailored line repeats a banned claim).
                page.locator(A("file-upload-input-ref")).first.set_input_files(
                    job.get("resume_file") or str(config.RESUME))
                page.wait_for_timeout(8000)  # Workday parses the résumé into later steps
                uploaded = True
            elif attached > 0:  # resumed draft: keep one résumé, delete duplicates
                while page.locator(A("delete-file")).count() > 1:
                    page.locator(A("delete-file")).last.click()
                    page.wait_for_timeout(1500)
                uploaded = True

        history = bool(re.search(r"experience", step, re.I))
        if history:
            problems = fill_history(page, dump)
            if problems:
                shot(f"history-{len(seen_steps)}")
                return record(job["url"], "blocked", f"work/education entries ({step}): " + "; ".join(problems), dry)

        fields = [f for f in form.read_fields(page) if f["kind"] != "file"]
        if history:
            fields = not_history(page, fields)
        bot_q = [f["label"] for f in fields if form.BOT_CHECK_RX.search(f["label"])]
        if bot_q:
            return record(job["url"], "blocked", f"bot/human check, apply by hand: {bot_q[0][:150]}", dry)
        if fields:
            def ask(fs, history=history):
                if history:   # every pass, not just the first: later re-reads see the panels as "new"
                    fs = not_history(page, fs)
                if not fs:
                    return {}, []
                return answerer.answer(fs, posting, job["company"], job["title"],
                                       resume_text=job.get("resume_text"), job=job)
            answers, needs = ask(fields)
            passes = [{"fields": fields, "answers": answers, "needs": needs}]
            if needs:
                dump(f"step{len(seen_steps)}-{re.sub(r'[^a-z0-9]+', '-', step.lower())}",
                     {"step": step, "fields": fields, "answers": answers, "needs": needs})
                shot(f"needs-{len(seen_steps)}")
                unrev = [n["question"][:120] for n in needs if n.get("unreviewed")]
                note = (f"unreviewed answer ({step}): " + "; ".join(unrev[:8]) if unrev else
                        f"needs you ({step}): " + "; ".join(n["question"][:120] for n in needs[:5]))
                return record(job["url"], "blocked", note, dry)
            unfilled = form.fill_all(page, fields, answers)
            unfilled += form.fill_new_fields(page, fields, ask, passes)
            dump(f"step{len(seen_steps)}-{re.sub(r'[^a-z0-9]+', '-', step.lower())}",
                 {"step": step, "fields": fields, "answers": answers, "needs": needs, "passes": passes})
            later = [n for ps in passes[1:] for n in ps["needs"]]
            if later:
                shot(f"needs-{len(seen_steps)}")
                return record(job["url"], "blocked", f"needs you ({step}): "
                              + "; ".join(n["question"][:120] for n in later[:5]), dry)
            if unfilled:
                shot(f"unfilled-{len(seen_steps)}")
                return record(job["url"], "failed", f"could not fill ({step}): " + "; ".join(unfilled), dry)
        missing = form.unanswered_required(page)   # final check on this step, whatever extract.js read
        if missing:
            shot(f"required-{len(seen_steps)}")
            return record(job["url"], "blocked", f"required field unanswered ({step}): "
                          + "; ".join(m[:120] for m in missing), dry)
        now = _step(page)
        if now and now != step:   # Workday moved on by itself: the step we filled is not the one Next would leave
            shot(f"moved-{len(seen_steps)}")
            return record(job["url"], "failed", f"the page left {step!r} by itself while it was being filled "
                          f"(now {now!r}); not continuing", dry)
        if not _visible(page, A("pageFooterNextButton"), timeout=8000):
            shot(f"no-next-{len(seen_steps)}")
            return record(job["url"], "failed", f"no Next/Save button on step {step!r}", dry)
        _click(page, "pageFooterNextButton")
    else:
        return record(job["url"], "failed", f"never reached Review (steps: {seen_steps})", dry)

    before = shot("review")
    unchecked = steps_not_checked(page, seen_steps)
    if unchecked:   # e.g. a step Workday skipped: its saved-draft answers were never read or checked
        return record(job["url"], "failed", "reached Review without checking step(s): " + "; ".join(unchecked), dry)
    if dry:
        note_dry_run(job["url"])
        print(f"  [dry-run] reached Review after {len(seen_steps)} step(s); screenshot {before}")
        return "dry-run"
    capped = cap_check()   # the company cap, re-checked right before the click
    if capped:
        return capped
    inflight(True)
    _click(page, "pageFooterNextButton")  # "Submit" on the Review step
    page.wait_for_timeout(8000)
    if form.confirmed(page) or re.search(r"application submitted|congratulations", form.page_text(page), re.I):
        after = shot("confirmation")
        return _after_submit(record, inflight, job["url"], "submitted",
                             f"Workday confirmation seen; screenshot {after}", dry)
    after = shot("after-submit")
    errs = _errors(page)
    if errs and _visible(page, A("pageFooterNextButton")):
        return _after_submit(record, inflight, job["url"], "failed",
                             "Workday rejected submit: " + " | ".join(errs)[:400], dry)
    return _after_submit(record, inflight, job["url"], "unverified",
                         f"no confirmation seen; screenshot {after}", dry)


def _after_submit(record, inflight, url, status, note, dry):
    """Record first, then clear the in-flight marker (see run.after_submit)."""
    out = record(url, status, note, dry)
    inflight(False)
    return out
