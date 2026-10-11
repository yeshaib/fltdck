"""Build and cache a full snapshot (GitHub + local + join)."""

from __future__ import annotations

import json
import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from . import activity, github, local
from .config import Config
from .join import build_rows, summarize


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_cache(cfg: Config) -> dict | None:
    try:
        return json.loads(cfg.cache_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def save_cache(cfg: Config, snap: dict) -> None:
    cfg.cache_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=cfg.cache_path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(snap, f, indent=1)
    os.replace(tmp, cfg.cache_path)


def scan_local(cfg: Config) -> list[dict]:
    found = local.find_repos(cfg.scan_roots, cfg.max_depth, cfg.skip_dirs)
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        return list(pool.map(lambda r: local.inspect_repo(r["path"], r["worktree"]), found))


def fetch_github(previous: dict | None) -> tuple[list[dict], dict, dict | None]:
    """Returns (repos, meta, error). On failure, falls back to the previous snapshot's repos."""
    try:
        repos, meta = github.fetch_all()
        meta["fetched_at"] = now_iso()
        return repos, meta, None
    except github.GitHubError as e:
        prev = previous or {}
        return prev.get("github_repos", []), prev.get("github_meta", {}), e.to_dict()


def fetch_github_commits(previous: dict | None) -> tuple[dict | None, str | None]:
    """Recent default-branch commits per repo. Falls back to the previous snapshot on failure."""
    try:
        return activity.github_commits(), None
    except (github.GitHubError, KeyError, TypeError, ValueError) as e:
        msg = e.message if isinstance(e, github.GitHubError) else f"{type(e).__name__}: {e}"
        return (previous or {}).get("github_commits"), msg


def build_activity(cfg: Config, rows: list[dict], gh_commits: dict | None) -> dict:
    paths = [c["path"] for r in rows for c in r["clones"]]
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        local_by_path = dict(zip(paths, pool.map(activity.local_commits, paths)))
    return activity.build(rows, gh_commits, local_by_path)


def assemble(cfg: Config, gh_repos: list[dict], gh_meta: dict, gh_error: dict | None,
             locals_: list[dict], timings: dict, gh_commits: dict | None = None,
             activity_error: str | None = None) -> dict:
    rows = build_rows(gh_repos, locals_)
    act = build_activity(cfg, rows, gh_commits)
    act["error"] = activity_error
    return {
        "generated_at": now_iso(),
        "summary": summarize(rows),
        "rows": rows,
        "github_repos": gh_repos,
        "github_meta": gh_meta,
        "github_error": gh_error,
        "local_repos": locals_,
        "scan_roots": local.root_status(cfg.scan_roots),  # no filesystem access here: it can block on macOS
        "clone_root": str(cfg.default_clone_root),
        "home": str(Path.home()),
        "timings": timings,
        "activity": act,
        "github_commits": gh_commits,
    }


def build_snapshot(cfg: Config) -> dict:
    previous = load_cache(cfg)
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=3) as pool:
        gh_fut = pool.submit(fetch_github, previous)
        act_fut = pool.submit(fetch_github_commits, previous)
        loc_fut = pool.submit(scan_local, cfg)
        locals_ = loc_fut.result()
        t_local = time.monotonic() - t0
        gh_repos, gh_meta, gh_error = gh_fut.result()
        gh_commits, act_error = act_fut.result()
    timings = {"local_s": round(t_local, 2), "total_s": round(time.monotonic() - t0, 2)}
    snap = assemble(cfg, gh_repos, gh_meta, gh_error, locals_, timings, gh_commits, act_error)
    save_cache(cfg, snap)
    return snap


def fetch_all_and_rebuild(cfg: Config, snap: dict) -> dict:
    """git fetch every local clone, then re-inspect and re-join (no GitHub API calls)."""
    paths = [c["path"] for c in snap.get("local_repos", [])]
    t0 = time.monotonic()
    with ThreadPoolExecutor(max_workers=min(cfg.workers, 8)) as pool:
        results = list(pool.map(local.fetch_repo, paths))
    t_fetch = time.monotonic() - t0
    with ThreadPoolExecutor(max_workers=cfg.workers) as pool:
        locals_ = list(pool.map(lambda c: local.inspect_repo(c["path"], c.get("worktree", False)),
                                snap["local_repos"]))
    failures = {r["path"]: r["error"] for r in results if not r["ok"]}
    for c in locals_:
        c["fetch_error"] = failures.get(c["path"])
    timings = {"fetch_s": round(t_fetch, 2), "total_s": round(time.monotonic() - t0, 2)}
    new = assemble(cfg, snap["github_repos"], snap["github_meta"], snap["github_error"], locals_, timings,
                   snap.get("github_commits"), (snap.get("activity") or {}).get("error"))
    new["fetched_at"] = now_iso()
    save_cache(cfg, new)
    return new


def refresh_paths(cfg: Config, snap: dict, paths: list[str]) -> dict:
    """Re-inspect specific local paths (e.g. after a clone) and re-join."""
    by_path = {c["path"]: c for c in snap.get("local_repos", [])}
    for p in paths:
        if Path(p, ".git").exists():
            by_path[p] = local.inspect_repo(p)
    locals_ = sorted(by_path.values(), key=lambda c: c["path"].lower())
    new = assemble(cfg, snap["github_repos"], snap["github_meta"], snap["github_error"],
                   locals_, snap.get("timings", {}), snap.get("github_commits"),
                   (snap.get("activity") or {}).get("error"))
    save_cache(cfg, new)
    return new
