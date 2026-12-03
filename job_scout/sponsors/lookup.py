#!/usr/bin/env python3
"""Has this company sponsored H-1B workers before? (reads data/sponsors.json)

  lookup("Globex")  -> {tier, evidence, matched_name, match, confidence, ...}

Matching, in order (first hit wins):
  alias / exact   company_key() (with profile/company_aliases.json) equals an
                  employer's key; all employers on that key are summed   1.0
  spacing         same key with spaces removed ("Open Thing" = "OpenThing")    0.99
  fein_group      another name filed under the same FEIN (or a DBA name)      0.97
  brand           the name is exactly ONE employer's key minus trailing generic
                  words ("Globex" = "Globex Technologies"); 4+ letters      0.95
  fuzzy           difflib ratio >= SPONSOR_FUZZY_MIN (0.92), same first word, and the name has at
                  least 2 words and 8 letters (a lone "ai" or "labs" never
                  fuzzy-matches)                                     the ratio
Tiers (thresholds in .env):
  strong     in ONE window, the latest 2 fiscal years of USCIS data (e.g. FY25–FY26):
             USCIS initial approvals >= SPONSOR_STRONG_USCIS (5) AND certified tech
             LCAs >= SPONSOR_STRONG_LCA (10), both signals. Tech LCAs count only
             window years with all 4 DOL quarters loaded (a partial year shows
             "partial, not counted"). A sponsors.json built before quarters were
             recorded counts all its tech LCAs.
  some       at least 1 initial approval or tech LCA
How sure the match is (match, confidence) is reported apart from the tier
(how much they sponsor). A one-word common-English name matched exactly
shows "exact_common" 0.90 until you confirm it; a name on file with no
filings at all shows "empty" 0.0.
  not_found  no confident match: NO EVIDENCE, not proof they don't sponsor
  deny       profile/sponsor_overrides.json "deny" (and "allow" forces strong)
SPONSOR_POLICY: strict (skip not_found and deny) | balanced (skip deny, flag
not_found as no_h1b_history) | off (info only).
Trend flag h1b_declining (info only), on either signal: tech LCAs in the
latest full DOL fiscal year, or USCIS initial approvals in the latest USCIS
fiscal year, are under SPONSOR_DECLINE_RATIO (0.5) of the year before, which
had at least 10. The evidence puts ↓ on the signal that fell
("USCIS init 70 (FY25=66 FY26=4 ↓)").

Stdlib only.
"""
import datetime as dt
import difflib
import functools
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "job_scout"))
import ats_hosts  # noqa: E402
import paths  # noqa: E402
from company_key import load_aliases, normalize, pin_aliases, split_dba  # noqa: E402

# Settings from .env, read the way fetch_jobs.py does: only these keys, the
# shell's environment wins, and nothing secret enters this process.
SETTINGS = ("SPONSOR_POLICY", "SPONSOR_STRONG_USCIS", "SPONSOR_STRONG_LCA", "SPONSOR_FUZZY_MIN",
            "SPONSOR_DECLINE_RATIO")
for _k, _v in paths.read_env_file().items():
    if _k in SETTINGS:
        os.environ.setdefault(_k, _v)

DB_PATH = paths.DATA_DIR / "sponsors.json"
OVERRIDES_FILE = "sponsor_overrides.json"
TIERS = ("strong", "some", "not_found")  # screening order; "deny" never gets screened
POLICIES = ("strict", "balanced", "off")
FLAG = "no_h1b_history"
FUZZY_MIN = float(os.environ.get("SPONSOR_FUZZY_MIN", "0.92"))
# Trailing words a filing name often adds to the brand: "Globex" files as
# "Globex Technologies, Inc." or "Globex USA". Only these are stripped for
# the brand match; anything else ("Globex Health") is a different name.
GENERIC_TAIL = {"technologies", "technology", "tech", "systems", "labs", "lab", "software", "international",
                "us", "usa", "america", "americas", "north", "holdings", "group", "industries", "markets",
                "financial", "services", "service", "semiconductor", "ai", "company", "enterprise",
                "enterprises", "solutions", "business", "global", "worldwide", "inc"}
