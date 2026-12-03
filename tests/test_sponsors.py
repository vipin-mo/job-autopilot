"""H-1B sponsor history: builder (DOL xlsx + USCIS tsv), lookup matching,
tiers, SPONSOR_POLICY gate, overrides, and the discover/auto_apply hooks.
All employers, FEINs and counts are made up."""
import argparse
import json
import zipfile
from xml.sax.saxutils import escape

import pytest

import auto_apply
from sponsors import build_db, lookup as L, xlsx
from job_scout.runner import discover

NO_OV = {"allow": [], "deny": [], "everify": {}}


# ---------------------------------------------------------------- builder

def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def make_xlsx(path, rows):
    """A minimal workbook: strings inline, numbers as <v>, plus a styled blank row."""
    out = []
    for r, row in enumerate(rows, 1):
        cells = []
        for c, v in enumerate(row):
            ref = f"{_col(c)}{r}"
            if isinstance(v, (int, float)):
                cells.append(f'<c r="{ref}"><v>{v}</v></c>')
            elif v != "":
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(v)}</t></is></c>')
        out.append(f'<row r="{r}">{"".join(cells)}</row>')
    n = len(rows) + 1
    out.append(f'<row r="{n}"><c r="A{n}" s="1"/><c r="C{n}" s="1"/></row>')
    sheet = ('<?xml version="1.0" encoding="UTF-8"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             'spreadsheetml/2006/main"><sheetData>' + "".join(out) + "</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/worksheets/sheet1.xml", sheet)


DOL_HEADER = ["CASE_NUMBER", "CASE_STATUS", "DECISION_DATE", "VISA_CLASS", "SOC_CODE", "EMPLOYER_NAME",
              "TRADE_NAME_DBA", "EMPLOYER_FEIN", "PW_WAGE_LEVEL", "JOB_TITLE", "WORKSITE_CITY", "WORKSITE_STATE"]
# 46295 = 2026-09-30, 46200 = 2026-06-27
DOL_ROWS = [
    ["I-1", "Certified", 46295, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I",
     "Software Engineer", "SPRINGFIELD", "il"],
    ["I-2", "Certified", 46200, "H-1B", "15-1252.00", "Globex Inc", "", "11-1111111", "III",
     "software  engineer", "Springfield,", "IL"],
    ["I-3", "Certified", 46200, "H-1B", "13-1111.00", "Globex Web Services LLC", "", "11-1111111", "II",
     "Analyst", "Shelbyville", "IL"],
    ["I-4", "Certified - Withdrawn", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"],
    ["I-5", "Denied", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"],
    ["I-6", "Certified", 46200, "E-3 Australian", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"],
    ["I-7", "Certified", 46200, "H-1B", "15-1211.00", "Initech LLC", "Initech Cloud", "22-2222222", "II"],
    ["I-8", "Certified", "not a date", "H-1B", "15-1211.00", "Initech LLC", "", "22-2222222", "IV"],
    ["I-9", "Certified", 46200, "H-1B", "15-1211.00", "", "", "33-3333333", "I"],
]


def write_uscis(path, rows):
    header = ["Line by line", "Fiscal Year    ", "Employer (Petitioner) Name", "Tax ID", "Industry (NAICS) Code",
              "New Employment Approval", "New Employment Denial", "Continuation Approval"]
    text = "\n".join("\t".join(map(str, r)) for r in [header] + rows) + "\n"
    path.write_text(text, encoding="utf-16")


@pytest.fixture
def built(tmp_path):
    make_xlsx(tmp_path / "lca.xlsx", [DOL_HEADER] + DOL_ROWS)
    write_uscis(tmp_path / "u2025.csv", [
        [1, 2025, "GLOBEX INC", "1111", "54", 3, 1, 9],
        [2, 2025, "HOOLI LLC", "4444", "54", 2, 0, 0],
        [3, 2025, "", "5555", "54", 1, 0, 0],
    ])
    write_uscis(tmp_path / "u2026.csv", [
        [1, 2026, "GLOBEX, INC.", "1111", "54", 4, 0, 0],
        [2, 2026, "HOOLI LLC DBA HOOLI SEARCH", "4444", "54", 1, 0, 0],
    ])
    db, fails = build_db.build([tmp_path / "lca.xlsx"], [tmp_path / "u2025.csv", tmp_path / "u2026.csv"])
    return db, fails


def test_xlsx_reader_streams_rows_and_dates(tmp_path):
    make_xlsx(tmp_path / "a.xlsx", [["A", "B"], ["x", 46295], ["", 1]])
    rows = xlsx.iter_rows(tmp_path / "a.xlsx")
    assert next(rows) == ["A", "B"]
    assert list(rows) == [{"A": "x", "B": "46295"}, {"A": "", "B": "1"}, {"A": "", "B": ""}]
    assert xlsx.excel_date("46295") == "2026-09-30"
    assert xlsx.excel_date("2026-01-02 00:00:00") == "2026-01-02"
    assert xlsx.excel_date("9/30/2026") == "2026-09-30"
    assert xlsx.excel_date("soon") is None


def test_builder_counts_dol(built):
    db, _ = built
    g = db["globex"]
    assert g["lca_total"] == 3                 # certified H-1B only (not denied, not E-3)
    assert g["lca_withdrawn"] == 1             # counted separately
    assert g["lca_tech"] == 2                  # SOC 15-*
    assert g["lca_tech_entry"] == 1            # wage level I/II
    assert g["last_seen"] == "2026-09-30"
    assert g["fein"] == ["111111111"]
    assert "Globex Web Services LLC" in g["names"]   # merged by FEIN
    assert "globex web services" not in db           # not a record of its own
    assert g["fein_count"] == 1
    assert g["top_titles"] == [["Software Engineer", 2], ["Analyst", 1]]   # case/space-blind
    assert g["top_cities"] == [["Springfield, IL", 2], ["Shelbyville, IL", 1]]
    assert g["lca_tech_by_fy"] == {"2026": 2}         # 2026-06-27 and 2026-09-30 are FY2026
    assert db["_meta"]["lca_quarters"] == {"2026": [3, 4]}
    assert db["_meta"]["wage_level_rows"] > 0
    i = db["initech"]
    assert i["lca_tech"] == 2 and i["lca_tech_entry"] == 1 and "Initech Cloud" in i["names"]


def test_builder_joins_uscis_and_reports_failures(built):
    db, fails = built
    assert db["globex"]["uscis_initial_by_fy"] == {"2025": {"approved": 3, "denied": 1},
                                                   "2026": {"approved": 4, "denied": 0}}
    h = db["hooli"]                                  # USCIS only, DBA name kept as a variant
    assert h["lca_total"] == 0 and h["uscis_initial_by_fy"]["2026"]["approved"] == 1
    assert "HOOLI SEARCH" in h["names"]
    assert db["_meta"]["uscis_fys"] == [2026, 2025]
    reasons = {r for (_, r) in fails.count}
    assert "no employer name" in reasons and "bad DECISION_DATE (row kept)" in reasons
    assert db["_meta"]["rows"]["lca.xlsx"]["blank"] == 1


def test_builder_counts_a_case_once_across_quarters_with_newest_status(tmp_path):
    old = ["I-1", "Certified", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"]
    new = ["I-1", "Certified - Withdrawn", 46295, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"]
    other = ["I-2", "Certified", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"]
    make_xlsx(tmp_path / "LCA_FY2026_Q1.xlsx", [DOL_HEADER, old, other])
    make_xlsx(tmp_path / "LCA_FY2026_Q2.xlsx", [DOL_HEADER, new])
    db, _ = build_db.build([tmp_path / "LCA_FY2026_Q1.xlsx", tmp_path / "LCA_FY2026_Q2.xlsx"], [])
    g = db["globex"]
    assert (g["lca_total"], g["lca_withdrawn"], g["lca_tech"]) == (1, 1, 1)
    assert db["_meta"]["rows"]["LCA_FY2026_Q1.xlsx"]["duplicate_case"] == 1


def test_uscis_tax_id_never_joins_different_names(tmp_path):
    """USCIS "Tax ID" is only the FEIN's last 4 digits: it only picks between
    records whose NAME already matches, never joins two names by itself."""
    rows = [["C-1", "Certified", 46295, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111234", "II"],
            ["C-2", "Certified", 46295, "H-1B", "15-1252.00", "Initech LLC", "", "22-2221234", "II"]]
    make_xlsx(tmp_path / "lca.xlsx", [DOL_HEADER] + rows)
    write_uscis(tmp_path / "u.csv", [
        [1, 2026, "VANDELAY INDUSTRIES", "1234", "54", 7, 0, 0],   # same last 4 as both, no name match
        [2, 2026, "INITECH LLC", "1234", "54", 2, 0, 0],
        [3, 2026, "PIED PIPER INC", "5555", "54", 3, 0, 0],        # two USCIS-only employers, same last 4
        [4, 2026, "HOOLI LLC", "5555", "54", 4, 0, 0],
    ])
    db, _ = build_db.build([tmp_path / "lca.xlsx"], [tmp_path / "u.csv"])
    approved = {k: v["uscis_initial_by_fy"].get("2026", {}).get("approved", 0)
                for k, v in db.items() if k != "_meta"}
    assert approved == {"globex": 0, "initech": 2, "vandelay industries": 7, "pied piper": 3, "hooli": 4}
    assert db["vandelay industries"]["lca_total"] == 0 and db["vandelay industries"]["names"] == ["VANDELAY INDUSTRIES"]


def test_uscis_tax_id_breaks_a_tie_between_same_name_records(tmp_path):
    # two DOL employers whose names normalize the same but sit on different FEINs
    rows = [["T-1", "Certified", 46295, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111234", "II"],
            ["T-2", "Certified", 46295, "H-1B", "15-1252.00", "Globex Holdings", "Globex", "33-3335678", "II"]]
    make_xlsx(tmp_path / "lca.xlsx", [DOL_HEADER] + rows)
    write_uscis(tmp_path / "u.csv", [[1, 2026, "GLOBEX", "5678", "54", 6, 0, 0]])
    db, _ = build_db.build([tmp_path / "lca.xlsx"], [tmp_path / "u.csv"])
    assert db["globex holdings"]["uscis_initial_by_fy"]["2026"]["approved"] == 6
    assert "2026" not in db["globex"]["uscis_initial_by_fy"]


def test_builder_orders_files_by_data_period_not_name(tmp_path, capsys):
    # the file NAMED like the older quarter holds the newer data: its status wins
    old = ["I-1", "Certified", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"]
    new = ["I-1", "Certified - Withdrawn", 46295, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "I"]
    make_xlsx(tmp_path / "LCA_FY2026_Q4.xlsx", [DOL_HEADER, old])
    make_xlsx(tmp_path / "LCA_FY2026_Q3.xlsx", [DOL_HEADER, new])
    db, _ = build_db.build([tmp_path / "LCA_FY2026_Q4.xlsx", tmp_path / "LCA_FY2026_Q3.xlsx"], [])
    g = db["globex"]
    assert (g["lca_total"], g["lca_withdrawn"]) == (0, 1)
    assert db["_meta"]["dol_order"] == [["LCA_FY2026_Q3.xlsx", "2026-09-30"], ["LCA_FY2026_Q4.xlsx", "2026-06-27"]]
    assert db["_meta"]["rows"]["LCA_FY2026_Q4.xlsx"]["duplicate_case"] == 1
    assert "newest data first: LCA_FY2026_Q3.xlsx (to 2026-09-30)" in capsys.readouterr().out


def test_scan_dates_reads_one_column_fast(tmp_path):
    make_xlsx(tmp_path / "lca.xlsx", [DOL_HEADER] + DOL_ROWS)
    header, latest = xlsx.scan_dates(tmp_path / "lca.xlsx", "DECISION_DATE")
    assert header[:3] == ["CASE_NUMBER", "CASE_STATUS", "DECISION_DATE"] and latest == "2026-09-30"
    assert xlsx.scan_dates(tmp_path / "lca.xlsx", "NO_SUCH")[1] is None
    assert [xlsx._letters(i) for i in (0, 25, 26, 97)] == ["A", "Z", "AA", "CT"]
    assert all(xlsx._col(xlsx._letters(i)) == i for i in range(200))


def test_builder_stops_without_case_number(tmp_path):
    header = [h for h in DOL_HEADER if h != "CASE_NUMBER"]
    make_xlsx(tmp_path / "nocase.xlsx", [header, DOL_ROWS[0][1:]])
    with pytest.raises(SystemExit, match=r"nocase.xlsx: missing required column\(s\) \['CASE_NUMBER'\]"):
        build_db.build([tmp_path / "nocase.xlsx"], [])


def test_fiscal_year():
    assert build_db.fiscal_year("2025-10-01") == (2026, 1)
    assert build_db.fiscal_year("2026-03-31") == (2026, 2)
    assert build_db.fiscal_year("2026-04-01") == (2026, 3)
    assert build_db.fiscal_year("2026-09-30") == (2026, 4)


def test_builder_fails_loudly_on_missing_columns(tmp_path):
    make_xlsx(tmp_path / "bad.xlsx", [["CASE_STATUS", "EMPLOYER_NAME"], ["Certified", "Globex"]])
    with pytest.raises(SystemExit, match="missing required column"):
        build_db.build([tmp_path / "bad.xlsx"], [])


# ---------------------------------------------------------------- lookup

def rec(names, tech=0, uscis=None, total=None, fein=()):
    return {"names": names, "fein": list(fein), "lca_total": tech if total is None else total,
            "lca_withdrawn": 0, "lca_tech": tech, "lca_tech_entry": 0,
            "uscis_initial_by_fy": {fy: {"approved": n, "denied": 0} for fy, n in (uscis or {}).items()},
            "last_seen": "2026-09-30"}


DATA = {
    "_meta": {"uscis_fys": [2026, 2025, 2024]},
    "acme ai": rec(["Acme AI, Inc."], tech=12),
    "acme computing": rec(["Acme Computing LLC"], tech=0, uscis={"2026": 1}),
    "globex": rec(["Globex, Inc.", "Globex Web Services LLC"], tech=3),
    "globex holdings": rec(["Globex Holdings"], uscis={"2026": 2}),
    "openthing": rec(["OpenThing Inc"], uscis={"2026": 5}),
    "both signals": rec(["Both Signals Inc"], tech=10, uscis={"2026": 3, "2025": 2}),
    "initech technologies": rec(["Initech Technologies, Inc."], tech=1),
    "vandelay industries": rec(["Vandelay Industries"], uscis={"2024": 40}),
    "hooli labs": rec(["Hooli Labs"], tech=1),
    "hooli": rec(["HOOLI"], total=4),               # LCAs, but none in tech
    "labs": rec(["Labs Inc"], tech=50),
    "dunder mifflin paper": rec(["Dunder Mifflin Paper Co"], tech=10),
    "piedpiper systems": rec(["PiedPiper Systems"], tech=1),
    "piedpiper software": rec(["PiedPiper Software"], tech=1),
}


@pytest.fixture
def db():
    return L.DB(json.loads(json.dumps(DATA)), aliases={"gws": "globex", "acme": "acme ai"})


def look(db, name, ov=NO_OV):
    return L.lookup(name, db=db, overrides=ov)


def test_exact_and_alias(db):
    r = look(db, "Acme AI, Inc.")
    assert (r["match"], r["confidence"], r["matched_name"]) == ("exact", 1.0, "Acme AI, Inc.")
    r = look(db, "GWS")
    assert r["match"] == "alias" and r["matched_name"] == "Globex, Inc."


def test_scale_ai_is_not_scale_computing(db):
    # brand + "AI" must not match brand + "Computing" (and vice versa)
    assert look(db, "Acme AI")["records"] == ["acme ai"]
    assert look(db, "Acme Computing")["records"] == ["acme computing"]
    assert look(db, "Acme Robotics")["tier"] == "not_found"
    assert look(db, "Acme Robotics")["match"] is None


def test_spacing_and_fein_group(db):
    r = look(db, "Open Thing")
    assert r["match"] == "spacing" and r["confidence"] == 0.99 and r["records"] == ["openthing"]
    r = look(db, "Globex Web Services")
    assert r["match"] == "fein_group" and r["records"] == ["globex"] and r["confidence"] == 0.97


def test_brand_match_only_when_unambiguous(db):
    r = look(db, "Initech")
    assert r["match"] == "brand" and r["records"] == ["initech technologies"] and r["confidence"] == 0.95
    assert look(db, "PiedPiper")["match"] is None     # two candidates: no match


def test_fuzzy_needs_two_words_same_first_word_and_high_ratio(db):
    r = look(db, "Dunder Mifflin Papers")
    assert r["match"] == "fuzzy" and 0.92 <= r["confidence"] < 1.0
    assert look(db, "Dunder Miffin Pulp")["match"] is None        # ratio too low
    assert look(db, "Wunder Mifflin Paper")["match"] is None      # first word differs
    assert look(db, "Lab")["match"] is None                       # a lone short word never fuzzy-matches
    assert look(db, "Labz")["match"] is None
    assert L.fuzzy_candidates(db, "ai", 5, floor=0.0) == []


def test_tier_thresholds(db, monkeypatch):
    monkeypatch.delenv("SPONSOR_STRONG_USCIS", raising=False)
    monkeypatch.delenv("SPONSOR_STRONG_LCA", raising=False)
    assert look(db, "Both Signals")["tier"] == "strong"       # 5 approvals in FY26/25 AND 10 tech LCAs
    assert look(db, "Acme AI")["tier"] == "some"              # 12 tech LCAs, but no USCIS approvals
    assert look(db, "OpenThing")["tier"] == "some"            # 5 approvals, but no tech LCAs
    assert look(db, "Globex")["tier"] == "some"               # 3 tech LCAs
    assert look(db, "Globex Holdings")["tier"] == "some"      # 2 approvals
    assert look(db, "Vandelay Industries")["tier"] == "some"  # 40 approvals, but only in FY24
    assert look(db, "Hooli")["tier"] == "not_found"           # LCAs, none in tech
    assert look(db, "Hooli")["totals"]["lca_total"] == 4
    monkeypatch.setenv("SPONSOR_STRONG_USCIS", "6")
    assert look(db, "Both Signals")["tier"] == "some"
    monkeypatch.setenv("SPONSOR_STRONG_USCIS", "5")
    monkeypatch.setenv("SPONSOR_STRONG_LCA", "11")
    assert look(db, "Both Signals")["tier"] == "some"


def test_evidence_and_short_label(db):
    r = look(db, "Acme AI")
    # old build: no quarters recorded (all tech LCAs count), no wage data
    assert r["evidence"] == "FY25–FY26: USCIS init 0 (FY25=0 FY26=0), tech LCA 12 (all years)"
    assert L.short(r) == "H1B:some (FY25–FY26: USCIS init 0 (FY25=0 FY26=0), tech LCA 12 (all years))"
    assert L.match_label(r) == "match:exact 1.00" and L.match_label(look(db, "Nobody Here")) == "match:none"
    assert L.short(look(db, "Nobody Here")) == "H1B:not_found"


TREND = {
    "_meta": {"uscis_fys": [2026, 2025], "lca_quarters": {"2024": [4], "2025": [1, 2, 3, 4], "2026": [1, 2, 3, 4]},
              "wage_level_rows": 100},
    "falling": dict(rec(["Falling Inc"], tech=160), lca_tech_by_fy={"2025": 120, "2026": 40}, lca_tech_entry=30),
    "half": dict(rec(["Half Inc"], tech=30), lca_tech_by_fy={"2025": 20, "2026": 10}),
    "small": dict(rec(["Small Inc"], tech=12), lca_tech_by_fy={"2025": 9, "2026": 3}),
    "rising": dict(rec(["Rising Inc"], tech=50), lca_tech_by_fy={"2025": 10, "2026": 40}),
}


def test_declining_flag_and_trend_evidence():
    db = L.DB(json.loads(json.dumps(TREND)), aliases={})
    r = look(db, "Falling")
    assert r["flags"] == ["h1b_declining"]
    assert r["evidence"] == "FY25–FY26: USCIS init 0 (FY25=0 FY26=0), tech LCA 160 (FY25=120 FY26=40 ↓), entry I/II=30"
    assert look(db, "Half")["flags"] == []          # exactly 50%: not below
    assert look(db, "Small")["flags"] == []         # FY25 under 10
    assert look(db, "Rising")["flags"] == []
    assert "↓" not in look(db, "Rising")["evidence"]


WINDOW = {
    "_meta": {"uscis_fys": [2026, 2025, 2024],
              "lca_quarters": {"2024": [1, 2, 3, 4], "2025": [1, 2, 3, 4], "2026": [1, 2, 3, 4]}},
    "old lcas": dict(rec(["Old Lcas Inc"], tech=40), lca_tech_by_fy={"2024": 38, "2025": 2},
                     uscis_initial_by_fy={"2026": {"approved": 9, "denied": 0}}),
    "both now": dict(rec(["Both Now Inc"], tech=12), lca_tech_by_fy={"2025": 4, "2026": 8},
                     uscis_initial_by_fy={"2025": {"approved": 5, "denied": 0}}),
}


def test_strong_counts_both_signals_in_the_same_window():
    data = json.loads(json.dumps(WINDOW))
    db = L.DB(data, aliases={})
    assert db.window == ["2025", "2026"]
    r = look(db, "Old Lcas")              # 40 tech LCAs in all, but only 2 in FY25–FY26
    assert r["tier"] == "some" and r["evidence"].startswith("FY25–FY26: USCIS init 9 (FY25=0 FY26=9), tech LCA 2 (")
    assert look(db, "Both Now")["tier"] == "strong"
    data["_meta"]["lca_quarters"]["2026"] = [1, 2, 3]   # FY2026 not fully loaded: its 8 don't count
    r = look(L.DB(data, aliases={}), "Both Now")
    assert r["tier"] == "some" and "tech LCA 4 (FY25=4; FY26 partial, not counted)" in r["evidence"]


def u(fy25, fy26):
    return {"2025": {"approved": fy25, "denied": 0}, "2026": {"approved": fy26, "denied": 0}}


USCIS_TREND = {
    "_meta": {"uscis_fys": [2026, 2025, 2024], "lca_quarters": {"2025": [1, 2, 3, 4], "2026": [1, 2, 3, 4]}},
    "dropping": dict(rec(["Dropping Inc"], tech=60), lca_tech_by_fy={"2025": 30, "2026": 30},
                     uscis_initial_by_fy=u(66, 4)),
    "both down": dict(rec(["Both Down Inc"], tech=200), lca_tech_by_fy={"2025": 150, "2026": 50},
                      uscis_initial_by_fy=u(40, 10)),
    "few": dict(rec(["Few Inc"], tech=20), lca_tech_by_fy={"2025": 10, "2026": 10}, uscis_initial_by_fy=u(9, 1)),
    "halved": dict(rec(["Halved Inc"], tech=20), lca_tech_by_fy={"2025": 10, "2026": 10},
                   uscis_initial_by_fy=u(20, 10)),
}


def test_declining_on_uscis_approvals_shows_which_signal():
    db = L.DB(json.loads(json.dumps(USCIS_TREND)), aliases={})
    r = look(db, "Dropping")
    assert r["flags"] == ["h1b_declining"] and r["decline"] == ["uscis"]
    assert r["evidence"].startswith("FY25–FY26: USCIS init 70 (FY25=66 FY26=4 ↓), tech LCA 60 (FY25=30 FY26=30)")
    r = look(db, "Both Down")
    assert r["decline"] == ["uscis", "lca"]
    assert "USCIS init 50 (FY25=40 FY26=10 ↓), tech LCA 200 (FY25=150 FY26=50 ↓)" in r["evidence"]
    assert look(db, "Few")["flags"] == []          # FY25 under 10
    assert look(db, "Halved")["flags"] == []       # exactly 50%: not below


def test_trend_needs_two_full_fiscal_years():
    data = json.loads(json.dumps(TREND))
    data["_meta"]["lca_quarters"]["2026"] = [1, 2]   # FY2026 half loaded
    db = L.DB(data, aliases={})
    r = look(db, "Falling")
    assert r["flags"] == [] and "tech LCA 120 (FY25=120; FY26 partial, not counted)" in r["evidence"]


def test_health_warns_on_old_data_and_missing_word_list(monkeypatch, tmp_path):
    import datetime as dt
    words = tmp_path / "words"
    words.write_text("lantern\n")
    monkeypatch.setattr(L, "WORDS_FILE", words)
    L._common_words.cache_clear()
    data = json.loads(json.dumps(DATA))
    data["_meta"]["build_date"] = "2026-07-01"
    db = L.DB(data, aliases={})
    try:
        assert L.health(db, dt.date(2026, 10, 29)) == []                 # 120 days: still fine
        (w,) = L.health(db, dt.date(2026, 10, 30))
        assert "121 days old (built 2026-07-01; over 120)" in w and "build_sponsors.sh" in w
        monkeypatch.setattr(L, "WORDS_FILE", tmp_path / "missing")
        L._common_words.cache_clear()
        (w,) = L.health(db, dt.date(2026, 7, 2))
        assert "missing" in w and L.UNCONFIRMED in w
    finally:
        L._common_words.cache_clear()


def test_common_word(monkeypatch, tmp_path):
    words = tmp_path / "words"
    words.write_text("lantern\nharbor\nGlobex\nkite\n")
    monkeypatch.setattr(L, "WORDS_FILE", words)
    L._common_words.cache_clear()
    try:
        assert L.common_word("Lantern") and L.common_word("Harbor, Inc.")
        assert not L.common_word("Globex")            # capitalized there: a proper noun
        assert not L.common_word("Lantern Works")     # two words
        monkeypatch.setattr(L, "WORDS_FILE", tmp_path / "missing")
        L._common_words.cache_clear()
        assert L.common_word("Lantern") is None
    finally:
        L._common_words.cache_clear()


def test_overrides(db):
    ov = {"allow": ["Brand New Startup"], "deny": ["Acme AI, Inc."], "everify": {"OpenThing, Inc.": "yes"}}
    assert look(db, "Brand New Startup", ov)["tier"] == "strong"
    assert look(db, "Brand New Startup", ov)["evidence"].startswith("override: allow")
    assert look(db, "ACME AI", ov)["tier"] == "deny"
    assert look(db, "Open Thing", ov)["everify"] == "unknown"   # override keys use company_key, not spacing
    assert look(db, "OpenThing", ov)["everify"] == "yes"
    assert L.denied("acme ai llc", ov) and not L.denied("Globex", ov)


def test_set_everify_replaces_any_spelling(tmp_path):
    f = tmp_path / "ov.json"
    L.set_everify("Globex, Inc.", "no", f)
    L.set_everify("GLOBEX", "yes", f)
    data = json.loads(f.read_text())
    assert data["everify"] == {"GLOBEX": "yes"} and data["allow"] == [] and data["deny"] == []
    with pytest.raises(ValueError):
        L.set_everify("Globex", "maybe", f)


def test_no_db_means_no_flag():
    r = L.lookup("Globex", db=None, overrides=NO_OV) if L.load_db() is None else None
    if r is None:
        pytest.skip("a sponsors.json exists in the test data dir")
    assert r["match"] == "no_db" and r["tier"] == "not_found"
    for p in L.POLICIES:
        assert L.gate(r, p) is None


@pytest.mark.parametrize("tier,policy,want", [
    ("strong", "strict", None), ("some", "strict", None), ("not_found", "strict", "skip"), ("deny", "strict", "skip"),
    ("strong", "balanced", None), ("some", "balanced", None), ("not_found", "balanced", "flag"),
    ("deny", "balanced", "skip"),
    ("strong", "off", None), ("not_found", "off", None), ("deny", "off", None),
])
def test_policy_gate(tier, policy, want):
    assert L.gate({"tier": tier, "match": "exact"}, policy) == want


def test_policy_setting(monkeypatch):
    monkeypatch.delenv("SPONSOR_POLICY", raising=False)
    assert L.policy() == "balanced"
    monkeypatch.setenv("SPONSOR_POLICY", "Strict")
    assert L.policy() == "strict"
    monkeypatch.setenv("SPONSOR_POLICY", "loose")
    with pytest.raises(SystemExit):
        L.policy()


# ---------------------------------------------------------------- pipeline hooks

def _job(n, company, posted="2026-11-20", source="tracker"):
    return {"company": company, "title": f"Engineer {n}", "url": f"https://example.com/{n}",
            "posted": posted, "source": source, "red_flags": []}


def test_sponsor_check_tags_flags_and_skips(db):
    jobs = [_job(1, "Acme AI"), _job(2, "Nobody Here"), _job(3, "Acme AI, Inc."), _job(4, "Denied Co")]
    ov = {"allow": [], "deny": ["Denied Co"], "everify": {}}
    calls = []

    def fake(c):
        calls.append(c)
        return L.lookup(c, db=db, overrides=ov)
    kept, skipped, results = discover.sponsor_check(jobs, "balanced", fake)
    assert [j["url"][-1] for j in kept] == ["1", "2", "3"]
    assert [(j["url"][-1], why) for j, why in skipped] == [("4", "H1B:deny (SPONSOR_POLICY=balanced)")]
    assert kept[0]["sponsor_tier"] == "some" and kept[0]["sponsor_match"]["how"] == "exact"
    assert kept[1]["red_flags"] == ["no_h1b_history"] and kept[1]["sponsor_tier"] == "not_found"
    assert "no_h1b_history" not in kept[0]["red_flags"]
    assert len(calls) == 4 and len(results) == 4      # one lookup per distinct company name

    kept, skipped, _ = discover.sponsor_check([_job(5, "Nobody Here")], "strict", fake)
    assert kept == [] and len(skipped) == 1


def test_screen_order_tier_first():
    jobs = [_job(1, "A", "2026-11-25"), _job(2, "B", "2026-11-01"), _job(3, "C", "2026-11-28"),
            _job(4, "D", "2026-11-28", "greenhouse/d"), _job(5, "E", "")]
    for j, t in zip(jobs, ["not_found", "strong", "some", "some", "strong"]):
        j["sponsor_tier"] = t
    assert [j["url"][-1] for j in discover.screen_order(jobs)] == ["2", "5", "4", "3", "1"]


def test_sponsor_check_adds_declining_flag():
    db = L.DB(json.loads(json.dumps(TREND)), aliases={})
    kept, _, _ = discover.sponsor_check([_job(1, "Falling")], "balanced", lambda c: L.lookup(c, db=db, overrides=NO_OV))
    assert kept[0]["red_flags"] == ["h1b_declining"] and kept[0]["sponsor_tier"] == "some"


@pytest.mark.parametrize("url,want", [
    ("https://boards.greenhouse.io/globex/jobs/123", "greenhouse:globex"),
    ("https://job-boards.greenhouse.io/Globex/jobs/123?gh_jid=123", "greenhouse:globex"),
    ("https://boards.greenhouse.io/embed/job_app?for=initech&token=1", "greenhouse:initech"),
    ("https://jobs.ashbyhq.com/hooli/8df4-aba8", "ashby:hooli"),
    ("https://jobs.lever.co/vandelay/abc", "lever:vandelay"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/X_R1", "workday:acme"),
    ("https://go.example.nyc/1q7?s=A", "go.example.nyc"),
    ("https://globex.greenhouse.io.example.net/jobs/1", "globex.greenhouse.io.example.net"),  # lookalike: just a host
    ("", "no link"),
])
def test_board_of(url, want):
    assert auto_apply.board_of(url) == want


def test_gating_flags_cover_sponsor_and_opt():
    assert {"no_h1b_history", "no_opt"} <= auto_apply.GATING_FLAGS


def test_review_line_shows_saved_tier_without_db():
    if L.load_db() is not None:
        pytest.skip("a sponsors.json exists in the test data dir")
    j = {"score": 70, "company": "Globex", "title": "SWE", "url": "https://job-boards.greenhouse.io/globex/jobs/1",
         "red_flags": [], "sponsor_tier": "some", "sponsor_evidence": "USCIS init FY26=2 FY25=0, tech LCA=3"}
    line = auto_apply.describe(j, sponsor=True)
    assert "H1B:some (USCIS init FY26=2 FY25=0, tech LCA=3)" in line and "E-Verify:?" in line
    assert "H1B" not in auto_apply.describe(j)


# ---------------------------------------------------------------- review warnings

REVIEW = {
    "_meta": {"uscis_fys": [2026, 2025], "lca_quarters": {"2025": [1, 2, 3, 4], "2026": [1, 2, 3, 4]},
              "wage_level_rows": 10},
    "lantern labs": dict(rec(["Lantern Labs, Inc."], tech=30), lca_tech_by_fy={"2025": 25, "2026": 5},
                         lca_tech_entry=7),
    "kite": dict(rec(["Kite LLC"], tech=4), lca_tech_by_fy={"2025": 2, "2026": 2}, lca_tech_entry=1),
    "harbor works": dict(rec(["Harbor Works Inc"], tech=4), lca_tech_by_fy={"2025": 2, "2026": 2}),
}


@pytest.fixture
def review_db(monkeypatch, tmp_path):
    words = tmp_path / "words"
    words.write_text("lantern\nkite\nharbor\nglobex\n")
    monkeypatch.setattr(L, "WORDS_FILE", words)
    L._common_words.cache_clear()
    db = L.DB(json.loads(json.dumps(REVIEW)), aliases={})
    monkeypatch.setattr(L, "load_db", lambda path=None: db)
    yield db
    L._common_words.cache_clear()


def _line(company):
    return auto_apply.describe({"score": 70, "company": company, "title": "SWE", "red_flags": [],
                                "url": "https://jobs.ashbyhq.com/x/1"}, sponsor=True)


def test_review_warns_on_inexact_one_common_word_match(review_db):
    line = _line("Lantern")                        # brand match, 0.95
    assert "⚠ match unconfirmed (Lantern Labs, Inc.)" in line


def test_review_no_warning_for_two_words_aliases_or_no_match(review_db):
    assert "unconfirmed" not in _line("Lantern Labs")     # two words
    assert "unconfirmed" not in _line("Harbor")           # no match at all ("works" is not generic)
    r = L.lookup("Lantern", db=review_db, overrides=NO_OV)
    assert L.unconfirmed(r, aliases={})
    assert not L.unconfirmed(r, aliases={"lantern": "lantern labs"})   # you added an alias
    assert not L.unconfirmed(L.lookup("Nobody", db=review_db, overrides=NO_OV), aliases={})


def test_exact_one_word_match_to_unrelated_filer_warns_until_confirmed(review_db, tmp_path, monkeypatch, capsys):
    # A one-word brand ("Kite") can be an EXACT match (1.0) to an unrelated
    # filer with the same name. It must be flagged until you confirm it.
    import company_key
    alias_file = tmp_path / "company_aliases.json"
    alias_file.write_text('{"_comment": "kept", "ia": "initech labs"}')
    monkeypatch.setattr(company_key, "aliases_path", lambda: alias_file)
    company_key._file_aliases.cache_clear()
    try:
        r = L.lookup("Kite", db=review_db, overrides=NO_OV)
        assert (r["match"], r["confidence"]) == ("exact_common", 0.90)   # same name, maybe not the same company
        assert "⚠ match unconfirmed (Kite LLC)" in _line("Kite")

        answers = iter(["n"])
        monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
        auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=["Kite"]))
        assert "not changed" in capsys.readouterr().out
        assert "kite" not in json.loads(alias_file.read_text())
        assert "unconfirmed" in _line("Kite")

        def eof(_prompt):
            raise EOFError
        monkeypatch.setattr("builtins.input", eof)
        auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=["Kite"]))
        assert "kite" not in json.loads(alias_file.read_text())

        monkeypatch.setattr("builtins.input", lambda _prompt: "y")
        auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=["Kite"]))
        out = capsys.readouterr().out
        assert out.index("Matched legal names") < out.index("Kite  (key")   # names list first, then the report
        assert "Kite LLC" in out and "alias saved: 'kite' -> 'kite'" in out
        saved = json.loads(alias_file.read_text())
        assert saved == {"_comment": "kept", "ia": "initech labs", "kite": "kite"}   # others kept
        assert "unconfirmed" not in _line("Kite")
    finally:
        company_key._file_aliases.cache_clear()


def test_confirm_refuses_without_a_match(review_db, capsys):
    with pytest.raises(SystemExit) as e:
        auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=["Nobody", "Here"]))
    assert e.value.code == 1 and "nothing to confirm" in capsys.readouterr().out


MERGED = {
    "_meta": {"uscis_fys": [2026, 2025]},
    "denverly technologies": rec(["Denverly Technologies, Inc. d.b.a. Zephyr"], tech=5, fein=["111111111"]),
    "poastly technologies": rec(["Poastly Technologies Inc.", "Poastly Technologies Inc DBA Zephyr Inc"],
                                tech=1, fein=["222222222"]),
    "acme": rec(["Acme, Inc."], tech=3, fein=["333333333"]),
    "acme inc": rec(["ACME INC"], tech=1, fein=["444444444"]),
    "globex east": rec(["Globex East LLC"], tech=2, fein=["555555555"]),
    "globex west": rec(["Globex West LLC"], tech=2, fein=["666666666"]),
}


def test_merged_employers_listed_and_warned(monkeypatch, capsys):
    db = L.DB(json.loads(json.dumps(MERGED)), aliases={})
    monkeypatch.setattr(L, "load_db", lambda path=None: db)
    r = L.lookup("Zephyr", db=db, overrides=NO_OV)        # a d.b.a. name shared by two FEINs
    assert r["match"] == "fein_group"
    assert [e["key"] for e in r["merged"]] == ["denverly technologies", "poastly technologies"]
    assert L.merged_label(r).startswith("⚠ merged 2 employers (Denverly Technologies")
    assert L.merged_label(r, show=1).endswith("; +1 more)")
    assert "⚠ merged 2 employers" in _line("Zephyr")
    auto_apply.cmd_sponsor(argparse.Namespace(company=["Zephyr"], json=False))
    out = capsys.readouterr().out
    assert "⚠ merged 2 employers" in out and "Poastly Technologies Inc." in out


def test_not_merged_when_names_differ_only_by_suffix_or_aliases_group_them():
    db = L.DB(json.loads(json.dumps(MERGED)), aliases={})
    r = L.lookup("Acme", db=db, overrides=NO_OV)          # "Acme, Inc." vs "ACME INC": one employer
    assert len(r["records"]) == 2 and r["merged"] == []
    db = L.DB(json.loads(json.dumps(MERGED)), aliases={"globex east": "globex", "globex west": "globex"})
    r = L.lookup("Globex", db=db, overrides=NO_OV)        # you grouped them with aliases
    assert len(r["records"]) == 2 and r["merged"] == []
    db = L.DB(json.loads(json.dumps(MERGED)), aliases={"zephyr": "zephyr"})
    assert L.lookup("Zephyr", db=db, overrides=NO_OV)["merged"] == []   # an alias for the name


def test_review_shows_trend_arrow_and_entry_count(review_db):
    line = _line("Lantern Labs")
    assert "tech LCA 30 (FY25=25 FY26=5 ↓)" in line and "entry I/II=7" in line
    assert "↓" not in _line("Kite") and "entry I/II=1" in _line("Kite")


# ---------------------------------------------------------------- confirming merged matches, batch confirm

@pytest.fixture
def confirm_env(monkeypatch, tmp_path):
    """Words list, a temp alias file, and a DB rebuilt with the current aliases
    on every load (as after a real write)."""
    import company_key
    words = tmp_path / "words"
    words.write_text("lantern\nkite\nharbor\n")
    monkeypatch.setattr(L, "WORDS_FILE", words)
    alias_file = tmp_path / "company_aliases.json"
    alias_file.write_text('{"_comment": "kept"}')
    monkeypatch.setattr(company_key, "aliases_path", lambda: alias_file)
    data = {**json.loads(json.dumps(REVIEW)), **{k: v for k, v in MERGED.items() if k != "_meta"}}
    monkeypatch.setattr(L, "load_db", lambda path=None: L.DB(json.loads(json.dumps(data))))
    L._common_words.cache_clear()
    company_key._file_aliases.cache_clear()
    monkeypatch.setattr(auto_apply, "TO_APPLY", tmp_path / "to_apply.json")
    monkeypatch.setattr(auto_apply, "DATA_DIR", tmp_path)
    yield alias_file
    L._common_words.cache_clear()
    company_key._file_aliases.cache_clear()


def _answers(monkeypatch, *answers):
    prompts, it = [], iter(answers)

    def fake(prompt):
        prompts.append(prompt)
        try:
            return next(it)
        except StopIteration:
            raise EOFError from None
    monkeypatch.setattr("builtins.input", fake)
    return prompts


def test_confirm_merged_all_keeps_the_whole_group(confirm_env, monkeypatch, capsys):
    prompts = _answers(monkeypatch, "a")
    assert auto_apply.confirm_one("Zephyr") == "saved"
    assert prompts == ["Is this the right company? [a]ll / [m]ain only / [n]o "]
    assert json.loads(confirm_env.read_text()) == {
        "_comment": "kept", "zephyr": "zephyr",
        "denverly technologies": "zephyr", "poastly technologies": "zephyr"}
    r = L.lookup("Zephyr", overrides=NO_OV)
    assert sorted(r["records"]) == ["denverly technologies", "poastly technologies"]   # both kept
    assert r["totals"]["lca_tech"] == 6 and r["totals"]["fein_count"] == 2
    assert r["merged"] == [] and not L.unconfirmed(r)
    assert "merged" not in _line("Zephyr")


def test_confirm_merged_main_only_and_no(confirm_env, monkeypatch):
    _answers(monkeypatch, "n")
    assert auto_apply.confirm_one("Zephyr") == "skipped"
    assert json.loads(confirm_env.read_text()) == {"_comment": "kept"}
    _answers(monkeypatch, "y")                      # not an option for a merged match
    assert auto_apply.confirm_one("Zephyr") == "skipped"
    _answers(monkeypatch, "m")
    assert auto_apply.confirm_one("Zephyr") == "saved"
    assert json.loads(confirm_env.read_text()) == {"_comment": "kept", "zephyr": "denverly technologies"}
    r = L.lookup("Zephyr", overrides=NO_OV)
    assert r["records"] == ["denverly technologies"] and r["merged"] == []


def test_confirm_all_leaves_employers_you_aliased_elsewhere(confirm_env, monkeypatch):
    confirm_env.write_text('{"poastly technologies": "poastly"}')
    import company_key
    company_key._file_aliases.cache_clear()
    r = L.lookup("Zephyr", overrides=NO_OV)
    pairs = L.confirm({**r, "records": ["denverly technologies", "poastly technologies"]}, "all")
    assert pairs == {"zephyr": "zephyr", "denverly technologies": "zephyr"}
    assert json.loads(confirm_env.read_text())["poastly technologies"] == "poastly"


def _feed(env_dir, queue, latest):
    (env_dir / "to_apply.json").write_text(json.dumps([{"company": c} for c in queue]))
    (env_dir / "raw").mkdir(exist_ok=True)
    (env_dir / "raw" / "latest.json").write_text(json.dumps({"jobs": [{"company": c} for c in latest]}))


def test_all_unconfirmed_goes_through_each_with_a_count(confirm_env, monkeypatch, capsys):
    _feed(confirm_env.parent, ["Kite"], ["Zephyr", "Zephyr", "Zephyr", "Kite", "Lantern", "Lantern Labs",
                                         "Zephyr Inc", "Harbor", ""])
    assert auto_apply.needs_confirm() == [("Zephyr", 3), ("Kite", 2), ("Lantern", 1), ("Zephyr Inc", 1)]
    prompts = _answers(monkeypatch, "a", "n", "y")
    auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=[], all_unconfirmed=True))
    out = capsys.readouterr().out
    assert "===== 1 of 4: Zephyr (3 job(s)) =====" in out and "===== 3 of 4: Lantern (1 job(s)) =====" in out
    assert "already settled by an earlier answer" in out          # "Zephyr Inc" after [a]ll for Zephyr
    assert "confirmed 2, skipped 1, already settled 1, of 4" in out
    assert len(prompts) == 3 and prompts[0].endswith("[n]o / [q]uit ") and prompts[1].endswith("[y/N] / [q]uit ")
    saved = json.loads(confirm_env.read_text())
    assert saved["zephyr"] == "zephyr" and saved["lantern"] == "lantern labs" and "kite" not in saved
    assert auto_apply.needs_confirm() == [("Kite", 2)]


def test_all_unconfirmed_q_quits_and_keeps_answers(confirm_env, monkeypatch, capsys):
    _feed(confirm_env.parent, [], ["Zephyr", "Zephyr", "Kite", "Lantern"])
    _answers(monkeypatch, "m", "q")
    auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=[], all_unconfirmed=True))
    out = capsys.readouterr().out
    assert "quit at 2 of 3; answers so far are saved" in out and "3 of 3" not in out
    assert json.loads(confirm_env.read_text()) == {"_comment": "kept", "zephyr": "denverly technologies"}
    _answers(monkeypatch)                                    # no input at all (EOF) also quits
    auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=[], all_unconfirmed=True))
    assert "quit at 1 of 2" in capsys.readouterr().out


