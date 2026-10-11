"""Attention rules and human-readable summaries, shared by events, the daily digest, and the MCP server.

Mirrors mac/Sources/Fltdck/Insights.swift so the app, notifications, and agents agree.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

SEVERITY = {"not_backed_up": 0, "conflict": 0, "unpushed": 1, "uncommitted": 2, "behind": 2,
            "upstream_gone": 3, "detached": 3}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _parse(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None


def ago(iso: str | None) -> str:
    d = _parse(iso)
    if not d:
        return "never"
    s = max(0, int((datetime.now(timezone.utc) - d).total_seconds()))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{s // size}{unit} ago"
    return "just now"


def attention_items(rows: list[dict]) -> list[dict]:
    """One item per (problem, clone). `id` is stable across scans, so new ids = new problems."""
    items = []
    for r in rows:
        for c in r["clones"]:
            name = r["name"] if len(r["clones"]) == 1 else f"{r['name']} ({c['name']})"
            base = {"repo": name, "row_key": r["key"], "path": c["path"]}

            def add(kind: str, detail: str):
                items.append({**base, "id": f"{kind}:{c['path']}", "kind": kind,
                              "severity": SEVERITY[kind], "detail": detail})

            if r["bucket"] == "local_only" and not c.get("remotes"):
                add("not_backed_up", "no commits and no remote" if not c.get("last_commit_date")
                    else "not backed up (no remote)")
            if c.get("conflicts"):
                add("conflict", _plural(c["conflicts"], "merge conflict"))
            if c.get("ahead"):
                add("unpushed", _plural(c["ahead"], "unpushed commit"))
            if c.get("dirty"):
                add("uncommitted", _plural(c["dirty"], "uncommitted file")
                    + (f", last commit {ago(c.get('last_commit_date'))}" if c.get("last_commit_date") else ""))
            if c.get("behind"):
                add("behind", f"{_plural(c['behind'], 'commit')} behind {c.get('upstream') or 'upstream'}")
            if c.get("upstream_gone"):
                add("upstream_gone", "upstream branch was deleted")
            elif c.get("detached"):
                add("detached", f"detached HEAD at {c.get('head') or '?'}")
    items.sort(key=lambda i: (i["severity"], i["repo"].lower()))
    return items


def attention_by_repo(rows: list[dict]) -> list[dict]:
    grouped: dict[str, dict] = {}
    for i in attention_items(rows):
        g = grouped.setdefault(i["repo"], {"repo": i["repo"], "row_key": i["row_key"], "path": i["path"],
                                           "severity": i["severity"], "kinds": [], "details": []})
        g["kinds"].append(i["kind"])
        g["details"].append(i["detail"])
    return [{**g, "detail": "; ".join(g["details"])} for g in grouped.values()]


def active_elsewhere(rows: list[dict], days: int = 14) -> list[dict]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    out = []
    for r in rows:
        pushed = _parse((r.get("github") or {}).get("pushedAt"))
        if r["bucket"] == "not_cloned" and pushed and pushed > cutoff:
            out.append({"repo": r["name"], "name_with_owner": r["github"]["nameWithOwner"],
                        "pushed_at": r["github"]["pushedAt"], "url": r["github"]["url"]})
    return sorted(out, key=lambda x: x["pushed_at"], reverse=True)


def digest_text(snap: dict | None, claude_info: dict | None = None, gh: dict | None = None) -> str:
    """Plain-text daily summary (no Markdown, so repo names with _ or * survive chat apps)."""
    if not snap:
        return "fltdck: no scan data yet."
    s = snap["summary"]
    now = datetime.now()
    lines = [f"fltdck — {now:%a %b} {now.day}"]  # %-d isn't supported on Windows
    att = attention_by_repo(snap["rows"])
    if att:
        lines.append(f"\n{_plural(len(att), 'repo')} need attention:")
        lines += [f"• {a['repo']}: {a['detail']}" for a in att[:8]]
        if len(att) > 8:
            lines.append(f"• …and {len(att) - 8} more")
    else:
        lines.append("\nAll clear: everything committed and pushed.")
    act = snap.get("activity") or {}
    if act:
        trend = act["week"] - act["prev_week"]
        lines.append(f"\nCommits: {act['week']} this week ({'+' if trend >= 0 else ''}{trend} vs last), "
                     f"{act['month']} in 30 days, active {act['active_days_30']}/30 days.")
        top = [f"{r['key'].split('/')[-1]} ({r['d30']})" for r in (act.get("repos") or [])[:3]]
        if top:
            lines.append("Most active: " + ", ".join(top))
    elsewhere = active_elsewhere(snap["rows"])
    if elsewhere:
        lines.append("Pushed recently but not on this Mac: " + ", ".join(e["repo"] for e in elsewhere[:5]))
    if gh:
        failing = [b["repo"].split("/")[-1] for b in gh.get("builds", []) if b["state"] in ("FAILURE", "ERROR")]
        if failing:
            lines.append("Failing builds: " + ", ".join(failing))
        if gh.get("reviews"):
            lines.append(f"Reviews waiting on you: {len(gh['reviews'])}")
        if gh.get("mine"):
            approved = sum(p.get("review_decision") == "APPROVED" for p in gh["mine"])
            lines.append(f"Your open PRs: {len(gh['mine'])} ({approved} approved)")
    sessions = (claude_info or {}).get("sessions") or []
    if sessions:
        busy = sum(x["status"] == "busy" for x in sessions)
        remote = sum(x["remote_control"] for x in sessions)
        lines.append(f"Claude Code: {len(sessions)} open, {busy} working, {remote} with Remote Control.")
    lines.append(f"\n{s['cloned']} of {s['github_total']} GitHub repos cloned · {s['local_only']} local-only.")
    return "\n".join(lines)