BRAND_MIN_LETTERS = 4
DECLINE_FLAG, DECLINE_MIN = "h1b_declining", 10
DECLINE_RATIO = float(os.environ.get("SPONSOR_DECLINE_RATIO", "0.5"))
# Lowercase entries of the system word list = common English words (proper
# nouns are capitalized there). Used to warn about one-word company names
# like "Lantern" or "Harbor" whose match is not exact.
WORDS_FILE = Path("/usr/share/dict/words")
EVERIFY_VALUES = ("yes", "no", "unknown")
STALE_DAYS = 120  # DOL publishes a new quarter about every 90 days


def policy():
    p = os.environ.get("SPONSOR_POLICY", "balanced").strip().lower()
    if p not in POLICIES:
        raise SystemExit(f"SPONSOR_POLICY={p!r}: use one of {', '.join(POLICIES)}")
    return p


def thresholds():
    return (int(os.environ.get("SPONSOR_STRONG_USCIS", "5")), int(os.environ.get("SPONSOR_STRONG_LCA", "10")))


class DB:
    """sponsors.json plus the indexes lookup() needs. Aliases are applied
    here, at read time, so editing company_aliases.json needs no rebuild."""

    def __init__(self, data, aliases=None):
        self.aliases = load_aliases() if aliases is None else aliases
        self.meta = data.get("_meta", {})
        self.records = {k: v for k, v in data.items() if k != "_meta"}
        fys = self.meta.get("uscis_fys") or sorted(
            {int(fy) for r in self.records.values() for fy in r.get("uscis_initial_by_fy", {})}, reverse=True)
        self.recent_fys = [str(fy) for fy in sorted(fys, reverse=True)[:2]]
        # trend: the latest two DOL fiscal years with all 4 quarters loaded
        full = sorted(fy for fy, q in (self.meta.get("lca_quarters") or {}).items() if len(q) == 4)
        self.trend_fys = full[-2:] if len(full) >= 2 else []
        # the "strong" window: the USCIS years (else the latest full DOL years);
        # tech LCAs count only its fully loaded years (None: an old build, count all)
        self.window = sorted(self.recent_fys) or full[-2:]
        self.lca_window = [fy for fy in self.window if fy in full] if self.meta.get("lca_quarters") else None
        self.has_wage_level = bool(self.meta.get("wage_level_rows"))
        self.has_title_levels = any("tech_titles" in r for r in list(self.records.values())[:50])
        self.by_key = defaultdict(list)
        for k in self.records:  # re-normalized: a normalize() fix needs no rebuild
            self.by_key[self._canon(normalize(k))].append(k)
        self.by_variant = defaultdict(set)
        for k, r in self.records.items():
            for n in r.get("names", []):
                for part in split_dba(n):
                    c = self._canon(normalize(part))
                    if c and c not in self.by_key:
                        self.by_variant[c].add(k)
        self.flat = defaultdict(list)
        self.first_word = defaultdict(list)
        self.brand = defaultdict(set)
        for c in self.by_key:
            self.flat[c.replace(" ", "")].append(c)
            self.first_word[c.split()[0]].append(c)
            base = brand_base(c)
            if base != c:
                self.brand[base].add(c)

    def _canon(self, k):
        return self.aliases.get(k, k)


def brand_base(key):
    """The key minus trailing GENERIC_TAIL words ("globex technologies us" -> "globex")."""
    words = key.split()
    while len(words) > 1 and words[-1] in GENERIC_TAIL:
        words.pop()
    return " ".join(words)


_CACHE = {}


def load_db(path=None):
    """The cached DB, or None if sponsors.json hasn't been built yet."""
    path = Path(path or DB_PATH)
    if not path.exists():
        return None
    stamp = (str(path), path.stat().st_mtime_ns)
    if stamp not in _CACHE:
        _CACHE.clear()
        _CACHE[stamp] = DB(json.loads(path.read_text()))
    return _CACHE[stamp]


