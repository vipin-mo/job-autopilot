#!/usr/bin/env python3
"""Per-company application cap (stdlib only).

At most JOB_COMPANY_CAP applications (default 2) per company within
JOB_COMPANY_WINDOW_DAYS (default 30); search.json "company_caps"
{"<Company>": n} overrides it per company. Companies are compared with
company_key() (aliases applied), so "Stripe", "Stripe, Inc." and "stripe"
are one company.

"Used" = inside the window:
  - data/apply_log.json attempts whose status is submitted or unverified
    (unverified may have gone through), each job counted once;
  - data/manual_applications.json: applications you made yourself
    (auto_apply.py log-manual, and tracker rows imported as "applied").
A job is inside the window when it was applied to fewer than WINDOW days
ago; its slot frees on (date + WINDOW days).
"""
import datetime as dt
import json
import os

import paths
from apply_tracking import norm_url
from company_key import company_key, load_aliases
from match_key import key as match_key
from paths import DATA_DIR

APPLY_LOG = DATA_DIR / "apply_log.json"
MANUAL_APPS = DATA_DIR / "manual_applications.json"
USED_STATUSES = ("submitted", "unverified")


def _setting(key, default):
    return os.environ.get(key) or paths.read_env_file().get(key) or default


def default_cap():
    return int(_setting("JOB_COMPANY_CAP", "2"))


def window_days():
    return int(_setting("JOB_COMPANY_WINDOW_DAYS", "30"))


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def key(company, aliases=None):
    return company_key(company or "", load_aliases() if aliases is None else aliases)


def caps(aliases=None, config=None):
    """{company key: cap} from search.json company_caps."""
    aliases = load_aliases() if aliases is None else aliases
    cfg = paths.search_config() if config is None else config
    return {key(n, aliases): int(v) for n, v in (cfg.get("company_caps") or {}).items()}


def _day(s):
    try:
        return dt.date.fromisoformat((s or "")[:10])
    except ValueError:
        return None


def events(log=None, manual=None):
    """[(company, title, date, source)] for every application that counts:
    the latest submitted / unverified attempt of each job, and each manual
    application (one per company + title; the same job logged both ways
    counts once)."""
    log = _load(APPLY_LOG, []) if log is None else log
    manual = _load(MANUAL_APPS, {}) if manual is None else manual
    latest = {}
    for a in log:
        if a.get("status") in USED_STATUSES:
            latest[a.get("key") or norm_url(a.get("url", ""))] = a
    out, seen = [], set()
    for a in latest.values():
        d = _day(a.get("date"))
        if d:
            out.append((a.get("company", ""), a.get("title", ""), d, "auto"))
            seen.add(match_key(a.get("company", ""), a.get("title", "")))
    for k, m in manual.items():
        d = _day(m.get("date"))
        if d and k not in seen and match_key(m.get("company", ""), m.get("title", "")) not in seen:
            out.append((m.get("company", ""), m.get("title", ""), d, "manual"))
    return out


class Usage:
    """Used / cap / when the next slot frees, per company key, as of `today`."""

    def __init__(self, today=None, log=None, manual=None, aliases=None, config=None, cap=None, window=None):
        self.today = today or dt.date.today()
        self.aliases = load_aliases() if aliases is None else aliases
        self.cap_default = default_cap() if cap is None else cap
        self.window = window_days() if window is None else window
        self.caps = caps(self.aliases, config)
        self.dates, self.last, self.names = {}, {}, {}
        for company, _title, d, _src in events(log, manual):
            k = key(company, self.aliases)
            self.names.setdefault(k, company)
            self.last[k] = max(self.last.get(k, d), d)
            if 0 <= (self.today - d).days < self.window:
                self.dates.setdefault(k, []).append(d)

    def cap(self, company):
        return self.caps.get(key(company, self.aliases), self.cap_default)

    def used(self, company):
        return len(self.dates.get(key(company, self.aliases), []))

    def left(self, company):
        return max(0, self.cap(company) - self.used(company))

    def frees_on(self, company, extra=0):
        """The date a slot opens again when used (+ extra planned) is at the
        cap: the oldest counted application + WINDOW days. None if under it."""
        dates = sorted(self.dates.get(key(company, self.aliases), []))
        if len(dates) + extra < self.cap(company) or not dates:
            return None
        return (dates[0] + dt.timedelta(days=self.window)).isoformat()

    def label(self, company):
        """'[Stripe 1/2 in 30d]'."""
        return f"[{company} {self.used(company)}/{self.cap(company)} in {self.window}d]"

    def slots(self, company):
        """'1 of 2 left' / '0 of 2 left (frees 2026-12-20)' for the by-hand lists."""
        left = self.left(company)
        free = f" (frees {self.frees_on(company)})" if left == 0 and self.frees_on(company) else ""
        return f"{left} of {self.cap(company)} left{free}"

    def reached(self, company):
        """Why applying to one more job at this company would go over the cap, or None."""
        if self.used(company) < self.cap(company):
            return None
        free = self.frees_on(company)
        return (f"company cap reached ({self.used(company)}/{self.cap(company)} in {self.window}d"
                + (f"; next slot {free}" if free else "") + ")")

    def companies(self):
        """Every company with an application on file: [(key, name, used, cap, last)]."""
        rows = [(k, self.names[k], len(self.dates.get(k, [])), self.caps.get(k, self.cap_default),
                 self.last[k].isoformat()) for k in self.names]
        return sorted(rows, key=lambda r: (-r[2], r[1].lower()))


def hold(work, usage):
    """Split a work list (highest score first) into (handed out, held): a job
    is held when its company's used + already-planned count reaches the cap."""
    out, held, planned = [], [], {}
    for j in work:
        k = key(j["company"], usage.aliases)
        used, cap = usage.used(j["company"]), usage.cap(j["company"])
        if used + planned.get(k, 0) >= cap:
            held.append({"company": j["company"], "title": j["title"], "url": j["url"], "used": used, "cap": cap,
                         "frees_on": usage.frees_on(j["company"], planned.get(k, 0))})
            continue
        planned[k] = planned.get(k, 0) + 1
        out.append(j)
    return out, held
