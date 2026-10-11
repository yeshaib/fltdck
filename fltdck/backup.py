"""Back up a local-only repo to a new private GitHub repo.

Nothing in the working copy changes: committed history is pushed as-is, and uncommitted files the
user explicitly selects are committed through a *temporary* index (GIT_INDEX_FILE) with
`git commit-tree`, then pushed to a separate `backup/<date>` branch. The user's files, index, HEAD,
and branches are untouched; the only local changes are the new remote and the current branch's
upstream.
"""

from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable

from .local import GIT_ENV

GITHUB_FILE_LIMIT = 100 * 1024 * 1024     # GitHub rejects pushes containing larger blobs
LARGE_WARN = 50 * 1024 * 1024             # GitHub warns above this
SECRET_PATTERNS = [".env", ".env.*", "*.env", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "*.jks",
                   "id_rsa*", "id_ed25519*", "*.ppk", "credentials*", "*secret*", "*.mobileprovision",
                   "service-account*.json", "*.sqlite", "*.db"]
JUNK_NAMES = {"node_modules", ".DS_Store", "__pycache__", ".venv", "venv", "dist", "build", ".next", ".cache",
              "DerivedData", "Pods", ".gradle", "target", "coverage", ".idea"}
NAME_OK = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class BackupError(Exception):
    pass


