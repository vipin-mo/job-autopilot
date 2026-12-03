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
"""
import json
import re
from datetime import date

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
    """[(label substring, value)] set for this job."""
    if not url:
        return []
    return [(a["label"], a["value"]) for a in _load(overrides_path(url), {"answers": []})["answers"]]
