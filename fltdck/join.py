"""Join GitHub repos with local clones into cloned / not_cloned / local_only rows."""

from __future__ import annotations

from .urls import repo_key

CLONED, NOT_CLONED, LOCAL_ONLY = "cloned", "not_cloned", "local_only"


def match_key(local: dict, github_keys: set[str]) -> str | None:
    """First of the local repo's GitHub remotes (origin first) that is in my GitHub list."""
    for k in local.get("github_keys", []):
        if k in github_keys:
            return k
    return None


def build_rows(gh_repos: list[dict], locals_: list[dict]) -> list[dict]:
    gh_by_key = {repo_key(r["nameWithOwner"]): r for r in gh_repos}
    clones: dict[str, list[dict]] = {k: [] for k in gh_by_key}
    rows: list[dict] = []

    for loc in locals_:
        k = match_key(loc, set(gh_by_key))
        if k:
            clones[k].append(loc)
            continue
        if loc.get("github_keys"):
            # Points at GitHub, but not at anything I can see: lost access, renamed, or someone else's.
            note = f"GitHub remote {loc['github_keys'][0]} not in your repo list"
        elif loc.get("remotes"):
            note = "Remote is not on GitHub"
        else:
            note = "No remote"
        owner, _, name = (loc["github_keys"][0].partition("/") if loc.get("github_keys")
                          else (None, None, loc["name"]))
        rows.append({
            "key": "local:" + loc["path"],
            "bucket": LOCAL_ONLY,
            "name": name or loc["name"],
            "owner": owner,
            "github": None,
            "clones": [loc],
            "note": note,
        })

    for k, r in gh_by_key.items():
        owner, _, name = r["nameWithOwner"].partition("/")
        cl = sorted(clones[k], key=lambda c: c["path"])
        rows.append({
            "key": k,
            "bucket": CLONED if cl else NOT_CLONED,
            "name": name,
            "owner": owner,
            "github": r,
            "clones": cl,
            "note": None,
        })

    rows.sort(key=lambda row: ((row["owner"] or "~").lower(), row["name"].lower()))
    return rows


def summarize(rows: list[dict]) -> dict:
    all_clones = [c for r in rows for c in r["clones"]]
    return {
        "github_total": sum(1 for r in rows if r["github"]),
        "cloned": sum(1 for r in rows if r["bucket"] == CLONED),
        "not_cloned": sum(1 for r in rows if r["bucket"] == NOT_CLONED),
        "local_only": sum(1 for r in rows if r["bucket"] == LOCAL_ONLY),
        "local_total": len(all_clones),
        "dirty": sum(1 for c in all_clones if c.get("dirty")),
        "behind": sum(1 for c in all_clones if (c.get("behind") or 0) > 0),
        "ahead": sum(1 for c in all_clones if (c.get("ahead") or 0) > 0),
    }
