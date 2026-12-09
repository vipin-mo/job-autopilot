"""Deterministic answers for standard application fields.

The stable facts (contact, work authorization, EEO, salary, consents,
employment, education) are identical on every application, so they are
answered here by matching the field's label — no model call, no run-to-run
variance. Every value comes from profile/profile.json (the source of truth),
including the structured employment/education entries.

resolve(field, form_fields) -> value (shaped for the field's kind) or None
when no rule matches, leaving it to the model/answer API. Anything a rule can't
map on a choice field (option text doesn't match) also returns None. A
NeedsHuman means the table owns the question but can't answer it safely (the
model must not try either): required -> "needs you", optional -> blank.
"""
import datetime as dt
import re

from . import config
from .config import paths
from company_key import company_key, load_aliases  # noqa: E402 — job_scout/ is on sys.path via config

PROF = paths.profile()
_I, _W, _PREF = PROF["identity"], PROF["work_auth"], PROF["preferences"]
_S, EEO = PROF.get("standing_answers", {}), PROF.get("eeo", {})

# Canonical scalars, all from profile/profile.json.
P = {
    "first": _I["first"], "last": _I["last"], "full": f"{_I['first']} {_I['last']}",
    "preferred": _I.get("preferred_name") or "",
    "email": _I["email"], "phone": _I["phone"], "phone_type": _I.get("phone_type", "Mobile"),
    "addr1": _I.get("addr1", ""), "city": _I.get("city", ""), "state": _I.get("state", ""),
    "zip": _I.get("zip", ""), "country": _I.get("country", "United States"),
    "linkedin": _I.get("linkedin", ""), "github": _I.get("github", ""), "website": _I.get("website", ""),
    "current_company": PROF.get("current_company", ""),
    # "current / most recent employer": your last full-time engineering job
    "employer": PROF.get("most_recent_employer") or PROF.get("current_company", ""),
    "salary": _PREF.get("salary", ""), "start_date": _PREF.get("start_date", ""),
    "how_heard": _PREF.get("how_did_you_hear", "LinkedIn"), "skill": _PREF.get("default_skill", ""),
    "relocate": _PREF.get("willing_to_relocate", "Yes"), "willing": _PREF.get("willing_general", "Yes"),
    "authorized": _W.get("authorized_to_work", "Yes"), "sponsor": _W.get("needs_sponsorship", "No"),
    # "currently / at this time / right now / today" authorized: e.g. "No" until a work permit arrives
    "authorized_now": _W.get("currently_authorized") or _W.get("authorized_to_work", "Yes"),
    "reside": _W.get("resides_in_country", "Yes"), "visa": _W.get("visa_status", ""),
    "clearance": _W.get("security_clearance", "No"), "us_person": _W.get("us_person_itar", "No"),
    "relatives": _S.get("relatives_at_company", "No"),
}
EMPLOYMENT, EDUCATION = PROF.get("employment", []), PROF.get("educationEntries", [])
_HS = PROF.get("education", {})
_ALIASES = load_aliases()


def employer_key(name):
    """company_key(), also ignoring Indian-style legal suffixes ("Pvt. Ltd.")."""
    k = company_key(name or "", _ALIASES)
    return company_key(re.sub(r"\s+(pvt|private)$", "", k), _ALIASES)


def _employer_names(entries):
    out = []
    for e in entries:
        c = e.get("company") or ""
        out += [re.sub(r"\s*\([^)]*\)", "", c).strip(), *re.findall(r"\(([^)]+)\)", c)]
    return [n for n in out if n]


# Your past employers (profile.json employment): "have you worked at X?" -> Yes only for these
PAST_EMPLOYERS = _employer_names(EMPLOYMENT)


def worked_at(company, employers=None):
    k = employer_key(company)
    return bool(k) and any(employer_key(n) == k for n in (PAST_EMPLOYERS if employers is None else employers))
LANGUAGES = [x for x in PROF.get("languages") or [] if isinstance(x, dict) and x.get("name")]
# a language question: "languages", or one of your languages named with a level word
LANGUAGE_RX = r"\blanguages?\b" + ("|(?=.*\\b(" + "|".join(re.escape(x["name"]) for x in LANGUAGES) +
                                    r")\b).*\b(level|proficien\w*|fluen\w*|how well|rate)\b" if LANGUAGES else "")
