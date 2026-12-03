"""Where your profile and the pipeline's state live (stdlib only).

  profile/  (JOB_PROFILE_DIR)  your facts: profile.json, cv.md, notes.md,
                               rubric.md, search.json, résumé PDF. Git-ignored.
  data/     (JOB_DATA_DIR)     queue, approvals, apply log, seen store,
                               fetch snapshots. Git-ignored.
Importing this module sets umask 077, so all of it is private to your user.
If profile/ doesn't exist yet, profile.example/ is used so you can try the
fetcher, but the runner refuses to submit with the example profile.
"""
import json
import os
import re
from pathlib import Path

# Everything the pipeline writes (queue, screenshots of filled forms, cover
# letters, saved sign-in cookies, the browser profile) is readable by you only.
os.umask(0o077)

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DIR = ROOT / "profile.example"
PROFILE_DIR = Path(os.environ.get("JOB_PROFILE_DIR", ROOT / "profile"))
if not PROFILE_DIR.exists():
    PROFILE_DIR = EXAMPLE_DIR
DATA_DIR = Path(os.environ.get("JOB_DATA_DIR", ROOT / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)
SECRETS_DIR = Path(os.environ.get("JOB_SECRETS_DIR", ROOT / "secrets"))
# settings + secrets file (KEY=value lines); RUNNER_ENV_FILE moves it
ENV_FILE = Path(os.environ.get("RUNNER_ENV_FILE", ROOT / ".env"))


def read_env_file(path=None):
    """{key: value} from a .env file (missing file: {}). Blank lines and
    # comments are skipped; one pair of matching quotes around a value is
    removed. Parsing only: callers decide which keys go into os.environ."""
    path = Path(path or ENV_FILE)
    out = {}
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def using_example():
    return PROFILE_DIR.resolve() == EXAMPLE_DIR.resolve()


def profile():
    return json.loads((PROFILE_DIR / "profile.json").read_text())


def search_config():
    return json.loads((PROFILE_DIR / "search.json").read_text())


def resume_pdf():
    return PROFILE_DIR / profile().get("resume_pdf", "resume.pdf")


def jobsearch_dir():
    """The daily-picks folder (.env JOBSEARCH_DIR; the shell's environment
    wins), or None when it isn't set. Only this one key is read from .env."""
    v = os.environ.get("JOBSEARCH_DIR") or read_env_file().get("JOBSEARCH_DIR")
    return Path(v).expanduser() if v else None


def full_name():
    i = profile()["identity"]
    return f"{i['first']} {i['last']}"


# A value you still have to fill in: "TODO_" plus capitals/digits, e.g. TODO_OWNER.
PLACEHOLDER_RX = re.compile(r"^TODO_[A-Z0-9_]+$")


def placeholder_fields(obj=None, prefix=""):
    """Paths of every profile.json value that is still a placeholder, e.g.
    ["identity.zip", "educationEntries[0].start"]. The runner refuses
    live runs while this is non-empty."""
    if obj is None:
        obj = profile()
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            found += placeholder_fields(v, f"{prefix}.{k}" if prefix else k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            found += placeholder_fields(v, f"{prefix}[{i}]")
    elif isinstance(obj, str) and PLACEHOLDER_RX.match(obj.strip()):
        found.append(prefix)
    return found
