#!/usr/bin/env python3
"""One key per company, so "Globex", "Globex, Inc." and "GLOBEX L.L.C." are
the same employer everywhere (sponsor lookup, manual-only check, and the
per-company cap).

  normalize("The Globex Corporation, Inc.")  -> "globex"
  company_key("Globex Web Services")         -> "globex"  (with an alias)

Aliases live in profile/company_aliases.json: {"variant": "canonical", ...}.
Both sides are normalized, and an alias is applied once (no chains). Use it
for brand vs legal names ("Initech" -> "Initech Holdings") and for
subsidiaries that hire through the parent.

Stdlib only.
"""
import functools
import json
import re
import sys
from pathlib import Path

import paths

# Legal-form words dropped from the END of a name (repeatedly), plus a
# leading "the". Words that carry meaning ("labs", "ai", "technologies",
# "group") are kept.
LEGAL_SUFFIXES = {"inc", "incorporated", "llc", "corp", "corporation", "co", "ltd", "limited",
                  "plc", "lp", "llp", "pllc", "pbc"}
# Letter runs left by dotted abbreviations once punctuation is removed:
# "L.L.C." -> "l l c" -> "llc", "U.S." -> "u s" -> "us".
_JOINS = [(re.compile(r"\bl l c\b"), "llc"), (re.compile(r"\bl l p\b"), "llp"),
          (re.compile(r"\bl p\b"), "lp"), (re.compile(r"\bd b a\b"), "dba"),
          (re.compile(r"\bu s a\b"), "usa"), (re.compile(r"\bu s\b"), "us")]
_DBA = re.compile(r"\s+(?:d\s*/\s*b\s*/\s*a|dba|d\.b\.a\.?)\s+", re.I)
ALIASES_FILE = "company_aliases.json"


def normalize(name):
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"['’`]", "", s)  # "Macy's" -> "macys"
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for rx, rep in _JOINS:
        s = rx.sub(rep, s)
    words = s.split()
    if "dba" in words[1:]:  # "legal name dba trade name": the legal name
        words = words[:words.index("dba", 1)]
    if len(words) > 1 and words[0] == "the":
        words = words[1:]
    # "Globex & Co., L.P." -> "globex and co lp" -> "globex"
    while len(words) > 1 and (words[-1] in LEGAL_SUFFIXES or words[-1] == "and"):
        words.pop()
    return " ".join(words)


def split_dba(name):
    """["Legal Name", "Trade Name"] for "Legal Name DBA Trade Name"; else [name]."""
    parts = [p.strip(" ,;") for p in _DBA.split(name or "") if p.strip(" ,;")]
    return parts or [name or ""]


@functools.lru_cache(maxsize=None)
def _file_aliases(path):
    try:
        raw = json.loads(open(path, encoding="utf-8").read())
    except FileNotFoundError:
        return {}
    return {normalize(k): normalize(v) for k, v in raw.items() if not str(k).startswith("_")}


def aliases_path():
    return paths.PROFILE_DIR / ALIASES_FILE


def load_aliases():
    """Normalized {variant: canonical} from profile/company_aliases.json ({} if missing)."""
    return _file_aliases(str(aliases_path()))


def pin_alias(variant, canonical, path=None):
    """Write "variant": "canonical" (both normalized) into the alias file,
    keeping every other entry, and make the next load_aliases() see it."""
    pin_aliases({variant: canonical}, path)


def pin_aliases(pairs, path=None):
    """Write several {variant: canonical} aliases in one go (see pin_alias)."""
    path = Path(path or aliases_path())
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for variant, canonical in pairs.items():
        data[normalize(variant)] = normalize(canonical)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    _file_aliases.cache_clear()


def company_key(name, aliases=None):
    """normalize(name), then one alias lookup. A "X DBA Y" name keys on X."""
    aliases = load_aliases() if aliases is None else aliases
    k = normalize(split_dba(name)[0])
    return aliases.get(k, k)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: company_key.py NAME [NAME ...]")
    for n in sys.argv[1:]:
        print(f"{n!r} -> {company_key(n)!r}")
