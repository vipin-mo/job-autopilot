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
  uscis_initial_by_fy  {FY: {approved, denied}} from "New Employment" petitions
                       (new hires, including change of status from F-1)
  last_seen       latest LCA decision date
An LCA (CASE_NUMBER) found in several quarterly files counts once, with
the status from the newest file. DOL name variants that share a FEIN are one employer. USCIS rows join an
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
from paths import DATA_DIR  # noqa: E402
from sponsors import xlsx  # noqa: E402

RAW = DATA_DIR / "sponsor_raw"
OUT = DATA_DIR / "sponsors.json"

DOL_REQUIRED = ("CASE_STATUS", "VISA_CLASS", "DECISION_DATE", "EMPLOYER_NAME", "EMPLOYER_FEIN", "SOC_CODE")
DOL_OPTIONAL = ("TRADE_NAME_DBA", "PW_WAGE_LEVEL", "CASE_NUMBER")
USCIS_COLS = {"fy": "Fiscal Year", "name": "Employer (Petitioner) Name", "tax": "Tax ID",
              "approved": "New Employment Approval", "denied": "New Employment Denial"}
MAX_NAMES, MAX_FEINS, MAX_FAIL_SAMPLES = 15, 10, 20


class Employer:
    __slots__ = ("names", "fein", "lca_total", "lca_withdrawn", "lca_tech", "lca_tech_entry", "uscis", "last_seen")

    def __init__(self):
        self.names = collections.Counter()
        self.fein = set()
        self.lca_total = self.lca_withdrawn = self.lca_tech = self.lca_tech_entry = 0
        self.uscis = {}
        self.last_seen = ""

    def absorb(self, o):
        self.names.update(o.names)
        self.fein |= o.fein
        for f in ("lca_total", "lca_withdrawn", "lca_tech", "lca_tech_entry"):
            setattr(self, f, getattr(self, f) + getattr(o, f))
        for fy, c in o.uscis.items():
            add_uscis(self, fy, c["approved"], c["denied"])
        self.last_seen = max(self.last_seen, o.last_seen)

    def primary_key(self):
        return normalize(split_dba(self.names.most_common(1)[0][0])[0]) if self.names else ""

    def name_keys(self):
        return {normalize(part) for n in self.names for part in split_dba(n)} - {""}

    def to_json(self):
        return {"names": [n for n, _ in self.names.most_common(MAX_NAMES)],
                "fein": sorted(self.fein)[:MAX_FEINS],
                "lca_total": self.lca_total, "lca_withdrawn": self.lca_withdrawn,
                "lca_tech": self.lca_tech, "lca_tech_entry": self.lca_tech_entry,
                "uscis_initial_by_fy": {fy: self.uscis[fy] for fy in sorted(self.uscis)},
                "last_seen": self.last_seen}


def add_uscis(emp, fy, approved, denied):
    c = emp.uscis.setdefault(str(fy), {"approved": 0, "denied": 0})
    c["approved"] += approved
    c["denied"] += denied


def _status(s):
    return re.sub(r"\s+", "", (s or "").lower())  # "Certified - Withdrawn" -> "certified-withdrawn"


def _fein(s):
    d = re.sub(r"\D", "", s or "")
    return d if len(d) == 9 else ""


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


def read_dol(path, groups, fails, stats, limit=None, show=3, seen_cases=None):
    rows = xlsx.iter_rows(path, columns=set(DOL_REQUIRED + DOL_OPTIONAL))
    header = next(rows)
    missing = [c for c in DOL_REQUIRED if c not in header]
    if missing:
        raise SystemExit(f"{path.name}: missing required column(s) {missing}; columns are {header}")
    src, samples, t0 = path.name, [], time.time()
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
        if not normalize(name):
            fails.add(src, "no employer name", {k: r.get(k, "") for k in ("CASE_STATUS", "EMPLOYER_FEIN", "SOC_CODE")})
            continue
        decided = xlsx.excel_date(r.get("DECISION_DATE"))
        if decided is None:
            fails.add(src, "bad DECISION_DATE (row kept)", {"EMPLOYER_NAME": name, "DECISION_DATE": r.get("DECISION_DATE")})
        fein = _fein(r.get("EMPLOYER_FEIN"))
        gid = f"fein:{fein}" if fein else f"name:{normalize(name)}"
        emp = groups.get(gid) or groups.setdefault(gid, Employer())
        emp.names[name] += 1
        dba = (r.get("TRADE_NAME_DBA") or "").strip()
        if dba and normalize(dba) and dba.upper() not in ("N/A", "NA", "NONE"):
            emp.names[dba] += 0  # a known variant, never the primary name
        if fein:
            emp.fein.add(fein)
        if status == "certified-withdrawn":
            emp.lca_withdrawn += 1
            st["kept_withdrawn"] += 1
        else:
            emp.lca_total += 1
            st["kept_certified"] += 1
            if (r.get("SOC_CODE") or "").strip().startswith("15-"):
                emp.lca_tech += 1
                if (r.get("PW_WAGE_LEVEL") or "").strip().upper() in ("I", "II"):
                    emp.lca_tech_entry += 1
        if decided and decided > emp.last_seen:
            emp.last_seen = decided
        if decided:
            st["first_decision"] = min(st.get("first_decision") or decided, decided)
            st["last_decision"] = max(st.get("last_decision") or decided, decided)
    if len(samples) < show:
        _show_sample(src, header, samples, DOL_REQUIRED + DOL_OPTIONAL)
    print(f"   {src}: {st['rows']:,} data rows ({st['blank']:,} blank) in {time.time() - t0:.0f}s; "
          f"decisions {st.get('first_decision')} .. {st.get('last_decision')}", flush=True)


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
            key = normalize(parts[0])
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
    print(f"\n== {src}: {len(header)} columns\n   " + ", ".join(header))
    for i, s in enumerate(samples, 1):
        print(f"   sample {i}: " + json.dumps(s, ensure_ascii=False))


def build(dol_files, uscis_files, limit=None):
    groups, fails, stats, seen_cases = {}, Failures(), {}, set()
    # newest file first: a case listed in two quarters (its status changed)
    # is counted once, with its latest status
    for p in sorted(dol_files, key=lambda x: x.name, reverse=True):
        read_dol(p, groups, fails, stats, limit=limit, seen_cases=seen_cases)
    db, uscis_only = merge_by_name(groups), set()
    for p in uscis_files:
        read_uscis(p, db, fails, stats, uscis_only)
    fys = sorted({int(fy) for e in db.values() for fy in e.uscis}, reverse=True)
    out = {k: e.to_json() for k, e in sorted(db.items())}
    out["_meta"] = {
        "build_date": dt.date.today().isoformat(),
        "sources": [p.name for p in list(dol_files) + list(uscis_files)],
        "rows": {k: dict(v) for k, v in stats.items()},
        "employers": len(db),
        "uscis_fys": fys,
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


if __name__ == "__main__":
    main()