def test_all_unconfirmed_with_nothing_to_do(confirm_env, capsys):
    _feed(confirm_env.parent, [], ["Lantern Labs", "Harbor"])
    auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=[], all_unconfirmed=True))
    assert "Nothing to confirm" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="--all-unconfirmed"):
        auto_apply.cmd_sponsor_confirm(argparse.Namespace(company=[], all_unconfirmed=False))


# ---------------------------------------------------------------- review fixes: bad names, FEIN groups, levels

def test_title_level():
    tl = build_db.title_level
    assert [tl(t) for t in ("Software Engineer I", "Associate Software Engineer", "New Grad SWE",
                            "Junior Developer", "Software Engineer 1")] == ["entry"] * 5
    assert [tl(t) for t in ("Senior Software Engineer", "Staff Engineer", "Engineering Manager",
                            "Software Engineer III", "Backend L4", "Senior Member of Technical Staff")] == ["senior"] * 6
    assert [tl(t) for t in ("Software Engineer II", "Member of Technical Staff", "Member of Design Staff",
                            "Software Engineer", "Data Scientist, II")] == ["unmarked"] * 5


def test_shares_base():
    assert build_db.shares_base("globex web services", "globex holdings")
    assert build_db.shares_base("initech", "initech labs us")
    assert build_db.shares_base("hooli services", "services")          # only generic words: can't tell
    assert build_db.shares_base("pied piper", "piedpiper")             # spacing
    assert not build_db.shares_base("chewbacca", "vandelay energy")
    assert not build_db.shares_base("globex", "initech")