def overrides_path():
    return paths.PROFILE_DIR / OVERRIDES_FILE


def load_overrides(path=None):
    path = Path(path or overrides_path())
    data = json.loads(path.read_text()) if path.exists() else {}
    return {"allow": list(data.get("allow") or []), "deny": list(data.get("deny") or []),
            "everify": dict(data.get("everify") or {}),
            "cap_exempt_maybe": list(data.get("cap_exempt_maybe") or []),
            "board_aliases": {str(k).lower(): v for k, v in (data.get("board_aliases") or {}).items()}}


def name_for(job, overrides=None):
    """The employer name to look a job up by. Usually its company name; but
    a job on a board listed in sponsor_overrides.json "board_aliases"
    ({"workday/globex.wd5.myworkdayjobs.com": "Globex Systems LLC"}) uses
    that legal name. For a short name two employers share: the pin applies
    only to jobs on that employer's own board (ats_hosts.board), never to
    the same name elsewhere."""
    ov = load_overrides() if overrides is None else overrides
    b = ats_hosts.board(job.get("url") or "")
    return (b and ov["board_aliases"].get(b)) or job.get("company", "")


def _key(name, aliases):
    k = normalize(split_dba(name)[0])
    return aliases.get(k, k)


def everify(company, overrides=None, aliases=None):
    """"yes" / "no" / "unknown": what you recorded with `auto_apply.py everify`."""
    aliases = load_aliases() if aliases is None else aliases
    ov = load_overrides() if overrides is None else overrides
    k = _key(company, aliases)
    for name, v in ov["everify"].items():
        if _key(name, aliases) == k:
            return str(v).lower()
    return "unknown"


def set_everify(company, value, path=None):
    """Record an E-Verify answer you checked by hand (replaces any spelling of the same company)."""
    value = value.lower()
    if value not in EVERIFY_VALUES:
        raise ValueError(f"E-Verify value must be one of {EVERIFY_VALUES}")
    path = Path(path or overrides_path())
    data = json.loads(path.read_text()) if path.exists() else {"allow": [], "deny": [], "everify": {}}
    ev = data.setdefault("everify", {})
    aliases = load_aliases()
    for name in [n for n in ev if _key(n, aliases) == _key(company, aliases)]:
        del ev[name]
    ev[company] = value
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")


def _match(db, q):
    """(record keys, match type, confidence, canonical key) for a canonical query key."""
    if q in db.by_key:
        return db.by_key[q], "exact", 1.0, q
    flat = q.replace(" ", "")
    if len(flat) >= 6 and db.flat.get(flat):
        c = db.flat[flat][0]
        return db.by_key[c], "spacing", 0.99, c
    if q in db.by_variant:
        return sorted(db.by_variant[q]), "fein_group", 0.97, q
    brands = db.brand.get(q) or set()
    if len(brands) == 1 and len(q.replace(" ", "")) >= BRAND_MIN_LETTERS:
        c = next(iter(brands))
        return db.by_key[c], "brand", 0.95, c
    best = fuzzy_candidates(db, q, 1)
    if best and best[0][1] >= FUZZY_MIN:
        c = best[0][0]
        return db.by_key[c], "fuzzy", round(best[0][1], 3), c
    return [], None, 0.0, q


def fuzzy_candidates(db, q, n=5, floor=FUZZY_MIN):
    """[(canonical key, ratio)] best first, ratio >= floor. Only for names of
    2+ words and 8+ letters, and only against keys with the same first word."""
    words = q.split()
    if len(words) < 2 or len(q.replace(" ", "")) < 8:
        return []
    out = []
    for c in db.first_word.get(words[0], []):
        if c == q:
            continue
        sm = difflib.SequenceMatcher(None, q, c)
        if sm.real_quick_ratio() >= floor and sm.quick_ratio() >= floor:
            r = sm.ratio()
            if r >= floor:
                out.append((c, r))
    return sorted(out, key=lambda x: -x[1])[:n]


