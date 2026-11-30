"""scripts/check_resume_src.py: copies the résumé folder, then notices any change."""
import importlib.util
import json
import os

from job_scout.runner.config import paths

spec = importlib.util.spec_from_file_location("check_resume_src", paths.ROOT / "scripts" / "check_resume_src.py")
crs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(crs)


def _folder(tmp_path):
    src = tmp_path / "resumes"
    src.mkdir()
    (src / "master.md").write_text("# Sample Person\n- Built a widget service.\n")
    (src / "Sample_Resume_SWE.pdf").write_bytes(b"%PDF-1.7 sample")
    (src / ".DS_Store").write_bytes(b"ignored")
    return src


def _init(tmp_path):
    src, dest = _folder(tmp_path), tmp_path / "profile" / "resume_src"
    crs.init(src, dest)
    return src, dest / crs.MANIFEST_NAME


def test_init_copies_and_records_every_file(tmp_path):
    src, manifest = _init(tmp_path)
    m = json.loads(manifest.read_text())
    assert m["source_dir"] == str(src.resolve())
    assert [f["name"] for f in m["files"]] == ["Sample_Resume_SWE.pdf", "master.md"]
    for f in m["files"]:
        assert (manifest.parent / f["name"]).read_bytes() == (src / f["name"]).read_bytes()
        assert len(f["sha256"]) == 64 and f["size"] > 0 and f["mtime"] and f["path"].startswith(str(src.resolve()))
    assert (src / "master.md").exists()  # copied, not moved


def test_unchanged_folder_passes(tmp_path):
    _, manifest = _init(tmp_path)
    assert crs.check(manifest) == ([], [])
    assert crs.main(["--manifest", str(manifest)]) == 0


def test_changed_content_fails(tmp_path):
    src, manifest = _init(tmp_path)
    (src / "master.md").write_text("# Sample Person\n- Built a gadget service.\n")  # same size
    errors, _ = crs.check(manifest)
    assert errors and "content changed" in errors[0]
    assert crs.main(["--manifest", str(manifest)]) == 1


def test_changed_size_fails(tmp_path):
    src, manifest = _init(tmp_path)
    (src / "master.md").write_text("longer text than before\n" * 3)
    assert "size changed" in crs.check(manifest)[0][0]


def test_missing_file_fails(tmp_path):
    src, manifest = _init(tmp_path)
    (src / "Sample_Resume_SWE.pdf").unlink()
    assert "missing" in crs.check(manifest)[0][0]


def test_missing_manifest_fails(tmp_path):
    assert crs.main(["--manifest", str(tmp_path / "nope.json")]) == 1


def test_touch_and_new_file_only_warn(tmp_path):
    src, manifest = _init(tmp_path)
    st = (src / "master.md").stat()
    os.utime(src / "master.md", ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))
    (src / "extra.docx").write_bytes(b"new")
    errors, warnings = crs.check(manifest)
    assert errors == []
    assert any("modified time" in w for w in warnings) and any("extra.docx" in w for w in warnings)


def test_init_refuses_to_write_inside_source(tmp_path):
    src = _folder(tmp_path)
    try:
        crs.init(src, src / "copies")
    except SystemExit as e:
        assert "inside the source" in str(e)
    else:
        raise AssertionError("init wrote inside the source folder")
    assert not (src / "copies").exists()


def test_example_profile_skips_the_check():
    assert paths.using_example()
    assert crs.main([]) == 0
