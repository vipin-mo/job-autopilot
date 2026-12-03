"""$JOBSEARCH_DIR/h1b-sponsors.csv from a tiny made-up sponsors DB."""
import csv

from sponsors import lookup

META = {"build_date": "2026-11-30", "uscis_fys": [2026, 2025],
        "lca_quarters": {"2025": [1, 2, 3, 4], "2026": [1, 2, 3, 4]}}


def rec(name, uscis=(0, 0), lca=(0, 0), naics=("54",), w1=0, w2=0):
    return {"names": [name], "lca_total": sum(lca), "lca_tech": sum(lca), "lca_tech_wage1": w1, "lca_tech_wage2": w2,
            "lca_tech_by_fy": {"2025": lca[0], "2026": lca[1]}, "naics": list(naics),
            "uscis_initial_by_fy": {"2025": {"approved": uscis[0], "denied": 0}, "2026": {"approved": uscis[1], "denied": 0}}}


DB = lookup.DB({"_meta": META,
                "globex": rec("Globex Inc", uscis=(20, 30), lca=(40, 60), w1=5, w2=9),
                "initech": rec("Initech LLC", uscis=(0, 1)),
                "hooli": rec("Hooli Corp", uscis=(30, 5), lca=(50, 10)),                   # falling
                "springfield university": rec("Springfield University", naics=("61",)),    # no filings, cap-exempt
                "vandelay": rec("Vandelay Industries"),                                    # nothing: left out
                "umbrella": rec("Umbrella Corp")},                                          # nothing, but allowed
               aliases={"globex systems": "globex"})
OV = {"allow": ["Umbrella"], "deny": ["Initech"], "everify": {}, "cap_exempt_maybe": [], "board_aliases": {}}


def test_rows():
    rows = {r["company_key"]: r for r in lookup.export_rows(DB, OV)}
    assert set(rows) == {"globex", "initech", "hooli", "springfield university", "umbrella"}
    g = rows["globex"]
    assert (g["tier"], g["uscis_initial"], g["tech_lca"], g["wage_1"], g["wage_2"]) == ("strong", 50, 100, 5, 9)
    assert g["aliases"] == "globex systems" and g["legal_name"] == "Globex Inc" and g["built_date"] == "2026-11-30"
    assert rows["initech"]["tier"] == "deny" and rows["umbrella"]["tier"] == "strong"          # overrides
    assert rows["hooli"]["declining"] == "yes" and g["declining"] == "no"
    su = rows["springfield university"]
    assert su["tier"] == "not_found" and su["cap_exempt_maybe"] == "yes"                         # kept anyway


def test_csv_written_atomically(tmp_path):
    n = lookup.export_csv(tmp_path / "h1b-sponsors.csv", DB, OV)
    with (tmp_path / "h1b-sponsors.csv").open(newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert n == len(rows) == 5 and list(rows[0]) == lookup.EXPORT_COLS
    assert not list(tmp_path.glob(".*.tmp"))
