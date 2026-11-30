"""discover: screening order, the 3-strikes page-load limit (needs_you.md),
and both models (screening + answers) passing the sandbox check."""
import json
import subprocess

import pytest

import needs_you
from job_scout.runner import answer_api, answerer, config, discover


def J(n, posted="", source="tracker", company="Acme"):
    return {"company": company, "title": f"Engineer {n}", "url": f"https://example.com/{n}",
            "posted": posted, "source": source}


def test_screen_order_newest_first_boards_break_ties():
    jobs = [J(1, "2026-11-01", "tracker"), J(2, "", "greenhouse/acme"), J(3, "2026-11-20", "html_table"),
            J(4, "2026-11-20", "ashby/acme"), J(5, "2026-11-25", "jobright"), J(6, "", "tracker"),
            J(7, "2026-11-20", "lever/acme")]
    order = [j["url"][-1] for j in discover.screen_order(jobs)]
    assert order == ["5", "4", "7", "3", "1", "2", "6"]


@pytest.fixture
def failures(tmp_path, monkeypatch):
    monkeypatch.setattr(needs_you, "FILE", tmp_path / "needs_you.md")
    return discover.LoadFailures(tmp_path / "load_failures.json")


def test_gives_up_after_three_failed_loads(failures, tmp_path):
    j = J(1)
    assert not failures.failed(j, "Error: net::ERR_HTTP2_PROTOCOL_ERROR", "2026-11-28")
    assert not failures.failed(j, "Error: net::ERR_HTTP2_PROTOCOL_ERROR", "2026-11-29")
    assert failures.failed(j, "Error: net::ERR_HTTP2_PROTOCOL_ERROR", "2026-11-30")
    failures.save()
    again = discover.LoadFailures(tmp_path / "load_failures.json")
    assert again.data["https://example.com/1"]["count"] == 3
    md = needs_you.FILE.read_text()
    assert "Engineer 1" in md and "after 3 tries" in md and "ERR_HTTP2_PROTOCOL_ERROR" in md


def test_a_successful_load_resets_the_count(failures):
    j = J(1)
    failures.failed(j, "x")
    failures.failed(j, "x")
    failures.loaded(j)
    assert not failures.failed(j, "x")


def test_needs_you_sections_do_not_clobber_each_other(tmp_path):
    f = tmp_path / "needs_you.md"
    needs_you.write_section("unsupported-ats", "Approved jobs on other ATSs", "- [ ] A", f)
    needs_you.write_section("page-failures", "Pages that wouldn't load", "- [ ] B", f)
    needs_you.write_section("unsupported-ats", "Approved jobs on other ATSs", "- [ ] C", f)
    text = f.read_text()
    assert text.startswith("# Needs you")
    assert "- [ ] B" in text and "- [ ] C" in text and "- [ ] A" not in text
    needs_you.write_section("page-failures", "Pages that wouldn't load", "", f)
    assert "- [ ] B" not in f.read_text() and "- [ ] C" in f.read_text()
    assert needs_you.read_section("unsupported-ats", f).strip().endswith("- [ ] C")


class Page:
    def __init__(self, fail=None):
        self.fail = fail

    def goto(self, url, **_):
        if self.fail:
            raise RuntimeError(self.fail)

    def wait_for_timeout(self, _ms):
        pass


OK = {"page_error": False, "posting_available": True, "role_match": True, "location_ok": True,
      "exceeds_experience": False, "explicitly_no_sponsorship": False, "pay_max_annual_usd": 200000,
      "fit_score": 70, "evidence": "fine", "location": "Austin, TX", "red_flags": []}


def test_screen_counts_load_errors_not_model_errors(failures, monkeypatch):
    monkeypatch.setattr(discover.form, "page_text", lambda page, n: "posting text")
    j = J(1)
    for _ in range(2):
        assert discover.screen(Page("net::ERR_HTTP2_PROTOCOL_ERROR at x"), j, failures) is None
    assert failures.data[j["url"]]["count"] == 2

    def model_down(*a, **k):
        raise RuntimeError("claude CLI failed")
    monkeypatch.setattr(discover.answerer, "eligibility", model_down)
    assert discover.screen(Page(), j, failures) is None
    assert failures.data[j["url"]]["count"] == 2              # model error: not counted

    assert discover.screen(Page("net::ERR_TIMED_OUT"), j, failures) == "GAVE_UP"


def test_screen_success_clears_failures(failures, monkeypatch):
    monkeypatch.setattr(discover.form, "page_text", lambda page, n: "posting text")
    monkeypatch.setattr(discover.answerer, "eligibility", lambda *a, **k: dict(OK))
    j = J(1)
    failures.failed(j, "x")
    e, why = discover.screen(Page(), j, failures)
    assert e["fit_score"] == 70 and j["url"] not in failures.data


def test_eligibility_uses_screen_model(monkeypatch):
    seen = {}

    def fake(system, prompt, schema, timeout=600, model=None):
        seen["model"] = model
        return {}
    monkeypatch.setattr(answer_api, "ask_structured", fake)
    monkeypatch.setattr(config, "SCREEN_MODEL", "screen-model-x")
    answerer.eligibility("text", "Acme", "Engineer")
    assert seen["model"] == "screen-model-x"


def test_sandbox_check_runs_for_both_models(monkeypatch):
    monkeypatch.setattr(answer_api, "use_api", lambda: False)
    monkeypatch.setattr(config, "SCREEN_MODEL", "screen-model-x")
    monkeypatch.setattr(config, "CLAUDE_MODEL", "answer-model-y")
    calls = []

    def fake_run(cmd, **kw):
        model = cmd[cmd.index("--model") + 1]
        calls.append(model)
        tools = ["Bash"] if model == "answer-model-y" and fake_run.leak else []
        out = json.dumps({"type": "system", "subtype": "init", "tools": tools, "mcp_servers": []})
        return subprocess.CompletedProcess(cmd, 0, out, "")
    fake_run.leak = False
    monkeypatch.setattr(answerer.subprocess, "run", fake_run)
    answerer.assert_sandboxed()
    assert calls == ["screen-model-x", "answer-model-y"]

    fake_run.leak = True                       # the answer model must pass too
    with pytest.raises(SystemExit, match="answer-model-y is not sandboxed"):
        answerer.assert_sandboxed()


def test_sandbox_check_once_when_models_match(monkeypatch):
    monkeypatch.setattr(answer_api, "use_api", lambda: False)
    monkeypatch.setattr(config, "SCREEN_MODEL", "same")
    monkeypatch.setattr(config, "CLAUDE_MODEL", "same")
    calls = []

    def fake_run(cmd, **kw):
        calls.append(1)
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"subtype": "init", "tools": []}), "")
    monkeypatch.setattr(answerer.subprocess, "run", fake_run)
    answerer.assert_sandboxed()
    assert calls == [1]
