#!/usr/bin/env python3
"""Build data/sponsors.json from the public H-1B records you downloaded.

  python job_scout/sponsors/build_db.py          (or: bash scripts/build_sponsors.sh)

Inputs (download by hand, see README "H-1B sponsor history"):
  data/sponsor_raw/dol/*.xlsx    DOL OFLC LCA disclosure data (one row per LCA)
  data/sponsor_raw/uscis/*.csv   USCIS H-1B Employer Data Hub (one row per
                                 employer per fiscal year; UTF-16, tab-separated)

Per employer:
  lca_total       certified H-1B LCAs           lca_withdrawn  certified-withdrawn ones
  lca_tech        certified, SOC code 15-*      lca_tech_entry tech LCAs at wage level I/II
  lca_tech_by_fy  {FY: tech LCAs} by decision date (FY starts Oct 1)
  lca_tech_wage1 / lca_tech_wage2   tech LCAs at prevailing-wage level I / II
  tech_titles     tech LCA titles by level: entry (says I, 1, Associate, New Grad,
                  Junior...), senior (Senior, Staff, Lead, III, Manager...), unmarked
  top_titles, top_cities   most common job titles / worksites (to check a match)
  mixed_names     legal names filed under the same FEIN that share no main
                  word with the main name (a rename, or a filing error)
  naics           USCIS industry sectors ("61" = educational services)
  naics_counts    {sector: USCIS rows filed under it} (the main sector = most rows)
  uscis_initial_by_fy  {FY: {approved, denied}} from "New Employment" petitions
                       (new hires, including change of status from F-1)
  last_seen       latest LCA decision date
An LCA (CASE_NUMBER) found in several quarterly files counts once, with
the status from the newest file (newest by the latest DECISION_DATE inside
it, not by file name). DOL name variants that share a FEIN are one employer, except a legal name
that is another FEIN's main name (a filing under the wrong FEIN): those
filings move to that employer. Names with no letters (an industry code
typed into the trade-name field) are dropped. USCIS rows join an
employer by name (USCIS publishes only the last 4 FEIN digits, used to pick
between same-named employers). Aliases are NOT applied here: lookup.py
applies profile/company_aliases.json at read time, so editing it needs no rebuild.

Rebuild every quarter when DOL publishes new data. Stdlib only.
"""
import argparse
import collections
import csv
import datetime as dt
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "job_scout"))
from company_key import normalize, split_dba  # noqa: E402
import paths  # noqa: E402
from paths import DATA_DIR  # noqa: E402
from sponsors import xlsx  # noqa: E402

RAW = DATA_DIR / "sponsor_raw"
OUT = DATA_DIR / "sponsors.json"

# CASE_NUMBER is required: without it a case listed in two quarterly files
# would be counted twice
DOL_REQUIRED = ("CASE_NUMBER", "CASE_STATUS", "VISA_CLASS", "DECISION_DATE", "EMPLOYER_NAME", "EMPLOYER_FEIN",
                "SOC_CODE")
DOL_OPTIONAL = ("TRADE_NAME_DBA", "PW_WAGE_LEVEL", "JOB_TITLE", "WORKSITE_CITY", "WORKSITE_STATE")
USCIS_COLS = {"fy": "Fiscal Year", "name": "Employer (Petitioner) Name", "tax": "Tax ID",
              "approved": "New Employment Approval", "denied": "New Employment Denial"}
USCIS_NAICS = "Industry (NAICS) Code"
# Words too common to show two names are the same company ("Globex Services"
# and "Initech Services" share nothing that matters).
BASE_STOP = {"and", "of", "the", "for", "us", "usa", "america", "americas", "north", "group", "services",
             "service", "holdings", "international", "technologies", "technology", "tech", "systems",
             "solutions", "company", "global", "worldwide", "enterprises", "enterprise", "consulting",
             "software", "labs", "lab", "ai", "na", "corp", "inc", "llc"}
_SENIOR = re.compile(r"(?i)\b(senior|sr|staff|principal|lead|manager|director|head|chief|vp|president|architect|"
                     r"distinguished|fellow|iii|iv|v|vi|[3-9]|l[4-9]|level [3-9])\b")