# language level words -> rank (5 = native); options are ranked the same way
LEVELS = [
    (5, r"native|bilingual|mother tongue|first language"),
    (4, r"fluent|full professional|advanced|highly proficient|c2|c1"),
    (3, r"professional working|upper[- ]intermediate|proficient|b2"),
    (2, r"intermediate|limited working|conversational|working knowledge|b1"),
    (1, r"basic|elementary|beginner|novice|a1|a2"),
]
LOCATIONS = _PREF.get("preferred_locations") or []
# what a preferred location matches in an office list ("SF Bay Area" -> "Palo Alto, CA")
LOCATION_WORDS = {
    "sf bay area": ["san francisco", "bay area", "palo alto", "mountain view", "menlo park", "sunnyvale",
                    "san jose", "santa clara", "san mateo", "redwood city", "oakland", "cupertino", "foster city"],
    "new york": ["new york", "nyc", "manhattan", "brooklyn"],
    "seattle": ["seattle", "bellevue", "redmond", "kirkland"],
    "dallas": ["dallas", "plano", "irving", "fort worth", "richardson"],
    "boston": ["boston", "cambridge", "somerville"],
    "remote (us)": ["remote"],
}


class NeedsHuman:
    """resolve() result: don't type anything, don't ask the model."""
    def __init__(self, why):
        self.why = why

    def __repr__(self):
        return f"NeedsHuman({self.why!r})"


# --- GPA: typed only into REQUIRED fields, never converted between scales ---
GPA_RX = re.compile(r"\bc?gpa\b|grade point|grade average|cumulative average", re.I)
SCALE_WORD_RX = re.compile(r"\bscale\b|\bout of\b|\bmaximum\b|\bmax\b", re.I)
STATED_SCALE_RX = re.compile(r"(?:out of|/|on an?)\s*(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)[\s-]*(?:point|pt)\b|"
                             r"(\d+(?:\.\d+)?)\s*scale\b|\b(?:max|maximum)\s*(\d+(?:\.\d+)?)", re.I)
UNDERGRAD_RX = re.compile(r"undergrad|bachelor", re.I)
GRAD_RX = re.compile(r"\bgraduate\b|master", re.I)
OTHER_DEGREE_RX = re.compile(r"high school|secondary|ph\.?\s?d|doctor", re.I)


def _stated_scale(label):
    m = STATED_SCALE_RX.search(label)
    return next((float(g) for g in m.groups() if g), None) if m else None


def is_gpa_scale_question(label):
    """"GPA scale" / "GPA out of" (asks for the scale) vs "GPA (out of 4.0)"
    (asks for the GPA, on a stated scale)."""
    return bool(GPA_RX.search(label) and SCALE_WORD_RX.search(label) and _stated_scale(label) is None)


def _edu_for(label):
    """Which educationEntries item a GPA question is about (None = not on file).
    No degree named -> the first entry (your most recent degree)."""
    if OTHER_DEGREE_RX.search(label):
        return None
    if UNDERGRAD_RX.search(label):
        rx = r"bachelor|\bb\.?\s?(e|s|a|sc|tech)\b"
    elif GRAD_RX.search(label):
        rx = r"master|\bm\.?\s?(s|sc|eng)\b"
    else:
        return EDUCATION[0] if EDUCATION else None
    return next((e for e in EDUCATION if re.search(rx, e.get("degree", ""), re.I)), None)


def _num_option(value, options):
    """The option whose number equals `value` exactly ("4.0" ~ "4"), else None."""
    want = float(value)
    for o in options:
        m = re.search(r"\d+(?:\.\d+)?", o)
        if m and float(m.group()) == want:
            return o
    return None


def _gpa_question(f, form_fields):
    """The form's GPA-value field, seen from its separate scale field."""
    return next((o for o in form_fields if o is not f and GPA_RX.search(o.get("label") or "")
                 and not is_gpa_scale_question(o.get("label") or "")), None)


def _gpa_scale(f, form_fields):
    label = f.get("label") or ""
    gpa_q = _gpa_question(f, form_fields)
    if not (f.get("required") or (gpa_q and gpa_q.get("required"))):
        return ""                              # no GPA is being given: leave the scale blank too
    names_degree = UNDERGRAD_RX.search(label) or GRAD_RX.search(label) or OTHER_DEGREE_RX.search(label)
    e = _edu_for(label if names_degree or not gpa_q else gpa_q.get("label") or "")
    scale = str((e or {}).get("gpa_scale") or "").strip()
    if not scale:
        return NeedsHuman("GPA scale: no gpa_scale in profile.json for this degree")
    opts = f.get("options") or []
    if opts:
        return _num_option(scale, opts) or NeedsHuman(f"GPA scale: no option for a {scale}-point scale")
    return scale


