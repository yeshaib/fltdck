"""MCP server (stdio) so agents such as Hermes Agent or Claude Code can ask about repos and act.

It talks to the running fltdck service over HTTP (localhost is trusted, no token needed), so
answers match the dashboard and actions go through the same code paths.

Hermes (~/.hermes/config.yaml):
    mcp_servers:
      fltdck:
        command: fltdck
        args: ["mcp"]
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import insights
from .config import Config

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
ACT = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)

INSTRUCTIONS = """fltdck tracks the user's GitHub repos, the clones on their Mac, and their Claude Code sessions.
Start with needs_attention or daily_summary for "what's going on?" questions. To let the user work on a
repo from their phone, call start_remote_control and give them the session_link. Use claude_sessions for
"is Claude done / waiting on me?". repo_status gives details for one repo (matched by name).
refresh rescans (takes a few seconds); fetch_all runs git fetch in every clone. Only clone a repo when asked.
docker_containers lists the Docker apps running on the machine with their URLs and health."""


class Backend:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, path: str, method: str = "GET", body: dict | None = None, timeout: float = 30) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read()).get("detail")
            except ValueError:
                detail = None
            raise RuntimeError(detail or f"fltdck returned HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            raise RuntimeError(f"The fltdck service isn't reachable at {self.base}. "
                               "Start it with scripts/install.sh on the Mac.") from None

    def snapshot(self) -> dict:
        snap = self.call("/api/snapshot").get("snapshot")
        if not snap:
            raise RuntimeError("fltdck has no scan data yet; try refresh.")
        return snap

    def wait_for_job(self, timeout: float = 180) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.call("/api/status")["job"]
            if not job["running"]:
                return job
            time.sleep(1)
        return {"running": True, "note": "still running; check again shortly"}


def _clone_view(c: dict, home: str | None) -> dict:
    path = c["path"]
    if home and path.startswith(home + "/"):
        path = "~" + path[len(home):]
    return {"path": path, "branch": c.get("branch") or (f"detached@{c.get('head')}" if c.get("detached") else None),
            "upstream": c.get("upstream"), "ahead": c.get("ahead"), "behind": c.get("behind"),
            "uncommitted_files": c.get("dirty"), "last_commit": c.get("last_commit_date"),
            "last_commit_message": c.get("last_commit_msg")}


def build_server(cfg: Config) -> MCPServer:
    api = Backend(f"http://127.0.0.1:{cfg.port}")
    mcp = MCPServer("fltdck", instructions=INSTRUCTIONS)

    @mcp.tool(annotations=READ)
    def needs_attention() -> dict:
        """Repos that need the user's attention: not backed up, unpushed, uncommitted, behind, conflicts."""
        snap = api.snapshot()
        items = insights.attention_by_repo(snap["rows"])
        return {"count": len(items), "scanned": insights.ago(snap["generated_at"]),
                "repos": [{"repo": i["repo"], "issues": i["details"], "path": i["path"]} for i in items]}

    @mcp.tool(annotations=READ)
    def daily_summary() -> str:
        """A short plain-text summary: attention items, commit activity, Claude sessions."""
        return api.call("/api/digest")["text"]

    @mcp.tool(annotations=READ)
    def claude_sessions() -> dict:
        """Live Claude Code sessions on the Mac: which are working, which wait for input, Remote Control."""
        info = api.call("/api/claude")
        if not info.get("available"):
            return {"available": False}
        return {"sessions": [{"name": s.get("name"), "repo": s.get("repo_key") or s.get("cwd"),
                              "status": "working" if s["status"] == "busy" else "waiting for input",
                              "since": insights.ago(s.get("status_since")),
                              "remote_control": s["remote_control"]} for s in info["sessions"]]}

    @mcp.tool(annotations=READ)
    def repo_status(name: str) -> dict:
        """Details for one repo, matched by name or owner/name (case-insensitive, partial match ok)."""
        snap = api.snapshot()
        q = name.strip().lower()
        rows = snap["rows"]
        match = ([r for r in rows if r["name"].lower() == q or r["key"].lower() == q]
                 or [r for r in rows if q in r["key"].lower() or q in r["name"].lower()])
        if not match:
            return {"error": f"No repo matching '{name}'."}
        if len(match) > 5:
            return {"error": "Too many matches; be more specific.", "matches": [r["key"] for r in match[:20]]}
        out = []
        for r in match:
            g = r.get("github") or {}
            out.append({
                "repo": g.get("nameWithOwner") or r["name"], "status": r["bucket"].replace("_", " "),
                "url": g.get("url"), "private": g.get("isPrivate"), "last_pushed": g.get("pushedAt"),
                "clones": [_clone_view(c, snap.get("home")) for c in r["clones"]],
                "issues": [i["detail"] for i in insights.attention_items([r])],
                "note": r.get("note"),
            })
        return {"matches": out}

    @mcp.tool(annotations=READ)
    def activity_summary() -> dict:
        """Commit activity across all repos: this week vs last, 30-day total, streak, most active repos."""
        act = api.snapshot().get("activity") or {}
        return {k: act.get(k) for k in ("today", "week", "prev_week", "month", "active_days_30", "streak")} | {
            "most_active_30d": [{"repo": r["key"], "commits": r["d30"]} for r in (act.get("repos") or [])[:5]]}

    @mcp.tool(annotations=READ)
    def recent_events(limit: int = 20) -> dict:
        """Recent fltdck events (Claude finished, new problems, pushes elsewhere, digests), newest first."""
        evs = api.call("/api/events?after=0&limit=200")["events"]
        items = [{"type": e["type"], "when": insights.ago(e["ts"]), "text": e["text"]}
                 for e in reversed(evs)][:max(1, min(limit, 100))]
        return {"count": len(items), "events": items,
                **({} if items else {"note": "No events since the service last started."})}

    @mcp.tool(annotations=ACT)
    def refresh(wait: bool = True) -> dict:
        """Rescan GitHub and local folders. With wait=True, returns the updated attention count."""
        started = api.call("/api/refresh", "POST")["started"]
        if not wait:
            return {"started": started}
        job = api.wait_for_job()
        snap = api.snapshot()
        return {"started": started, "error": job.get("error"), "scanned": insights.ago(snap["generated_at"]),
                "needs_attention": len(insights.attention_by_repo(snap["rows"]))}

    @mcp.tool(annotations=ACT)
    def fetch_all(wait: bool = True) -> dict:
        """git fetch every local clone, then recompute ahead/behind."""
        started = api.call("/api/fetch", "POST")["started"]
        if not wait:
            return {"started": started}
        job = api.wait_for_job(300)
        snap = api.snapshot()
        behind = [r["name"] for r in snap["rows"] if any((c.get("behind") or 0) > 0 for c in r["clones"])]
        return {"started": started, "error": job.get("error"), "behind": behind}

    @mcp.tool(annotations=ACT)
    def clone_repo(repo: str, dest: str | None = None) -> dict:
        """Clone one of the user's GitHub repos onto the Mac. Only use when the user asks.
        repo: owner/name or name. dest: full target folder (default: <clone root>/<name>)."""
        snap = api.snapshot()
        q = repo.strip().lower()
        cands = [r for r in snap["rows"] if r.get("github") and
                 (r["key"] == q or r["name"].lower() == q)]
        if len(cands) != 1:
            return {"error": f"Need exactly one GitHub repo matching '{repo}', found {len(cands)}."}
        r = cands[0]
        if r["bucket"] != "not_cloned":
            return {"error": f"{r['github']['nameWithOwner']} is already on this Mac.",
                    "paths": [c["path"] for c in r["clones"]]}
        target = dest or f"{snap.get('clone_root', '~/Development').rstrip('/')}/{r['name']}"
        res = api.call("/api/clone", "POST", {"nameWithOwner": r["github"]["nameWithOwner"], "dest": target},
                       timeout=900)
        return {"cloned": r["github"]["nameWithOwner"], "path": res["path"]}

    @mcp.tool(annotations=READ)
    def pull_requests_and_builds() -> dict:
        """For the repos the user watches: PRs waiting for their review, their own open PRs (with review
        decision and checks), and the default-branch build status (GitHub Actions, Xcode Cloud, etc.)."""
        r = api.call("/api/github/activity")
        act = r.get("activity")
        if not r.get("watched"):
            return {"note": "No repos are watched yet. The user picks them in fltdck → Settings → GitHub."}
        if not act:
            return {"note": "Not fetched yet.", "error": r.get("error")}
        return {"reviews_waiting": [{"repo": p["repo"], "number": p["number"], "title": p["title"], "url": p["url"],
                                     "author": p["author"]} for p in act["reviews"]],
                "my_open_prs": [{"repo": p["repo"], "number": p["number"], "title": p["title"], "url": p["url"],
                                 "review": p.get("review_decision"), "checks": p.get("checks")} for p in act["mine"]],
                "builds": [{"repo": b["repo"], "state": b["state"], "commit": b.get("commit_title"),
                            "failing_checks": [c["name"] for c in b["checks"] if c.get("state") in ("FAILURE", "ERROR")]}
                           for b in act["builds"]],
                "fetched": insights.ago(act["fetched_at"])}

    @mcp.tool(annotations=READ)
    def claude_usage() -> dict:
        """Claude Code token usage on this Mac: today/week/30 days, top repos and recent sessions."""
        u = api.call("/api/claude/usage")
        if u.get("disabled"):
            return {"disabled": True}
        return {"tokens_today": u["today"], "tokens_week": u["week"], "tokens_30_days": u["month"],
                "top_repos": [{"repo": r["label"], "tokens_30_days": r["month"], "sessions": r["sessions"]}
                              for r in u["repos"][:5]],
                "models_by_output": u["models"][:4], "note": u["note"]}

    def _host_view(h: dict) -> dict:
        return {"id": h["id"], "name": h["name"], "status": h["status"], "session_link": h.get("url"),
                "folder": h["path"], "mode": h["spawn"], "restarts": h["restarts"], "note": h.get("detail")}

    def _find_host(name: str, hosts: list[dict]) -> dict | None:
        q = name.strip().lower()
        return next((h for h in hosts if h["id"] == q or h["name"].lower() == q), None) or \
            next((h for h in hosts if q in h["name"].lower() or q in h["path"].lower()), None)

    @mcp.tool(annotations=READ)
    def remote_hosts() -> dict:
        """Remote Control hosts on the Mac (supervised `claude remote-control` servers) and their session links.
        Open a link in the Claude app or claude.ai/code to start a session in that repo from anywhere."""
        return {"hosts": [_host_view(h) for h in api.call("/api/remote/hosts")["hosts"]]}

    @mcp.tool(annotations=ACT)
    def start_remote_control(repo: str, mode: str = "worktree", wait_seconds: int = 30) -> dict:
        """Start (or restart) a Remote Control host for a repo so the user can work on it from their phone.
        repo: repo name or owner/name. mode: 'worktree' (each session gets its own git worktree; default),
        'same-dir', or 'session'. Waits up to wait_seconds for the session link."""
        hosts = api.call("/api/remote/hosts")["hosts"]
        h = _find_host(repo, hosts)
        if h:
            h = api.call(f"/api/remote/hosts/{h['id']}/start", "POST")
        else:
            snap = api.snapshot()
            q = repo.strip().lower()
            rows = [r for r in snap["rows"] if r["clones"] and (r["key"] == q or r["name"].lower() == q)] or \
                   [r for r in snap["rows"] if r["clones"] and q in r["name"].lower()]
            if len(rows) != 1:
                return {"error": f"Need exactly one repo on this Mac matching '{repo}', found {len(rows)}.",
                        "matches": [r["name"] for r in rows[:10]]}
            path = rows[0]["clones"][0]["path"]
            h = api.call("/api/remote/hosts", "POST", {"path": path, "name": rows[0]["name"], "spawn": mode})
        deadline = time.monotonic() + max(0, min(wait_seconds, 120))
        while time.monotonic() < deadline and h["status"] in ("starting", "backoff") and not h.get("url"):
            time.sleep(2)
            h = next((x for x in api.call("/api/remote/hosts")["hosts"] if x["id"] == h["id"]), h)
        view = _host_view(h)
        if h["status"] == "blocked":
            view["action_needed"] = ("The host needs a one-time step on the Mac (see note). "
                                     "It can't be completed remotely.")
        return view

    @mcp.tool(annotations=ACT)
    def stop_remote_control(host: str) -> dict:
        """Stop a Remote Control host (by name or id). Sessions it serves go offline."""
        h = _find_host(host, api.call("/api/remote/hosts")["hosts"])
        if not h:
            return {"error": f"No Remote Control host matching '{host}'."}
        return _host_view(api.call(f"/api/remote/hosts/{h['id']}/stop", "POST"))

    def _container_view(c: dict) -> dict:
        return {k: c.get(k) for k in ("id", "name", "image", "state", "health", "health_output", "exit_code",
                                      "started_at", "restart_count", "project", "service", "repo_name")} | {
            "urls": [l["url"] for l in c["links"]], "ports": [f"{p['public']}->{p['private']}/{p['proto']}"
                                                            for p in c["ports"]],
            "cpu_percent": (c.get("stats") or {}).get("cpu"), "memory_bytes": (c.get("stats") or {}).get("mem")}

    @mcp.tool(annotations=READ)
    def docker_containers(only_problems: bool = False) -> dict:
        """Docker containers on the machine: state, health, URLs of published ports, Compose project and the
        repo it belongs to, CPU and memory. only_problems: just crashed, restarting or unhealthy ones."""
        o = api.call("/api/docker")
        if not o["available"]:
            return {"available": False, "message": o["message"]}
        cs = o["containers"]
        if only_problems:
            cs = [c for c in cs if c["health"] == "unhealthy" or c["state"] == "restarting"
                  or (c["state"] in ("exited", "dead") and (c.get("exit_code") not in (0, 130, 137, 143)
                                                              or c.get("oom_killed")))]
        return {"summary": o["summary"], "containers": [_container_view(c) for c in cs]}

    @mcp.tool(annotations=ACT)
    def docker_container_action(container: str, action: str) -> dict:
        """Start, stop, restart, pause or unpause a Docker container (by name or id), or a whole Compose
        project when container is 'project:<name>' (start, stop or restart). Only when the user asks."""
        if container.startswith("project:"):
            r = api.call(f"/api/docker/projects/{urllib.parse.quote(container[8:], safe='')}/{action}", "POST", timeout=150)
            return {"containers": [_container_view(c) for c in r["containers"]]}
        r = api.call(f"/api/docker/containers/{urllib.parse.quote(container, safe='')}/{action}", "POST", timeout=90)
        return _container_view(r["container"])

    return mcp


def run(cfg: Config) -> None:
    build_server(cfg).run("stdio")
