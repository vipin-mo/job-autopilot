#!/usr/bin/env python3
"""data/needs_you.md: things only you can do, one section per writer.

runner/run.py writes "unsupported-ats" (approved jobs on ATSs it can't fill);
runner/discover.py writes "page-failures" (postings that wouldn't load 3
times). Each writer replaces only its own section, so neither wipes the
other's list. Stdlib only.
"""
import datetime as dt
import re

from paths import DATA_DIR

FILE = DATA_DIR / "needs_you.md"


def _markers(name):
    return f"<!-- section:{name} -->", f"<!-- /section:{name} -->"


def write_section(name, heading, body, path=None):
    """Replace section `name` with `heading` + `body` (markdown); an empty
    body removes the section."""
    path = path or FILE
    text = path.read_text() if path.exists() else ""
    start, end = _markers(name)
    text = re.sub(rf"\n*{re.escape(start)}.*?{re.escape(end)}\n*", "\n\n", text, flags=re.S).strip()
    if not text.startswith("# Needs you"):
        text = "# Needs you\n\n" + text
    text = re.sub(r"\A# Needs you[^\n]*", f"# Needs you (updated {dt.date.today()})", text)
    if body.strip():
        text = f"{text.rstrip()}\n\n{start}\n## {heading}\n\n{body.strip()}\n{end}"
    path.write_text(text.rstrip() + "\n")


def read_section(name, path=None):
    path = path or FILE
    if not path.exists():
        return ""
    start, end = _markers(name)
    m = re.search(rf"{re.escape(start)}\n(.*?){re.escape(end)}", path.read_text(), re.S)
    return m.group(1) if m else ""
