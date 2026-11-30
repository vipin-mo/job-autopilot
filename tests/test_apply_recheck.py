"""Right before a form opens, run.py / workday.py check again: manual-only,
defense / clearance, the sponsor deny override and SPONSOR_POLICY. A job that
fails is skipped with the reason saved. Names are made up."""
import argparse
import json

import pytest

import auto_apply
from job_scout.runner import adapters, form, run, workday
from sponsors import lookup as sponsors


def J(company="Globex", title="Software Engineer", url="https://jobs.ashbyhq.com/globex/1"):
    return {"company": company, "title": title, "url": url, "slug": "globex-swe", "red_flags": []}


def found(tier):
    return lambda company: {"tier": tier, "match": "exact" if tier != "not_found" else None}


@pytest.fixture
def needs_sponsor(monkeypatch):
    monkeypatch.setattr(run, "NEEDS_SPONSOR", True)
    monkeypatch.setattr(run.manual_only, "is_manual_only", lambda c: c == "Hooli")
    monkeypatch.setattr(run.defense, "names", lambda: ["Vandelay Defense"])
    monkeypatch.setattr(sponsors, "denied", lambda c: c == "Initech")
    monkeypatch.setattr(sponsors, "lookup", found("strong"))
    monkeypatch.setenv("SPONSOR_POLICY", "balanced")


@pytest.mark.parametrize("job,want", [
    (J(), None),
    (J("Hooli"), "manual-only company"),
    (J("Vandelay Defense"), "defense/clearance: defense company"),
    (J(title="Software Engineer (TS/SCI)"), "defense/clearance: title says 'TS/SCI'"),
    (J(title="Software Engineer, Fraud Defense"), None),   # soft term: was flagged and approved by you
    (J("Initech"), "sponsor override: deny"),
])
def test_pre_form_reason(needs_sponsor, job, want):
    got = run.pre_form_reason(job)
    assert got == want if want is None else got.startswith(want)


def test_sponsor_policy_at_apply_time(needs_sponsor, monkeypatch):
    monkeypatch.setattr(sponsors, "lookup", found("not_found"))
    assert run.pre_form_reason(J()) is None                        # balanced: only a flag
    monkeypatch.setenv("SPONSOR_POLICY", "strict")
    assert run.pre_form_reason(J()) == "H1B:not_found (SPONSOR_POLICY=strict)"


def test_without_sponsorship_only_manual_only_counts(needs_sponsor, monkeypatch):
    monkeypatch.setattr(run, "NEEDS_SPONSOR", False)
    assert run.pre_form_reason(J("Vandelay Defense")) is None
    assert run.pre_form_reason(J("Hooli")) == "manual-only company (apply by hand)"


class Page:
    url = "https://jobs.ashbyhq.com/globex/1"

    def goto(self, *a, **k):
        pass

    def wait_for_timeout(self, ms):
        pass


def test_apply_one_skips_before_the_form_opens(needs_sponsor, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(run, "ineligible_reason", lambda job, text: None)
    monkeypatch.setattr(form, "page_text", lambda page, limit=20000: "a posting")
    monkeypatch.setattr(form, "looks_like_outage", lambda text: False)

    class NoForm:
        name = "ashby"

        def open_form(self, page, url):
            raise AssertionError("opened the form")
    monkeypatch.setattr(adapters, "for_url", lambda url: NoForm())
    assert run.apply_one(Page(), J("Hooli"), tmp_path, dry=True) == "skipped"
    assert "apply-time check: manual-only company" in capsys.readouterr().out


def test_workday_rechecks_before_the_form_opens(monkeypatch):
    def no_form(page, url):
        raise AssertionError("opened the form")
    monkeypatch.setattr(workday, "open_apply", no_form)
    job = J(url="https://globex.wd5.myworkdayjobs.com/en-US/External/job/X_R1")
    got = workday.apply(Page(), job, True, None, None, None, recheck=lambda: "skipped")
    assert got == "skipped"


def test_skip_saves_the_reason(monkeypatch, tmp_path):
    monkeypatch.setattr(auto_apply, "TO_APPLY", tmp_path / "to_apply.json")
    monkeypatch.setattr(auto_apply, "APPROVALS", tmp_path / "approvals.json")
    monkeypatch.setattr(auto_apply, "APPLY_LOG", tmp_path / "apply_log.json")
    job = {**J(), "score": 70}
    auto_apply.save(auto_apply.TO_APPLY, [job])
    auto_apply.decide(argparse.Namespace(numbers=[], url=[job["url"]], note="apply-time check: deny"), "skip")
    (entry,) = json.loads(auto_apply.APPROVALS.read_text()).values()
    assert entry["decision"] == "skip" and entry["note"] == "apply-time check: deny"