def _sum(db, keys):
    tot = {"lca_total": 0, "lca_withdrawn": 0, "lca_tech": 0, "lca_tech_entry": 0, "fein_count": 0,
           "lca_tech_wage1": 0, "lca_tech_wage2": 0, "tech_titles": {"entry": 0, "senior": 0, "unmarked": 0},
           "lca_tech_by_fy": {}, "uscis_initial_by_fy": {}, "top_titles": [], "top_cities": [],
           "mixed_names": [], "naics": []}
    titles, cities = {}, {}
    for k in keys:
        r = db.records[k]
        for f in ("lca_total", "lca_withdrawn", "lca_tech", "lca_tech_entry", "lca_tech_wage1", "lca_tech_wage2"):
            tot[f] += r.get(f, 0)
        for lv, n in (r.get("tech_titles") or {}).items():
            tot["tech_titles"][lv] = tot["tech_titles"].get(lv, 0) + n
        tot["mixed_names"] += [m for m in r.get("mixed_names", []) if m not in tot["mixed_names"]]
        tot["naics"] = sorted(set(tot["naics"]) | set(r.get("naics", [])))
        for code, n in (r.get("naics_counts") or {}).items():
            tot.setdefault("naics_counts", {})[code] = tot.get("naics_counts", {}).get(code, 0) + n
        tot["fein_count"] += r.get("fein_count", len(r.get("fein") or []))
        for fy, n in r.get("lca_tech_by_fy", {}).items():
            tot["lca_tech_by_fy"][fy] = tot["lca_tech_by_fy"].get(fy, 0) + n
        for fy, c in r.get("uscis_initial_by_fy", {}).items():
            t = tot["uscis_initial_by_fy"].setdefault(fy, {"approved": 0, "denied": 0})
            t["approved"] += c.get("approved", 0)
            t["denied"] += c.get("denied", 0)
        for t, n in r.get("top_titles", []):
            titles[t] = titles.get(t, 0) + n
        for c, n in r.get("top_cities", []):
            cities[c] = cities.get(c, 0) + n
    tot["top_titles"] = sorted(titles.items(), key=lambda x: (-x[1], x[0]))[:5]
    tot["top_cities"] = sorted(cities.items(), key=lambda x: (-x[1], x[0]))[:3]
    return tot


def _fell(prev, last):
    return prev >= DECLINE_MIN and last < DECLINE_RATIO * prev


def decline_signals(db, tot):
    """Which signals fell below DECLINE_RATIO of the year before (which had
    >= DECLINE_MIN): "uscis" (initial approvals, the latest 2 USCIS fiscal
    years) and / or "lca" (tech LCAs, the latest 2 full DOL fiscal years)."""
    out = []
    fys = sorted(db.recent_fys)
    if len(fys) == 2 and _fell(*(tot["uscis_initial_by_fy"].get(fy, {}).get("approved", 0) for fy in fys)):
        out.append("uscis")
    if db.trend_fys and _fell(*(tot["lca_tech_by_fy"].get(fy, 0) for fy in db.trend_fys)):
        out.append("lca")
    return out


def declining(db, tot):
    """True if either signal fell (decline_signals)."""
    return bool(decline_signals(db, tot))


def window_uscis(db, tot):
    """Initial approvals in the window."""
    return sum(tot["uscis_initial_by_fy"].get(fy, {}).get("approved", 0) for fy in db.window)


def window_lca(db, tot):
    """Certified tech LCAs in the window's fully loaded years (old build: all)."""
    if db.lca_window is None:
        return tot["lca_tech"]
    return sum(tot["lca_tech_by_fy"].get(fy, 0) for fy in db.lca_window)


def _fy(fy):
    return f"FY{str(fy)[-2:]}"