def _scale_field_takes(form_fields, f, e):
    """True if the form has a separate GPA-scale field that can take e's scale."""
    for o in form_fields:
        if o is f or not is_gpa_scale_question(o.get("label") or ""):
            continue
        opts = o.get("options") or []
        if not opts or _num_option(e["gpa_scale"], opts):
            return True
    return False


def _gpa(f, form_fields):
    label = f.get("label") or ""
    if is_gpa_scale_question(label):
        return _gpa_scale(f, form_fields)
    if not f.get("required"):
        return ""                              # optional GPA: always blank
    e = _edu_for(label)
    if not e or not e.get("gpa"):
        return NeedsHuman("GPA: no GPA in profile.json for the degree this question asks about")
    scale = str(e.get("gpa_scale") or "").strip()
    stated = _stated_scale(label)
    if stated is not None:
        if not scale or float(scale) != stated:
            return NeedsHuman(f"GPA: form asks for a {stated:g}-point GPA, yours is on a "
                              f"{scale or 'unknown'}-point scale (never converted)")
    elif scale and float(scale) != 4.0 and not _scale_field_takes(form_fields, f, e):
        return NeedsHuman(f"GPA: yours is on a {scale}-point scale and this form doesn't show it accepts that")
    opts = f.get("options") or []
    if opts:
        return _num_option(e["gpa"], opts) or NeedsHuman("GPA: no option equals your GPA (never rounded or bucketed)")
    return str(e["gpa"])


def _yn_not(v):
    return {"yes": "No", "no": "Yes"}.get(str(v).strip().lower(), None)


DECLINE_RX = re.compile(r"decline|not wish|don.t wish|prefer not|choose not|not to (say|answer|disclose|identify)", re.I)


def _eeo(key, f, yes_no=False):
    """Pick the option for an EEO item. The profile value is a string or a
    list of preferred option names (tried in order, anchored at the start so
    "Male" never matches "Female"); "decline" picks the decline option."""
    want = EEO.get(key)
    if want is None:
        return None
    opts = f.get("options") or []
    wants = want if isinstance(want, list) else [want]
    if any(str(w).lower() == "decline" for w in wants):
        return next((o for o in opts if DECLINE_RX.search(o)), None)
    if not opts:
        return str(wants[0])
    for w in wants:
        hit = next((o for o in opts if o.strip().lower() == str(w).strip().lower()), None) or \
            next((o for o in opts if re.match(rf"\s*{re.escape(str(w))}\b", o, re.I)), None)
        if hit:
            return hit
    return pick_option(str(wants[0]), opts) if yes_no else None


AFFIRM = re.compile(r"\byes\b|i (consent|agree|certify|acknowledge|authorize)|"
                    r"i am (currently )?(legally )?authorized|i will require|i have read", re.I)
DENY = re.compile(r"\bno\b|not|don't|do not|decline|neither", re.I)


US_NAMES = ("united states of america", "united states", "usa", "us", "u.s.")
DIAL_CODE = re.compile(r"\(\+\d[\d\s-]*\)")


def pick_option(value, options):
    """Map a canonical value onto one of a choice field's option strings."""
    if not options:
        return value  # typeahead / free combobox: type the value
    low = {o.lower().strip(): o for o in options}
    v = value.lower().strip()
    if v in low:
        return low[v]
    if v in ("yes", "no"):  # intent match (incl. full-sentence consent options)
        want_yes = v == "yes"
        for o in options:
            aff, den = bool(AFFIRM.search(o)), bool(DENY.search(o))
            if want_yes and aff and not den:
                return o
            if not want_yes and den and not aff:
                return o
    if v in US_NAMES:   # never "… Minor Outlying Islands" or a phone code by substring
        hit = next((low[n] for n in US_NAMES if n in low), None)
        if hit:
            return hit
    near = [o for o in options if v and (v in o.lower() or o.lower() in v)]   # substring either way
    # "United States of America (+1)" is a phone code: a plain country option wins
    plain = [o for o in near if not DIAL_CODE.search(o)]
    return (plain or near or [None])[0]