def test_builder_fein_groups_bad_names_and_levels(tmp_path):
    rows = [
        # Globex: its own FEIN, plus one filing by "Vandelay Energy" under Globex's FEIN (a filing error)
        ["C-1", "Certified", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "459910", "11-1111111", "I",
         "Software Engineer I", "Springfield", "IL"],
        ["C-2", "Certified", 46200, "H-1B", "15-1252.00", "Globex, Inc.", "", "11-1111111", "II",
         "Senior Software Engineer", "Springfield", "IL"],
        ["C-3", "Certified", 46200, "H-1B", "15-1244.00", "VANDELAY ENERGY, INC.", "", "11-1111111", "II",
         "IT Asset Analyst", "Orlando", "FL"],
        ["C-4", "Certified", 46200, "H-1B", "17-2071.00", "Vandelay Energy, Inc.", "", "55-5555555", "III",
         "Electrical Engineer", "Orlando", "FL"],
        ["C-5", "Certified", 46200, "H-1B", "17-2071.00", "Vandelay Energy Inc", "", "55-5555555", "III",
         "Electrical Engineer", "Houston", "TX"],
        # Initech: a second legal name under its FEIN that has no group of its own (rename / error)
        ["C-6", "Certified", 46200, "H-1B", "15-1252.00", "Initech LLC", "Initech Cloud", "22-2222222", "II",
         "Member of Technical Staff", "Austin", "TX"],
        ["C-7", "Certified", 46200, "H-1B", "15-1252.00", "Initech LLC", "", "22-2222222", "I",
         "Software Engineer II", "Austin", "TX"],
        ["C-8", "Certified", 46200, "H-1B", "15-1252.00", "Tribex Robotics, Inc", "", "22-2222222", "I",
         "Software Engineer", "Austin", "TX"],
        # Hooli d.b.a. a different-looking trade name: linked by the filing, not flagged
        ["C-9", "Certified", 46200, "H-1B", "15-1252.00", "Hooli Holdings, Inc.", "Nucleus", "33-3333333", "I",
         "Software Engineer", "Palo Alto", "CA"],
        # a FEIN typed into the employer name field
        ["C-10", "Certified", 46200, "H-1B", "15-1252.00", "44-4444444", "", "44-4444444", "I",
         "Software Engineer", "Austin", "TX"],
    ]
    make_xlsx(tmp_path / "lca.xlsx", [DOL_HEADER] + rows)
    write_uscis(tmp_path / "u.csv", [[1, 2026, "STATE UNIVERSITY OF SPRINGFIELD", "9999", "61 - Educational Services", 2, 0, 0],
                                     [2, 2026, "GLOBEX INC", "1111", "54 - Professional", 1, 0, 0],
                                     [3, 2026, "77", "1234", "54 - Professional", 1, 0, 0]])
    db, fails = build_db.build([tmp_path / "lca.xlsx"], [tmp_path / "u.csv"])
    g, v, i, h = db["globex"], db["vandelay energy"], db["initech"], db["hooli holdings"]
    assert "459910" not in g["names"] and "VANDELAY ENERGY, INC." not in g["names"]
    assert (g["lca_total"], g["lca_tech"]) == (2, 2)                       # the misfiled filing moved out
    assert (v["lca_total"], v["lca_tech"], v["fein"]) == (3, 1, ["555555555"])
    assert db["_meta"]["rows"]["_fein_groups"]["moved_to_their_own_employer"] == 1
    assert i["mixed_names"] == ["Tribex Robotics, Inc"] and i["lca_tech"] == 3
    assert h["mixed_names"] == [] and "Nucleus" in h["names"]
    assert (g["lca_tech_wage1"], g["lca_tech_wage2"]) == (1, 1)
    assert g["tech_titles"] == {"entry": 1, "senior": 1, "unmarked": 0}
    assert i["tech_titles"] == {"entry": 0, "senior": 0, "unmarked": 3}   # MTS and "II" are unmarked
    assert db["state university of springfield"]["naics"] == ["61"] and g["naics"] == ["54"]
    reasons = {r for (_, r) in fails.count}
    assert "employer name has no letters" in reasons and "44 4444444" not in db
    assert "77" not in db                                                  # USCIS name with no letters
    assert db["_meta"]["rows"]["lca.xlsx"]["dba_without_letters"] == 1


