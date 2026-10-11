"""Which fltdck build this is (version + git commit), and whether a newer one is on GitHub."""

from __future__ import annotations

import json
import subprocess
import threading
import time
from importlib.metadata import PackageNotFoundError, version as pkg_version
from pathlib import Path

REPO = "yeshaib/fltdck"
HERE = Path(__file__).resolve().parent

_info: dict | None = None
_update: dict = {"checked_at": None, "status": "unknown"}
_lock = threading.Lock()


def _git(*args: str) -> str:
    try:
        r = subprocess.run(["git", "-C", str(HERE.parent), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=5, stdin=subprocess.DEVNULL)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def checkout_version() -> str | None:
    """In a source checkout: <major>.<minor> from pyproject.toml plus the commit count, like the build does."""
    import re
    try:
        text = (HERE.parent / "pyproject.toml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r'^\[tool\.fltdck\][^\[]*?^version\s*=\s*"(\d+\.\d+)"', text, re.M | re.S)
    n = _git("rev-list", "--count", "HEAD")
    return f"{m.group(1)}.{n}" if m and n.isdigit() else None


def build_info() -> dict:
    """{version, commit, dirty, commit_date, built_at, label}. Read once per process."""
    global _info
    if _info is not None:
        return _info
    try:
        v = pkg_version("fltdck")
    except PackageNotFoundError:
        v = "dev"
    info: dict = {}
    if (HERE.parent / ".git").exists():  # running from a checkout (uv run, editable install): ask git directly
        commit = _git("rev-parse", "HEAD")
        if commit:
            info = {"commit": commit, "commit_date": _git("log", "-1", "--format=%cI"),
                    "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")), "built_at": None}
            v = checkout_version() or v
    if not info:
        try:
            info = json.loads((HERE / "_build.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            info = {}
    commit = info.get("commit") or None
    _info = {"version": v, "commit": commit[:7] if commit else None, "commit_full": commit,
             "dirty": bool(info.get("dirty")), "commit_date": info.get("commit_date") or None,
             "built_at": info.get("built_at"), "label": v}   # plain numbers, e.g. 0.1.14
    return _info


def parse_compare(data: dict) -> dict:
    """GitHub compare <installed>...main → how this build relates to main."""
    behind, ahead = int(data.get("ahead_by") or 0), int(data.get("behind_by") or 0)
    status = "latest" if behind == 0 else "behind"
    return {"status": status, "behind": behind, "ahead": ahead,
            "latest_commit": ((data.get("commits") or [{}])[-1].get("sha") or "")[:7] or None if behind else None}


def check_updates(gh) -> dict:
    """Compare this build with GitHub: commits behind main (source installs) and the latest release tag.
    `gh` is github.gh (uses the user's gh login, so it also works while the repo is private)."""
    info = build_info()
    out: dict = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "status": "unknown",
                 "behind": None, "latest_release": None, "error": None}
    try:
        rel = json.loads(gh(["api", f"repos/{REPO}/releases/latest"], timeout=20) or "{}")
        out["latest_release"] = (rel.get("tag_name") or "").lstrip("v") or None
    except Exception:  # no releases yet, or offline
        pass
    if info["commit_full"]:
        try:
            data = json.loads(gh(["api", f"repos/{REPO}/compare/{info['commit_full']}...main"], timeout=20))
            out.update(parse_compare(data))
        except Exception as e:  # commit not on GitHub (local-only), offline, or no access
            msg = str(e)
            out["status"] = "unpushed" if "404" in msg or "No commit found" in msg else "unknown"
            out["error"] = None if out["status"] == "unpushed" else msg[:200]
    elif out["latest_release"]:
        out["status"] = "latest" if _numeric(out["latest_release"]) <= _numeric(info["version"]) else "behind"
    with _lock:
        _update.clear()
        _update.update(out)
    return out


def _numeric(v: str | None) -> tuple:
    return tuple(int(x) for x in (v or "0").split(".") if x.isdigit())


def update_status() -> dict:
    with _lock:
        return dict(_update)


def run_forever(gh, stop: threading.Event, every: float = 6 * 3600) -> None:
    stop.wait(20)  # let startup settle first
    while not stop.is_set():
        check_updates(gh)
        stop.wait(every)
