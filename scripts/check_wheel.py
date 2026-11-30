"""Check a built wheel before it is released.

Usage: python scripts/check_wheel.py dist/m17_reflector_bench-<version>-py3-none-any.whl

Fails (exit 1, one line per problem) unless the wheel holds the web view and the built-in clips, its metadata version
is the package's ``__version__`` (an rc may be spelt ``0.1.0-rc.1`` or ``0.1.0rc1``; read from src/m17bench/version.py), and it carries nothing from tests/, tmp/ or
.claude/. Prints the file count when it passes.
"""

from __future__ import annotations

import fnmatch
import re
import sys
import zipfile
from pathlib import Path

VERSION_FILE = Path(__file__).resolve().parent.parent / "src" / "m17bench" / "version.py"
REQUIRED = ("m17bench/web/index.html", "m17bench/web/vendor/preact.mjs")
REQUIRED_GLOBS = ("m17bench/store/builtin_clips/*.c2",)
FORBIDDEN_PARTS = ("tests", "tmp", ".claude")


def source_version(path: Path = VERSION_FILE) -> str:
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', path.read_text(), re.MULTILINE)
    if not match:
        raise ValueError(f"no __version__ in {path}")
    return match.group(1)


def normalise_version(version: str) -> str:
    """The wheel's spelling of a SemVer release: ``0.1.0-rc.1`` and ``0.1.0rc1`` both become ``0.1.0rc1``."""
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:[-.]?rc[-.]?(\d+))?", version.strip())
    if not match:
        return version.strip()
    return match.group(1) + (f"rc{int(match.group(2))}" if match.group(2) else "")


def metadata_version(names: list[str], read) -> str | None:
    for name in names:
        parts = name.split("/")
        if len(parts) == 2 and parts[0].endswith(".dist-info") and parts[1] == "METADATA":
            for line in read(name).decode("utf-8").splitlines():
                if line.startswith("Version:"):
                    return line.split(":", 1)[1].strip()
    return None


def check(wheel: Path, version: str) -> tuple[list[str], int]:
    """The problems found (empty when the wheel is fine) and the number of files in it."""
    problems: list[str] = []
    with zipfile.ZipFile(wheel) as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        for want in REQUIRED:
            if want not in names:
                problems.append(f"missing {want}")
        for pattern in REQUIRED_GLOBS:
            if not fnmatch.filter(names, pattern):
                problems.append(f"nothing matches {pattern}")
        found = metadata_version(names, zf.read)
        if found is None:
            problems.append("no Version in the wheel's METADATA")
        elif normalise_version(found) != normalise_version(version):
            problems.append(f"metadata version {found} is not __version__ {version}")
        for name in names:
            if any(part in FORBIDDEN_PARTS for part in name.split("/")[:-1]):
                problems.append(f"should not ship {name}")
    return problems, len(names)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: check_wheel.py WHEEL", file=sys.stderr)
        return 2
    wheel = Path(argv[0])
    problems, count = check(wheel, source_version())
    for problem in problems:
        print(f"check_wheel: {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"{wheel.name}: {count} files, version {source_version()}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