def git(path: str, *args: str, env: dict | None = None, timeout: int = 120, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, encoding="utf-8", timeout=timeout,
                       env={**GIT_ENV, **(env or {})}, errors="replace")
    if check and r.returncode != 0:
        raise BackupError(f"git {args[0]} failed: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


def suggest_name(folder: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", folder).strip("-.") or "backup"
    return name[:100]


def classify(rel: str) -> list[str]:
    base = os.path.basename(rel.rstrip("/"))
    flags = []
    if any(fnmatch.fnmatch(base.lower(), p) for p in SECRET_PATTERNS):
        flags.append("secret")
    parts = Path(rel.rstrip("/")).parts
    if any(part in JUNK_NAMES for part in parts):
        flags.append("junk")
    if parts and parts[0] in (".claude", ".vscode", ".idea") or base == "settings.local.json":
        flags.append("local")  # personal editor/Claude Code settings
    return flags


def _size(p: Path, budget: list[int]) -> int:
    """Size of a file or folder, giving up after `budget` entries (huge folders are junk anyway)."""
    try:
        if p.is_file() or p.is_symlink():
            return p.lstat().st_size
        total = 0
        for root, _dirs, files in os.walk(p):
            for f in files:
                budget[0] -= 1
                if budget[0] < 0:
                    return total
                try:
                    total += os.lstat(os.path.join(root, f)).st_size
                except OSError:
                    pass
        return total
    except OSError:
        return 0


def uncommitted(path: str) -> list[dict]:
    """Changed and untracked entries (untracked folders collapsed), with size and flags."""
    out = git(path, "status", "--porcelain=v1", "-z", "--untracked-files=normal")
    entries, tokens, i = [], out.split("\0"), 0
    while i < len(tokens):
        t = tokens[i]
        i += 1
        if len(t) < 4:
            continue
        xy, rel = t[:2], t[3:]
        if xy[0] in "RC":
            i += 1  # skip the original path of a rename/copy
        deleted = "D" in xy
        full = Path(path, rel)
        size = 0 if deleted else _size(full, [20000])
        flags = classify(rel)
        if size > GITHUB_FILE_LIMIT and full.is_file():
            flags.append("too_large")
        elif size > LARGE_WARN:
            flags.append("large")
        entries.append({"path": rel, "status": "untracked" if xy == "??" else ("deleted" if deleted else "modified"),
                        "is_dir": rel.endswith("/"), "size": size, "flags": flags})
    entries.sort(key=lambda e: (bool(e["flags"]), e["path"].lower()))
    return entries


def history_issues(path: str) -> dict:
    """Committed blobs too big for GitHub, and secret-looking files in the current tree."""
    if not has_commits(path):
        return {"too_large": [], "large": [], "secrets": []}
    objs = git(path, "rev-list", "--objects", "--all", timeout=300)
    batch = subprocess.run(["git", "-C", path, "cat-file", "--batch-check=%(objecttype) %(objectsize) %(rest)"],
                           input=objs, capture_output=True, text=True, encoding="utf-8", timeout=300, env=GIT_ENV, errors="replace")
    too_large, large = [], []
    for line in batch.stdout.splitlines():
        parts = line.split(" ", 2)
        if len(parts) == 3 and parts[0] == "blob":
            size = int(parts[1])
            if size > GITHUB_FILE_LIMIT:
                too_large.append({"path": parts[2], "size": size})
            elif size > LARGE_WARN:
                large.append({"path": parts[2], "size": size})
    tree = git(path, "ls-tree", "-r", "--name-only", "HEAD").splitlines()
    secrets = [f for f in tree if "secret" in classify(f)]
    return {"too_large": too_large, "large": large, "secrets": secrets[:50]}


def has_commits(path: str) -> bool:
    return subprocess.run(["git", "-C", path, "rev-parse", "--verify", "-q", "HEAD"], capture_output=True,
                          env=GIT_ENV).returncode == 0


def preview(path: str, owner: str, exists: Callable[[str], bool]) -> dict:
    name = suggest_name(os.path.basename(path))
    remotes = dict(line.split(maxsplit=1) for line in git(path, "remote", "-v").splitlines()
                   if line.endswith("(push)")) if git(path, "remote").strip() else {}
    commits = int(git(path, "rev-list", "--count", "HEAD").strip()) if has_commits(path) else 0
    branch = git(path, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or None
    taken = exists(f"{owner}/{name}")
    alt = next((f"{name}-{s}" for s in ("backup", "local", "2", "3") if not exists(f"{owner}/{name}-{s}")), None) \
        if taken else None
    return {
        "path": path, "owner": owner, "suggested_name": alt or name, "name_taken": f"{owner}/{name}" if taken else None,
        "remote_name": "origin" if "origin" not in remotes else "github",
        "existing_remotes": {k: v.replace(" (push)", "") for k, v in remotes.items()},
        "branch": branch, "commits": commits, "history": history_issues(path), "uncommitted": uncommitted(path),
        "backup_branch": f"backup/{datetime.now().strftime('%Y-%m-%d-%H%M')}",
    }


def snapshot_commit(path: str, include: list[str], message: str) -> str:
    """Commit HEAD + the selected paths via a temporary index; returns the commit SHA. Touches nothing else."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {"GIT_INDEX_FILE": os.path.join(tmp, "index")}
        if has_commits(path):
            git(path, "read-tree", "HEAD", env=env)
        else:
            git(path, "read-tree", "--empty", env=env)
        for rel in include:
            # -A picks up modifications, new files, and deletions for this path
            git(path, "add", "-A", "--", rel.rstrip("/"), env=env, timeout=600)
        tree = git(path, "write-tree", env=env).strip()
        parents = ["-p", "HEAD"] if has_commits(path) else []
        ident = {"GIT_AUTHOR_NAME": "fltdck backup", "GIT_AUTHOR_EMAIL": "fltdck@localhost",
                 "GIT_COMMITTER_NAME": "fltdck backup", "GIT_COMMITTER_EMAIL": "fltdck@localhost"}
        # Use the user's identity when configured
        for key, cfg in (("NAME", "user.name"), ("EMAIL", "user.email")):
            v = git(path, "config", cfg, check=False).strip()
            if v:
                ident[f"GIT_AUTHOR_{key}"] = ident[f"GIT_COMMITTER_{key}"] = v
        return git(path, "commit-tree", tree, *parents, "-m", message, env=ident).strip()


def run(path: str, *, name: str, owner: str, private: bool, include: list[str], description: str | None,
        create_repo: Callable[[str, bool, str | None], str], remote_name: str = "origin") -> dict:
    """create_repo(owner/name, private, description) -> clone URL. Returns what was pushed."""
    if not NAME_OK.match(name):
        raise BackupError("Repo names can use letters, numbers, '.', '-' and '_' only.")
    if not has_commits(path) and not include:
        raise BackupError("This repo has no commits. Select some files to back up.")
    issues = history_issues(path)
    if issues["too_large"]:
        big = ", ".join(f["path"] for f in issues["too_large"][:3])
        raise BackupError(f"History contains files over GitHub's 100 MB limit ({big}); the push would be rejected.")
    too_big_selected = [e["path"] for e in uncommitted(path) if e["path"] in include and "too_large" in e["flags"]]
    if too_big_selected:
        raise BackupError(f"Selected files exceed GitHub's 100 MB limit: {', '.join(too_big_selected[:3])}")

    # Build the snapshot before touching GitHub, so a git problem doesn't leave an empty repo behind.
    backup_sha = snapshot_commit(path, include, "fltdck backup of uncommitted work") if include else None
    url = create_repo(f"{owner}/{name}", private, description)
    git(path, "remote", "add", remote_name, url)
    pushed = []
    branch = git(path, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip()
    if has_commits(path):
        target = branch or "main"
        src = branch or "HEAD"
        git(path, "push", "-u" if branch else "--no-verify", remote_name, f"{src}:refs/heads/{target}", timeout=1800)
        pushed.append(target)
    if backup_sha:
        bname = f"backup/{datetime.now().strftime('%Y-%m-%d-%H%M')}"
        git(path, "push", remote_name, f"{backup_sha}:refs/heads/{bname}", timeout=1800)
        pushed.append(bname)
    return {"repo": f"{owner}/{name}", "url": url, "remote": remote_name, "branches": pushed,
            "backup_commit": backup_sha}
