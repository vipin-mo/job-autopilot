"""Greenhouse boards on a company careers domain: fetch keeps a Greenhouse
URL, the adapter falls back to the embed form, and the runner never fills a
form page that isn't on the job's ATS."""
import json

import pytest

import auto_apply
import fetch_jobs
from job_scout.runner import adapters, form, run

GH = adapters.Greenhouse()


class FakePage:
    """goto() lands wherever `route(url)` says (simulating redirects)."""

    def __init__(self, route):
        self.route, self.url, self.visited = route, "about:blank", []

    def goto(self, url, **_):
        self.visited.append(url)
        self.url = self.route(url)

    def wait_for_timeout(self, _ms):
        pass


@pytest.mark.parametrize("url,embed", [
    ("https://job-boards.greenhouse.io/acme/jobs/123",
     "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=123"),
    ("https://boards.greenhouse.io/acme-co/jobs/4567/",
     "https://job-boards.greenhouse.io/embed/job_app?for=acme-co&token=4567"),
    ("https://acme.com/careers?gh_jid=123", None),                     # no board token in it
    ("https://job-boards.greenhouse.io.evil.example/acme/jobs/1", None),
    ("https://jobs.lever.co/acme/jobs/123", None),
])
def test_embed_url(url, embed):
    assert GH.embed_url(url) == embed


def test_redirect_to_company_site_falls_back_to_embed_form():
    url = "https://job-boards.greenhouse.io/acme/jobs/123"
    page = FakePage(lambda u: "https://careers.acme.com/jobs/123" if "/jobs/" in u else u)
    GH.open_form(page, url)
    assert page.url == "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=123"


def test_no_fallback_when_the_board_serves_the_form():
    url = "https://job-boards.greenhouse.io/acme/jobs/123"
    page = FakePage(lambda u: u)
    GH.open_form(page, url)
    assert page.visited == [url]


def test_fetch_keeps_a_greenhouse_url_for_custom_domain_boards(monkeypatch):
    board = {"jobs": [
        {"id": 111, "title": "Machine Learning Engineer", "location": {"name": "Remote"},
         "absolute_url": "https://careers.acme.com/jobs/111?gh_jid=111"},
        {"id": 222, "title": "Machine Learning Engineer II", "location": {"name": "Remote"},
         "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/222"},
    ]}
    monkeypatch.setattr(fetch_jobs, "get", lambda url, timeout=20: json.dumps(board))
    urls = [j["url"] for j in fetch_jobs.fetch_greenhouse("acme")]
    assert urls == ["https://job-boards.greenhouse.io/acme/jobs/111",
                    "https://job-boards.greenhouse.io/acme/jobs/222"]


def test_duplicate_keys_tell_jobs_apart_and_match_across_url_forms():
    a = "https://job-boards.greenhouse.io/acme/jobs/111"
    b = "https://job-boards.greenhouse.io/acme/jobs/222"
    assert auto_apply.posting_id(a) != auto_apply.posting_id(b)
    assert auto_apply.posting_id(a) == auto_apply.posting_id("https://careers.acme.com/jobs?gh_jid=111")
    assert auto_apply.norm_url(a) != auto_apply.norm_url(b)


def test_runner_blocks_a_form_page_that_left_the_ats(monkeypatch, tmp_path):
    monkeypatch.setattr(run, "ineligible_reason", lambda job, text: None)
    monkeypatch.setattr(form, "page_text", lambda page, limit=20000: "a posting")
    monkeypatch.setattr(form, "looks_like_outage", lambda text: False)

    def must_not_read(page):
        raise AssertionError("read the form on the wrong site")
    monkeypatch.setattr(form, "read_fields", must_not_read)
    job = {"url": "https://jobs.ashbyhq.com/acme/0f1e", "company": "Acme", "title": "MLE",
           "slug": "acme-mle", "red_flags": []}
    page = FakePage(lambda u: "https://evil.example/apply")   # every load redirects away
    assert run.apply_one(page, job, tmp_path, dry=True) == "blocked"
