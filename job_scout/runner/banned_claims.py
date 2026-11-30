"""Reject model-written text that repeats a claim you've marked false.

This is a code check, not a prompt instruction. The list lives in
profile/banned_claims.txt, one entry per line ("#" starts a comment):

  phrase            banned everywhere
  phrase @ scope    banned only in a paragraph (text between blank lines)
                    that also mentions scope, e.g. "patented @ Widget Search"

Matching ignores case, hyphen vs space, dash styles and number formats:
"350K", "350k+", "350,000" and "350000" are the same number; a "%" or "+"
after a number is optional, so "97.5" also matches "97.5%"; "a month",
"/month" and "per month" are the same. Numbers match whole: "97.5%" never
matches "197.5%" or "97.55%".

answerer runs check() on every model-written free-text answer and cover letter;
resume_or_base() is for tailored résumés. Each rejection is printed and
appended to data/banned_claims_log.jsonl (phrase, scope, field, action) so you
can tune the list.
"""
import datetime as dt
import json
import re
import unicodedata
from dataclasses import dataclass

from .config import paths

FILE = paths.PROFILE_DIR / "banned_claims.txt"
LOG = paths.DATA_DIR / "banned_claims_log.jsonl"

_NUM_TOKEN = re.compile(r"(\$?)(\d+(?:\.\d+)?)(%?)(\+?)")


def _fmt(x):
    return str(int(x)) if x == int(x) else repr(x)


def normalize(text):
    s = unicodedata.normalize("NFKC", text).lower()
    s = re.sub(r"[‐-―−]", "-", s).replace("‘", "'").replace("’", "'")
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)                       # 350,000 -> 350000
    s = re.sub(r"(?<![\w.])(\d+(?:\.\d+)?) ?k(?![a-z0-9])",                # 350k -> 350000
               lambda m: _fmt(float(m.group(1)) * 1000), s)
    s = re.sub(r"(?<=\d)\s*(?:%|percent\b)", "%", s)                       # 97.5 percent -> 97.5%
    s = re.sub(r"\s*(?:/|\bper\b|\ban?\b)\s*(hour|day|week|month|year)\b", r" per \1", s)
    s = re.sub(r"[-_]+", " ", s)                                           # fault-tolerant -> fault tolerant
    return re.sub(r"\s+", " ", s).strip()


def _pattern(phrase):
    toks = normalize(phrase).split(" ")
    parts = []
    for t in toks:
        m = _NUM_TOKEN.fullmatch(t)
        if m:
            parts.append(re.escape(m.group(1)) + r"(?<![\d.])" + re.escape(m.group(2)) + r"(?!\d|\.\d)%?\+?")
        else:
            parts.append(re.escape(t))
    rx = r" ?".join(parts)
    if re.match(r"[a-z0-9]", toks[0]):
        rx = r"(?<![a-z0-9])" + rx
    if re.search(r"[a-z0-9]$", toks[-1]) and not _NUM_TOKEN.fullmatch(toks[-1]):
        rx += r"(?![a-z0-9])"
    return re.compile(rx)


@dataclass
class Rule:
    phrase: str
    scope: str
    rx: re.Pattern
    scope_rx: re.Pattern


def parse(text):
    rules = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        phrase, _, scope = line.rpartition(" @ ") if " @ " in line else (line, "", "")
        phrase, scope = phrase.strip(), scope.strip()
        if phrase:
            rules.append(Rule(phrase, scope, _pattern(phrase), _pattern(scope) if scope else None))
    return rules


def load(path=None):
    path = path or FILE
    return parse(path.read_text()) if path.exists() else []


def find(text, rules=None):
    """-> [{"phrase", "scope", "paragraph"}] for every banned phrase in `text`."""
    rules = load() if rules is None else rules
    hits = []
    for i, para in enumerate(re.split(r"\n\s*\n", text or "")):
        norm = normalize(para)
        for r in rules:
            if r.scope_rx and not r.scope_rx.search(norm):
                continue
            if r.rx.search(norm):
                hits.append({"phrase": r.phrase, "scope": r.scope, "paragraph": i})
    return hits


def check(text, field, action, rules=None, **context):
    """find(), logging each hit. Returns the hits (empty = text is clean)."""
    hits = find(text, rules)
    for h in hits:
        scope = f" @ {h['scope']}" if h["scope"] else ""
        print(f"  [banned claim] {field!r}: {h['phrase']!r}{scope} (paragraph {h['paragraph'] + 1}) -> {action}")
        rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "field": field, "action": action, **h, **context}
        try:
            LOG.parent.mkdir(parents=True, exist_ok=True)
            with LOG.open("a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass
    return hits


def resume_or_base(tailored_text, tailored_pdf, base_pdf, rules=None, **context):
    """The tailored résumé if none of its lines repeats a banned claim, else
    the base résumé for that track. Separate entries in `tailored_text` (the
    skills block, each job, each project) with blank lines: scoped phrases are
    checked per paragraph, so one run-on block would let a scope in one entry
    ban a phrase that is true in another."""
    if check(tailored_text, "tailored résumé", "used base résumé", rules, **context):
        return base_pdf
    return tailored_pdf
