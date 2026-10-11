"""Discover and inspect local git repositories."""

from __future__ import annotations

import os
import subprocess
import time
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path

from . import osplatform
from .urls import normalize_remote

GIT_ENV = {
    **os.environ,
    "GIT_OPTIONAL_LOCKS": "0",       # don't take index.lock while reading status
    "GIT_TERMINAL_PROMPT": "0",      # never block on credential prompts
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes -o ConnectTimeout=10",
    "LC_ALL": "C",
}


ROOT_TIMEOUT = 20          # seconds a scan root may take before it's treated as blocked
RETRY_BLOCKED_AFTER = 600  # don't re-try a blocked root more often than this
_inflight: dict[str, Future] = {}   # root -> walk that timed out and may still be stuck
_blocked_at: dict[str, float] = {}
_root_status: dict[str, str] = {}   # root -> ok | missing | blocked


def root_status(roots: list[Path]) -> list[dict]:
    """Status of each scan root from the last scan, without touching the filesystem (that can block)."""
    out = []
    for r in roots:
        st = _root_status.get(str(r), "unknown")
        out.append({"path": str(r), "exists": st == "ok", "status": st})
    return out


def _walk(root: Path, max_depth: int, skip_dirs: set[str]) -> list[dict] | None:
    """Repos under one root, or None if it doesn't exist."""
    if not root.is_dir():
        return None
    found: list[dict] = []
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        d, depth = stack.pop()
        kind = _git_kind(d)
        if kind == "repo" or kind == "worktree":
            found.append({"path": str(d), "worktree": kind == "worktree"})
            continue
        if kind == "submodule" or depth >= max_depth:
            continue
        try:
            with os.scandir(d) as it:
                for entry in it:
                    name = entry.name
                    if name.startswith(".") or name in skip_dirs:
                        continue
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append((Path(entry.path), depth + 1))
                    except OSError:
                        continue
        except (PermissionError, FileNotFoundError, NotADirectoryError, OSError):
            continue
    return found


def find_repos(roots: list[Path], max_depth: int, skip_dirs: set[str], timeout: float = ROOT_TIMEOUT) -> list[dict]:
    """Walk roots and return [{path, worktree}] for each repo found.

    Stops descending at a repo root, so submodules and vendored nested repos are never double-counted.
    Symlinks are not followed. Each root is walked on its own thread with a time limit: on macOS, reading a
    privacy-protected folder (Documents, Desktop, …) blocks until the user answers a permission prompt, and
    that must not stall the whole scan. A blocked root is skipped and retried later.
    """
    pool = ThreadPoolExecutor(max_workers=max(1, len(roots)), thread_name_prefix="fltdck-root")
    futures: dict[str, tuple[Path, Future]] = {}
    now = time.monotonic()
    for root in roots:
        key = str(root)
        stuck = _inflight.get(key)
        if stuck is not None and not stuck.done():
            _root_status[key] = "blocked"          # the previous walk is still waiting; don't pile up threads
            continue
        _inflight.pop(key, None)
        if key in _blocked_at and now - _blocked_at[key] < RETRY_BLOCKED_AFTER:
            _root_status[key] = "blocked"
            continue
        futures[key] = (root, pool.submit(_walk, root, max_depth, skip_dirs))
    deadline = time.monotonic() + timeout
    found: dict[str, dict] = {}
    for key, (root, fut) in futures.items():
        try:
            res = fut.result(timeout=max(0.1, deadline - time.monotonic()))
        except FutureTimeout:
            _inflight[key] = fut
            _blocked_at[key] = time.monotonic()
            _root_status[key] = "blocked"
            continue
        except Exception:
            _root_status[key] = "missing"
            continue
        _blocked_at.pop(key, None)
        _root_status[key] = "missing" if res is None else "ok"
        for r in res or []:
            found.setdefault(osplatform.same_file_key(r["path"]), r)  # same repo via two roots counts once
    pool.shutdown(wait=False, cancel_futures=True)  # never wait for a stuck walk
    return sorted(found.values(), key=lambda r: r["path"].lower())


def _git_kind(d: Path) -> str | None:
    git = d / ".git"
    try:
        if git.is_dir():
            return "repo"
        if git.is_file():
            content = git.read_text(errors="replace").strip()
            if content.startswith("gitdir:"):
                target = content[7:].strip().replace("\\", "/")
                if "/modules/" in target:
                    return "submodule"
                return "worktree"
    except OSError:
        return None
    return None


