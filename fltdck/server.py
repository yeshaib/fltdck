"""FastAPI app: serves the dashboard page and a small JSON API."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import threading
import time
import socket
import sys
import traceback
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel

from . import backup, claude, diskclean, docker, storage, tailscale, version, osplatform as platform, claude_cli, cleanup, events, github, github_activity, insights
from .telegram import TelegramError, TelegramService
from .usage import UsageIndex
from .remote_hosts import HostManager
from . import federation
from .collect import build_snapshot, fetch_all_and_rebuild, load_cache, now_iso, refresh_paths
from .config import Config, load_config

STATIC = Path(__file__).parent / "static"
COOKIE = "fltdck_token"
LOOPBACK = {"127.0.0.1", "::1"}
# Icons and the web app manifest load before a token is entered (e.g. on the login page).
PUBLIC_PATHS = {"/favicon.ico", "/apple-touch-icon.png", "/manifest.webmanifest"}
# Set by reverse proxies such as `tailscale serve`: the request came from another device even though it
# arrives from 127.0.0.1, so it must not get this-computer-only trust.
PROXY_HEADERS = ("x-forwarded-for", "forwarded", "x-real-ip", "tailscale-user-login", "tailscale-user-name")


def request_is_local(request: Request) -> bool:
    return bool(request.client and request.client.host in LOOPBACK) and \
        not any(h in request.headers for h in PROXY_HEADERS)


def server_version() -> str:
    return version.build_info()["version"]


class State:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.snapshot: dict | None = load_cache(cfg)
        self.on_snapshot = None  # called after each successful job with the new snapshot
        self.lock = threading.Lock()          # guards snapshot writes
        self.job_lock = threading.Lock()      # one background job at a time
        self.job: dict = {"kind": None, "running": False, "started_at": None,
                          "finished_at": None, "error": None}

    def start_job(self, kind: str, fn) -> bool:
        if not self.job_lock.acquire(blocking=False):
            return False
        self.job = {"kind": kind, "running": True, "started_at": now_iso(),
                    "finished_at": None, "error": None}

        def run():
            try:
                snap = fn()
                with self.lock:
                    self.snapshot = snap
                if self.on_snapshot:
                    self.on_snapshot(snap)
            except Exception as e:  # surface to the UI instead of dying silently
                traceback.print_exc()
                self.job["error"] = f"{type(e).__name__}: {e}"
            finally:
                self.job["running"] = False
                self.job["finished_at"] = now_iso()
                self.job_lock.release()

        threading.Thread(target=run, daemon=True, name=f"fltdck-{kind}").start()
        return True


class StorageActReq(BaseModel):
    key: str
    action: str


class StorageScanReq(BaseModel):
    mode: str = "auto"          # auto (only what changed, when macOS can say), full, folder
    path: str | None = None


class DiskCleanReq(BaseModel):
    key: str
    action: str


class ServeReq(BaseModel):
    on: bool


class CloneReq(BaseModel):
    nameWithOwner: str
    dest: str  # full destination path of the new clone, e.g. ~/Development/repo


class TerminalReq(BaseModel):
    step: str
    folder: str | None = None


class MachineReq(BaseModel):
    name: str


class TelegramTokenReq(BaseModel):
    token: str


class TelegramChatReq(BaseModel):
    chat_id: int
    name: str | None = None


class TelegramSettingsReq(BaseModel):
    enabled: bool | None = None
    events: list[str] | None = None


class CleanupReq(BaseModel):
    repo: str
    path: str | None = None
    branch: str | None = None


class WatchReq(BaseModel):
    repos: list[str]


class BackupReq(BaseModel):
    path: str
    name: str
    private: bool = True
    include: list[str] = []
    description: str | None = None


class HostReq(BaseModel):
    path: str
    name: str | None = None
    spawn: str = "worktree"


class OpenReq(BaseModel):
    path: str
    app: str  # "finder" | "vscode"


def public_snapshot(snap: dict | None) -> dict | None:
    if not snap:
        return None
    # rows already embed github + local data; drop the raw lists to halve the payload
    return {k: v for k, v in snap.items() if k not in ("github_repos", "local_repos", "github_commits")}


def create_app(cfg: Config | None = None) -> FastAPI:
    cfg = cfg or load_config()
    state = State(cfg)
    b = version.build_info()
    server_info = {"app": "fltdck", "version": b["version"], "commit": b["commit"], "dirty": b["dirty"],
                   "label": b["label"], "commit_date": b["commit_date"], "started_at": now_iso()}
    server_view = lambda: {**server_info, "update": version.update_status()}  # noqa: E731
    integ = cfg.integrations
    dispatcher = events.Dispatcher(events.parse_webhooks(integ.get("webhooks")), version=server_info["version"])

    class Fanout:
        """Every event goes to webhooks and (on its own thread, so the watcher never blocks) Telegram."""
        def dispatch(self, event: dict) -> None:
            dispatcher.dispatch(event)
            threading.Thread(target=lambda: tg.notify(event, buttons_for(event)), daemon=True).start()

    engine = events.EventEngine(cfg.cache_path.parent / "events_state.json", Fanout(),
                                claude_min_busy=float(integ.get("claude_min_busy_seconds", 30)),
                                digest_time=integ.get("digest_time", "08:30"))
    fed = cfg.federation
    registry = federation.Registry(cfg.cache_path.parent / "federation", federation.machine_name(fed.get("machine")),
                                   stale_after_minutes=float(fed.get("stale_after_minutes", 30)))
    reporter = (federation.Reporter(fed["primary"], str(fed["key"]), registry.self_name, server_info["version"])
                if fed.get("primary") and fed.get("key") else None)

    def on_new_snapshot(snap):
        engine.on_snapshot(snap)
        if reporter:
            threading.Thread(target=reporter.push, args=(snap,), daemon=True).start()

    state.on_snapshot = on_new_snapshot
    hosts = HostManager(cfg.cache_path.parent / "remote_hosts.json", platform.log_dir(),
                        lambda: claude_cli.find_cli(cfg.claude_cli), use_pty=cfg.remote_host_pty,
                        on_event=lambda t, title, text, data: engine.emit(t, title, text, data))
    app_state = {"stop": threading.Event(), "gh_poll": threading.Event()}
    dk_cfg = cfg.docker
    dk = docker.Docker(dk_cfg.get("cli"), emit=lambda t, title, text, data: engine.emit(t, title, text, data),
                       clones=lambda: [(c["path"], r["key"], r["name"]) for r in (state.snapshot or {}).get("rows", [])
                                       for c in r["clones"]],
                       stats_every=max(10.0, float(dk_cfg.get("poll_seconds", 30))))
    dk_enabled = bool(dk_cfg.get("enabled", True))
    disk = diskclean.DiskCleanup(cfg.disk, cfg.cache_path.parent / "disk_alerts.json",
                                 emit=lambda t, title, text, data: engine.emit(t, title, text, data))
    store = storage.Storage(cfg.disk, repos=lambda: [c for c in (state.snapshot or {}).get("local_repos", [])
                                                     if not c.get("worktree")],
                            state_path=cfg.cache_path.parent / "storage.json")
    watch = github_activity.WatchList(cfg.cache_path.parent / "watched_repos.json")
    gh_state: dict = {"activity": None, "error": None}

    def poll_github() -> None:
        try:
            act = github_activity.fetch(watch.repos)
            gh_state.update(activity=act, error=None)
            engine.on_github(act)
        except github.GitHubError as e:
            gh_state["error"] = e.to_dict()
        except Exception as e:  # keep the loop alive on unexpected API shapes
            traceback.print_exc()
            gh_state["error"] = {"kind": "other", "message": f"{type(e).__name__}: {e}"}

    usage_index = UsageIndex(cfg.claude_dir / "projects", cfg.cache_path.parent / "claude_usage.json")

    def usage_loop():
        while not app_state["stop"].is_set():
            if cfg.claude_enabled:
                try:
                    usage_index.update()
                except Exception:
                    traceback.print_exc()
            app_state["stop"].wait(300)

    def github_loop():
        every = float(integ.get("github_poll_minutes", 5)) * 60
        while not app_state["stop"].is_set():
            poll_github()
            app_state["gh_poll"].wait(every)   # set() to poll right away (e.g. watch list changed)
            app_state["gh_poll"].clear()

    def read_claude() -> dict:
        if not cfg.claude_enabled:
            return {"available": False, "disabled": True, "sessions": [], "history": [], "by_repo": []}
        return claude.collect(cfg.claude_dir, (state.snapshot or {}).get("rows", []))

    def watch_loop():
        """Every 10s: Claude session transitions, the daily digest, and periodic rescans."""
        scan_every = float(integ.get("scan_every_minutes", 15)) * 60
        push_every = float(fed.get("push_every_minutes", 5)) * 60
        last_push = 0.0
        engine.on_snapshot(state.snapshot)  # prime the baseline from the cache
        while not app_state["stop"].wait(10):
            try:
                info = read_claude()
                names = {r["key"]: r["name"] for r in (state.snapshot or {}).get("rows", [])}
                engine.on_claude(info, names)
                engine.maybe_digest(state.snapshot, info, gh_state["activity"])
                if reporter and time.monotonic() - last_push > push_every:  # heartbeat to the primary
                    last_push = time.monotonic()
                    reporter.push(state.snapshot)
                gen = events.insights._parse((state.snapshot or {}).get("generated_at"))
                if scan_every and not state.job["running"] and (
                        gen is None or (datetime.now(timezone.utc) - gen).total_seconds() > scan_every):
                    state.start_job("scan", lambda: build_snapshot(cfg))
            except Exception:
                traceback.print_exc()

    # --- Telegram: actions behind buttons, and chat commands
    def do_clone(nwo: str, dest: Path) -> Path:
        if dest.exists():
            raise HTTPException(409, f"{dest} already exists")
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            github.gh(["repo", "clone", nwo, str(dest), "--", "--quiet"], timeout=900)
        except github.GitHubError as e:
            raise HTTPException(502, f"Clone failed: {e.message}")
        with state.lock:
            state.snapshot = refresh_paths(cfg, state.snapshot, [str(dest)])
        return dest

    def start_rc(path: str, name: str, wait: float = 25) -> str:
        real = os.path.realpath(path)
        h = next((x for x in hosts.list() if platform.normpath(x["path"]) == platform.normpath(real)), None)
        if h:
            h = hosts.start(h["id"])
        else:
            spawn = "worktree" if os.path.isdir(os.path.join(real, ".git")) else "same-dir"
            h = hosts.add(real, name, spawn)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and not h.get("url") and h["status"] in ("starting", "backoff", "running"):
            time.sleep(1.5)
            h = next((x for x in hosts.list() if x["id"] == h["id"]), h)
        if h.get("url"):
            return f"Remote Control for {h['name']} is running:\n{h['url']}"
        return f"Remote Control for {h['name']}: {h['status']}. {h.get('detail') or 'No session link yet; try /hosts in a moment.'}"

    def find_clone(query: str) -> tuple[str, str] | None:
        q = query.strip().lower()
        rows = [r for r in (state.snapshot or {}).get("rows", []) if r["clones"]]
        match = [r for r in rows if r["name"].lower() == q or r["key"] == q] or \
                [r for r in rows if q and q in r["name"].lower()]
        return (match[0]["clones"][0]["path"], match[0]["name"]) if len(match) == 1 else None

    def act_fetch(_p):
        return "Fetching all remotes…" if state.start_job("fetch", lambda: fetch_all_and_rebuild(cfg, state.snapshot)) \
            else "Something is already running; try again in a minute."

    def act_refresh(_p):
        return "Rescanning…" if state.start_job("scan", lambda: build_snapshot(cfg)) else "A scan is already running."

    def act_retry_host(p):
        h = hosts.start(p["host_id"])
        return f"Restarting Remote Control host {h['name']}."

    def act_start_rc(p):
        return start_rc(p["path"], p["name"])

    def act_clone(p):
        dest = do_clone(p["nwo"], Path(cfg.default_clone_root) / p["nwo"].split("/", 1)[1])
        return f"Cloned {p['nwo']} to {str(dest).replace(str(Path.home()), '~')}"

    def act_docker(p):
        c = dk.act(p["container_id"], p.get("action", "restart"))
        return f"{c['name']}: {c['state']}" + (f" ({c['health']})" if c.get("health") else "")

    def act_disk_scan(_p):
        threading.Thread(target=disk.scan, daemon=True, name="fltdck-disk-scan").start()
        return "Rescanning disk usage…"

    def cmd_docker(_arg):
        if not dk_enabled:
            return "Docker is turned off in the fltdck config."
        o = dk.overview()
        if not o["available"]:
            return o["message"]
        if not o["containers"]:
            return "No containers."
        icon = lambda c: "🔴" if docker.is_crashed(c) or c["health"] == "unhealthy" else "🟢" if c["state"] == "running" else "⚪️"
        host = docker.lan_host()  # the phone isn't on localhost; ports bound to 127.0.0.1 aren't reachable from it
        return "\n".join(f"{icon(c)} {c['name']}: {c['state']}" + (f", {c['health']}" if c["health"] else "")
                         + "".join(f"\n    {docker.with_host(l['url'], host)}" for l in c["links"] if l["scope"] != "local")
                         for c in o["containers"])

    def cmd_rc(arg):
        if not arg:
            return "Usage: /rc <repo>, e.g. /rc api"
        found = find_clone(arg)
        return start_rc(*found) if found else f"No single repo on this Mac matches '{arg}'."

    def cmd_hosts(_arg):
        hs = hosts.list()
        if not hs:
            return "No Remote Control hosts. Start one with /rc <repo>."
        return "\n\n".join(f"{h['name']}: {h['status']}" + (f"\n{h['url']}" if h.get("url") else "") for h in hs)

    tg = TelegramService(cfg.cache_path.parent / "telegram.json",
                         actions={"fetch_all": act_fetch, "refresh": act_refresh, "retry_host": act_retry_host,
                                  "start_rc": act_start_rc, "clone": act_clone, "docker": act_docker, "disk_scan": act_disk_scan, "ping": lambda p: "Buttons work ✓"},
                         commands={"/status": lambda a: insights.digest_text(state.snapshot, read_claude(), gh_state["activity"]),
                                   "/hosts": cmd_hosts, "/rc": cmd_rc, "/fetch": lambda a: act_fetch({}), "/docker": cmd_docker,
                                   "/help": lambda a: "/status · /hosts · /rc <repo> · /fetch · /docker"})

    def buttons_for(e: dict) -> list[dict]:
        d, t = e.get("data") or {}, e["type"]
        rows = {r["key"]: r for r in (state.snapshot or {}).get("rows", [])}
        row = rows.get(d.get("repo_key") or "")
        if t == "fltdck.test":
            return [{"label": "Test the button", "action": "ping"}]
        if t == "remote.host_failed" and d.get("host_id"):
            return [{"label": "Retry host", "action": "retry_host", "params": {"host_id": d["host_id"]}}]
        if t in ("claude.waiting", "claude.remote_lost") and row and row["clones"] and not d.get("remote_control"):
            return [{"label": f"Start Remote Control for {row['name']}", "action": "start_rc",
                     "params": {"path": row["clones"][0]["path"], "name": row["name"]}}]
        if t == "github.pushed_elsewhere" and d.get("name_with_owner"):
            return [{"label": "Clone to this Mac", "action": "clone", "params": {"nwo": d["name_with_owner"]}},
                    {"label": "Open on GitHub", "url": d.get("url")}]
        if t == "repo.behind":
            return [{"label": "Fetch all", "action": "fetch_all"}]
        if t == "ci.failed" and d.get("url"):
            return [{"label": "Open failing check", "url": d["url"]}]
        if t in ("pr.review_requested", "pr.reviewed") and d.get("url"):
            return [{"label": "Open PR", "url": d["url"]}]
        if t in ("disk.reclaimable", "disk.low"):
            return [{"label": "Rescan disk", "action": "disk_scan"}]
        if t in ("docker.crashed", "docker.unhealthy") and d.get("container_id"):
            return [{"label": f"Restart {d.get('name') or 'container'}", "action": "docker",
                     "params": {"container_id": d["container_id"], "action": "restart"}}]
        if t == "digest.daily":
            return [{"label": "Refresh", "action": "refresh"}, {"label": "Fetch all", "action": "fetch_all"}]
        return []

    @asynccontextmanager
    async def lifespan(_app):
        if state.snapshot is None:  # first run: build the cache in the background
            state.start_job("scan", lambda: build_snapshot(cfg))
        dispatcher.start()
        threading.Thread(target=watch_loop, daemon=True, name="fltdck-watch").start()
        threading.Thread(target=hosts.run_forever, daemon=True, name="fltdck-rc-hosts").start()
        threading.Thread(target=github_loop, daemon=True, name="fltdck-github").start()
        threading.Thread(target=usage_loop, daemon=True, name="fltdck-usage").start()
        threading.Thread(target=tg.run_forever, daemon=True, name="fltdck-telegram").start()
        threading.Thread(target=disk.run_forever, args=(app_state["stop"],), daemon=True, name="fltdck-disk").start()
        threading.Thread(target=version.run_forever, args=(github.gh, app_state["stop"]), daemon=True,
                         name="fltdck-update-check").start()
        if dk_enabled:
            threading.Thread(target=dk.run_forever, args=(app_state["stop"],), daemon=True, name="fltdck-docker").start()
        yield
        app_state["stop"].set()
        hosts.shutdown()
        tg.stop()

    app = FastAPI(title="fltdck", docs_url=None, redoc_url=None, lifespan=lifespan)
    app.state.fltdck = state
    app.state.telegram = tg

    @app.middleware("http")
    async def token_auth(request: Request, call_next):
        # Loopback clients (the Mac app, local curl) are trusted: they can read config.yaml anyway.
        # Federation reports authenticate with their own per-machine key instead.
        if request_is_local(request) or request.url.path == "/api/federation/report" \
                or request.url.path in PUBLIC_PATHS or request.url.path.startswith("/icons/"):
            return await call_next(request)
        if not cfg.token:  # e.g. reached through `tailscale serve` while no token is set
            msg = "fltdck has no access token, so it only works on this computer. Set server.token in the config."
            return JSONResponse({"detail": msg}, status_code=403) if request.url.path.startswith("/api/") \
                else HTMLResponse(f"<p style='font:15px system-ui;padding:2em'>{msg}</p>", status_code=403)
        supplied = (request.query_params.get("token") or request.headers.get("x-token")
                    or request.cookies.get(COOKIE) or "")
        if not secrets.compare_digest(supplied.encode(), cfg.token.encode()):
            if request.url.path.startswith("/api/"):
                return JSONResponse({"detail": "token required"}, status_code=401)
            return HTMLResponse(LOGIN_PAGE, status_code=401)
        response = await call_next(request)
        if request.query_params.get("token"):
            response.set_cookie(COOKIE, cfg.token, max_age=60 * 60 * 24 * 365,
                                httponly=True, samesite="lax")
        return response

    ICON_FILES = {"favicon.ico", "favicon.svg", "apple-touch-icon.png", "icon-192.png", "icon-512.png",
                  "icon-maskable-512.png"}

    @app.get("/icons/{name}")
    def icon(name: str):
        if name not in ICON_FILES:
            raise HTTPException(404)
        return FileResponse(STATIC / "icons" / name, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/favicon.ico")
    def favicon():
        return FileResponse(STATIC / "icons" / "favicon.ico", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/apple-touch-icon.png")
    def apple_touch_icon():
        return FileResponse(STATIC / "icons" / "apple-touch-icon.png")

    @app.get("/manifest.webmanifest")
    def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/m")
    def phone_page():
        return FileResponse(STATIC / "m.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/glance")
    def glance():
        """Everything the phone page shows, in one small response."""
        snap = state.snapshot or {}
        info = read_claude()
        act = gh_state.get("activity") or {}
        dk_view = None
        if dk_enabled:
            o = dk.overview()
            dk_view = {"available": o["available"], "message": o["message"], "summary": o["summary"],
                       "apps": docker.app_summaries(o) if o["available"] else []}
        return {
            "machine": registry.self_name, "generated_at": snap.get("generated_at"),
            "attention": insights.attention_by_repo(snap.get("rows", []))[:12],
            "claude": {"available": info.get("available", False),
                       "sessions": [{k: x.get(k) for k in ("name", "cwd", "status", "status_since", "remote_control",
                                                              "remote_url", "repo_key", "entrypoint")}
                                    for x in info.get("sessions", [])]},
            "builds_failing": [{"repo": b["repo"], "url": next((c.get("url") for c in b.get("checks", [])
                                                                 if c.get("state") in ("FAILURE", "ERROR")), None)}
                               for b in act.get("builds", []) if b.get("state") in ("FAILURE", "ERROR")],
            "reviews": [{"repo": p["repo"], "number": p["number"], "title": p["title"], "url": p["url"]}
                        for p in act.get("reviews", [])],
            "docker": dk_view,
        }

    @app.get("/api/overview")
    def overview():
        """The home screen: what needs you across repos, builds, reviews, Docker and Claude, plus the big picture."""
        snap = state.snapshot or {}
        rows = snap.get("rows", [])
        info = read_claude()
        act = gh_state.get("activity") or {}
        items: list[dict] = []
        for s in info.get("sessions", []):
            if s.get("status") != "busy":
                items.append({"kind": "claude", "severity": 1, "title": s.get("name") or Path(s.get("cwd") or "").name,
                              "detail": "Claude is waiting for you", "since": s.get("status_since"),
                              "url": s.get("remote_url"), "repo_key": s.get("repo_key")})
        for b in act.get("builds", []):
            if b.get("state") in ("FAILURE", "ERROR"):
                bad = [c for c in b.get("checks", []) if c.get("state") in ("FAILURE", "ERROR")]
                items.append({"kind": "build", "severity": 0, "title": b["repo"].split("/")[-1],
                              "detail": "Build failing" + (f": {', '.join(c['name'] for c in bad[:2])}" if bad else ""),
                              "url": next((c.get("url") for c in bad if c.get("url")), b.get("url"))})
        for p in act.get("reviews", []):
            items.append({"kind": "review", "severity": 1, "title": p["title"],
                          "detail": f"Review requested · {p['repo'].split('/')[-1]} #{p['number']}", "url": p["url"]})
        dk_view = None
        if dk_enabled:
            o = dk.overview()
            apps = docker.app_summaries(o) if o["available"] else []
            for a_ in apps:
                if a_["problem"]:
                    items.append({"kind": "docker", "severity": 0, "title": a_["name"],
                                  "detail": f"Docker app {a_['status']}", "repo_key": a_.get("repo_key")})
            dk_view = {"available": o["available"], "status": o["status"], "message": o["message"],
                       "summary": o["summary"], "totals": o.get("totals"), "history": (o.get("history") or [])[-60:],
                       "apps": apps}
        for g in insights.attention_by_repo(rows):
            items.append({"kind": "repo", "severity": min(3, g["severity"] + 1) if g["severity"] else 0,
                          "title": g["repo"], "detail": g["detail"], "repo_key": g["row_key"], "path": g["path"]})
        dv = disk.overview()
        if dv["scanned_at"]:
            t = dv["thresholds"]
            if t["low_disk"] > 0 and dv["disk"]["free"] < t["low_disk"]:
                items.append({"kind": "disk", "severity": 0, "title": "Disk almost full",
                              "detail": f"{dv['disk']['free'] / 1e9:.0f} GB free · {dv['reclaimable'] / 1e9:.0f} GB can be freed"})
            elif t["alert_reclaimable"] > 0 and dv["reclaimable"] >= t["alert_reclaimable"]:
                items.append({"kind": "disk", "severity": 2, "title": f"{dv['reclaimable'] / 1e9:.0f} GB can be freed",
                              "detail": "Build caches and leftovers: " + ", ".join(
                                  a["title"] for a in dv["areas"] if a.get("reclaimable", 0) > 5e8)})
        items.sort(key=lambda i: i["severity"])
        usage = None
        if cfg.claude_enabled:
            try:
                u = usage_index.summary(repo_label)
                usage = {k: u.get(k) for k in ("today", "week", "month")} | {"daily": (u.get("daily") or [])[-14:]}
            except Exception:  # usage is a nice-to-have on this screen
                usage = None
        a = snap.get("activity") or {}
        return {
            "machine": registry.self_name, "generated_at": snap.get("generated_at"), "summary": snap.get("summary") or {},
            "attention": items,
            "claude": {"available": info.get("available", False), "usage": usage,
                       "sessions": [{k: x.get(k) for k in ("name", "cwd", "status", "status_since", "remote_control",
                                                              "remote_url", "repo_key")} for x in info.get("sessions", [])]},
            "docker": dk_view,
            "github": {"fetched_at": act.get("fetched_at"), "watched": len(watch.repos),
                       "builds": [{"repo": b["repo"], "state": b.get("state"), "url": b.get("url"),
                                   "commit_title": b.get("commit_title")} for b in act.get("builds", [])],
                       "reviews": act.get("reviews", []), "mine": act.get("mine", []),
                       "error": (gh_state.get("error") or {}).get("message") if isinstance(gh_state.get("error"), dict) else gh_state.get("error")},
            "activity": {k: a.get(k) for k in ("today", "week", "prev_week", "month", "streak", "active_days_30")}
                        | {"days": a.get("days") or [], "repos": (a.get("repos") or [])[:5]},
            "machines": registry.machines(),
            "disk": {"scanned_at": dv["scanned_at"], "reclaimable": dv["reclaimable"], **dv["disk"]},
        }

    @app.get("/api/disk")
    def disk_overview():
        """Disk & Cleanup. Viewable with the token; cleaning only on this computer."""
        o = disk.overview()
        if o["scanned_at"] is None and not o["scanning"]:
            threading.Thread(target=disk.scan, daemon=True, name="fltdck-disk-scan").start()
            o["scanning"] = True
        return o

    @app.post("/api/disk/scan")
    def disk_rescan(request: Request):
        local_only(request)
        threading.Thread(target=disk.scan, daemon=True, name="fltdck-disk-scan").start()
        return {"started": True}

    @app.post("/api/disk/clean")
    def disk_clean(req: DiskCleanReq, request: Request):
        local_only(request)   # deletes things: only from this computer
        try:
            return disk.start(req.key, req.action)
        except KeyError:
            raise HTTPException(404, "That item isn't there anymore. Rescan and try again.")
        except diskclean.CleanupError as e:
            raise HTTPException(409, str(e))

    @app.get("/api/storage")
    def storage_overview(request: Request):
        """Storage explorer: file names of the home folder, so only on this computer."""
        local_only(request)
        if store.stale():         # never scanned, or a quick re-measure of what changed is due
            store.start()
        return store.overview()

    @app.get("/api/storage/browse")
    def storage_browse(request: Request, path: str | None = None):
        local_only(request)
        try:
            return store.browse(path)
        except storage.StorageError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/storage/scan")
    def storage_rescan(request: Request, req: StorageScanReq | None = None):
        local_only(request)
        req = req or StorageScanReq()
        if req.mode not in ("auto", "full", "folder") or (req.mode == "folder" and not req.path):
            raise HTTPException(400, "mode is auto, full or folder (with a path)")
        store.start(req.mode, req.path)
        return {"started": True}

    @app.post("/api/storage/act")
    def storage_act(req: StorageActReq, request: Request):
        local_only(request)
        try:
            return store.act(req.key, req.action)
        except KeyError:
            raise HTTPException(404, "That item isn't there anymore. Rescan and try again.")
        except storage.StorageError as e:
            raise HTTPException(409, str(e))

    @app.get("/api/phone")
    def phone_links(request: Request, refresh: bool = False):
        """Links (with the token, for a QR code) that open fltdck on a phone. Shown only on this computer."""
        local_only(request)
        ts = tailscale.status(cfg.port, force=refresh)
        tok = f"?token={cfg.token}" if cfg.token else ""
        lan = cfg.host not in ("127.0.0.1", "::1", "localhost")
        return {"token_set": bool(cfg.token), "listening_on_network": lan, "tailscale": ts,
                "links": {"tailscale_https": f"{ts['serve_url']}/m{tok}" if ts.get("serve_url") and cfg.token else None,
                          "tailscale": f"{ts['direct_url']}/m{tok}" if ts.get("direct_url") and lan and ts["running"] else None,
                          "lan": f"http://{docker.lan_host()}:{cfg.port}/m{tok}" if lan else None}}

    @app.post("/api/tailscale/serve")
    def tailscale_serve(req: ServeReq, request: Request):
        local_only(request)
        if req.on and not cfg.token:
            raise HTTPException(400, "Set server.token in the config first: other devices need it to sign in.")
        try:
            return tailscale.set_serve(cfg.port, req.on)
        except tailscale.TailscaleError as e:
            return JSONResponse({"detail": str(e), "approve_url": e.approve_url}, status_code=409)

    @app.get("/api/snapshot")
    def snapshot():
        snap = public_snapshot(state.snapshot)
        if snap and registry.peers:
            snap = {**snap, "rows": registry.merge_into(snap["rows"]), "machines": registry.machines()}
        if snap:
            snap = {**snap, "machine": registry.self_name}
        return {"snapshot": snap, "job": state.job, "server": server_view()}

    @app.post("/api/federation/report")
    async def federation_report(request: Request):
        body = await request.body()
        try:
            registry.accept(request.headers.get("x-fltdck-machine"), request.headers.get("x-fltdck-key"), body)
        except PermissionError:
            return JSONResponse({"detail": "unknown machine or wrong key"}, status_code=401)
        except OverflowError:
            return JSONResponse({"detail": "report too large"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "malformed report"}, status_code=400)
        return {"ok": True}

    @app.get("/api/federation")
    def federation_status():
        return {"machine": registry.self_name, "machines": registry.machines(),
                "reporting": reporter.status if reporter else None}

    @app.get("/api/federation/machines/{name}")
    def federation_machine(name: str):
        d = registry.machine_detail(name)
        if not d:
            raise HTTPException(404, "No such machine")
        return d

    @app.post("/api/federation/machines")
    def federation_add(req: MachineReq, request: Request):
        local_only(request)
        try:
            key = registry.add_machine(req.name)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"name": req.name.strip(), **federation.secondary_snippet(req.name.strip(), key, cfg.port)}

    @app.delete("/api/federation/machines/{name}")
    def federation_remove(name: str, request: Request):
        local_only(request)
        try:
            registry.remove_machine(name)
        except KeyError:
            raise HTTPException(404, "No such machine")
        return {"ok": True}

    @app.post("/api/federation/push")
    def federation_push(request: Request):
        local_only(request)
        if not reporter:
            raise HTTPException(409, "This machine isn't set up to report to a primary")
        return {"ok": reporter.push(state.snapshot), **reporter.status}

    @app.get("/api/claude")
    def claude_sessions():
        return read_claude()

    @app.get("/api/events")
    def list_events(after: int = 0, limit: int = 100):
        return {"events": engine.since(after, min(limit, 200)), "last_seq": engine.seq}

    @app.get("/api/digest")
    def digest():
        return {"text": insights.digest_text(state.snapshot, read_claude(), gh_state["activity"])}

    def repo_label(cwd: str | None) -> tuple[str, str]:
        rows = (state.snapshot or {}).get("rows", [])
        key = claude.repo_for(cwd, {c["path"]: r["key"] for r in rows for c in r["clones"]})
        if key:
            return key, next((r["name"] for r in rows if r["key"] == key), key)
        return f"dir:{cwd}", os.path.basename(cwd or "") or "unknown"

    @app.get("/api/claude/usage")
    def claude_usage(refresh: bool = False):
        if not cfg.claude_enabled:
            return {"disabled": True}
        if refresh:
            usage_index.update()
        names = {s["session_id"]: s["name"] for s in read_claude().get("sessions", []) if s.get("name")}
        return usage_index.summary(repo_label, names)

    def in_use_paths() -> set[str]:
        paths = {os.path.realpath(s["cwd"]) for s in read_claude().get("sessions", []) if s.get("cwd")}
        return paths | {os.path.realpath(h["path"]) for h in hosts.list()}

    @app.get("/api/cleanup")
    def cleanup_scan(request: Request):
        local_only(request)
        repos = [c["path"] for c in (state.snapshot or {}).get("local_repos", []) if not c.get("worktree")]
        return {"repos": cleanup.scan(repos, in_use_paths())}

    @app.post("/api/cleanup/{action}")
    def cleanup_action(action: str, req: CleanupReq, request: Request):
        local_only(request)
        repo = known_clone(req.repo)
        try:
            if action == "remove-worktree" and req.path:
                cleanup.remove_worktree(repo, req.path, in_use_paths())
            elif action == "prune":
                return {"ok": True, "output": cleanup.prune(repo)}
            elif action == "delete-branch" and req.branch:
                cleanup.delete_branch(repo, req.branch)
            else:
                raise HTTPException(400, "Unknown action")
        except cleanup.CleanupError as e:
            raise HTTPException(409, str(e))
        return {"ok": True}

    def tg_call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except TelegramError as e:
            raise HTTPException(400, str(e))

    @app.get("/api/telegram")
    def telegram_get(request: Request):
        local_only(request)
        return tg.public()

    @app.post("/api/telegram/token")
    def telegram_token(req: TelegramTokenReq, request: Request):
        local_only(request)
        return tg_call(tg.set_token, req.token)

    @app.post("/api/telegram/detect")
    def telegram_detect(request: Request):
        local_only(request)
        return tg_call(tg.detect_chat)

    @app.post("/api/telegram/chat")
    def telegram_chat(req: TelegramChatReq, request: Request):
        local_only(request)
        return tg_call(tg.set_chat, req.chat_id, req.name)

    @app.put("/api/telegram")
    def telegram_update(req: TelegramSettingsReq, request: Request):
        local_only(request)
        return tg.update(enabled=req.enabled, events=req.events)

    @app.get("/api/github/activity")
    def github_activity_get():
        return {"activity": gh_state["activity"], "error": gh_state["error"], "watched": watch.repos}

    @app.post("/api/github/activity/refresh")
    def github_activity_refresh():
        app_state["gh_poll"].set()
        return {"ok": True}

    @app.put("/api/github/watch")
    def github_watch(req: WatchReq):
        repos = watch.set(req.repos)
        app_state["gh_poll"].set()
        return {"watched": repos}

    @app.get("/api/integrations")
    def integrations():
        return {"webhooks": [h.public() for h in dispatcher.webhooks],
                "deliveries": list(dispatcher.deliveries),
                "event_types": events.EVENT_TYPES,
                "digest_time": engine.digest_time,
                "scan_every_minutes": integ.get("scan_every_minutes", 15)}

    @app.post("/api/integrations/test")
    def test_event():
        e = engine.emit("fltdck.test", "fltdck test event",
                        "This is a test from fltdck. If you can read this, the integration works.",
                        {"host": socket.gethostname()})
        return {"event": e, "webhooks": [h.name for h in dispatcher.webhooks if h.enabled]}

    def local_only(request: Request) -> None:
        # Remote Control hosts hand out control of this Mac's code to your Claude account; manage them
        # only from the Mac itself, never over the LAN (even with the token).
        if not request_is_local(request):
            raise HTTPException(403, "Only available from this Mac")

    def is_local(request: Request) -> bool:
        return request_is_local(request)

    @app.get("/api/docker")
    def docker_overview(request: Request):
        if not dk_enabled:
            return {"available": False, "status": "disabled", "message": "Docker is turned off in the fltdck config "
                    "(docker.enabled).", "containers": [], "projects": [], "summary": docker.summarize([]),
                    "can_act": False, "can_read_logs": False}
        return {**dk.overview(), "can_act": is_local(request) or bool(dk_cfg.get("remote_actions")),
                "can_read_logs": is_local(request)}

    def docker_guard(request: Request) -> None:
        if not dk_enabled:
            raise HTTPException(404, "Docker is turned off in the fltdck config")
        if not (is_local(request) or dk_cfg.get("remote_actions")):
            raise HTTPException(403, "Container actions are only available on this computer "
                                     "(set docker.remote_actions: true to allow them with the token)")

    def docker_call(fn, *a):
        try:
            return fn(*a)
        except KeyError:
            raise HTTPException(404, "No such container or project")
        except ValueError as e:
            raise HTTPException(400, str(e))
        except docker.DockerError as e:
            raise HTTPException(503 if e.status != "error" else 500, str(e))

    @app.post("/api/docker/containers/{ref}/{action}")
    def docker_action(ref: str, action: str, request: Request):
        docker_guard(request)
        return {"container": docker_call(dk.act, ref, action)}

    @app.post("/api/docker/projects/{name}/{action}")
    def docker_project_action(name: str, action: str, request: Request):
        docker_guard(request)
        return {"containers": docker_call(dk.act_project, name, action)}

    @app.get("/api/docker/containers/{ref}/logs")
    def docker_logs(ref: str, request: Request, tail: int = 200):
        local_only(request)  # logs often contain tokens and connection strings
        if not dk_enabled:
            raise HTTPException(404, "Docker is turned off in the fltdck config")
        return {"logs": docker_call(dk.logs, ref, tail)}

    @app.get("/api/claude/setup")
    def claude_setup(request: Request, refresh: bool = False):
        local_only(request)
        st = claude_cli.status(cfg.claude_dir, cfg.claude_cli, force=refresh)
        return {**st, "remote_control_confirmed": hosts.confirmed or claude_cli.remote_control_accepted(cfg.claude_dir)}

    @app.get("/api/remote/hosts")
    def list_hosts(request: Request):
        local_only(request)
        return {"hosts": hosts.list(), "confirmed": hosts.confirmed or claude_cli.remote_control_accepted(cfg.claude_dir)}

    @app.post("/api/remote/hosts")
    def add_host(req: HostReq, request: Request):
        local_only(request)
        try:
            return hosts.add(req.path, req.name, req.spawn)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/remote/hosts/{host_id}/{action}")
    def host_action(host_id: str, action: str, request: Request):
        local_only(request)
        fn = {"start": hosts.start, "stop": hosts.stop, "restart": hosts.restart}.get(action)
        if not fn:
            raise HTTPException(400, "action must be start, stop or restart")
        try:
            return fn(host_id)
        except KeyError:
            raise HTTPException(404, "No such host")

    @app.delete("/api/remote/hosts/{host_id}")
    def remove_host(host_id: str, request: Request):
        local_only(request)
        try:
            hosts.remove(host_id)
        except KeyError:
            raise HTTPException(404, "No such host")
        return {"ok": True}

    def known_clone(path: str) -> str:
        real = os.path.realpath(os.path.expanduser(path))
        known = {platform.normpath(c["path"]) for c in (state.snapshot or {}).get("local_repos", [])}
        if platform.normpath(real) not in known:
            raise HTTPException(404, "Not a repo fltdck has scanned")
        return real

    def gh_owner() -> str:
        login = ((state.snapshot or {}).get("github_meta") or {}).get("login")
        if not login:
            raise HTTPException(409, "GitHub login unknown; run a scan first")
        return login

    def gh_repo_exists(full: str) -> bool:
        try:
            github.gh(["repo", "view", full, "--json", "name"], timeout=30)
            return True
        except github.GitHubError:
            return False

    @app.get("/api/backup/preview")
    def backup_preview(path: str, request: Request):
        local_only(request)
        try:
            return backup.preview(known_clone(path), gh_owner(), gh_repo_exists)
        except backup.BackupError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/backup")
    def backup_run(req: BackupReq, request: Request):
        local_only(request)
        path, owner = known_clone(req.path), gh_owner()

        def create(full: str, private: bool, description: str | None) -> str:
            if gh_repo_exists(full):
                raise backup.BackupError(f"{full} already exists on GitHub; pick another name.")
            args = ["repo", "create", full, "--private" if private else "--public"]
            if description:
                args += ["--description", description]
            try:
                github.gh(args, timeout=60)
            except github.GitHubError as e:
                raise backup.BackupError(f"Couldn't create {full}: {e.message}")
            return f"https://github.com/{full}.git"

        try:
            remote = backup.preview(path, owner, lambda _f: False)["remote_name"]
            res = backup.run(path, name=req.name.strip(), owner=owner, private=req.private, include=req.include,
                             description=req.description, create_repo=create, remote_name=remote)
        except backup.BackupError as e:
            raise HTTPException(400, str(e))
        state.start_job("scan", lambda: build_snapshot(cfg))  # pick up the new repo and the moved bucket
        return res

    # Fixed commands only: the web page can never run arbitrary shell commands.
    TERMINAL_STEPS = {
        "install": ("irm https://claude.ai/install.ps1 | iex" if platform.IS_WINDOWS
                    else "curl -fsSL https://claude.ai/install.sh | bash", "Install Claude Code"),
        "install_brew": ("brew install --cask claude-code", "Install Claude Code (Homebrew)"),
        "signin": ("claude auth login", "Sign in to Claude Code"),
        "accept_rc": ("claude remote-control", "Accept Remote Control"),
    }

    @app.post("/api/terminal")
    def open_terminal(req: TerminalReq, request: Request):
        local_only(request)
        if req.step not in TERMINAL_STEPS or (req.step == "install_brew" and platform.IS_WINDOWS):
            raise HTTPException(400, "Unknown step")
        folder = known_clone(req.folder) if req.folder else None
        cmd, title = TERMINAL_STEPS[req.step]
        try:
            platform.open_terminal(cmd, folder, title)
        except OSError as e:
            raise HTTPException(500, str(e))
        return {"ok": True}

    @app.post("/api/version/check")
    def version_check():
        return {"server": {**server_info, "update": version.check_updates(github.gh)}}

    @app.get("/api/status")
    def status(request: Request):
        return {"job": state.job, "server": server_view(),
                "local": request_is_local(request),
                "platform": "windows" if platform.IS_WINDOWS else ("mac" if platform.IS_MAC else "linux"),
                "generated_at": (state.snapshot or {}).get("generated_at")}

    @app.post("/api/refresh")
    def refresh():
        started = state.start_job("scan", lambda: build_snapshot(cfg))
        return {"started": started, "job": state.job}

    @app.post("/api/fetch")
    def fetch_all():
        if not state.snapshot:
            raise HTTPException(409, "No snapshot yet; wait for the first scan.")
        started = state.start_job("fetch", lambda: fetch_all_and_rebuild(cfg, state.snapshot))
        return {"started": started, "job": state.job}

    @app.post("/api/clone")
    def clone(req: CloneReq):
        snap = state.snapshot or {}
        known = {r["nameWithOwner"].lower(): r["nameWithOwner"] for r in snap.get("github_repos", [])}
        nwo = known.get(req.nameWithOwner.lower())
        if not nwo:
            raise HTTPException(404, f"{req.nameWithOwner} is not in your GitHub repo list")
        dest = Path(os.path.expanduser(req.dest.strip())).resolve()
        if not Path(os.path.expanduser(req.dest.strip())).is_absolute():
            raise HTTPException(400, "Destination must be an absolute path (~ is fine)")
        do_clone(nwo, dest)
        row = next((r for r in state.snapshot["rows"] if r["key"] == nwo.lower()), None)
        return {"path": str(dest), "row": row, "summary": state.snapshot["summary"]}

    @app.post("/api/open")
    def open_path(req: OpenReq):
        known = {c["path"] for c in (state.snapshot or {}).get("local_repos", [])}
        if req.path not in known or not Path(req.path).is_dir():
            raise HTTPException(404, "Unknown repo path")
        try:
            if req.app == "finder":
                platform.open_folder(req.path)
            elif req.app == "vscode":
                platform.open_in_vscode(req.path)
            else:
                raise HTTPException(400, "app must be finder or vscode")
        except (OSError, subprocess.SubprocessError) as e:
            raise HTTPException(500, f"Couldn't open: {e}")
        return {"ok": True}

    return app


LOGIN_PAGE = """<!doctype html><meta name=viewport content="width=device-width,initial-scale=1">
<title>fltdck</title><link rel="icon" href="/icons/favicon.svg"><style>body{font:15px system-ui;background:#111;color:#ddd;display:grid;
place-items:center;height:100vh;margin:0}form{display:flex;gap:8px}input,button{font:inherit;
padding:8px 10px;border-radius:6px;border:1px solid #444;background:#1c1c1c;color:inherit}</style>
<form method=get><input name=token type=password placeholder="Access token" autofocus>
<button>Open</button></form>"""


class InsecureBind(SystemExit):
    pass


def check_bind(cfg: Config) -> None:
    """Listening beyond this machine without a token would expose repo data and actions to the network."""
    if cfg.host not in ("127.0.0.1", "::1", "localhost") and not cfg.token:
        raise InsecureBind(
            f"Refusing to listen on {cfg.host} without a token: anyone on the network could see your repos and "
            "Claude sessions. Set server.token in the config (or FLTDCK_TOKEN), or use host 127.0.0.1.")


class PortInUse(SystemExit):
    pass


def check_port_free(port: int) -> None:
    """Refuse to start if another program already answers on this port on this machine.

    Binding 0.0.0.0 can succeed even when something else (e.g. a Docker container) holds 127.0.0.1:<port>;
    local clients would then reach that other program instead of fltdck."""
    import socket as _socket
    try:
        with _socket.create_connection(("127.0.0.1", port), timeout=1):
            pass
    except OSError:
        return
    raise PortInUse(f"Port {port} is already used by another program on this machine. Stop it, or set "
                    f"server.port to a free port in the config (fltdck config path).")


def run(cfg: Config, log_file: str | None = None) -> None:
    check_bind(cfg)
    check_port_free(cfg.port)
    import uvicorn
    log_config = None
    if log_file:  # pythonw on Windows has no console: send everything to a file
        Path(log_file).parent.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(log_file, "a", encoding="utf-8", buffering=1)
        log_config = {"version": 1, "disable_existing_loggers": False,
                      "formatters": {"f": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
                      "handlers": {"file": {"class": "logging.FileHandler", "filename": log_file,
                                            "encoding": "utf-8", "formatter": "f"}},
                      "loggers": {"uvicorn": {"handlers": ["file"], "level": "INFO"},
                                  "uvicorn.access": {"handlers": ["file"], "level": "INFO", "propagate": False}}}
    uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_level="info",
                **({"log_config": log_config} if log_config else {}))
