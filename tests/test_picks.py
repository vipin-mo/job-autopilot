"""Daily Gmail picks import (picks.py). Everything here is made up: a fake
JobSearch folder with a tracker CSV and a daily report."""
import csv
import json
from types import SimpleNamespace

import pytest

import off_site
import picks

COLS = ["date_found", "company", "title", "location", "link", "track", "resume", "fit_score", "sponsorship",
        "status", "notes"]
REPORT = """# Job picks — 2026-12-03

## Picks (3)

| # | Role | Company | Location | Link | Fit | Why | Resume | Sponsorship | Level flag |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Software Engineer I | Globex | Austin TX | [LinkedIn](https://www.linkedin.com/jobs/view/111/) · [Globex Ashby](https://jobs.ashbyhq.com/globex/1a2b) | 8 | x | Backend/SWE | Known sponsor | - |
| 2 | **Data Engineer** | Initech | Remote US | [Glassdoor](https://www.glassdoor.com/job/222) · [Initech careers](https://careers.initech.example/jobs/9) | 7 | x | Backend/SWE | ? | - |
| 3 | ML Engineer | Hooli | NYC | [Jobright](https://jobright.ai/jobs/info/333) · [Hooli site](https://hooli.example/careers?gh_jid=4455) | 7 | x | ML | ? | - |
"""


def row(company, title, link, status="new", notes="", **extra):
    return {"date_found": "2026-12-03", "company": company, "title": title, "location": "US", "link": link,
            "track": "Backend/SWE", "resume": "Backend/SWE", "fit_score": "8", "sponsorship": "?",
            "status": status, "notes": notes, **extra}


