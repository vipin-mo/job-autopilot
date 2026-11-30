#!/usr/bin/env python3
"""Turn tracker short links (go.example.nyc/x8) into the real job URL.

A short link hides which employer and ATS a job is on, so it can't be
checked against the manual-only list, the sponsor records or the ATS host
rules. runner/discover.py resolves each new one before screening: one HTTP
request that follows the redirects and reads the final URL (no browser, no
cookies, no model call). The final URL must be https, not another short
link, and not an ATS look-alike host (ats_hosts.suspicious).

  data/short_links.json   {short url: {url, fails, last_try, reason}}

A link that won't resolve is tried again next run; after MAX_FAILS runs
the job goes to data/needs_you.md and is marked seen. Short-link hosts come
from search.json "short_link_hosts". Stdlib only.
"""
import concurrent.futures
import json
import urllib.error
import urllib.request
from datetime import date

import ats_hosts
from paths import DATA_DIR, search_config

STORE = DATA_DIR / "short_links.json"
MAX_FAILS = 3
UA = {"User-Agent": "Mozilla/5.0 (job-autopilot personal script)"}


def hosts():
    return [h.lower() for h in search_config().get("short_link_hosts", [])]


def is_short(url, hosts_=None):
    h = ats_hosts.hostname(url)
    return bool(h) and any(ats_hosts.on_domain(h, s) for s in (hosts() if hosts_ is None else hosts_))


def load():
    return json.loads(STORE.read_text()) if STORE.exists() else {}


def save(store):
    STORE.write_text(json.dumps(store, indent=1, sort_keys=True, ensure_ascii=False))


def _follow(url, timeout):
    """The URL after redirects. HEAD first; some shorteners only answer GET."""
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, headers=UA, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.geturl()
        except urllib.error.HTTPError as e:
            if method == "HEAD" and e.code in (400, 403, 404, 405, 501):
                continue
            if e.code < 500 and e.url and e.url != url:  # the redirect worked; the job page refused
                return e.url
            raise
    raise ValueError("no answer to HEAD or GET")


def check(final, hosts_=None):
    """None if `final` is an acceptable job URL, else why not."""
    if not final.startswith("https://"):
        return f"not https: {final[:80]}"
    if is_short(final, hosts_):
        return "redirects to another short link"
    if ats_hosts.suspicious(final):
        return f"look-alike ATS host {ats_hosts.hostname(final)}"
    if not ats_hosts.hostname(final):
        return "no host"
    return None


def resolve(url, timeout=15, follow=None, hosts_=None):
    """(final url, None) or (None, reason)."""
    try:
        final = (follow or _follow)(url, timeout)
    except Exception as ex:  # noqa: BLE001 — network, TLS, HTTP errors: try again next run
        return None, f"{type(ex).__name__}: {str(ex)[:100]}"
    why = check(final or "", hosts_)
    return (None, why) if why else (final, None)


def resolve_jobs(jobs, store, today=None, follow=None, workers=8):
    """Resolve the short link of each job, in place (job["url"] becomes the
    real URL, job["short_url"] keeps the link). Known links come from the
    store. Returns (resolved, retry_later, gave_up) lists of jobs; each
    unresolved job carries "short_link_error"."""
    today = today or date.today().isoformat()
    todo = [j for j in jobs if not (store.get(j["url"]) or {}).get("url")]
    found = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for j, (final, why) in zip(todo, ex.map(lambda j: resolve(j["url"], follow=follow), todo)):
            found[j["url"]] = (final, why)
    resolved, retry, gave_up = [], [], []
    for j in jobs:
        short = j["url"]
        e = store.setdefault(short, {"url": None, "fails": 0})
        if short in found:
            final, why = found[short]
            e["last_try"] = today
            if final:
                e.update(url=final, reason=None)
            else:
                e.update(fails=e["fails"] + 1, reason=why)
        if e.get("url"):
            j["short_url"], j["url"] = short, e["url"]
            resolved.append(j)
        else:
            j["short_link_error"] = e.get("reason") or "not resolved"
            (gave_up if e["fails"] >= MAX_FAILS else retry).append(j)
    return resolved, retry, gave_up