_ENTRY = re.compile(r"(?i)\b(i|1|associate|new grad(uate)?|graduate|junior|jr|entry|early career|"
                    r"university grad(uate)?|level [1]|l[12])\b")
MAX_NAMES, MAX_FEINS, MAX_FAIL_SAMPLES = 15, 10, 20
TOP_TITLES, TOP_CITIES = 5, 3


class Employer:
    __slots__ = ("names", "fein", "lca_total", "lca_withdrawn", "lca_tech", "lca_tech_entry", "uscis", "last_seen",
                 "tech_by_fy", "titles", "cities", "wage1", "wage2", "levels", "mixed", "naics")

    def __init__(self):
        self.names = collections.Counter()
        self.fein = set()
        self.lca_total = self.lca_withdrawn = self.lca_tech = self.lca_tech_entry = 0
        self.uscis = {}
        self.last_seen = ""
        self.tech_by_fy = collections.Counter()
        self.titles = {}  # casefolded title -> [title as first written, count]
        self.cities = collections.Counter()
        self.wage1 = self.wage2 = 0
        self.levels = collections.Counter()  # tech titles: entry / senior / unmarked
        self.mixed = []
        self.naics = collections.Counter()   # USCIS industry sector -> rows filed under it

    def add_title(self, title, n=1):
        t = " ".join((title or "").split())
        if t:
            e = self.titles.setdefault(t.casefold(), [t, 0])
            e[1] += n

    def absorb(self, o):
        self.names.update(o.names)
        self.fein |= o.fein
        self.tech_by_fy.update(o.tech_by_fy)
        self.cities.update(o.cities)
        for t, n in o.titles.values():
            self.add_title(t, n)
        for f in ("lca_total", "lca_withdrawn", "lca_tech", "lca_tech_entry", "wage1", "wage2"):
            setattr(self, f, getattr(self, f) + getattr(o, f))
        self.levels.update(o.levels)
        self.mixed += [m for m in o.mixed if m not in self.mixed]
        self.naics.update(o.naics)
        for fy, c in o.uscis.items():
            add_uscis(self, fy, c["approved"], c["denied"])
        self.last_seen = max(self.last_seen, o.last_seen)

    def primary_key(self):
        return normalize(split_dba(self.names.most_common(1)[0][0])[0]) if self.names else ""

    def name_keys(self):
        return {normalize(part) for n in self.names for part in split_dba(n)} - {""}

    def filings(self):
        return self.lca_total + self.lca_withdrawn

    def to_json(self):
        titles = sorted(self.titles.values(), key=lambda e: (-e[1], e[0]))[:TOP_TITLES]
        return {"names": [n for n, _ in self.names.most_common(MAX_NAMES)],
                "fein": sorted(self.fein)[:MAX_FEINS], "fein_count": len(self.fein),
                "lca_total": self.lca_total, "lca_withdrawn": self.lca_withdrawn,
                "lca_tech": self.lca_tech, "lca_tech_entry": self.lca_tech_entry,
                "lca_tech_wage1": self.wage1, "lca_tech_wage2": self.wage2,
                "tech_titles": {k: self.levels[k] for k in ("entry", "senior", "unmarked")},
                "lca_tech_by_fy": {fy: self.tech_by_fy[fy] for fy in sorted(self.tech_by_fy)},
                "mixed_names": self.mixed[:MAX_NAMES], "naics": sorted(self.naics),
                "naics_counts": dict(sorted(self.naics.items())),
                "top_titles": [[t, n] for t, n in titles],
                "top_cities": [[c, n] for c, n in self.cities.most_common(TOP_CITIES)],
                "uscis_initial_by_fy": {fy: self.uscis[fy] for fy in sorted(self.uscis)},
                "last_seen": self.last_seen}


def add_uscis(emp, fy, approved, denied):
    c = emp.uscis.setdefault(str(fy), {"approved": 0, "denied": 0})
    c["approved"] += approved
    c["denied"] += denied


def has_letters(s):
    """A name needs at least one letter: "459910" is an industry code, not a name."""
    return bool(re.search(r"[A-Za-z]", s or ""))


