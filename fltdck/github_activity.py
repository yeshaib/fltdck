"""Pull requests, review requests, and CI status for the repos the user chose to watch.

One GraphQL request per poll: two searches (review requests, my open PRs) plus one aliased
`repository` lookup per watched repo. CI state comes from GitHub's statusCheckRollup, so it covers
GitHub Actions, Xcode Cloud, and any other system that reports checks or statuses to GitHub.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import github

FAILING = {"FAILURE", "ERROR"}

_PR_FIELDS = """number title url isDraft createdAt updatedAt author { login } repository { nameWithOwner }"""
_ROLLUP = """statusCheckRollup { state contexts(first: 30) { nodes { __typename
  ... on CheckRun { name conclusion status detailsUrl }
  ... on StatusContext { context state targetUrl } } } }"""


def _q(s: str) -> str:
    return json.dumps(s)


def build_query(watched: list[str]) -> str:
    repos = []
    for i, nwo in enumerate(watched):
        owner, _, name = nwo.partition("/")
        repos.append(f"""r{i}: repository(owner: {_q(owner)}, name: {_q(name)}) {{
          nameWithOwner url defaultBranchRef {{ name target {{ ... on Commit {{
            oid committedDate messageHeadline url {_ROLLUP} }} }} }} }}""")
    return f"""query {{
      reviews: search(query: "is:open is:pr review-requested:@me archived:false", type: ISSUE, first: 50) {{
        nodes {{ ... on PullRequest {{ {_PR_FIELDS} }} }} }}
      mine: search(query: "is:open is:pr author:@me archived:false", type: ISSUE, first: 50) {{
        nodes {{ ... on PullRequest {{ {_PR_FIELDS} reviewDecision mergeable
          commits(last: 1) {{ nodes {{ commit {{ statusCheckRollup {{ state }} }} }} }} }} }} }}
      {' '.join(repos)}
    }}"""


def _checks(rollup: dict | None) -> list[dict]:
    out = []
    for n in ((rollup or {}).get("contexts") or {}).get("nodes") or []:
        if n.get("__typename") == "CheckRun":
            state = n.get("conclusion") or n.get("status")
            out.append({"name": n.get("name"), "state": state, "url": n.get("detailsUrl")})
        elif n.get("__typename") == "StatusContext":
            out.append({"name": n.get("context"), "state": n.get("state"), "url": n.get("targetUrl")})
    return out


def parse(data: dict, watched: list[str]) -> dict:
    watched_lc = {w.lower() for w in watched}
    d = data.get("data") or {}

    def pr(n: dict) -> dict:
        return {"number": n["number"], "title": n["title"], "url": n["url"], "draft": n.get("isDraft", False),
                "repo": n["repository"]["nameWithOwner"], "author": (n.get("author") or {}).get("login"),
                "created_at": n.get("createdAt"), "updated_at": n.get("updatedAt")}

    reviews = [pr(n) for n in (d.get("reviews") or {}).get("nodes") or []
               if n and n["repository"]["nameWithOwner"].lower() in watched_lc]
    mine = []
    for n in (d.get("mine") or {}).get("nodes") or []:
        if not n or n["repository"]["nameWithOwner"].lower() not in watched_lc:
            continue
        commit = (((n.get("commits") or {}).get("nodes") or [{}])[-1] or {}).get("commit") or {}
        mine.append({**pr(n), "review_decision": n.get("reviewDecision"), "mergeable": n.get("mergeable"),
                     "checks": ((commit.get("statusCheckRollup") or {}).get("state"))})

    builds = []
    for i, nwo in enumerate(watched):
        r = d.get(f"r{i}")
        if not r:
            builds.append({"repo": nwo, "state": "UNAVAILABLE", "checks": [], "branch": None})
            continue
        ref = r.get("defaultBranchRef") or {}
        target = ref.get("target") or {}
        rollup = target.get("statusCheckRollup")
        builds.append({
            "repo": r["nameWithOwner"], "url": r["url"], "branch": ref.get("name"),
            "sha": (target.get("oid") or "")[:10] or None, "commit_url": target.get("url"),
            "commit_title": target.get("messageHeadline"), "committed_at": target.get("committedDate"),
            "state": (rollup or {}).get("state") or "NONE",  # NONE = no CI reports for this commit
            "checks": _checks(rollup),
        })
    builds.sort(key=lambda b: (b["state"] not in FAILING, b["state"] == "NONE", b["repo"].lower()))
    return {"reviews": reviews, "mine": mine, "builds": builds,
            "failing": sum(b["state"] in FAILING for b in builds),
            "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "watched": watched}


def fetch(watched: list[str]) -> dict:
    if not watched:
        return parse({}, [])
    out = github.gh(["api", "graphql", "-f", f"query={build_query(watched)}"], timeout=90)
    return parse(json.loads(out), watched)


class WatchList:
    """Repos the user ticked in Settings → GitHub. Nothing is watched by default."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.repos: list[str] = list(json.loads(path.read_text(encoding="utf-8")).get("repos", []))
        except (OSError, ValueError):
            self.repos = []

    def set(self, repos: list[str]) -> list[str]:
        clean = sorted({r.strip() for r in repos if r and "/" in r}, key=str.lower)
        self.repos = clean
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"repos": clean}, indent=1), encoding="utf-8")
        return clean
