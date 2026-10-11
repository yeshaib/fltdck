"""GitHub data via the `gh` CLI."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from . import osplatform as platform

FIELDS = (
    "nameWithOwner,url,sshUrl,description,isPrivate,isArchived,isFork,"
    "updatedAt,pushedAt,defaultBranchRef"
)


class GitHubError(Exception):
    """kind: not_installed | not_authenticated | rate_limited | other"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind
        self.message = message

    def to_dict(self) -> dict:
        return {"kind": self.kind, "message": self.message}


def _classify(stderr: str) -> str:
    s = stderr.lower()
    if "rate limit" in s or "secondary rate" in s or "abuse detection" in s:
        return "rate_limited"
    if "gh auth login" in s or "not logged in" in s or "authentication" in s or "http 401" in s:
        return "not_authenticated"
    return "other"


def gh(args: list[str], timeout: int = 120) -> str:
    if not shutil.which("gh", path=platform.tool_env()["PATH"]):
        raise GitHubError("not_installed", "The gh CLI is not installed. Install it with `brew install gh`, then run `gh auth login`.")
    try:
        proc = subprocess.run(
            ["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            env={**_env(), "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
        )
    except subprocess.TimeoutExpired:
        raise GitHubError("other", f"gh {' '.join(args[:2])} timed out after {timeout}s")
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        kind = _classify(err)
        if kind == "not_authenticated":
            err = "gh is not authenticated. Run `gh auth login` on this Mac."
        raise GitHubError(kind, err)
    return proc.stdout


def _env() -> dict:
    # launchd / Task Scheduler start with a minimal PATH; make the usual install locations reachable.
    return platform.tool_env()


def check_auth() -> str:
    """Return the authenticated login, or raise GitHubError."""
    return gh(["api", "user", "--jq", ".login"], timeout=30).strip()


def list_orgs() -> list[str]:
    out = gh(["api", "--paginate", "user/orgs", "--jq", ".[].login"], timeout=60)
    return [line.strip() for line in out.splitlines() if line.strip()]


def list_repos(owner: str | None = None) -> list[dict]:
    args = ["repo", "list"] + ([owner] if owner else []) + ["--limit", "1000", "--json", FIELDS]
    return json.loads(gh(args) or "[]")


def list_collaborator_repos() -> list[dict]:
    """Repos owned by other users that I'm a collaborator on (not covered by repo list)."""
    out = gh(["api", "--paginate", "user/repos?affiliation=collaborator&per_page=100",
              "--jq", ".[]"], timeout=120)
    repos = []
    for line in out.splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        repos.append({
            "nameWithOwner": r["full_name"],
            "url": r["html_url"],
            "sshUrl": r["ssh_url"],
            "description": r.get("description") or "",
            "isPrivate": r["private"],
            "isArchived": r["archived"],
            "isFork": r["fork"],
            "updatedAt": r["updated_at"],
            "pushedAt": r["pushed_at"],
            "defaultBranchRef": {"name": r.get("default_branch")},
        })
    return repos


def fetch_all() -> tuple[list[dict], dict]:
    """Fetch every repo I can see. Returns (repos, meta).

    Raises GitHubError only if the user-level listing fails; per-org failures
    (e.g. SAML SSO not authorized) are recorded as warnings.
    """
    login = check_auth()
    warnings: list[str] = []
    try:
        orgs = list_orgs()
    except GitHubError as e:
        if e.kind == "rate_limited":
            raise
        orgs = []
        warnings.append(f"Could not list orgs: {e.message}")

    jobs: dict[str, Callable[[], list[dict]]] = {login: lambda: list_repos(None)}
    for org in orgs:
        jobs[org] = (lambda o=org: list_repos(o))
    jobs["(collaborator)"] = list_collaborator_repos

    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {name: pool.submit(fn) for name, fn in jobs.items()}
        for name, fut in futures.items():
            try:
                results[name] = fut.result()
            except GitHubError as e:
                if name == login:
                    raise
                warnings.append(f"{name}: {e.message}")

    by_key: dict[str, dict] = {}
    for name, repos in results.items():
        for r in repos:
            key = r["nameWithOwner"].lower()
            if key not in by_key:
                r["defaultBranch"] = (r.pop("defaultBranchRef", None) or {}).get("name")
                by_key[key] = r

    meta = {"login": login, "orgs": orgs, "warnings": warnings}
    return sorted(by_key.values(), key=lambda r: r["nameWithOwner"].lower()), meta