def title_level(title):
    """"senior", "entry" or "unmarked" from the words of a job title. "II" and
    titles with no level ("Member of Technical Staff") are unmarked."""
    # "Member of Technical Staff" is a title with no level, not a Staff engineer
    t = re.sub(r"(?i)\bmember of (the )?(\w+ )?staff\b", " ", title or "")
    if _SENIOR.search(t):
        return "senior"
    if _ENTRY.search(t):
        return "entry"
    return "unmarked"


def shares_base(a, b):
    """Do two normalized names share a main word ("globex com services" /
    "globex web services": yes; "initech" / "vandelay energy": no)? Also yes when
    one is the other without spaces, or either has only generic words."""
    wa, wb = set(a.split()) - BASE_STOP, set(b.split()) - BASE_STOP
    if not wa or not wb or wa & wb:
        return True
    fa, fb = a.replace(" ", ""), b.replace(" ", "")
    return fa in fb or fb in fa


def _status(s):
    return re.sub(r"\s+", "", (s or "").lower())  # "Certified - Withdrawn" -> "certified-withdrawn"


def _fein(s):
    d = re.sub(r"\D", "", s or "")
    return d if len(d) == 9 else ""


def fiscal_year(iso):
    """US federal fiscal year (starts Oct 1) and its quarter: "2025-10-01" -> (2026, 1)."""
    y, m = int(iso[:4]), int(iso[5:7])
    return (y + 1, (m - 10) // 3 + 1) if m >= 10 else (y, (m + 2) // 3 + 1)


def _int(s):
    s = (s or "").strip().replace(",", "")
    return int(float(s)) if s else 0


class Failures:
    def __init__(self):
        self.count = collections.Counter()
        self.samples = []

    def add(self, source, reason, row):
        self.count[(source, reason)] += 1
        if len(self.samples) < MAX_FAIL_SAMPLES:
            self.samples.append((source, reason, row))


def _show_sample(source, header, samples, keep):
    print(f"\n== {source}: {len(header)} columns")
    print("   " + ", ".join(header))
    for i, s in enumerate(samples, 1):
        # only the columns this builder uses: the DOL rows also carry contact
        # people's names, emails and phones, which have no business on screen
        print(f"   sample {i}: " + json.dumps({k: s.get(k, "") for k in keep}, ensure_ascii=False))


def read_dol(path, groups, fails, stats, limit=None, show=3, seen_cases=None, quarters=None):
    rows = xlsx.iter_rows(path, columns=set(DOL_REQUIRED + DOL_OPTIONAL))
    header = next(rows)
    missing = [c for c in DOL_REQUIRED if c not in header]
    if missing:
        raise SystemExit(f"{path.name}: missing required column(s) {missing}; columns are {header}")
    src, samples, t0 = path.name, [], time.time()
    quarters = set() if quarters is None else quarters
    st = stats.setdefault(src, collections.Counter())
    for n, r in enumerate(rows, 1):
        if len(samples) < show:
            samples.append(r)
            if len(samples) == show:
                _show_sample(src, header, samples, DOL_REQUIRED + DOL_OPTIONAL)
        if limit and n > limit:
            break
        if not any(v.strip() for v in r.values()):
            st["blank"] += 1  # formatted but empty rows below the data
            continue
        st["rows"] += 1
        case = (r.get("CASE_NUMBER") or "").strip()
        if not case:
            st["no_case_number"] += 1  # kept, but can't be checked for duplicates
        if case and seen_cases is not None:
            if case in seen_cases:  # same LCA in an earlier-read (newer) file
                st["duplicate_case"] += 1
                continue
            seen_cases.add(case)
        if n % 200000 == 0:
            print(f"   {src}: {n:,} rows ({time.time() - t0:.0f}s)", flush=True)
        if (r.get("VISA_CLASS") or "").strip().upper() != "H-1B":
            st["other_visa"] += 1
            continue
        status = _status(r.get("CASE_STATUS"))
        if status not in ("certified", "certified-withdrawn"):
            st["not_certified"] += 1
            continue
        name = (r.get("EMPLOYER_NAME") or "").strip()
        if not normalize(name) or not has_letters(name):
            fails.add(src, "no employer name" if not normalize(name) else "employer name has no letters",
                      {k: r.get(k, "") for k in ("CASE_STATUS", "EMPLOYER_NAME", "EMPLOYER_FEIN", "SOC_CODE")})
            continue
        decided = xlsx.excel_date(r.get("DECISION_DATE"))
        if decided is None:
            fails.add(src, "bad DECISION_DATE (row kept)", {"EMPLOYER_NAME": name, "DECISION_DATE": r.get("DECISION_DATE")})
        fein = _fein(r.get("EMPLOYER_FEIN"))
        nk = normalize(split_dba(name)[0])
        gid = f"fein:{fein}" if fein else f"name:{nk}"
        subs = groups.get(gid) or groups.setdefault(gid, {})
        emp = subs.get(nk) or subs.setdefault(nk, Employer())  # one per legal name in the FEIN group
        emp.names[name] += 1
        dba = (r.get("TRADE_NAME_DBA") or "").strip()
        if dba and normalize(dba) and has_letters(dba) and dba.upper() not in ("N/A", "NA", "NONE"):
            emp.names[dba] += 0  # a known variant, never the primary name
        elif dba and not has_letters(dba):
            st["dba_without_letters"] += 1
        if fein:
            emp.fein.add(fein)
        if decided:
            fy, q = fiscal_year(decided)
            quarters.add((fy, q))
        if status == "certified-withdrawn":
            emp.lca_withdrawn += 1
            st["kept_withdrawn"] += 1
        else:
            emp.lca_total += 1
            st["kept_certified"] += 1
            emp.add_title(r.get("JOB_TITLE"))
            city = " ".join((r.get("WORKSITE_CITY") or "").split()).strip(" ,.;")
            state = (r.get("WORKSITE_STATE") or "").strip(" ,.").upper()
            if city:
                emp.cities[f"{city.title()}, {state}" if state else city.title()] += 1
            wage = (r.get("PW_WAGE_LEVEL") or "").strip().upper()
            if wage:
                st["wage_level_present"] += 1
            if (r.get("SOC_CODE") or "").strip().startswith("15-"):
                emp.lca_tech += 1
                emp.levels[title_level(r.get("JOB_TITLE"))] += 1
                if decided:
                    emp.tech_by_fy[str(fy)] += 1
                if wage in ("I", "II"):
                    emp.lca_tech_entry += 1
                    if wage == "I":
                        emp.wage1 += 1
                    else:
                        emp.wage2 += 1
        if decided and decided > emp.last_seen:
            emp.last_seen = decided
        if decided:
            st["first_decision"] = min(st.get("first_decision") or decided, decided)
            st["last_decision"] = max(st.get("last_decision") or decided, decided)
    if len(samples) < show:
        _show_sample(src, header, samples, DOL_REQUIRED + DOL_OPTIONAL)
    print(f"   {src}: {st['rows']:,} data rows ({st['blank']:,} blank) in {time.time() - t0:.0f}s; "
          f"decisions {st.get('first_decision')} .. {st.get('last_decision')}", flush=True)


def resolve_fein_groups(groups, stats):
    """{gid: {legal-name key: Employer}} -> {gid: Employer}. In each FEIN
    group the name with most filings is the main one. Another legal name
    that shares a main word with it is a variant. One that doesn't, and is
    the main name of a different FEIN group, was filed under the wrong FEIN:
    its filings move there. Anything else stays, listed in mixed_names."""
    main = {gid: max(subs, key=lambda nk: (subs[nk].filings(), nk)) for gid, subs in groups.items() if subs}
    owner = {}
    for gid, nk in main.items():
        if nk not in owner or groups[gid][nk].filings() > groups[owner[nk]][nk].filings():
            owner[nk] = gid
    out = {gid: groups[gid][nk] for gid, nk in main.items()}
    st = stats.setdefault("_fein_groups", collections.Counter())
    for gid, subs in groups.items():
        for nk, emp in subs.items():
            if nk == main[gid]:
                continue
            if shares_base(nk, main[gid]):
                out[gid].absorb(emp)
            elif nk in owner and owner[nk] != gid:
                emp.fein = set()  # the FEIN on these filings is the other company's
                out[owner[nk]].absorb(emp)
                st["moved_to_their_own_employer"] += emp.filings()
            else:
                mixed = [n for n, c in emp.names.most_common() if c > 0][:1]
                out[gid].absorb(emp)
                out[gid].mixed += [m for m in mixed if m not in out[gid].mixed]
                st["mixed_name_groups"] += 1
    return out


def merge_by_name(groups):
    """{primary key: Employer}; FEIN groups whose main name normalizes the same are one."""
    out = {}
    for emp in groups.values():
        k = emp.primary_key()
        if not k:
            continue
        if k in out:
            out[k].absorb(emp)
        else:
            out[k] = emp
    return out


def read_uscis(path, db, fails, stats, uscis_only, show=3):
    src = path.name
    st = stats.setdefault(src, collections.Counter())
    index = collections.defaultdict(list)  # name key -> record keys
    for k, emp in db.items():
        for nk in emp.name_keys():
            index[nk].append(k)
    with open(path, encoding="utf-16", newline="") as f:
        rd = csv.reader(f, delimiter="\t")
        header = [h.strip() for h in next(rd)]
        missing = [c for c in USCIS_COLS.values() if c not in header]
        if missing:
            raise SystemExit(f"{src}: missing column(s) {missing}; columns are {header}")
        col = {k: header.index(v) for k, v in USCIS_COLS.items()}
        naics_col = header.index(USCIS_NAICS) if USCIS_NAICS in header else None
        samples = []
        for row in rd:
            row = [c.strip() for c in row]
            if not any(row):
                continue
            st["rows"] += 1
            if len(samples) < show and col["name"] < len(row) and row[col["name"]]:
                samples.append(dict(zip(header, row)))
            get = lambda k: row[col[k]] if col[k] < len(row) else ""  # noqa: E731
            name = get("name")
            parts = split_dba(name)
            parts = [x for x in parts if has_letters(x)]
            key = normalize(parts[0]) if parts else ""
            if not key:
                st["no_name"] += 1
                if any(_int(get(k)) for k in ("approved", "denied")):
                    fails.add(src, "no employer name", {"Fiscal Year": get("fy"), "Tax ID": get("tax"),
                                                         "approved": get("approved"), "denied": get("denied")})
                continue
            try:
                fy, approved, denied = int(get("fy")), _int(get("approved")), _int(get("denied"))
            except ValueError:
                fails.add(src, "bad number", {"name": name, "fy": get("fy"),
                                              "approved": get("approved"), "denied": get("denied")})
                continue
            cands = index.get(key) or []
            if len(cands) > 1:
                tax = re.sub(r"\D", "", get("tax"))
                by_tax = [c for c in cands if tax and any(f.endswith(tax) for f in db[c].fein)]
                cands = by_tax or ([key] if key in cands else cands)
            if cands:
                tkey = cands[0]
            else:  # no LCA employer by this name: a USCIS-only record
                tkey = key
                db[key] = Employer()
                index[key].append(key)
                uscis_only.add(key)
            target = db[tkey]
            if tkey in uscis_only:
                st["uscis_only"] += 1
                target.names[name] += 1
            else:
                st["joined_dol"] += 1
                target.names[name] += 0  # a known variant; the DOL name stays primary
            for p in parts[1:]:
                target.names[p] += 0
            add_uscis(target, fy, approved, denied)
            if naics_col is not None and naics_col < len(row):
                m = re.match(r"\s*(\d{2})", row[naics_col])
                if m:
                    target.naics[m.group(1)] += 1
    print(f"\n== {src}: {len(header)} columns\n   " + ", ".join(header))
    for i, s in enumerate(samples, 1):
        print(f"   sample {i}: " + json.dumps(s, ensure_ascii=False))


def dol_periods(dol_files):
    """{file: latest DECISION_DATE in it}: the data period each file covers,
    whatever it is called. Stops at once if a file lacks a required column."""
    out = {}
    for p in dol_files:
        header, latest = xlsx.scan_dates(p, "DECISION_DATE")
        missing = [c for c in DOL_REQUIRED if c not in header]
        if missing:
            raise SystemExit(f"{p.name}: missing required column(s) {missing}; columns are {header}")
        if latest is None:  # unusual sheet XML: read the column the slow way
            rows = xlsx.iter_rows(p, columns={"DECISION_DATE"})
            next(rows)
            latest = max((d for d in (xlsx.excel_date(r["DECISION_DATE"]) for r in rows) if d), default=None)
        out[p] = latest
    return out


def build(dol_files, uscis_files, limit=None):
    groups, fails, stats, seen_cases, quarters = {}, Failures(), {}, set(), set()
    # newest data first, by the latest decision date inside each file (not
    # its name): a case listed in two quarters (its status changed) is
    # counted once, with its latest status
    periods = dol_periods(dol_files)
    order = sorted(dol_files, key=lambda x: (periods[x] or "", x.name), reverse=True)
    if order:
        print("DOL files, newest data first: " + ", ".join(f"{p.name} (to {periods[p]})" for p in order))
    for p in order:
        read_dol(p, groups, fails, stats, limit=limit, seen_cases=seen_cases, quarters=quarters)
    db, uscis_only = merge_by_name(resolve_fein_groups(groups, stats)), set()
    for p in uscis_files:
        read_uscis(p, db, fails, stats, uscis_only)
    fys = sorted({int(fy) for e in db.values() for fy in e.uscis}, reverse=True)
    out = {k: e.to_json() for k, e in sorted(db.items())}
    out["_meta"] = {
        "build_date": dt.date.today().isoformat(),
        "sources": [p.name for p in list(dol_files) + list(uscis_files)],
        "dol_order": [[p.name, periods[p]] for p in order],
        "rows": {k: dict(v) for k, v in stats.items()},
        "employers": len(db),
        "uscis_fys": fys,
        # DOL fiscal quarters with decisions: the trend flag only compares full years
        "lca_quarters": {str(fy): sorted(q for f, q in quarters if f == fy) for fy in sorted({f for f, _ in quarters})},
        "wage_level_rows": sum(v.get("wage_level_present", 0) for v in stats.values()),
        "parse_failures": {f"{s}: {r}": n for (s, r), n in fails.count.items()},
    }
    return out, fails


def report(db, fails, top=30):
    rows = sorted(((k, v) for k, v in db.items() if k != "_meta"), key=lambda kv: -kv[1]["lca_tech"])[:top]
    fys = db["_meta"]["uscis_fys"][:2]
    print(f"\nTop {top} employers by tech LCAs (certified, SOC 15-*); USCIS initial approvals FY{'/'.join(map(str, fys))}:")
    print(f"{'#':>3} {'tech LCA':>8} {'entry':>6} {'USCIS':>6}  employer")
    for i, (k, v) in enumerate(rows, 1):
        u = sum(v["uscis_initial_by_fy"].get(str(fy), {}).get("approved", 0) for fy in fys)
        print(f"{i:>3} {v['lca_tech']:>8,} {v['lca_tech_entry']:>6,} {u:>6,}  {v['names'][0] if v['names'] else k}")
    total = sum(fails.count.values())
    print(f"\nRows that failed to parse: {total}")
    for (s, r), n in sorted(fails.count.items()):
        print(f"   {n:>6,}  {s}: {r}")
    for s, r, row in fails.samples:
        print(f"   e.g. {s}: {r}: {json.dumps(row, ensure_ascii=False)}")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--raw", type=Path, default=RAW, help="folder holding dol/ and uscis/")
    p.add_argument("--out", type=Path, default=OUT)
    p.add_argument("--limit", type=int, help="read only this many rows per DOL file (quick test)")
    args = p.parse_args()
    dol = sorted((args.raw / "dol").glob("*.xlsx"))
    uscis = sorted((args.raw / "uscis").glob("*.csv"))
    if not dol and not uscis:
        sys.exit(f"no input files in {args.raw}/dol (*.xlsx) or {args.raw}/uscis (*.csv)")
    print(f"DOL files: {[x.name for x in dol]}\nUSCIS files: {[x.name for x in uscis]}")
    db, fails = build(dol, uscis, limit=args.limit)
    args.out.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")))
    report(db, fails)
    print(f"\nwrote {args.out} ({db['_meta']['employers']:,} employers, "
          f"{args.out.stat().st_size / 2**20:.1f} MB)")
    js = paths.jobsearch_dir()   # the daily task's sponsor list ($JOBSEARCH_DIR/h1b-sponsors.csv)
    if js and js.is_dir() and args.out == OUT:
        from sponsors import lookup
        lookup._CACHE.clear()
        n = lookup.export_csv(js / "h1b-sponsors.csv")
        print(f"wrote h1b-sponsors.csv ({n:,} employers) in JOBSEARCH_DIR")


if __name__ == "__main__":
    main()
