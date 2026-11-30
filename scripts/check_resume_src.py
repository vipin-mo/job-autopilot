#!/usr/bin/env python3
"""Check that your résumé source folder still matches its manifest (stdlib only).

profile/resume_src/ holds copies of the files in your résumé folder, and
profile/resume_src/MANIFEST.json records each original's full path, size,
modified time and sha256. This script re-hashes the ORIGINALS and exits 1 if
any file is missing or its size or content changed. A changed modified time
with identical content, or a new file in the folder, is only a warning.

The source folder is only ever opened for reading.

  python scripts/check_resume_src.py                # check (runner + run_once.sh call this)
  python scripts/check_resume_src.py --init DIR     # copy DIR's files into profile/resume_src/
                                                    # and write the manifest (re-run after you
                                                    # update your résumés)
"""
import argparse
import datetime as dt
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "job_scout"))
import paths  # noqa: E402

MANIFEST_NAME = "MANIFEST.json"


def default_dest():
    return paths.PROFILE_DIR / "resume_src"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:  # read-only
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _source_files(src):
    return sorted(p for p in src.iterdir() if p.is_file() and not p.name.startswith("."))


def _entry(p):
    st = p.stat()
    return {"name": p.name, "path": str(p), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "mtime": dt.datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
            "sha256": sha256(p)}


def init(src, dest):
    """Copy (never move) every file in `src` into `dest` and write the manifest."""
    src, dest = Path(src).resolve(), Path(dest).resolve()
    if not src.is_dir():
        raise SystemExit(f"not a folder: {src}")
    if dest == src or src in dest.parents:
        raise SystemExit("refusing to write inside the source folder")
    dest.mkdir(parents=True, exist_ok=True)
    files = []
    for p in _source_files(src):
        e = _entry(p)
        shutil.copy2(p, dest / p.name)
        if sha256(dest / p.name) != e["sha256"]:
            raise SystemExit(f"copy of {p.name} does not match the original")
        files.append(e)
    manifest = {"source_dir": str(src), "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                "files": files}
    (dest / MANIFEST_NAME).write_text(json.dumps(manifest, indent=1, ensure_ascii=False) + "\n")
    return manifest


def check(manifest_path):
    """-> (errors, warnings). Any error means the originals changed."""
    try:
        manifest = json.loads(Path(manifest_path).read_text())
    except (OSError, ValueError) as e:
        return [f"cannot read manifest {manifest_path}: {e}"], []
    errors, warnings = [], []
    listed = set()
    for e in manifest.get("files", []):
        p = Path(e["path"])
        listed.add(p.name)
        if not p.is_file():
            errors.append(f"missing: {p}")
            continue
        st = p.stat()
        if st.st_size != e["size"]:
            errors.append(f"size changed: {p} ({e['size']} -> {st.st_size} bytes)")
        elif sha256(p) != e["sha256"]:
            errors.append(f"content changed: {p}")
        elif st.st_mtime_ns != e.get("mtime_ns"):
            warnings.append(f"modified time changed, content identical: {p}")
    src = Path(manifest.get("source_dir", ""))
    if src.is_dir():
        for p in _source_files(src):
            if p.name not in listed:
                warnings.append(f"new file not in the manifest: {p}")
    elif manifest.get("source_dir"):
        errors.append(f"source folder missing: {src}")
    return errors, warnings


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--init", metavar="SRC_DIR", help="copy SRC_DIR's files and write a fresh manifest")
    ap.add_argument("--manifest", help=f"manifest path (default: profile/resume_src/{MANIFEST_NAME})")
    args = ap.parse_args(argv)
    if args.init:
        dest = Path(args.manifest).parent if args.manifest else default_dest()
        m = init(args.init, dest)
        print(f"copied {len(m['files'])} file(s) to {dest} and wrote {MANIFEST_NAME}")
        return 0
    manifest = Path(args.manifest) if args.manifest else default_dest() / MANIFEST_NAME
    if not args.manifest and paths.using_example():
        print("résumé source check: example profile in use, nothing to check")
        return 0
    errors, warnings = check(manifest)
    for w in warnings:
        print(f"résumé source check WARNING: {w}")
    for e in errors:
        print(f"résumé source check FAILED: {e}")
    if errors:
        print("Your résumé folder no longer matches the manifest. If you changed it on purpose, "
              "re-run with --init to refresh the copies and the manifest.")
        return 1
    print(f"résumé source check OK ({manifest})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