# (label regex, handler) — handler(field) returns the canonical value (pre
# option-mapping) or None. First match wins; order matters (specific first).
RULES = [
    # specific phrasings first: the broad rules below would otherwise grab them
    (r"pronounc", lambda f: None),                                     # model / leave to you
    (r"\bpronouns?\b", lambda f: _pronouns(f)),
    (r"unable to relocate|only work remotely|cannot relocate|can't relocate", lambda f: _yn_not(P["relocate"])),
    (r"country (phone )?code|phone country|dial(l?ing)? code", lambda f: P["country"]),
    (r"phone extension|^ext(ension)?\.?$", lambda f: ""),
    (r"(what|which) city|city and state|city, state", lambda f: f"{P['city']}, {P['state']}"),
    # optional -> blank (Workday pre-suggests from the résumé); required -> one real cv.md skill
    (r"type to add skills|^skills$", lambda f: P["skill"] if f.get("required") else ""),
    (r"^first name|given name|legal first", lambda f: P["first"]),
    (r"^last name|family name|surname|legal last", lambda f: P["last"]),
    (r"preferred (first )?name|preferred name", lambda f: (P["preferred"] or P["first"]) if f.get("required") else P["preferred"]),
    (r"^(full |legal |candidate )?name$|your name", lambda f: P["full"]),
    (r"^e-?mail", lambda f: P["email"]),
    (r"phone (device )?type|is .*(a )?(mobile|landline)|mobile or landline|type of phone",
     lambda f: next((o for o in f.get("options") or [] if re.search(r"cell|mobile", o, re.I)), P["phone_type"])),
    (r"^(?=.{0,40}$).*\b(phone|mobile|cell|telephone|contact number)\b", lambda f: P["phone"]),
    (r"address line ?1|street address|^address$|^address line$", lambda f: P["addr1"]),
    (r"^(?=.{0,40}$).*(address line ?2|\b(apt|suite|unit)\b)", lambda f: ""),
    (r"^city$|^town$|city/town", lambda f: P["city"]),
    (r"location \(city\)|^current location$|^location$", lambda f: P["city"]),
    (r"^(?=.{0,40}$).*\b(state|province|region)\b", lambda f: P["state"]),
    (r"^(?=.{0,40}$).*\b(zip|postal code|post code)\b", lambda f: P["zip"]),
    (r"^country|country/region", lambda f: P["country"]),
    (r"linkedin", lambda f: P["linkedin"]),
    (r"github", lambda f: P["github"]),
    (r"website|portfolio|personal site", lambda f: P["website"]),
    # current / most recent employer -> your full-time engineering job, unless
    # the question wants the latest job of any kind (then the model decides)
    (r"(job|role|position|work|employ\w*) of any kind|any (kind|type) of (job|work|employment)|"
     r"including (part[- ]time|student|academic|tutoring)", lambda f: None),
    (r"current (company|employer)|most recent (employer|company)|(where|who) have you (most )?recently worked|"
     r"(current|previous|most recent|last) (or (previous|most recent|former) )?(employer|company)|"
     r"who is your (current|previous|most recent) employer|where (do|did) you (currently |last )?work\b",
     lambda f: P["employer"]),
    (r"offer deadline|competing offers?|other (job )?offers|pending offers?|offers? with (a )?deadline",
     lambda f: _S.get("offer_deadlines")),
    (r"(name of (your )?|^)high school( name)?\s*$|high school (name|attended)|which high school",
     lambda f: _filled("education.high_school_name", _HS.get("high_school_name"))),
    (r"high school.{0,30}(graduat|year|date)|(year|date) of high school",
     lambda f: _year_choice(f, _filled("education.high_school_grad_year", _HS.get("high_school_grad_year")))),
    (LANGUAGE_RX, lambda f: _language(f)),
    (r"preferred (office |work |job )?locations?|(office|location) preferences?|which (office|location)s?\b|"
     r"office locations?\b.{0,40}(prefer|work from|like)|prefer(red)? to work (from|in)",
     lambda f: _locations(f)),
    # work authorization / sponsorship / residency
    # "authorized ... WITHOUT sponsorship" is the inverse of "do you need sponsorship"
    (r"without (requiring |needing |the need for |any )?(visa |employer |future )?sponsorship|"
     r"without (the )?need (of|for) sponsorship", lambda f: _yn_not(P["sponsor"])),
    (r"require (visa )?sponsorship|need sponsorship|sponsorship (for|now)|require.*immigration|"
     r"require .{0,40}\bsponsor(ship)?\b|\bsponsor (you|me)\b|"
     r"\bneed\b.{0,80}\bsponsorship\b|immigration (support|sponsorship)",
     lambda f: P["sponsor"]),
    (r"authori[sz]ed to work|legally authori[sz]ed|work authori[sz]ation|right to work", lambda f: _authorized(f)),
    (r"currently reside|reside in the united states|located in the us", lambda f: P["reside"]),
    (r"visa status|immigration status|work status", lambda f: P["visa"]),
    (r"us person under itar|\bitar\b", lambda f: P["us_person"]),
    (r"security clearance|clearance", lambda f: P["clearance"]),
    # logistics / willingness
    (r"willing to relocate|open to relocation|relocate", lambda f: P["relocate"]),
    (r"relocation assistance", lambda f: ""),                        # optional
    (r"notice period|when (can|could) you start.*notice|availability to start", lambda f: _notice(f)),
    (r"type(s)? of schedule|schedule.*willing|which schedule|shift", lambda f: _schedule(f)),
    (r"willing to (relocate|work|travel|commute)|willingness|are you willing|"
     r"able to work onsite|work onsite|work in (our|the) .*office|in[- ]?office|"
     r"days per week in|commute to", lambda f: P["willing"]),
    (r"desired (annual |base )?salary|salary (expectation|requirement)|compensation expectation|"
     r"expected (salary|compensation)", lambda f: _salary(f)),
    # employed by a government / the military / a state-owned or publicly funded
    # body: a judgment call (is a university job "publicly funded"?), so only
    # your standing answer is used. Before the veteran rule ("military").
    (r"(employed|worked) (by|for|at) .{0,80}(government|military|state-owned|publicly[- ]funded)|"
     r"government (official|employee|entity)", lambda f: _government(f)),
    # relatives / prior employment
    (r"relative|personal relation|blood relation|know anyone|family member.*employ", lambda f: P["relatives"]),
    (r"previously (worked|employed)|former employee|current or former|worked (for|at) (us|this)",
     lambda f: _prev_employed()),
    # EEO / self-identification
    (r"gender identity|^gender$|^sex$|\bgender\b", lambda f: _eeo_only(_gender(f), f)),
    (r"\brace\b|racial|ethnic", lambda f: _eeo_only(_race(f), f)),
    (r"hispanic|latino|latinx", lambda f: _eeo_only(_eeo("hispanic", f, yes_no=True), f)),
    (r"veteran|protected veteran|military", lambda f: _eeo_only(_veteran(f), f)),
    (r"disabilit|chronic condition", lambda f: _eeo_only(_disability(f), f)),
    # a stand-alone "decline" checkbox: unticked unless the profile declines everything
    (r"^\s*(i do not want to answer|i don.t wish to answer|prefer not to (say|answer|disclose))\s*$",
     lambda f: bool(EEO.get("decline_all")) if f["kind"] == "checkbox" else None),
    (r"sexual orientation", lambda f: _eeo_only(_eeo("sexual_orientation", f), f)),
    (r"transgender", lambda f: _eeo_only(_eeo("transgender", f, yes_no=True), f)),
    (r"consent|i agree|i certify|i acknowledge|terms and conditions|privacy (policy|notice)|"
     r"do you consent", lambda f: _consent(f)),
    (r"text message|sms|opt[- ]?in|newsletter|talent (community|network)|marketing", lambda f: _optout(f)),
    (r"how (did )?you (first )?(hear|heard|find out|found out|learn|learned)|^\s*(lead |candidate )?source\b|referral source|"
     r"where (did )?you (find|found|hear|heard)", lambda f: _how_heard(f)),
    (r"today'?s date|date of signature|signature date|^date\b", lambda f: _today(f)),
]
COMPILED = [(re.compile(rx, re.I), fn) for rx, fn in RULES]
# textarea labels that still ask for one short profile fact
SHORT_FACT_RX = re.compile(r"high school", re.I)