# ---------------------------------------------------------------- match certainty, empty records, cap-exempt

CERT = {
    "_meta": {"uscis_fys": [2026, 2025], "wage_level_rows": 5},
    "kite": dict(rec(["Kite LLC"], tech=12, uscis={"2026": 6}, fein=["1"]),
                 lca_tech_wage1=2, lca_tech_wage2=3, tech_titles={"entry": 1, "senior": 8, "unmarked": 3}),
    "harbor": dict(rec(["HARBOR INC"], tech=0, total=0)),                       # USCIS-only, nothing filed
    "globex": dict(rec(["Globex, Inc."], tech=2, fein=["2"]), mixed_names=["Tribex Robotics, Inc"]),
    "springfield university": dict(rec(["Springfield University"], tech=1, fein=["3"])),
    "vandelay": dict(rec(["Vandelay LLC"], tech=1, fein=["4"]), naics=["61"]),
}


@pytest.fixture
def cert_db(monkeypatch, tmp_path):
    words = tmp_path / "words"
    words.write_text("kite\nharbor\n")
    monkeypatch.setattr(L, "WORDS_FILE", words)
    L._common_words.cache_clear()
    yield L.DB(json.loads(json.dumps(CERT)), aliases={})
    L._common_words.cache_clear()


def test_exact_common_word_is_not_certain(cert_db):
    r = look(cert_db, "Kite")
    assert (r["match"], r["confidence"]) == ("exact_common", 0.90)
    assert L.match_label(r) == "match:exact_common 0.90"
    assert r["tier"] == "strong"                       # who it is and how much they sponsor stay apart
    db = L.DB(json.loads(json.dumps(CERT)), aliases={"kite": "kite"})   # after sponsor-confirm
    assert (look(db, "Kite")["match"], look(db, "Kite")["confidence"]) == ("alias", 1.0)
    assert look(cert_db, "Kite LLC")["match"] == "exact_common"         # suffix stripped: still one word


