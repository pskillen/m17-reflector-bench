"""scripts/check_wheel.py against small made-up wheels."""

import importlib.util
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("check_wheel", ROOT / "scripts" / "check_wheel.py")
check_wheel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_wheel)

GOOD = {
    "m17bench/__init__.py": "",
    "m17bench/web/index.html": "<!doctype html>",
    "m17bench/web/vendor/preact.mjs": "export {}",
    "m17bench/store/builtin_clips/tone.c2": "x" * 8,
    "m17_reflector_bench-1.2.3.dist-info/METADATA": "Metadata-Version: 2.4\nName: m17-reflector-bench\nVersion: 1.2.3\n",
}


def _wheel(tmp_path, files):
    path = tmp_path / "m17_reflector_bench-1.2.3-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


def test_a_good_wheel_passes_and_counts_its_files(tmp_path):
    problems, count = check_wheel.check(_wheel(tmp_path, GOOD), "1.2.3")
    assert problems == []
    assert count == len(GOOD)


def test_missing_web_view_and_clips_fail(tmp_path):
    files = {k: v for k, v in GOOD.items() if "web/" not in k and "builtin_clips" not in k}
    problems, _ = check_wheel.check(_wheel(tmp_path, files), "1.2.3")
    assert "missing m17bench/web/index.html" in problems
    assert "missing m17bench/web/vendor/preact.mjs" in problems
    assert any("builtin_clips" in p for p in problems)


def test_a_version_mismatch_fails(tmp_path):
    problems, _ = check_wheel.check(_wheel(tmp_path, GOOD), "1.2.4")
    assert problems == ["metadata version 1.2.3 is not __version__ 1.2.4"]


def test_tests_tmp_and_claude_must_not_ship(tmp_path):
    files = dict(GOOD) | {"tests/test_x.py": "", "m17bench/tmp/notes.md": "", ".claude/settings.json": "{}"}
    problems, _ = check_wheel.check(_wheel(tmp_path, files), "1.2.3")
    assert len([p for p in problems if p.startswith("should not ship")]) == 3


def test_source_version_matches_the_package():
    from m17bench import __version__

    assert check_wheel.source_version() == __version__


def test_an_rc_tag_matches_the_normalised_wheel_version(tmp_path):
    meta = "m17_reflector_bench-1.2.3.dist-info/METADATA"
    rc = {**GOOD, meta: GOOD[meta].replace("Version: 1.2.3", "Version: 1.2.3rc1")}
    wheel = _wheel(tmp_path, rc)
    assert check_wheel.check(wheel, "1.2.3-rc.1")[0] == []
    assert check_wheel.check(wheel, "1.2.3rc1")[0] == []
    assert any("is not __version__" in p for p in check_wheel.check(wheel, "1.2.3-rc.2")[0])
    assert any("is not __version__" in p for p in check_wheel.check(wheel, "1.2.3")[0])
    assert check_wheel.check(_wheel(tmp_path, GOOD), "1.2.3")[0] == []
    assert check_wheel.normalise_version("0.1.0") == "0.1.0"
    assert check_wheel.normalise_version("0.1.0-rc.1") == "0.1.0rc1"