def _notice(f):
    for o in f.get("options") or []:
        if re.search(r"less than|immediate|0|1 ?week|two week|< ?30", o, re.I):
            return o
    return (f.get("options") or [None])[0]


def _schedule(f):
    for pat in (r"hybrid", r"full[- ]?time", r"standard", r"any|flexible|all"):
        for o in f.get("options") or []:
            if re.search(pat, o, re.I):
                return o
    return None


NOW_RX = re.compile(r"\b(currently|at this time|right now|today|at present|presently)\b", re.I)


def _authorized(f):
    """Authorized to work: the "currently" wording gets work_auth.currently_authorized
    (you may be eligible but not yet hold the permit), any other wording
    work_auth.authorized_to_work."""
    return P["authorized_now"] if NOW_RX.search(f.get("label") or "") else P["authorized"]


def _level_rank(text):
    t = (text or "").lower()
    return next((r for r, rx in LEVELS if re.search(rf"\b({rx})\b", t)), None)


def _language(f):
    """Languages from profile.json "languages" [{name, level}]:
    "which languages" checkboxes -> the options naming your languages; a
    level question about one language -> the option nearest your level (at
    most one step away, the lower one on a tie), else needs you."""
    if not LANGUAGES:
        return None
    label, opts = f.get("label") or "", f.get("options") or []
    named = [x for x in LANGUAGES if re.search(rf"\b{re.escape(x['name'])}\b", label, re.I)]
    if len(named) == 1 and re.search(r"level|proficien|fluen|how well|rate", label, re.I):
        lv = named[0].get("level")
        levels = [x for x in (lv if isinstance(lv, list) else [lv]) if isinstance(x, str) and x.strip()]
        if not levels or any(paths.PLACEHOLDER_RX.match(x) for x in levels):
            return NeedsHuman(f"profile.json languages: no level for {named[0]['name']} yet")
        if not opts:
            return levels[0]
        ranked = [(o, _level_rank(o)) for o in opts]
        for want in levels:   # your level names, best first: that option, or one at the same level
            hit = next((o for o in opts if re.match(rf"\s*{re.escape(want)}\b", o, re.I)), None) or \
                next((o for o, r in ranked if r is not None and r == _level_rank(want)), None)
            if hit:
                return hit
        want = _level_rank(levels[0])
        near = [(o, r) for o, r in ranked if r is not None]
        if want is None or not near:
            return NeedsHuman(f"{named[0]['name']} level {levels}: no matching option")
        o, r = min(near, key=lambda x: (abs(x[1] - want), x[1]))
        return o if abs(r - want) <= 1 else NeedsHuman(f"{named[0]['name']} level {levels}: no close option")
    if f["kind"] == "checkbox_group" and opts:
        picked = [o for o in opts if any(re.match(rf"\s*{re.escape(x['name'])}\b", o, re.I) for x in LANGUAGES)]
        return picked or None
    return None


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0