def test_empty_record_is_not_a_match(cert_db):
    r = look(cert_db, "Harbor")
    assert (r["match"], r["confidence"], r["tier"]) == ("empty", 0.0, "not_found")
    assert r["evidence"] == "name on file (HARBOR INC), no H-1B filings"
    assert r["pin"] is None and not L.unconfirmed(r, aliases={})
    assert L.gate(r, "balanced") == "flag"


def test_evidence_splits_wage_levels_and_title_levels(cert_db):
    assert look(cert_db, "Kite")["evidence"] == (
        "FY25–FY26: USCIS init 6 (FY25=0 FY26=6), tech LCA 12 (all years), wage I=2 II=3, "
        "titles entry=1 senior=8 unmarked=3")


def test_mixed_fein_names_warn_until_aliased(cert_db):
    r = look(cert_db, "Globex")
    assert L.mixed_label(r) == "⚠ FEIN names differ (Globex, Inc. vs Tribex Robotics, Inc)"
    db = L.DB(json.loads(json.dumps(CERT)), aliases={"globex": "globex"})
    assert look(db, "Globex")["mixed_names"] == []


def test_cap_exempt_maybe(cert_db):
    assert look(cert_db, "Springfield University")["cap_exempt_maybe"]     # name pattern
    assert look(cert_db, "Vandelay")["cap_exempt_maybe"]                   # USCIS sector 61
    assert not look(cert_db, "Globex")["cap_exempt_maybe"]
    ov = {**NO_OV, "cap_exempt_maybe": ["Globex Inc"]}                      # your override list
    assert look(cert_db, "Globex", ov)["cap_exempt_maybe"]