def _git(path: str, *args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", path, *args], capture_output=True, text=True, encoding="utf-8",
        timeout=timeout, env=GIT_ENV, errors="replace",
    )


def parse_status(out: str) -> dict:
    """Parse `git status --porcelain=v2 --branch -z` output."""
    info = {
        "branch": None, "detached": False, "head": None, "upstream": None,
        "ahead": None, "behind": None, "upstream_gone": False,
        "modified": 0, "untracked": 0, "conflicts": 0,
    }
    tokens = out.split("\0")
    i = 0
    while i < len(tokens):
        t = tokens[i]
        i += 1
        if not t:
            continue
        if t.startswith("# branch.oid "):
            oid = t[len("# branch.oid "):]
            info["head"] = None if oid == "(initial)" else oid[:10]
        elif t.startswith("# branch.head "):
            head = t[len("# branch.head "):]
            if head == "(detached)":
                info["detached"] = True
            else:
                info["branch"] = head
        elif t.startswith("# branch.upstream "):
            info["upstream"] = t[len("# branch.upstream "):]
        elif t.startswith("# branch.ab "):
            a, b = t[len("# branch.ab "):].split()
            info["ahead"], info["behind"] = int(a), abs(int(b))
        elif t[:2] == "1 ":
            info["modified"] += 1
        elif t[:2] == "2 ":
            info["modified"] += 1
            i += 1  # renamed/copied entries carry the original path as the next token
        elif t[:2] == "u ":
            info["conflicts"] += 1
        elif t[:2] == "? ":
            info["untracked"] += 1
    if info["upstream"] and info["ahead"] is None:
        info["upstream_gone"] = True  # configured upstream no longer exists
    return info


def inspect_repo(path: str, worktree: bool = False) -> dict:
    repo: dict = {"path": path, "name": os.path.basename(path), "worktree": worktree, "error": None}
    try:
        st = _git(path, "status", "--porcelain=v2", "--branch", "-z", "--untracked-files=normal")
        if st.returncode != 0:
            repo["error"] = st.stderr.strip() or "git status failed"
        repo.update(parse_status(st.stdout))

        rem = _git(path, "config", "--get-regexp", r"^remote\..*\.url$")
        remotes: dict[str, str] = {}
        for line in rem.stdout.splitlines():
            key, _, url = line.partition(" ")
            remotes[key[len("remote."):-len(".url")]] = url.strip()
        repo["remotes"] = remotes
        repo["origin_url"] = remotes.get("origin")

        # origin first, then the rest in name order, for matching precedence
        ordered = ([remotes["origin"]] if "origin" in remotes else []) + [
            u for n, u in sorted(remotes.items()) if n != "origin"
        ]
        keys: list[str] = []
        for u in ordered:
            k = normalize_remote(u)
            if k and k not in keys:
                keys.append(k)
        repo["github_keys"] = keys

        log = _git(path, "log", "-1", "--format=%cI%x00%s")
        if log.returncode == 0 and log.stdout.strip():
            date, _, msg = log.stdout.rstrip("\n").partition("\0")
            repo["last_commit_date"], repo["last_commit_msg"] = date, msg
        else:
            repo["last_commit_date"], repo["last_commit_msg"] = None, None
    except subprocess.TimeoutExpired:
        repo["error"] = "git timed out"
    except OSError as e:
        repo["error"] = str(e)

    repo.setdefault("remotes", {})
    repo.setdefault("github_keys", [])
    repo.setdefault("last_commit_date", None)
    repo.setdefault("last_commit_msg", None)
    for k, v in parse_status("").items():
        repo.setdefault(k, v)
    repo["dirty"] = repo["modified"] + repo["untracked"] + repo["conflicts"]
    return repo


def fetch_repo(path: str) -> dict:
    """`git fetch --all --prune`. Returns {path, ok, error}."""
    try:
        r = _git(path, "fetch", "--all", "--prune", "--quiet", timeout=120)
        ok = r.returncode == 0
        return {"path": path, "ok": ok, "error": None if ok else (r.stderr.strip()[-500:] or "fetch failed")}
    except subprocess.TimeoutExpired:
        return {"path": path, "ok": False, "error": "fetch timed out"}