def salary_answer(ctx=None):
    """The posting's range -> its bottom (even below preferences.salary);
    no range stated -> preferences.salary."""
    ctx = CTX if ctx is None else ctx
    lo, hi = ctx.get("pay_min"), ctx.get("pay_max")
    if _num(lo) and _num(hi) and lo < hi:
        return str(int(round(lo)))
    return P["salary"]


_MONEY = re.compile(r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*([kK])?")


def _amounts(text):
    out = []
    for m in _MONEY.finditer(text or ""):
        n = float(m.group(1).replace(",", ""))
        out.append(n * 1000 if m.group(2) or n < 1000 else n)
    return out


def _salary(f):
    want = salary_answer()
    opts = f.get("options") or []
    if not opts or not str(want).isdigit():
        return want
    v = float(want)
    for o in opts:  # a bucket list ("$120,000 - $140,000", "150k+")
        nums = _amounts(o)
        if len(nums) >= 2 and nums[0] <= v <= nums[1]:
            return o
        if len(nums) == 1 and re.search(r"\+|or more|and above|over", o, re.I) and v >= nums[0]:
            return o
        if len(nums) == 1 and re.search(r"under|less than|below|up to", o, re.I) and v < nums[0]:
            return o
    return NeedsHuman(f"salary {want}: no matching option")


BOARD_SOURCES = ("greenhouse", "ashby", "lever")      # search.json boards you picked by hand
LISTING_SOURCES = ("tracker", "html_table", "jobright")
HEARD = {  # where the job came from -> what to say, best first (each a regex over the options)
    "board": [r"company('?s)? (web)?site|careers? (page|site)|company careers|employer('?s)? (web)?site|"
              r"official (web)?site|company website", r"\bwebsite\b|\bcareers?\b"],
    "listing": [r"job (board|site|search (site|engine))|online job", r"internet|online search|search engine|"
                r"\bonline\b|\bweb\b"],
}
HEARD_TEXT = {"board": "Company website", "listing": "Job board"}


def heard_from(ctx=None):
    """"board", "listing" or None for the job in ctx (answerer.table_context)."""
    src = ((CTX if ctx is None else ctx).get("source") or "").lower()
    kind = src.split("/")[0]
    if kind in BOARD_SOURCES and "/" in src:
        return "board"
    if kind in LISTING_SOURCES:
        return "listing"
    return None


def _how_heard(f):
    """How you heard about the job: the source a row names itself (e.g. a
    daily-picks row: LinkedIn, Glassdoor, Jobright, Handshake), else by where
    the job was found: a hand-picked company board -> "Company website", a
    GitHub tracker or Jobright -> "Job board" / "Internet search", else
    preferences.how_did_you_hear. On a choice field, the closest option."""
    opts = f.get("options") or []
    row = (CTX.get("how_heard") or "").strip()
    kind = heard_from()
    if not opts:
        return row or (HEARD_TEXT[kind] if kind else P["how_heard"])
    if row:
        hit = pick_option(row, opts)
        if hit:
            return hit
    for rx in HEARD.get(kind, []):
        hit = next((o for o in opts if re.search(rx, o, re.I)), None)
        if hit:
            return hit
    return pick_option(P["how_heard"], opts)


def _year_choice(f, year):
    """A known year on a list of years that doesn't include it: the form's
    "Other" option if it has one (that is the true answer), else needs you."""
    opts = f.get("options") or []
    if isinstance(year, NeedsHuman) or not opts or str(year) in opts:
        return year
    other = next((o for o in opts if re.match(r"\s*other\b", o, re.I)), None)
    return other or NeedsHuman(f"{f.get('label', 'year')}: {year} is not among the options")


def _pronouns(f):
    """identity.pronouns: "He/him" or a list ["He", "Him", "His"] (joined with "/")."""
    v = _I.get("pronouns")
    if isinstance(v, list):
        v = "/".join(str(x).strip() for x in v if str(x).strip())
    return _filled("identity.pronouns", v)


def _filled(path, v):
    """A profile value, or "needs you" while it is still missing / a TODO_ placeholder."""
    if v in (None, "") or (isinstance(v, str) and paths.PLACEHOLDER_RX.match(v)):
        return NeedsHuman(f"profile.json {path} is not filled in yet")
    return v


def _location_words(pref):
    return LOCATION_WORDS.get(pref.strip().lower()) or [re.sub(r"\s*\(.*\)\s*$", "", pref).strip().lower()]


def _locations(f):
    """Office / location preference from preferences.preferred_locations, in
    that order: one choice -> the first preference the options offer;
    checkboxes -> every offered preference, in your order; text -> the list."""
    if not LOCATIONS:
        return None
    opts = f.get("options") or []
    if not opts:
        return ", ".join(LOCATIONS)
    picked = []
    for pref in LOCATIONS:
        for o in opts:
            if o not in picked and any(re.search(rf"\b{re.escape(w)}\b", o.lower()) for w in _location_words(pref)):
                picked.append(o)
    if not picked:
        return None
    return picked if f["kind"] == "checkbox_group" else picked[0]


def _prev_employed():
    """Worked for THIS employer before (the form's company)?"""
    company = CTX.get("company")
    if not company:
        return NeedsHuman("prior employment: the form's company is unknown")
    return "Yes" if worked_at(company) else "No"


# "Have you (ever) worked at / been employed by X ...?" -> X
WORKED_AT_RX = re.compile(r"\b(?:have you|did you)\s+(?:ever\s+)?(?:previously\s+)?(?:worked|been employed)\s+"
                          r"(?:at|for|by)\s+(.+?)(?=\s+(?:in|as|before|previously|during|or any|for any|for a|at any)\b|[,?(]|$)", re.I)


def asked_employer(label, company=""):
    """The employer a "have you worked at X?" question names, when X is the
    form's company or one of your past employers; else None (other rules)."""
    m = WORKED_AT_RX.search(label or "")
    if not m:
        return None
    x = m.group(1).strip()
    if company and employer_key(x) == employer_key(company):
        return company
    return x if worked_at(x) else None


def _government(f):
    v = _S.get("government_employment")
    return v if v not in (None, "") else NeedsHuman(
        "government/military employment: add standing_answers.government_employment to profile.json")


def _eeo_only(v, f):
    """EEO answers come only from profile.json eeo, never from the model: no
    matching option -> needs you (required) or blank (optional)."""
    if v not in (None, ""):
        return v
    return NeedsHuman("EEO: no option matches profile.json eeo") if f.get("required") else ""


def _gender(f):
    return _eeo("gender", f)


def _race(f):
    """Race/ethnicity. A Hispanic/Latino yes-no labelled "ethnicity" gets the
    hispanic answer; otherwise the preferred race names, start-anchored so a
    plain "Asian" never grabs "East Asian"."""
    label = f.get("label") or ""
    if f.get("options") and re.search(r"hispanic|latin", label, re.I) and not re.search(r"\brace\b|racial", label, re.I):
        return _eeo("hispanic", f, yes_no=True)
    return _eeo("race", f)


def _veteran(f):
    want = str(EEO.get("veteran", "No")).lower()
    opts = f.get("options") or []
    if want == "decline":
        return next((o for o in opts if DECLINE_RX.search(o)), None)
    if want == "no":   # "I am not a veteran" first; never "I identify as a veteran, just not a protected one"
        ok = [o for o in opts if not re.match(r"\s*i identify as", o, re.I)]
        return next((o for o in ok if re.search(r"\bnot a veteran\b", o, re.I)), None) or \
            next((o for o in ok if re.search(r"not a protected veteran|i am not", o, re.I)), "Not a protected veteran")
    return _eeo("veteran", f, yes_no=True)


def _disability(f):
    want = str(EEO.get("disability", "No")).lower()
    no_rx = r"^no,|do not have a disab|don't have a disab|have not had"
    if f["kind"] == "checkbox":  # one checkbox per answer (some Workday tenants): tick only the matching one
        if want == "no":
            return bool(re.search(no_rx, f["label"], re.I))
        if want == "decline":
            return bool(DECLINE_RX.search(f["label"]))
        return bool(re.search(r"^yes", f["label"], re.I))
    if want == "no":
        return next((o for o in f.get("options") or [] if re.search(no_rx.replace("^", ""), o, re.I)), "No")
    return _eeo("disability", f, yes_no=True)


def _consent(f):  # consent/acknowledgment boxes for this application
    return "Yes" if _S.get("agree_to_consents", True) else None


def _optout(f):
    if _S.get("marketing_opt_in"):
        return "Yes"
    if f["kind"] == "checkbox":
        return False
    for o in f.get("options") or []:
        if DENY.search(o):
            return o
    return "No"


def _today(f):
    d = dt.date.today()
    label = f["label"].lower()
    if "month" in label:
        return f"{d:%m}"
    if "day" in label:
        return f"{d:%d}"
    if "year" in label:
        return f"{d:%Y}"
    return f"{d:%m/%d/%Y}"


CTX = {}   # the job being answered (answerer.table_context), set by resolve()


def resolve(field, form_fields=(), company="", ctx=None):
    """Deterministic value for `field`, or None to defer to the model.
    form_fields: every field on the page (GPA questions look for a separate
    scale field). company: the employer, for "Have you worked at <company>?".
    ctx: facts about this job (posted pay range, where it was found)."""
    CTX.clear()
    CTX.update(ctx or {})
    label = (field.get("label") or "").strip()
    if not label:
        return None
    if company:
        CTX["company"] = company
    named = asked_employer(label, company) if field.get("kind") != "textarea" else None
    if named:
        return _shape(field, "Yes" if worked_at(named) else "No")
    # Essays are never table-answered: a keyword anywhere in a long prompt ("open
    # source") once put "LinkedIn" into a required 200-word essay.
    # (A short single-fact box such as "High School Name" is
    # the exception.)
    if field.get("kind") == "textarea" and not (len(label) <= 40 and SHORT_FACT_RX.search(label)):
        return None
    if GPA_RX.search(label) and field.get("kind") not in ("checkbox", "checkbox_group"):
        return _gpa(field, list(form_fields))
    for rx, fn in COMPILED:
        if rx.search(label):
            return _shape(field, fn(field))
    return None


def _shape(field, val):
    """A rule's canonical value, mapped onto the field's kind and options."""
    if isinstance(val, NeedsHuman):
        return val
    if val in (None, ""):
        return val if val == "" else None
    kind, opts = field["kind"], field.get("options") or []
    if kind in ("select", "radio", "yesno", "wd_select") or (kind == "combobox" and opts):
        return pick_option(str(val), opts)
    if kind == "checkbox":
        if isinstance(val, bool):
            return val
        v = str(val).strip().lower()
        if v in ("yes", "true", "agree") or v.startswith("i consent"):
            return True
        if v in ("no", "false", "not a protected veteran"):
            return False
        return None  # a specific value (e.g. "Asian") can't map to a lone checkbox -> defer
    if kind == "checkbox_group":
        if isinstance(val, list):
            return [v for v in val if v in opts] or None
        picked = pick_option(str(val), opts)
        return [picked] if picked else None
    if isinstance(val, list):
        return None
    return str(val)
