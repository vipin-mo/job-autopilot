#!/usr/bin/env python3
"""Saved job descriptions (stdlib only). Postings change and vanish, so the
text is kept for the jobs that matter:

  data/postings/<company>--<title>--<id>.md   one readable file per job
  data/postings/index.json                    {normalized URL: {file, company, title, saved, kind}}

Saved when discover adds a job to the queue ("queued"), and again each time
the runner opens it to apply, dry runs included ("applying": the version you
applied to). prune() (end of each discover) deletes the files of jobs you
didn't apply to (skipped, closed, never approved, or gone from the queue)
once they are older than POSTINGS_KEEP_DAYS (60); anything submitted or
unverified is kept for good. `auto_apply.py show` prints one.
"""
import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

import paths
from apply_tracking import norm_url
from paths import DATA_DIR

DIR = DATA_DIR / "postings"
INDEX = DIR / "index.json"
KEPT_STATUSES = ("submitted", "unverified")


def keep_days():
    return int(os.environ.get("POSTINGS_KEEP_DAYS") or paths.read_env_file().get("POSTINGS_KEEP_DAYS") or 60)


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def _slug(s, n):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:n].strip("-") or "x"


def file_for(job):
    nu = norm_url(job.get("url", ""))
    return DIR / f"{_slug(job.get('company'), 30)}--{_slug(job.get('title'), 50)}--{hashlib.sha1(nu.encode()).hexdigest()[:8]}.md"


def save(job, text, kind="queued", meta=None, today=None, resume=None):
    """Write the job's description with a short header; returns the path.
    Re-saving replaces the text (the newest version wins) but keeps the date
    it was first saved. resume=(file name, text): the résumé uploaded for this
    application, added at the end so you know what the employer got."""
    if not (text or "").strip():
        return None
    DIR.mkdir(parents=True, exist_ok=True)
    meta = meta or {}
    path, nu = file_for(job), norm_url(job.get("url", ""))
    index = _load(INDEX, {})
    first = (index.get(nu) or {}).get("first_saved") or today or dt.date.today().isoformat()
    now = today or dt.date.today().isoformat()
    head = [f"# {job.get('company', '')} — {job.get('title', '')}", "",
            f"- Link: {job.get('url', '')}"]
    for label, k in (("Location", "location"), ("Pay", "comp"), ("Source", "source"), ("H1B", "sponsor_tier"),
                     ("Fit score", "score")):
        v = meta.get(k, job.get(k))
        if v not in (None, ""):
            head.append(f"- {label}: {v}")
    if resume:
        head.append(f"- Résumé uploaded: {resume[0]}")
    head += [f"- Saved: {now} ({kind}); first saved {first}", "", "---", ""]
    tail = (f"\n\n---\n\n## Résumé uploaded ({resume[0]})\n\n{(resume[1] or '(text not found)').strip()}\n"
            if resume else "\n")
    path.write_text("\n".join(head) + text.strip() + tail, encoding="utf-8")
    index[nu] = {"file": path.name, "company": job.get("company", ""), "title": job.get("title", ""),
                 "url": job.get("url", ""), "saved": now, "first_saved": first, "kind": kind,
                 **({"resume": resume[0]} if resume else {})}
    INDEX.write_text(json.dumps(index, indent=1, sort_keys=True, ensure_ascii=False))
    return path


def find(query):
    """Index entries matching a URL (exact job) or a company / title substring."""
    index = _load(INDEX, {})
    q = (query or "").strip()
    if q.startswith("http"):
        e = index.get(norm_url(q))
        return [e] if e else []
    ql = q.lower()
    return sorted((e for e in index.values() if ql in e["company"].lower() or ql in e["title"].lower()),
                  key=lambda e: e["saved"], reverse=True)


def text_of(entry):
    p = DIR / entry["file"]
    return p.read_text(encoding="utf-8") if p.exists() else None


def prune(today=None, days=None):
    """Delete saved descriptions of jobs you didn't apply to, older than
    `days` (default POSTINGS_KEEP_DAYS). Kept regardless of age: jobs
    submitted or unverified (apply log), and jobs still waiting in the queue
    (undecided, or approved and not done). Returns the deleted file names."""
    today = today or dt.date.today()
    days = keep_days() if days is None else days
    index = _load(INDEX, {})
    if not index:
        return []
    log = _load(DATA_DIR / "apply_log.json", [])
    last = {}
    for a in log:
        last[a.get("key")] = a.get("status")
    applied = {k for k, s in last.items() if s in KEPT_STATUSES}
    applied |= {norm_url(a.get("url", "")) for a in _load(DATA_DIR / "manual_applications.json", {}).values() if a.get("url")}
    approvals = _load(DATA_DIR / "approvals.json", {})
    waiting = set()
    for j in _load(DATA_DIR / "to_apply.json", []):
        nu = norm_url(j.get("url", ""))
        d = (approvals.get(nu) or {}).get("decision")
        if d != "skip" and last.get(nu) not in ("blocked",):
            waiting.add(nu)
    gone = []
    for nu, e in list(index.items()):
        if nu in applied or nu in waiting:
            continue
        try:
            age = (today - dt.date.fromisoformat(e.get("saved", ""))).days
        except ValueError:
            continue
        if age > days:
            (DIR / e["file"]).unlink(missing_ok=True)
            gone.append(e["file"])
            del index[nu]
    if gone:
        INDEX.write_text(json.dumps(index, indent=1, sort_keys=True, ensure_ascii=False))
    return gone
