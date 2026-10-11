"""Commit activity across all my repos, for the ambient dashboard.

GitHub's contribution calendar is unreliable (private repos are hidden unless the profile opts in,
commits with unlinked emails don't count), so instead we pull recent default-branch history for
every repo via GraphQL and merge it with local `git log` output (which also sees unpushed and
local-only work). Commits are deduped by SHA.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections import Counter
from datetime import datetime, timedelta, timezone

from . import github
from .local import GIT_ENV

DAYS = 91  # 13 weeks

_REPOS_QUERY = """
query($endCursor: String, $since: GitTimestamp!) {
  viewer {
    repositories(first: 50, after: $endCursor,
                 affiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER],
                 ownerAffiliations: [OWNER, COLLABORATOR, ORGANIZATION_MEMBER]) {
      pageInfo { hasNextPage endCursor }
      nodes {
        nameWithOwner
        defaultBranchRef { target { ... on Commit {
          history(since: $since, first: 100) {
            totalCount
            pageInfo { hasNextPage endCursor }
            nodes { oid committedDate }
          }
        } } }
      }
    }
  }
}
"""

_HISTORY_QUERY = """
query($owner: String!, $name: String!, $since: GitTimestamp!, $endCursor: String) {
  repository(owner: $owner, name: $name) {
    defaultBranchRef { target { ... on Commit {
      history(since: $since, first: 100, after: $endCursor) {
        pageInfo { hasNextPage endCursor }
        nodes { oid committedDate }
      }
    } } }
  }
}
"""


def _since(days: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=days)


def github_commits(days: int = DAYS) -> dict[str, list[tuple[str, str]]]:
    """{repo_key: [(sha, iso_date), ...]} for each repo's default branch."""
    since = _since(days).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = github.gh(["api", "graphql", "--paginate", "-F", f"since={since}", "-f", f"query={_REPOS_QUERY}",
                     "--jq", ".data.viewer.repositories.nodes[]"], timeout=120)
    result: dict[str, list[tuple[str, str]]] = {}
    for line in out.splitlines():
        if not line.strip():
            continue
        node = json.loads(line)
        hist = (((node.get("defaultBranchRef") or {}).get("target") or {}).get("history")) or {}
        commits = [(c["oid"], c["committedDate"]) for c in hist.get("nodes") or []]
        if (hist.get("pageInfo") or {}).get("hasNextPage"):
            commits += _more_history(node["nameWithOwner"], since, hist["pageInfo"]["endCursor"])
        result[node["nameWithOwner"].lower()] = commits
    return result


def _more_history(nwo: str, since: str, cursor: str) -> list[tuple[str, str]]:
    owner, name = nwo.split("/", 1)
    commits: list[tuple[str, str]] = []
    while cursor:
        out = github.gh(["api", "graphql", "-F", f"owner={owner}", "-F", f"name={name}", "-F", f"since={since}",
                         "-F", f"endCursor={cursor}", "-f", f"query={_HISTORY_QUERY}"], timeout=60)
        hist = json.loads(out)["data"]["repository"]["defaultBranchRef"]["target"]["history"]
        commits += [(c["oid"], c["committedDate"]) for c in hist["nodes"]]
        cursor = hist["pageInfo"]["endCursor"] if hist["pageInfo"]["hasNextPage"] else None
    return commits


def local_commits(path: str, days: int = DAYS) -> list[tuple[str, str]]:
    """Commits on all local branches in the window (includes unpushed work)."""
    try:
        r = subprocess.run(
            ["git", "-C", path, "log", "--branches", f"--since={days}.days", "--format=%H %cI"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30, env=GIT_ENV,
        )
    except (subprocess.TimeoutExpired, OSError):
        return []
    if r.returncode != 0:
        return []
    return [tuple(line.split(" ", 1)) for line in r.stdout.splitlines() if " " in line]  # type: ignore[misc]


def local_day(iso: str) -> str:
    """ISO timestamp -> YYYY-MM-DD in this Mac's local timezone."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().date().isoformat()


def build(rows: list[dict], gh_commits: dict[str, list[tuple[str, str]]] | None,
          local_by_path: dict[str, list[tuple[str, str]]], days: int = DAYS) -> dict:
    """Merge sources into {days: [{date, n}], repos: [{key, d7, d30, last_day}], week, streak, ...}."""
    today = datetime.now().astimezone().date()
    start = today - timedelta(days=days - 1)

    per_row: dict[str, dict[str, str]] = {}  # row key -> {sha: date}
    for row in rows:
        seen: dict[str, str] = {}
        for sha, iso in (gh_commits or {}).get(row["key"], []):
            seen[sha] = local_day(iso)
        for clone in row["clones"]:
            for sha, iso in local_by_path.get(clone["path"], []):
                seen[sha] = local_day(iso)
        if seen:
            per_row[row["key"]] = seen

    all_commits: dict[str, str] = {}
    for commits in per_row.values():
        all_commits.update(commits)  # same SHA in a fork and its parent counts once

    counts = Counter(d for d in all_commits.values() if d >= start.isoformat())
    series = {(start + timedelta(days=i)).isoformat(): counts.get((start + timedelta(days=i)).isoformat(), 0)
              for i in range(days)}

    def since(n: int) -> str:
        return (today - timedelta(days=n - 1)).isoformat()

    # Lists rather than dicts keyed by repo/date: clients with key-case conversion would mangle those keys.
    repos = []
    for key, commits in per_row.items():
        d7 = sum(1 for d in commits.values() if d >= since(7))
        d30 = sum(1 for d in commits.values() if d >= since(30))
        if d30:
            repos.append({"key": key, "d7": d7, "d30": d30, "last_day": max(commits.values())})
    repos.sort(key=lambda r: (-r["d30"], r["key"]))

    # Streak: consecutive active days ending today (or yesterday, if today is still empty).
    streak, day = 0, today
    if series.get(day.isoformat(), 0) == 0:
        day -= timedelta(days=1)
    while series.get(day.isoformat(), 0) > 0:
        streak += 1
        day -= timedelta(days=1)

    week_start = since(7)
    prev_week = (today - timedelta(days=13)).isoformat()
    return {
        "days": [{"date": d, "n": n} for d, n in series.items()],
        "repos": repos,
        "today": series.get(today.isoformat(), 0),
        "week": sum(n for d, n in series.items() if d >= week_start),
        "prev_week": sum(n for d, n in series.items() if prev_week <= d < week_start),
        "month": sum(n for d, n in series.items() if d >= since(30)),
        "active_days_30": sum(1 for d, n in series.items() if d >= since(30) and n > 0),
        "streak": streak,
        "sources": {"github": gh_commits is not None, "local": bool(local_by_path)},
    }
