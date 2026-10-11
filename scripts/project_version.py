"""fltdck's version: <major>.<minor> from pyproject.toml ([tool.fltdck] version) plus the number of commits, e.g.
0.1.14. Every commit gets the next number, so newer builds always have a higher version.

Outside a git checkout (building from the PyPI sdist) the version stamped into fltdck/_build.json is used.

    python3 scripts/project_version.py      # prints the version
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def base(root: Path = ROOT) -> str:
    text = (root / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^\[tool\.fltdck\][^\[]*?^version\s*=\s*"(\d+\.\d+)"', text, re.M | re.S)
    if not m:
        raise SystemExit('pyproject.toml needs [tool.fltdck] version = "<major>.<minor>"')
    return m.group(1)


def commit_count(root: Path = ROOT) -> int | None:
    try:
        r = subprocess.run(["git", "-C", str(root), "rev-list", "--count", "HEAD"], capture_output=True, text=True,
                           timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    out = r.stdout.strip()
    return int(out) if r.returncode == 0 and out.isdigit() else None


def version(root: Path = ROOT) -> str:
    n = commit_count(root)
    if n is not None:
        return f"{base(root)}.{n}"
    try:  # sdist: no git history, use the stamp made when the sdist was built
        return json.loads((root / "fltdck" / "_build.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return f"{base(root)}.0"


if __name__ == "__main__":
    print(version(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT))
