"""Saved job descriptions (postings.py). Made-up jobs."""
import datetime as dt
import json

import pytest

import postings

JOB = {"company": "Globex", "title": "Software Engineer I", "url": "https://jobs.lever.co/globex/1?utm=x",
       "location": "Austin, TX", "comp": "up to $150,000", "source": "lever/globex", "sponsor_tier": "strong", "score": 80}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(postings, "DIR", tmp_path / "postings")
    monkeypatch.setattr(postings, "INDEX", tmp_path / "postings" / "index.json")
    monkeypatch.setattr(postings, "DATA_DIR", tmp_path)
    return tmp_path


def test_save_writes_a_readable_file(store):
    p = postings.save(JOB, "About the role\nBuild APIs.", "queued", today="2026-12-01")
    text = p.read_text()
    assert p.name.startswith("globex--software-engineer-i--") and p.suffix == ".md"
    assert text.startswith("# Globex — Software Engineer I")
    for line in ("- Link: https://jobs.lever.co/globex/1?utm=x", "- Location: Austin, TX", "- H1B: strong",
                 "- Fit score: 80", "- Saved: 2026-12-01 (queued); first saved 2026-12-01", "Build APIs."):
        assert line in text
    assert postings.save(JOB, "   ") is None                                   # nothing to save


def test_resave_keeps_the_first_date_and_newest_text(store):
    postings.save(JOB, "old text", "queued", today="2026-12-01")
    p = postings.save(JOB, "new text", "applying", today="2026-12-05")
    assert "new text" in p.read_text() and "old text" not in p.read_text()
    assert "Saved: 2026-12-05 (applying); first saved 2026-12-01" in p.read_text()
    assert len(list(postings.DIR.glob("*.md"))) == 1


def test_find(store):
    postings.save(JOB, "x")
    postings.save(dict(JOB, company="Initech", title="Data Engineer", url="https://jobs.lever.co/initech/2"), "y")
    assert postings.find("https://jobs.lever.co/globex/1")[0]["company"] == "Globex"   # URL forms normalized
    assert [e["company"] for e in postings.find("initech")] == ["Initech"]
    assert [e["company"] for e in postings.find("engineer")] != []
    assert postings.find("https://jobs.lever.co/hooli/9") == []


def test_prune_keeps_applied_and_waiting_jobs(store):
    old = (dt.date(2026, 12, 6) - dt.timedelta(days=90)).isoformat()
    jobs = {n: dict(JOB, company=n, url=f"https://jobs.lever.co/{n.lower()}/1") for n in
            ("Applied", "Unverified", "Waiting", "Skipped", "Recent", "Gone", "Manual")}
    for name, j in jobs.items():
        postings.save(j, f"{name} text", today=old if name != "Recent" else "2026-12-01")
    url = lambda n: jobs[n]["url"]  # noqa: E731
    (store / "apply_log.json").write_text(json.dumps([
        {"key": url("Applied"), "status": "submitted"}, {"key": url("Unverified"), "status": "unverified"}]))
    (store / "manual_applications.json").write_text(json.dumps({"m": {"url": url("Manual")}}))
    (store / "to_apply.json").write_text(json.dumps([{"url": url("Waiting")}, {"url": url("Skipped")}]))
    (store / "approvals.json").write_text(json.dumps({url("Skipped"): {"decision": "skip"}}))
    gone = postings.prune(today=dt.date(2026, 12, 6), days=60)
    left = {e["company"] for e in json.loads(postings.INDEX.read_text()).values()}
    assert left == {"Applied", "Unverified", "Waiting", "Recent", "Manual"}
    assert len(gone) == 2 and not any(p.read_text().startswith("# Skipped") for p in postings.DIR.glob("*.md"))


def test_show_command(store, monkeypatch, capsys):
    import auto_apply
    monkeypatch.setattr(auto_apply.postings, "DIR", postings.DIR)
    postings.save(JOB, "Build APIs.")
    auto_apply.cmd_show(type("A", (), {"query": ["globex"]})())
    assert "Build APIs." in capsys.readouterr().out
    with pytest.raises(SystemExit, match="no saved description"):
        auto_apply.cmd_show(type("A", (), {"query": ["hooli"]})())


def test_the_uploaded_resume_is_saved_with_the_posting(store):
    p = postings.save(JOB, "Build APIs.", "applying", resume=("swe.pdf", "SAM EXAMPLE\nSoftware engineer"))
    text = p.read_text()
    assert "- Résumé uploaded: swe.pdf" in text and "## Résumé uploaded (swe.pdf)\n\nSAM EXAMPLE" in text
    assert text.index("Build APIs.") < text.index("## Résumé uploaded")
    assert postings.find("globex")[0]["resume"] == "swe.pdf"
