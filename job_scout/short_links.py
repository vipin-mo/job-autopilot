#!/usr/bin/env python3
"""Turn tracker short links (go.example.nyc/x8) into the real job URL.

A short link hides which employer and ATS a job is on, so it can't be
checked against the manual-only list, the sponsor records or the ATS host
rules. runner/discover.py resolves each new one before screening: one HTTP
request that follows the redirects and reads the final URL (no browser, no
cookies, no model call). Every hop must be https (a plain-http hop is
refused) and at most MAX_REDIRECTS are followed. The final URL is only
opened in the browser if ats_hosts.ats_for() accepts it: an https page on a
known ATS that isn't another short link or a look-alike host.

  data/short_links.json   {short url: {url, fails, last_try, reason, dest, host}}

A link that ends anywhere else (an employer's own site, a look-alike host,
a plain-http hop, too many redirects) is never opened: it goes straight to
data/needs_you.md with the host it reached ("dest" / "host"), and the job
is marked seen. A link that won't answer at all (network, TLS, 5xx) is tried
again next run; after SHORT_LINK_MAX_FAILS runs (default 3) it goes to
needs_you.md too. Each short link is fetched and counted once per run, however
many jobs share it. Short-link hosts come from search.json "short_link_hosts".
Stdlib only.
"""
import concurrent.futures
import json
import os
import urllib.error
import urllib.request
from datetime import date

import ats_hosts
import paths
from paths import DATA_DIR, search_config

# SHORT_LINK_MAX_FAILS from .env (only that key; the shell's environment wins)
for _k, _v in paths.read_env_file().items():
    if _k == "SHORT_LINK_MAX_FAILS":
        os.environ.setdefault(_k, _v)

STORE = DATA_DIR / "short_links.json"
MAX_FAILS = int(os.environ.get("SHORT_LINK_MAX_FAILS", "3"))
MAX_REDIRECTS = 5
UA = {"User-Agent": "Mozilla/5.0 (job-autopilot personal script)"}


class Refused(Exception):
    """The link was followed to somewhere we won't go: no retry. `url` is
    where it was going."""

    def __init__(self, why, url):
        super().__init__(why)
        self.url = url


class _Redirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise Refused(f"plain-http redirect refused: {newurl[:80]}", newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_OPENER = urllib.request.build_opener(_Redirects)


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
            with _OPENER.open(req, timeout=timeout) as r:
                return r.geturl()
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:  # urllib gave up following: too many hops or a loop
                raise Refused(f"more than {MAX_REDIRECTS} redirects (or a loop)", e.url or url) from None
            if method == "HEAD" and e.code in (400, 403, 404, 405, 501):
                continue
            if 400 <= e.code < 500 and e.url and e.url != url:  # the redirect worked; the job page refused
                return e.url
            raise
    raise ValueError("no answer to HEAD or GET")


def check(final, hosts_=None):
    """None if `final` may be opened in the browser, else why not. Only a
    real ATS page passes (ats_hosts.ats_for); an employer's own careers
    site goes to needs_you.md instead."""
    if not final.startswith("https://"):
        return f"not https: {final[:80]}"
    if is_short(final, hosts_):
        return "redirects to another short link"
    if ats_hosts.suspicious(final):
        return f"look-alike ATS host {ats_hosts.hostname(final)}"
    if not ats_hosts.hostname(final):
        return "no host"
    if not ats_hosts.ats_for(final):
        return f"not a job site (ATS): {ats_hosts.hostname(final)}"
    return None


def resolve(url, timeout=15, follow=None, hosts_=None):
    """(final url, None, None) on success; (None, reason, None) when the link
    didn't answer (try again next run); (None, reason, where it led) when it
    led somewhere we won't open (no retry)."""
    if url.startswith("http://"):  # the tracker's own host: ask it over https
        url = "https://" + url[len("http://"):]
    try:
        final = (follow or _follow)(url, timeout)
    except Refused as ex:
        return None, str(ex), ex.url or url
    except Exception as ex:  # noqa: BLE001 — network, TLS, HTTP errors: try again next run
        return None, f"{type(ex).__name__}: {str(ex)[:100]}", None
    why = check(final or "", hosts_)
    return (None, why, final or url) if why else (final, None, None)


def given_up(e, max_fails=None):
    """True for a store entry discover no longer tries: it led off the job
    sites, or it failed max_fails runs."""
    return not e.get("url") and (bool(e.get("dest")) or e.get("fails", 0) >= (max_fails or MAX_FAILS))


def resolve_jobs(jobs, store, today=None, follow=None, workers=8):
    """Resolve the short link of each job, in place (job["url"] becomes the
    real URL, job["short_url"] keeps the link). Known links come from the
    store; each other link is fetched, and counted, once however many jobs
    share it. Returns (resolved, retry_later, gave_up) lists of jobs; each
    unresolved job carries "short_link_error"."""
    today = today or date.today().isoformat()
    todo = list(dict.fromkeys(j["url"] for j in jobs
                              if not given_up(store.get(j["url"]) or {}) and not (store.get(j["url"]) or {}).get("url")))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        found = dict(zip(todo, ex.map(lambda u: resolve(u, follow=follow), todo)))
    for short, (final, why, dest) in found.items():
        e = store.setdefault(short, {"url": None, "fails": 0})
        e["last_try"] = today
        if final:
            e.update(url=final, reason=None)
            for k in ("dest", "host"):
                e.pop(k, None)
        elif dest:
            e.update(reason=why, dest=dest, host=ats_hosts.hostname(dest))
        else:
            e.update(fails=e.get("fails", 0) + 1, reason=why)
    resolved, retry, gave_up = [], [], []
    for j in jobs:
        short = j["url"]
        e = store.setdefault(short, {"url": None, "fails": 0})
        if e.get("url"):
            j["short_url"], j["url"] = short, e["url"]
            resolved.append(j)
        else:
            j["short_link_error"] = e.get("reason") or "not resolved"
            (gave_up if given_up(e) else retry).append(j)
    return resolved, retry, gave_up