def _evidence(db, tot):
    signals = decline_signals(db, tot)
    arrow = " ↓" if "lca" in signals else ""
    if not db.window:
        return f"USCIS init n/a, tech LCA={tot['lca_tech']}{arrow}"
    span = f"{_fy(db.window[0])}–{_fy(db.window[-1])}" if len(db.window) > 1 else _fy(db.window[0])
    uscis = " ".join(f"{_fy(fy)}={tot['uscis_initial_by_fy'].get(fy, {}).get('approved', 0)}" for fy in db.window)
    uscis += " ↓" if "uscis" in signals else ""
    if db.lca_window is None:
        lca = f"tech LCA {tot['lca_tech']} (all years){arrow}"
    else:
        per = " ".join(f"{_fy(fy)}={tot['lca_tech_by_fy'].get(fy, 0)}" for fy in db.lca_window)
        partial = [_fy(fy) for fy in db.window if fy not in db.lca_window]
        if partial:
            per += ("; " if per else "") + f"{' '.join(partial)} partial, not counted"
        lca = f"tech LCA {window_lca(db, tot)} ({per}{arrow})"
    head = f"{span}: USCIS init {window_uscis(db, tot)} ({uscis}), {lca}"
    if db.has_title_levels:
        tt = tot["tech_titles"]
        entry = (f", wage I={tot['lca_tech_wage1']} II={tot['lca_tech_wage2']}, "
                 f"titles entry={tt['entry']} senior={tt['senior']} unmarked={tt['unmarked']}")
    else:  # a sponsors.json built before wage I / II were split
        entry = f", entry I/II={tot['lca_tech_entry']}" if db.has_wage_level else ""
    return head + entry


def _empty(tot):
    """A name on file with nothing behind it: no LCA, no FEIN, no USCIS petition."""
    return (not tot["lca_total"] and not tot["lca_withdrawn"] and not tot["fein_count"]
            and not any(c["approved"] or c["denied"] for c in tot["uscis_initial_by_fy"].values()))


# Likely cap-exempt employers (no H-1B lottery): universities and their
# affiliates, nonprofit research organizations, government research labs.
# A guess from the name or USCIS industry sector 61 (educational services);
# only the employer can confirm. Add others in sponsor_overrides.json "cap_exempt_maybe".
# a name that looks like a university / college, a hospital, or a national lab
_CAP_EXEMPT = re.compile(r"(?i)\b(universit(y|ies)|college|polytechnic|institute of technology|school of medicine|"
                         r"hospitals?|medical center|health system|national lab(oratory|oratories|s)?)\b")
EDU_SECTOR = "61"   # USCIS industry sector: educational services


def main_sector_is_education(naics, naics_counts=None):
    """Sector 61 is the employer's MAIN sector: most of its USCIS rows (a
    build without counts: 61 is its only sector). One stray 61 among a big
    company's filings doesn't count."""
    if naics_counts:
        total = sum(naics_counts.values())
        return bool(total) and naics_counts.get(EDU_SECTOR, 0) * 2 > total
    return list(naics or []) == [EDU_SECTOR]


def cap_exempt_maybe(company, names, naics, overrides, naics_counts=None):
    """Maybe H-1B cap-exempt: in your overrides list (sponsor_overrides.json
    "cap_exempt_maybe"), or education is the main USCIS sector, or the name
    looks like a university, college, hospital or national lab."""
    k = normalize(split_dba(company or "")[0])
    if k and k in {normalize(n) for n in overrides.get("cap_exempt_maybe", [])}:
        return True
    return main_sector_is_education(naics, naics_counts) or any(_CAP_EXEMPT.search(n or "") for n in [company, *names])


@functools.lru_cache(maxsize=1)
def _common_words():
    try:
        return frozenset(w.strip() for w in WORDS_FILE.read_text().splitlines() if w.strip().islower())
    except OSError:
        return frozenset()


def common_word(company):
    """True if the name is one common English word ("Lantern", "Harbor");
    None if no word list is available on this system."""
    words = _common_words()
    if not words:
        return None
    k = normalize(split_dba(company or "")[0])
    return " " not in k and k in words


