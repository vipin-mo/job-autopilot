"""The résumé file the runner uploads, and the text of that résumé (stdlib only).

upload_copy(src, dest_dir): a copy named "<First>_<Last>_Resume.pdf" from
  profile.json identity. Employers see the uploaded file's name, so a working
  name such as "swe.pdf" is never uploaded.
text(pdf): what the uploaded résumé says, so essays know what the employer
  already has. Read from, in order: a .txt / .md with the same name next to
  the PDF; a .docx with the same name; the .docx beside a byte-identical PDF
  in profile/resume_src/ (a .docx is a zip of XML). None if none exists.
"""
import hashlib
import html
import re
import shutil
import zipfile
from pathlib import Path

from .config import paths


def upload_name(profile=None):
    ident = (profile or paths.profile())["identity"]
    part = lambda s: re.sub(r"[^A-Za-z0-9-]+", "", str(s or "").strip().replace(" ", "-"))  # noqa: E731
    first, last = part(ident.get("first")), part(ident.get("last"))
    if not (first and last):
        raise ValueError("profile.json identity.first / identity.last are needed for the résumé file name")
    return f"{first}_{last}_Resume.pdf"


def upload_copy(src, dest_dir, profile=None):
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dst = dest_dir / upload_name(profile)
    shutil.copyfile(src, dst)
    return dst


def docx_text(path):
    """Paragraph text of a .docx, one paragraph per line."""
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", errors="replace")
    out = []
    for para in re.split(r"</w:p>", xml):
        para = re.sub(r"<w:tab\s*/>", "\t", para)
        para = re.sub(r"<w:br\s*/>", "\n", para)
        t = html.unescape(re.sub(r"<[^>]+>", "", para)).strip()
        if t:
            out.append(t)
    return "\n".join(out)


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def text(pdf, source_dir=None):
    pdf = Path(pdf)
    for ext in (".txt", ".md"):
        side = pdf.with_suffix(ext)
        if side.exists():
            return side.read_text()
    if pdf.with_suffix(".docx").exists():
        return docx_text(pdf.with_suffix(".docx"))
    source_dir = Path(source_dir or paths.PROFILE_DIR / "resume_src")
    if pdf.exists() and source_dir.is_dir():
        want = _sha(pdf)
        for other in sorted(source_dir.glob("*.pdf")):
            if other.with_suffix(".docx").exists() and _sha(other) == want:
                return docx_text(other.with_suffix(".docx"))
    return None