def test_review_line_shows_match_and_tier_separately(cert_db, monkeypatch):
    monkeypatch.setattr(L, "load_db", lambda path=None: cert_db)
    line = _line("Kite")
    assert "match:exact_common 0.90 | H1B:strong (" in line and "⚠ match unconfirmed (Kite LLC)" in line
    assert "⚠ FEIN names differ" in _line("Globex")
    assert "cap_exempt_maybe: ask the employer" in _line("Springfield University")


@pytest.mark.parametrize("naics,counts,want", [
    (["54", "61"], {"54": 40, "61": 2}, False),     # a stray 61 in a big company's filings
    (["54", "61"], {"54": 3, "61": 9}, True),       # education is the main sector
    (["54", "61"], {"54": 5, "61": 5}, False),      # a tie is not "most"
    (["21", "31", "61"], None, False),              # an old build without counts: 61 must be the only sector
    (["61"], None, True),
])
def test_education_counts_only_as_the_main_sector(naics, counts, want):
    assert L.main_sector_is_education(naics, counts) is want


@pytest.mark.parametrize("name,want", [
    ("Springfield State University", True), ("Shelbyville Community College", True),
    ("Springfield General Hospital", True), ("Springfield National Laboratory", True),
    ("Globex Laboratories, Inc.", False), ("Initech Research Foundation", False), ("Globex Inc", False),
])
def test_cap_exempt_names(name, want):
    assert L.cap_exempt_maybe(name, [], ["54"], NO_OV, {"54": 10}) is want