def health(db=None, today=None, path=None):
    """Warnings about the data the sponsor check relies on (empty if all is
    well): sponsors.json older than STALE_DAYS, and no system word list (the
    "match unconfirmed" warning needs it). A missing sponsors.json is
    reported by its callers."""
    path = Path(path or DB_PATH)
    db = load_db(path) if db is None else db
    today = today or dt.date.today()
    out = []
    if db is not None:
        try:
            built = dt.date.fromisoformat(db.meta["build_date"])
        except (KeyError, TypeError, ValueError):
            built = dt.date.fromtimestamp(path.stat().st_mtime) if path.exists() else None
        if built and (today - built).days > STALE_DAYS:
            out.append(f"WARNING: {path.name} is {(today - built).days} days old (built {built}; over "
                       f"{STALE_DAYS}): download the newest DOL / USCIS files and run bash scripts/build_sponsors.sh")
    if not _common_words():
        out.append(f"WARNING: {WORDS_FILE} is missing or empty: the '{UNCONFIRMED}' warning for one-word "
                   "company names is off")
    return out


def lookup(company, db=None, overrides=None):
    """{tier, evidence, matched_name, match, confidence, records, totals, everify}.
    tier is "not_found" with match "no_db" when sponsors.json isn't built."""
    db = load_db() if db is None else db
    ov = load_overrides() if overrides is None else overrides
    aliases = db.aliases if db else load_aliases()
    q0 = normalize(split_dba(company or "")[0])
    q = aliases.get(q0, q0)
    res = {"company": company, "key": q, "tier": "not_found", "evidence": "", "matched_name": "",
           "match": None, "confidence": 0.0, "records": [], "totals": None, "flags": [], "merged": [],
           "mixed_names": [], "cap_exempt_maybe": False, "decline": [],
           "pin": None, "aliased": q0 in aliases, "everify": everify(company, ov, aliases)}
    if db is None:
        res.update(match="no_db", evidence="sponsors.json not built")
    elif q:
        keys, how, conf, canon = _match(db, q)
        tot = _sum(db, keys) if keys else None
        if keys and _empty(tot):
            main = keys[0]
            res.update(match="empty", confidence=0.0, records=keys, totals=tot,
                       matched_name=(db.records[main].get("names") or [main])[0],
                       evidence=f"name on file ({(db.records[main].get('names') or [main])[0]}), no H-1B filings")
        elif keys:
            any_init = sum(c["approved"] for c in tot["uscis_initial_by_fy"].values())
            s_uscis, s_lca = thresholds()
            tier = ("strong" if window_uscis(db, tot) >= s_uscis and window_lca(db, tot) >= s_lca
                    else "some" if any_init >= 1 or tot["lca_tech"] >= 1 else "not_found")
            main = max(keys, key=lambda k: db.records[k].get("lca_total", 0))
            how = "alias" if how == "exact" and (q != q0 or q0 in aliases) else how  # incl. one you confirmed
            if how == "exact" and q0 not in aliases and common_word(company):
                how, conf = "exact_common", 0.90  # one common word: same name, maybe not the same company
            names = [n for k in keys for n in db.records[k].get("names", [])]
            res.update(tier=tier, evidence=_evidence(db, tot), totals=tot, records=keys,
                       match=how, confidence=conf,
                       matched_name=(db.records[main].get("names") or [main])[0],
                       flags=[DECLINE_FLAG] if declining(db, tot) else [],
                       decline=decline_signals(db, tot),
                       merged=[] if q0 in aliases else merged_employers(db, keys),
                       mixed_names=[] if q0 in aliases else tot["mixed_names"],
                       cap_exempt_maybe=cap_exempt_maybe(company, names, tot["naics"], ov, tot.get("naics_counts")),
                       pin=db._canon(normalize(main)))
        else:
            res["evidence"] = "no H-1B record matched"
    allow = {_key(n, aliases) for n in ov["allow"]}
    deny = {_key(n, aliases) for n in ov["deny"]}
    if q and q in deny:
        res.update(tier="deny", evidence=f"override: deny; {res['evidence']}")
    elif q and q in allow:
        res.update(tier="strong", evidence=f"override: allow; {res['evidence']}")
    return res


