"""Find leftover git worktrees and merged/gone branches, and remove them safely.

Only git's safe operations are used: `git worktree remove` (refuses when the worktree has changes),
`git worktree prune` (only drops records whose folder is already gone), and `git branch -d` (refuses
unmerged branches). Worktrees in use by a live Claude session or a Remote Control host are marked
in_use and can't be removed from here.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone

from . import osplatform as platform
from .local import GIT_ENV

STALE_DAYS = 30


class CleanupError(Exception):
    pass


def _git(path: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                          env=GIT_ENV, errors="replace")


def _size(path: str, budget: int = 50000) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            budget -= 1
            if budget < 0:
                return total
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def default_branch(repo: str) -> str | None:
    r = _git(repo, "symbolic-ref", "--short", "-q", "refs/remotes/origin/HEAD")
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().split("/", 1)[-1]
    for b in ("main", "master"):
        if _git(repo, "show-ref", "--verify", "-q", f"refs/heads/{b}").returncode == 0:
            return b
    return None


def worktrees(repo: str) -> list[dict]:
    r = _git(repo, "worktree", "list", "--porcelain")
    items, cur = [], {}
    for line in r.stdout.splitlines() + [""]:
        if not line:
            if cur:
                items.append(cur)
            cur = {}
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur = {"path": val}
        elif key == "branch":
            cur["branch"] = val.removeprefix("refs/heads/")
        elif key == "HEAD":
            cur["head"] = val[:10]
        elif key in ("prunable", "locked", "detached", "bare"):
            cur[key] = val or True
    return items[1:]  # the first entry is the main working tree


def scan_repo(repo: str, in_use: set[str]) -> dict:
    now = datetime.now(timezone.utc)
    base = default_branch(repo)
    wts = []
    checked_out = set()
    for wt in worktrees(repo):
        path = wt["path"]
        if wt.get("branch"):
            checked_out.add(wt["branch"])
        exists = os.path.isdir(path)
        item = {"path": path, "branch": wt.get("branch"), "head": wt.get("head"), "exists": exists,
                "prunable": bool(wt.get("prunable")) or not exists, "locked": bool(wt.get("locked")),
                "in_use": platform.normpath(path) in {platform.normpath(p) for p in in_use}, "dirty": 0, "last_commit": None, "size": 0,
                "merged": False, "reasons": []}
        if exists:
            st = _git(path, "status", "--porcelain")
            item["dirty"] = len([x for x in st.stdout.splitlines() if x.strip()])
            lc = _git(path, "log", "-1", "--format=%cI")
            item["last_commit"] = lc.stdout.strip() or None
            item["size"] = _size(path)
        if base and item["branch"]:
            item["merged"] = _git(repo, "merge-base", "--is-ancestor", item["branch"], base).returncode == 0
        if item["prunable"]:
            item["reasons"].append("folder is gone")
        if item["merged"]:
            item["reasons"].append(f"merged into {base}")
        if item["last_commit"]:
            try:
                if now - datetime.fromisoformat(item["last_commit"]) > timedelta(days=STALE_DAYS):
                    item["reasons"].append(f"no commits for {STALE_DAYS}+ days")
            except ValueError:
                pass
        item["removable"] = (not item["in_use"] and not item["locked"] and item["dirty"] == 0
                             and bool(item["reasons"]) and item["exists"])
        wts.append(item)

    branches = []
    current = _git(repo, "symbolic-ref", "--short", "-q", "HEAD").stdout.strip()
    fmt = "%(refname:short)|%(upstream:track)|%(committerdate:iso-strict)"
    for line in _git(repo, "for-each-ref", "refs/heads", f"--format={fmt}").stdout.splitlines():
        name, track, date = (line.split("|") + ["", ""])[:3]
        if name in (base, current) or name in checked_out:
            continue
        merged = bool(base) and _git(repo, "merge-base", "--is-ancestor", name, base).returncode == 0
        gone = "[gone]" in track
        if merged or gone:
            branches.append({"name": name, "merged": merged, "upstream_gone": gone, "last_commit": date or None,
                             # -d only deletes merged branches; a gone-but-unmerged one (e.g. squash-merged
                             # PR) needs a manual `git branch -D` after checking
                             "deletable": merged})
    return {"repo": repo, "default_branch": base, "worktrees": wts, "branches": branches,
            "prunable": sum(w["prunable"] for w in wts)}


def scan(repos: list[str], in_use: set[str]) -> list[dict]:
    out = []
    for repo in repos:
        try:
            r = scan_repo(repo, in_use)
        except (subprocess.TimeoutExpired, OSError):
            continue
        if r["worktrees"] or r["branches"]:
            out.append(r)
    return out


def remove_worktree(repo: str, path: str, in_use: set[str]) -> None:
    # git prints C:/x on Windows while callers may pass C:\x; compare canonical forms
    listed = {platform.normpath(w["path"]): w["path"] for w in worktrees(repo)}
    path = listed.get(platform.normpath(path), "")
    if not path:
        raise CleanupError("That isn't a worktree of this repo.")
    if platform.normpath(path) in {platform.normpath(p) for p in in_use}:
        raise CleanupError("A Claude session or Remote Control host is using this worktree.")
    r = _git(repo, "worktree", "remove", path)  # no --force: git refuses if there are changes
    if r.returncode != 0:
        raise CleanupError(r.stderr.strip() or "git worktree remove failed")


def prune(repo: str) -> str:
    r = _git(repo, "worktree", "prune", "-v")
    if r.returncode != 0:
        raise CleanupError(r.stderr.strip() or "git worktree prune failed")
    return (r.stdout + r.stderr).strip()


def delete_branch(repo: str, branch: str) -> None:
    if branch.startswith("-"):
        raise CleanupError("Invalid branch name.")
    r = _git(repo, "branch", "-d", "--", branch)  # -d, not -D: refuses unmerged work
    if r.returncode != 0:
        raise CleanupError(r.stderr.strip() or "git branch -d failed")
