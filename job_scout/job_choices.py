#!/usr/bin/env python3
"""Your per-job choices, kept apart from the queue (discover rewrites
data/to_apply.json; these must survive it). Stdlib only.

  data/resume_choice.json       {normalized job URL: "ai" | "ml" | "swe" | "cloud" | "fde"}
  data/overrides/<job>.json     {"url", "answers": [{"label", "value", "set"}]}

Résumé: the base PDF profile/resumes/base/<track>.pdf is uploaded for that
job (as <First>_<Last>_Resume.pdf), and essays read that résumé's text.
Answer override: any field whose label contains the substring (any case)
gets the value, before the profile table and the model; it is still
checked against banned_claims and against the field's options.
Pinned answers (`auto_apply.py pin`): the model-written answers of a dry run
you reviewed, saved with the field's exact label. A live run uses only these
for fields the model would write; it never asks the model for new text.
"""

COVER_LETTER = "__cover_letter__"   # pseudo-label of a pinned cover letter
import json
import os
import re
from datetime import date
from pathlib import Path

import paths
from apply_tracking import norm_url
from paths import DATA_DIR, PROFILE_DIR

TRACKS = ("ai", "ml", "swe", "cloud", "fde")
RESUME_CHOICE = DATA_DIR / "resume_choice.json"
OVERRIDES_DIR = DATA_DIR / "overrides"


def _load(path, default):
    return json.loads(path.read_text()) if path.exists() else default


def base_resume(track):
    return PROFILE_DIR / "resumes" / "base" / f"{track}.pdf"


def set_resume(url, track):
    if track not in TRACKS:
        raise ValueError(f"track must be one of {', '.join(TRACKS)}")
    if not base_resume(track).exists():
        raise FileNotFoundError(f"no base résumé {base_resume(track)}")
    data = _load(RESUME_CHOICE, {})
    data[norm_url(url)] = track
    RESUME_CHOICE.write_text(json.dumps(data, indent=1, sort_keys=True))


def resume_for(url):
    """The chosen track for this job, or None (use profile.json resume_pdf)."""
    return _load(RESUME_CHOICE, {}).get(norm_url(url))


def overrides_path(url):
    slug = re.sub(r"[^a-z0-9]+", "-", norm_url(url).lower()).strip("-")[:150]
    return OVERRIDES_DIR / f"{slug}.json"


def set_answer(url, label, value, today=None):
    if not label.strip():
        raise ValueError("label substring is empty")
    path = overrides_path(url)
    data = _load(path, {"url": url, "answers": []})
    data["answers"] = [a for a in data["answers"] if a["label"].lower() != label.strip().lower()]
    data["answers"].append({"label": label.strip(), "value": value, "set": today or date.today().isoformat()})
    OVERRIDES_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    return path


def answers_for(url):
    """This job's overrides: [{"label", "value", "exact"}]; exact (a pinned
    answer) matches the whole label, otherwise the label is a substring."""
    if not url:
        return []
    return [{"label": a["label"], "value": a["value"], "exact": bool(a.get("exact"))}
            for a in _load(overrides_path(url), {"answers": []})["answers"]]


def label_key(label):
    return re.sub(r"\s+", " ", (label or "").strip()).lower()


def pinned_cover_letter(url):
    return next((a["value"] for a in answers_for(url) if a["label"] == COVER_LETTER), None)


def runs_dir():
    return Path(os.environ.get("RUNNER_RUNS_DIR") or paths.read_env_file().get("RUNNER_RUNS_DIR")
                or paths.ROOT / "runs")


def slug(company, title):
    """The runner's file-name stem for a job (run.py job["slug"])."""
    return "".join(c if c.isalnum() else "-" for c in f"{company}-{title}")[:80]


def run_answers(job, run=None, root=None):
    """(run dir, [answers files]) of the job's latest run, or of `run` (a
    runs/ folder name): files that record this job's URL, or, for runs from
    before that, the files named after the job."""
    root = Path(root or runs_dir())
    stem, want = slug(job["company"], job["title"]), norm_url(job["url"])
    dirs = [root / run] if run else sorted((d for d in root.iterdir() if d.is_dir()), reverse=True)
    for d in dirs:
        found = []
        for f in sorted(d.glob("*.json")):
            try:
                data = json.loads(f.read_text())
            except ValueError:
                continue
            if not isinstance(data, dict) or "answers" not in data:
                continue
            url = data.get("url")
            if (url and norm_url(url) == want) or (not url and f.name.startswith(stem + "-")):
                found.append((f, data))
        if found:
            return d, found
    return None, []


def model_answers(data):
    """[(field, value)] the model wrote in one answers file (all passes),
    plus optional fields it left blank (value "")."""
    out = []
    for ps in data.get("passes") or [data]:
        by_id = {f["id"]: f for f in ps.get("fields", [])}
        for fid, a in (ps.get("answers") or {}).items():
            if str(a.get("basis", "")).startswith("answer API") and fid in by_id:
                out.append((by_id[fid], a["value"]))
    blank = {label_key(x) for x in data.get("model_blank") or []}
    for ps in data.get("passes") or [data]:
        for f in ps.get("fields", []):
            if label_key(f["label"]) in blank:
                out.append((f, ""))
    return out


def pin(job, run=None, only=None, root=None, today=None):
    """Save the model-written answers of the job's latest (or given) run as
    exact-label overrides. only: pin just fields whose label contains it.
    Returns (run dir, [(label, value)] pinned)."""
    d, files = run_answers(job, run, root)
    if not files:
        raise FileNotFoundError(f"no answers saved for this job under {root or runs_dir()}"
                                + (f"/{run}" if run else ""))
    path = overrides_path(job["url"])
    data = _load(path, {"url": job["url"], "answers": []})
    pinned = []
    for _, answers in files:
        for f, value in model_answers(answers):
            if only and only.lower() not in f["label"].lower():
                continue
            data["answers"] = [a for a in data["answers"] if label_key(a["label"]) != label_key(f["label"])]
            data["answers"].append({"label": f["label"], "value": value, "exact": True, "pinned": d.name,
                                    "set": today or date.today().isoformat()})
            pinned.append((f["label"], value))
    letter = d / f"{slug(job['company'], job['title'])}-cover-letter.txt"
    if letter.exists() and not only:
        data["answers"] = [a for a in data["answers"] if a["label"] != COVER_LETTER]
        data["answers"].append({"label": COVER_LETTER, "value": letter.read_text(), "exact": True,
                                "pinned": d.name, "set": today or date.today().isoformat()})
        pinned.append(("cover letter", letter.read_text()))
    OVERRIDES_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False))
    return d, pinned