def merged_employers(db, keys):
    """The distinct employers a match adds together, when there are 2+ of
    them across 2+ FEINs: [{key, names, fein_count}], else []. Names that
    differ only in legal suffixes or d.b.a. text share a key, so they are one
    employer; records joined on purpose by company_aliases.json don't count."""
    by = {}
    for k in keys:
        nk = normalize(k)
        if nk in db.aliases:  # you grouped these yourself
            continue
        r = db.records[k]
        e = by.setdefault(nk, {"key": nk, "names": [], "fein_count": 0})
        e["names"] += [n for n in r.get("names", []) if n not in e["names"]]
        e["fein_count"] += r.get("fein_count", len(r.get("fein") or []))
    if len(by) < 2 or sum(e["fein_count"] for e in by.values()) < 2:
        return []
    return sorted(by.values(), key=lambda e: -e["fein_count"])


def merged_label(res, show=2):
    """"⚠ merged 3 employers (A; B; +1 more)" for a review line ("" if not merged)."""
    m = res.get("merged") or []
    if not m:
        return ""
    names = [e["names"][0] if e["names"] else e["key"] for e in m]
    more = f"; +{len(names) - show} more" if len(names) > show else ""
    return f"⚠ merged {len(m)} employers ({'; '.join(names[:show])}{more})"


def mixed_label(res):
    """"⚠ FEIN names differ (Globex, Inc. vs Initech LLC)" ("" if none)."""
    m = res.get("mixed_names") or []
    return f"⚠ FEIN names differ ({res['matched_name']} vs {'; '.join(m[:2])})" if m else ""


def match_label(res):
    """"match:exact 1.00" — how sure we are WHO this is (apart from the tier)."""
    if not res.get("match") or res["match"] == "no_db":
        return "match:none"
    return f"match:{res['match']} {res['confidence']:.2f}"


def unconfirmed(res, aliases=None):
    """True when a match needs a human check: the posting company is one common
    English word and company_aliases.json has no entry for it. Any confidence,
    exact matches included: a one-word brand can equal an unrelated filer's
    name. `auto_apply.py sponsor-confirm NAME` adds the alias."""
    if not res.get("match") or res["match"] in ("no_db", "empty"):
        return False
    if not common_word(res["company"]):
        return False
    aliases = load_aliases() if aliases is None else aliases
    return normalize(split_dba(res["company"] or "")[0]) not in aliases


UNCONFIRMED = "⚠ match unconfirmed"


def confirm(res, mode="main", path=None, aliases=None):
    """Save your answer to "is this the right company?" in company_aliases.json
    and return the {variant: canonical} pairs written.
      main: "<name>" -> the main matched employer (the one with most LCAs)
      all:  "<name>" and every matched employer's key -> one group key (the
            name), so a merged match keeps all its employers and FEINs.
            Employers you already aliased elsewhere are left alone."""
    if not res.get("pin"):
        raise ValueError(f"no match to confirm for {res.get('company')!r}")
    variant = normalize(split_dba(res["company"] or "")[0])
    if mode == "main":
        pairs = {variant: res["pin"]}
    elif mode == "all":
        aliases = load_aliases() if aliases is None else aliases
        pairs = {variant: variant}
        for k in res["records"]:
            nk = normalize(k)
            if nk != variant and nk not in aliases:
                pairs[nk] = variant
    else:
        raise ValueError(f"mode must be main or all, not {mode!r}")
    pin_aliases(pairs, path)
    _CACHE.clear()  # the DB holds the old aliases
    return pairs