@pytest.fixture
def folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    for mod, names in ((picks, {"DATA_DIR": data, "INBOX": data / "picks.json", "MANUAL_APPS": data / "manual_applications.json",
                                "MANUAL_PICKS": data / "manual_picks.md"}),
                       (off_site, {"STORE": data / "off_site.json", "REPORT": data / "off_site.md"})):
        for k, v in names.items():
            monkeypatch.setattr(mod, k, v)
    root = tmp_path / "JobSearch"
    (root / "daily").mkdir(parents=True)
    (root / "daily" / "2026-12-03.md").write_text(REPORT)

    def write(rows, cols=COLS):
        with (root / "jobs-tracker.csv").open("w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
    return SimpleNamespace(root=root, write=write, data=data)


ROWS = [
    row("Globex", "Software Engineer I", "https://www.linkedin.com/jobs/view/111/"),
    row("Initech", "Data Engineer", "https://www.glassdoor.com/job/222"),
    row("Hooli", "ML Engineer", "https://jobright.ai/jobs/info/333"),
    row("Vandelay", "Backend Engineer", "https://www.linkedin.com/jobs/view/444/"),
    row("Acme", "Platform Engineer", "https://www.linkedin.com/jobs/view/555/", status="Applied", notes="2026-11-28 via referral"),
    row("Umbrella", "SWE II", "https://www.linkedin.com/jobs/view/666/", status="Skipped"),
]


def test_employer_links_from_the_daily_report(folder):
    found = picks.daily_links(folder.root)
    assert found["globex::software engineer i"] == ["https://jobs.ashbyhq.com/globex/1a2b"]   # LinkedIn left out
    assert found["initech::data engineer"] == ["https://careers.initech.example/jobs/9"]       # ** stripped from role


def test_routing(folder):
    folder.write(ROWS)
    done, state = picks.import_picks(folder.root, "2026-12-03")
    routes = {r["company"]: r["route"] for r in state["rows"].values()}
    assert routes == {"Globex": "inbox", "Initech": "off_site", "Hooli": "off_site", "Vandelay": "manual_pick",
                      "Acme": "manual_applied", "Umbrella": "csv_skipped"}
    inbox = picks.inbox_jobs()
    assert inbox[0]["url"] == "https://jobs.ashbyhq.com/globex/1a2b" and inbox[0]["source"] == "daily-picks"
    assert inbox[0]["how_heard"] == "LinkedIn" and inbox[0]["picks_score"] == "8" and inbox[0]["resume_track"] == "swe"
    store = off_site.load()
    assert set(store) == {"https://careers.initech.example/jobs/9", "https://hooli.example/careers?gh_jid=4455"}
    assert off_site.gh_jid("https://hooli.example/careers?gh_jid=4455") == "4455"               # converted later
    md = picks.MANUAL_PICKS.read_text()
    assert "Vandelay" in md and "https://www.linkedin.com/jobs/view/444/" in md and "Globex" not in md


def test_applied_rows_become_manual_applications(folder):
    folder.write(ROWS + [row("Initrode", "SWE", "https://www.linkedin.com/jobs/view/777/", status="applied",
                             applied_date="2026-11-30")], COLS + ["applied_date"])
    done, _ = picks.import_picks(folder.root, "2026-12-03")
    apps = json.loads(picks.MANUAL_APPS.read_text())
    assert apps["acme::platform engineer"]["date"] == "2026-11-28"          # from the start of notes
    assert apps["initrode::swe"]["date"] == "2026-11-30"                     # applied_date column wins
    assert {r["company"] for r in done["manual_applied"]} == {"Acme", "Initrode"}
    assert all(a["via"] == "daily-picks" for a in apps.values())


@pytest.mark.parametrize("notes,want", [("2026-11-28 applied", "2026-11-28"), ("11/29 applied", f"{__import__('datetime').date.today().year}-11-29"),
                                        ("applied via referral", __import__("datetime").date.today().isoformat())])
def test_applied_date(notes, want):
    assert picks.applied_date({"notes": notes}) == want


def test_dedupe_against_what_job_autopilot_has(folder):
    (folder.data / "to_apply.json").write_text(json.dumps([{"company": "Vandelay", "title": "Backend Engineer",
                                                            "url": "https://jobs.lever.co/vandelay/1"}]))
    (folder.data / "seen.json").write_text(json.dumps({"https://jobs.ashbyhq.com/globex/1a2b": {}}))
    (folder.data / "applications.json").write_text(json.dumps({"hooli::ml engineer": {}}))
    folder.write(ROWS + [ROWS[1]])                                          # a duplicate row, too
    done, state = picks.import_picks(folder.root, "2026-12-03")
    routes = {r["company"]: r["route"] for r in state["rows"].values()}
    assert routes["Vandelay"] == routes["Globex"] == routes["Hooli"] == "known"   # queued / screened / applied
    assert len(done["off_site"]) == 1                                          # Initech once


def test_a_skipped_row_set_back_to_new_comes_back(folder):
    folder.write([row("Umbrella", "SWE II", "https://www.linkedin.com/jobs/view/666/", status="Skipped")])
    picks.import_picks(folder.root)
    folder.write([row("Umbrella", "SWE II", "https://www.linkedin.com/jobs/view/666/", status="new")])
    _, state = picks.import_picks(folder.root)
    assert state["rows"]["umbrella::swe ii"]["route"] == "manual_pick"


def test_but_not_one_job_autopilot_skipped(folder):
    (folder.data / "approvals.json").write_text(json.dumps({"https://jobs.ashbyhq.com/globex/1a2b": {"decision": "skip"}}))
    folder.write([dict(ROWS[0], status="Skipped")])
    picks.import_picks(folder.root)
    folder.write([ROWS[0]])
    _, state = picks.import_picks(folder.root)
    assert state["rows"]["globex::software engineer i"]["route"] == "known"


def test_imported_rows_keep_their_route(folder):
    folder.write(ROWS)
    picks.import_picks(folder.root)
    picks.mark_screened(picks.inbox_jobs())
    _, state = picks.import_picks(folder.root)
    assert state["rows"]["globex::software engineer i"]["route"] == "screened" and picks.inbox_jobs() == []


def test_dry_import_writes_nothing(folder):
    folder.write(ROWS)
    done, state = picks.import_picks(folder.root, save=False)
    assert "inbox" in done and not picks.INBOX.exists() and not picks.MANUAL_APPS.exists()
    assert picks.inbox_jobs(state)


def test_log_manual(folder):
    (folder.data / "to_apply.json").write_text(json.dumps([{"company": "Globex", "title": "SWE", "url": "https://x/1"}]))
    assert picks.log_manual("Globex", "SWE", date="2026-12-01", via="careers-site")
    assert not picks.log_manual("Globex", "SWE", via="careers-site")            # same job: updated
    assert json.loads((folder.data / "to_apply.json").read_text()) == []       # leaves the queue
    assert json.loads(picks.MANUAL_APPS.read_text())["globex::swe"]["via"] == "careers-site"
    with pytest.raises(ValueError):
        picks.log_manual("Globex", "SWE", via="carrier-pigeon")


def test_job_status_export(folder):
    d = folder.data
    (d / "to_apply.json").write_text(json.dumps([
        {"company": "Globex", "title": "SWE", "url": "https://jobs.lever.co/globex/1", "source": "lever/globex"},
        {"company": "Initech", "title": "SRE", "url": "https://jobs.lever.co/initech/2"},
        {"company": "Hooli", "title": "MLE", "url": "https://jobs.lever.co/hooli/3"},
        {"company": "Acme", "title": "Infra", "url": "https://jobs.lever.co/acme/4"}]))
    (d / "approvals.json").write_text(json.dumps({
        "https://jobs.lever.co/globex/1": {"decision": "approve", "date": "2026-12-01T10:00"},
        "https://jobs.lever.co/initech/2": {"decision": "skip", "date": "2026-12-01", "note": "not for me"},
        "https://jobs.lever.co/hooli/3": {"decision": "approve", "date": "2026-12-01"}}))
    (d / "apply_log.json").write_text(json.dumps([
        {"key": "https://jobs.lever.co/hooli/3", "url": "https://jobs.lever.co/hooli/3", "company": "Hooli",
         "title": "MLE", "status": "blocked", "note": "unreviewed answer: Why Hooli?", "date": "2026-12-02"}]))
    (d / "screened.jsonl").write_text(json.dumps({"date": "2026-12-02", "company": "Vandelay", "title": "Data",
                                                  "url": "https://jobs.lever.co/v/5", "gate": "CLOSED"}) + "\n")
    folder.write(ROWS)
    picks.import_picks(folder.root)                       # adds manual_pick / off_site / applied / skipped rows
    n = picks.export_status(folder.root)
    with (folder.root / "job-status.csv").open(newline="") as fh:
        got = {(r["company"], r["title"]): r for r in csv.DictReader(fh)}
    assert len(got) == n and list(next(iter(got.values()))) == picks.STATUS_COLS
    st = {k: v["status"] for k, v in got.items()}
    assert st[("Globex", "SWE")] == "approved" and st[("Initech", "SRE")] == "skipped"
    assert st[("Hooli", "MLE")] == "needs_you" and st[("Acme", "Infra")] == "queued"
    assert st[("Vandelay", "Data")] == "closed" and st[("Acme", "Platform Engineer")] == "manual_applied"
    assert st[("Vandelay", "Backend Engineer")] == "manual_pick" and st[("Umbrella", "SWE II")] == "skipped"
    assert st[("Initech", "Data Engineer")] == "off_site" and st[("Globex", "Software Engineer I")] == "queued"
    assert got[("Initech", "Data Engineer")]["link"] == "https://www.glassdoor.com/job/222"     # tracker's own link
    assert got[("Initech", "Data Engineer")]["employer_link"] == "https://careers.initech.example/jobs/9"
    assert set(st.values()) <= set(picks.STATUSES)


def test_a_stronger_status_wins(folder):
    d = folder.data
    (d / "to_apply.json").write_text(json.dumps([{"company": "Globex", "title": "SWE", "url": "https://x/1"}]))
    picks.log_manual("Globex", "SWE", via="careers-site")                  # also leaves the queue
    (d / "to_apply.json").write_text(json.dumps([{"company": "Globex", "title": "SWE", "url": "https://x/1"}]))
    assert [r["status"] for r in picks.status_rows()] == ["manual_applied"]


def test_export_is_atomic(folder, monkeypatch):
    (folder.root / "job-status.csv").write_text("old,content\n")
    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        picks.export_status(folder.root)
    assert (folder.root / "job-status.csv").read_text() == "old,content\n"     # untouched
    assert not list(folder.root.glob(".job-status.csv.*.tmp"))                  # temp file cleaned up


def test_no_folder_no_export(folder, monkeypatch):
    monkeypatch.setattr(picks.paths, "jobsearch_dir", lambda: None)
    assert picks.export_status(quiet=True) is None


@pytest.fixture
def master(folder, tmp_path, monkeypatch):
    monkeypatch.setattr(picks, "SYNC_STATE", folder.data / "master_sync.json")
    src = tmp_path / "resumes" / "master-career-bank.md"
    src.parent.mkdir()
    src.write_text("v1 master\n")
    return src


def sync(folder, master, dry=False):
    return picks.sync_master(folder.root, dry=dry, source=master, init_sha=picks._sha(master))


def test_master_copied_then_in_sync(folder, master):
    assert sync(folder, master) == "copied"
    assert (folder.root / "master-career-bank.md").read_text() == "v1 master\n"
    assert sync(folder, master) == "in_sync"
    master.write_text("v2 master\n")                                   # you edit your master
    assert sync(folder, master) == "copied" and (folder.root / "master-career-bank.md").read_text() == "v2 master\n"


def test_an_edited_copy_is_a_conflict_not_a_stop(folder, master, capsys):
    sync(folder, master)
    (folder.root / "master-career-bank.md").write_text("someone edited the copy\n")
    master.write_text("v2 master\n")
    assert sync(folder, master) == "conflict"                          # returns: the run goes on
    assert (folder.root / "master-career-bank.md").read_text() == "someone edited the copy\n"   # not overwritten
    note = (folder.root / "MASTER_CONFLICT.md").read_text()
    assert "did not overwrite" in note and str(master) in note
    assert "MASTER CONFLICT" in capsys.readouterr().out
    assert sync(folder, master) == "conflict"                          # warned again on every run
    (folder.root / "master-career-bank.md").write_text("v2 master\n")  # you resolve it
    assert sync(folder, master) == "in_sync" and not (folder.root / "MASTER_CONFLICT.md").exists()


def test_dry_runs_only_warn(folder, master):
    assert sync(folder, master, dry=True) == "copied"
    assert not (folder.root / "master-career-bank.md").exists() and not picks.SYNC_STATE.exists()


def test_no_personal_path_in_tracked_files():
    """JOBSEARCH_DIR and the résumé folder live in .env / profile/ only:
    no tracked file may name a home directory."""
    import re
    import subprocess
    from job_scout.runner import config
    files = subprocess.run(["git", "ls-files"], capture_output=True, text=True, cwd=config.ROOT,
                           env=config.child_env()).stdout.split()
    if not files:
        pytest.skip("not a git checkout")
    home = re.compile(r"/(Users|home)/[A-Za-z0-9._-]+/")
    hits = []
    for f in files:
        p = config.ROOT / f
        if p.is_file() and p.suffix not in (".png", ".pdf", ".xlsx", ".docx"):
            try:
                hits += [f"{f}: {m.group(0)}" for m in home.finditer(p.read_text(errors="ignore"))]
            except OSError:
                continue
    assert hits == []