def denied(company, overrides=None):
    """True if the company is on the "deny" override list (no sponsors.json needed)."""
    aliases = load_aliases()
    ov = load_overrides() if overrides is None else overrides
    return _key(company, aliases) in {_key(n, aliases) for n in ov["deny"]}


def gate(res, policy_=None):
    """None (keep), "flag" (keep, add no_h1b_history) or "skip" under SPONSOR_POLICY.
    Without sponsors.json nothing is flagged or skipped except a deny override."""
    p = policy_ or policy()
    if res["tier"] == "deny":
        return None if p == "off" else "skip"
    if res["tier"] != "not_found" or res["match"] == "no_db" or p == "off":
        return None
    return "skip" if p == "strict" else "flag"


def short(res):
    """One review-line label: H1B:strong (FY25–FY26: USCIS init 54 (FY25=14 FY26=40), tech LCA 220 (...))."""
    if res["match"] == "no_db":
        return "H1B:? (sponsors.json not built)"
    if res["tier"] == "not_found" and not res["totals"]:
        return "H1B:not_found"
    return f"H1B:{res['tier']} ({res['evidence']})"


if __name__ == "__main__":
    for name in sys.argv[1:]:
        print(json.dumps(lookup(name), indent=1, ensure_ascii=False))


EXPORT_COLS = ["company_key", "legal_name", "aliases", "tier", "uscis_initial", "tech_lca", "wage_1", "wage_2",
               "declining", "cap_exempt_maybe", "built_date"]


def export_rows(db=None, overrides=None):
    """One row per employer (company key, aliases applied) for the daily
    task: every employer with an H-1B record (tier strong / some), every
    cap_exempt_maybe employer whatever its tier, and your allow / deny
    overrides. USCIS initial approvals and tech LCAs count the same window as
    the "strong" tier."""
    db = load_db() if db is None else db
    if db is None:
        return []
    ov = load_overrides() if overrides is None else overrides
    allow = {_key(n, db.aliases) for n in ov["allow"]}
    deny = {_key(n, db.aliases) for n in ov["deny"]}
    s_uscis, s_lca = thresholds()
    variants = defaultdict(set)
    for v, c in db.aliases.items():
        if not str(v).startswith("_"):
            variants[c].add(v)
    out = []
    for c, keys in db.by_key.items():
        tot = _sum(db, keys)
        any_init = sum(x["approved"] for x in tot["uscis_initial_by_fy"].values())
        u, lca = window_uscis(db, tot), window_lca(db, tot)
        tier = ("strong" if u >= s_uscis and lca >= s_lca else "some" if any_init >= 1 or tot["lca_tech"] >= 1
                else "not_found")
        tier = "deny" if c in deny else "strong" if c in allow else tier
        main = max(keys, key=lambda k: db.records[k].get("lca_total", 0))
        names = [n for k in keys for n in db.records[k].get("names", [])]
        legal = (db.records[main].get("names") or [main])[0]
        exempt = cap_exempt_maybe(legal, names, tot["naics"], ov, tot.get("naics_counts"))
        if tier == "not_found" and not exempt:
            continue
        out.append({"company_key": c, "legal_name": legal,
                    "aliases": "; ".join(sorted(variants.get(c, set()) - {c})),
                    "tier": tier, "uscis_initial": u, "tech_lca": lca,
                    "wage_1": tot["lca_tech_wage1"], "wage_2": tot["lca_tech_wage2"],
                    "declining": "yes" if declining(db, tot) else "no",
                    "cap_exempt_maybe": "yes" if exempt else "no",
                    "built_date": db.meta.get("build_date", "")})
    return sorted(out, key=lambda r: r["company_key"])


def export_csv(path, db=None, overrides=None):
    """Write the rows to path atomically (temp file, then rename). Returns the count."""
    import csv
    import io
    import tempfile
    rows = export_rows(db, overrides)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLS)
    w.writeheader()
    w.writerows(rows)
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as fh:
            fh.write(buf.getvalue())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return len(rows)
