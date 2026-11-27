"""Fictional demo data ("acme" repos) built with the real internals, so it always matches the live
format. Used for `fltdck demo` (try the UI or take screenshots without touching your repos) and for
the Mac app's decoding-test fixtures."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone

from . import activity
from .join import build_rows, summarize

OWNER = "acme"


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def github_repos(now: datetime) -> list[dict]:
    spec = [  # name, private, archived, fork, pushed days ago, description
        ("api", True, False, False, 0.2, "Public REST API and background workers"),
        ("web", True, False, False, 1, "Customer web app"),
        ("mobile", True, False, False, 3, "iOS and Android app"),
        ("infra", True, False, False, 9, "Terraform and deploy scripts"),
        ("design-system", False, False, False, 12, "Shared UI components"),
        ("docs", False, False, False, 30, "Product documentation"),
        ("ml-experiments", True, False, False, 5, "Model training notebooks"),
        ("legacy-portal", True, True, False, 400, "Old customer portal (archived)"),
        ("fastapi", False, False, True, 200, "Fork of tiangolo/fastapi"),
    ]
    out = []
    for name, private, archived, fork, days, desc in spec:
        pushed = now - timedelta(days=days)
        out.append({"nameWithOwner": f"{OWNER}/{name}", "url": f"https://github.com/{OWNER}/{name}",
                    "sshUrl": f"git@github.com:{OWNER}/{name}.git", "description": desc, "isPrivate": private,
                    "isArchived": archived, "isFork": fork, "updatedAt": _iso(pushed), "pushedAt": _iso(pushed),
                    "defaultBranch": "main"})
    return out


def local_repos(home: str, now: datetime) -> list[dict]:
    def clone(name, *, remote=True, branch="main", dirty=0, untracked=0, ahead=0, behind=0, days=1.0, msg="Update",
              detached=False, upstream=True):
        path = f"{home}/code/{name}"
        remotes = {"origin": f"git@github.com:{OWNER}/{name}.git"} if remote else {}
        return {"path": path, "name": name, "worktree": False, "error": None,
                "branch": None if detached else branch, "detached": detached, "head": "3f9c2e1a7b",
                "upstream": f"origin/{branch}" if remote and upstream else None,
                "ahead": ahead if remote and upstream else None, "behind": behind if remote and upstream else None,
                "upstream_gone": False, "modified": dirty, "untracked": untracked, "conflicts": 0,
                "remotes": remotes, "origin_url": remotes.get("origin"),
                "github_keys": [f"{OWNER}/{name}"] if remote else [],
                "last_commit_date": _iso(now - timedelta(days=days)), "last_commit_msg": msg,
                "dirty": dirty + untracked}
    return [
        clone("api", dirty=3, untracked=1, days=0.1, msg="Add rate limiting to /v2/orders"),
        clone("web", ahead=2, days=0.5, msg="Checkout: show saved cards"),
        clone("mobile", behind=4, days=6, msg="Bump build number"),
        clone("infra", branch="feature/k8s-migration", days=9, msg="Move workers to k8s"),
        clone("design-system", days=12, msg="Button: focus ring"),
        clone("prototype", remote=False, untracked=14, days=20, msg="Spike: offline sync"),
    ]


def github_commits(now: datetime, rng: random.Random) -> dict[str, list[tuple[str, str]]]:
    weights = {"api": 5, "web": 3, "mobile": 2, "infra": 1, "ml-experiments": 1, "design-system": 1}
    out: dict[str, list[tuple[str, str]]] = {}
    for name, w in weights.items():
        commits = []
        for d in range(activity.DAYS):
            if d % 7 in (5, 6) and rng.random() < 0.7:  # quieter weekends
                continue
            for _ in range(rng.randint(0, w)):
                ts = now - timedelta(days=d, hours=rng.randint(0, 9))
                commits.append((f"{rng.getrandbits(160):040x}", _iso(ts)))
        out[f"{OWNER}/{name}"] = commits
    return out


def snapshot(home: str = "/Users/alex", seed: int = 7) -> dict:
    """A complete snapshot in the same shape `collect.build_snapshot` produces."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rng = random.Random(seed)
    gh, loc = github_repos(now), local_repos(home, now)
    rows = build_rows(gh, loc)
    commits = github_commits(now, rng)
    act = activity.build(rows, commits, {})
    act["error"] = None
    return {
        "generated_at": _iso(now - timedelta(minutes=2)), "summary": summarize(rows), "rows": rows,
        "github_repos": gh, "github_meta": {"login": "alex", "orgs": [OWNER], "warnings": [], "fetched_at": _iso(now)},
        "github_error": None, "local_repos": loc,
        "scan_roots": [{"path": f"{home}/code", "exists": True}], "clone_root": f"{home}/code", "home": home,
        "timings": {"local_s": 0.4, "total_s": 3.1}, "activity": act, "github_commits": commits,
    }


def run(port: int = 8799) -> None:
    """Serve the dashboard on demo data only: no GitHub calls, no scanning, no Claude data."""
    import json
    import tempfile
    from pathlib import Path

    from .config import Config
    from .server import run as serve

    tmp = Path(tempfile.mkdtemp(prefix="fltdck-demo-"))
    (tmp / "snapshot.json").write_text(json.dumps(snapshot()), encoding="utf-8")
    install_fake_docker()
    install_fake_disk()
    install_fake_storage()
    cfg = Config(scan_roots=[tmp], cache_path=tmp / "snapshot.json", host="127.0.0.1", port=port,
                 claude_enabled=False, integrations={"scan_every_minutes": 0, "digest_time": None},
                 federation={"machine": "Studio Mac"})  # fictional: never show the real hostname
    print(f"fltdck demo on http://127.0.0.1:{port} (fictional data in {tmp})")
    serve(cfg)


def docker_containers(home: str = "/Users/alex", now: datetime | None = None) -> list[dict]:
    """Fictional `docker inspect` output for the Docker tab."""
    now = now or datetime.now(timezone.utc)

    def c(i, name, image, *, project=None, service=None, workdir=None, ports=(), status="running", health=None,
          health_out="", exit_code=0, up_days=2.0, restarts=0, cmd=("serve",)):
        labels = {}
        if project:
            labels = {"com.docker.compose.project": project, "com.docker.compose.service": service or name,
                      "com.docker.compose.project.working_dir": workdir,
                      "com.docker.compose.project.config_files": f"{workdir}/compose.yaml"}
        binds: dict = {}
        for spec in ports:
            ip, pub, priv = spec
            binds.setdefault(f"{priv}/tcp", []).append({"HostIp": ip, "HostPort": str(pub)})
            if ip == "0.0.0.0":
                binds[f"{priv}/tcp"].append({"HostIp": "::", "HostPort": str(pub)})
        started = now - timedelta(days=up_days)
        st = {"Status": status, "ExitCode": exit_code, "OOMKilled": False, "Error": "",
              "StartedAt": _iso(started), "FinishedAt": _iso(now - timedelta(hours=5)) if status == "exited" else "0001-01-01T00:00:00Z"}
        if health:
            st["Health"] = {"Status": health, "Log": [{"Output": health_out}]}
        return {"Id": f"{i:02x}" * 32, "Name": "/" + name, "Created": _iso(started), "State": st, "RestartCount": restarts,
                "Config": {"Image": image, "Labels": labels, "Cmd": list(cmd), "Entrypoint": None},
                "HostConfig": {"RestartPolicy": {"Name": "unless-stopped" if project else "no"}},
                "NetworkSettings": {"Ports": binds, "Networks": {f"{project or 'bridge'}_default": {}}}, "Mounts": [],
                "Platform": "linux"}

    api, web, mon = f"{home}/code/api", f"{home}/code/web", f"{home}/code/infra/monitoring"
    return [
        c(1, "api-app-1", "acme/api:dev", project="api", service="app", workdir=api, ports=[("0.0.0.0", 8000, 8000)],
          health="healthy", cmd=("uvicorn", "app:main", "--reload")),
        c(2, "api-worker-1", "acme/api:dev", project="api", service="worker", workdir=api, health="unhealthy",
          health_out="worker heartbeat is 94s old (limit 60s)", cmd=("celery", "worker")),
        c(3, "api-postgres-1", "postgres:17-alpine", project="api", service="postgres", workdir=api,
          ports=[("127.0.0.1", 5432, 5432)], health="healthy", cmd=("postgres",)),
        c(4, "api-redis-1", "redis:7-alpine", project="api", service="redis", workdir=api,
          ports=[("127.0.0.1", 6379, 6379)], cmd=("redis-server",)),
        c(5, "web-app-1", "node:22-alpine", project="web", service="app", workdir=web, ports=[("0.0.0.0", 3000, 3000)],
          health="healthy", up_days=0.3, cmd=("npm", "run", "dev")),
        c(6, "web-storybook-1", "node:22-alpine", project="web", service="storybook", workdir=web,
          ports=[("0.0.0.0", 6006, 6006)], status="exited", exit_code=0, cmd=("npm", "run", "storybook")),
        c(7, "monitoring-grafana-1", "grafana/grafana:12.1.0", project="monitoring", service="grafana", workdir=mon,
          ports=[("0.0.0.0", 3001, 3000)], health="healthy", up_days=9),
        c(8, "monitoring-prometheus-1", "prom/prometheus:v3.5.0", project="monitoring", service="prometheus",
          workdir=mon, ports=[("127.0.0.1", 9090, 9090)], up_days=9),
        c(9, "n8n", "n8nio/n8n:1.110.1", ports=[("0.0.0.0", 5678, 5678)], health="healthy", up_days=14),
        c(10, "ollama", "ollama/ollama:0.12.3", ports=[("127.0.0.1", 11434, 11434)], up_days=14),
        c(11, "pdf-render-test", "acme/pdf-render:local", status="exited", exit_code=1, cmd=("python", "render.py")),
    ]


def install_fake_docker(home: str = "/Users/alex") -> None:
    """Make fltdck.docker answer from docker_containers() instead of the real Docker engine."""
    from . import docker as dk
    data = docker_containers(home)
    rng = random.Random(3)
    stats = "\n".join(json.dumps({"ID": d["Id"][:12], "CPUPerc": f"{rng.uniform(0, 14):.2f}%",
                                  "MemUsage": f"{rng.randint(40, 900)}MiB / 15.6GiB", "MemPerc": f"{rng.uniform(0.3, 6):.2f}%"})
                      for d in data if d["State"]["Status"] == "running")

    def run(cli, args, timeout=15, both=False):
        if args[0] == "ps":
            return "\n".join(d["Id"] for d in data)
        if args[0] == "inspect":
            return json.dumps([d for d in data if d["Id"] in args[1:]])
        if args[0] == "stats":
            return stats
        if args[0] == "version":
            return "28.5.1\n"
        if args[:2] == ["system", "df"]:
            return "\n".join(json.dumps(x) for x in [
                {"Type": "Images", "Size": "9.84GB", "TotalCount": "18", "Reclaimable": "2.1GB (21%)"},
                {"Type": "Containers", "Size": "3.1MB", "TotalCount": "11", "Reclaimable": "0B"},
                {"Type": "Local Volumes", "Size": "1.62GB", "TotalCount": "6", "Reclaimable": "120MB (7%)"},
                {"Type": "Build Cache", "Size": "4.3GB", "TotalCount": "64", "Reclaimable": "4.3GB"}])
        if args[0] == "logs":
            return "(demo mode: no logs)\n"
        raise dk.DockerError("error", "Demo mode: containers can't be changed.")

    orig_init = dk.Docker.__init__

    def init(self, *a, **kw):  # an hour of believable history so the sparklines aren't empty
        orig_init(self, *a, **kw)
        import math
        import time as _t
        now = int(_t.time())
        t = dk.totals(dk.parse_stats(stats))
        self.history = [{"t": now - (119 - i) * 30,
                         "cpu": round(t["cpu"] * (0.85 + 0.12 * math.sin(i / 9)) + rng.uniform(-2, 2), 1),
                         "mem": int(t["mem"] * (0.93 + 0.05 * math.sin(i / 14) + rng.uniform(-.01, .01)))} for i in range(120)]

    dk.Docker.__init__ = init
    dk._run = run
    dk.find_cli = lambda override=None: "docker"
    dk._lan_host = "studio-mac.local"


def install_fake_disk() -> None:
    """Make Disk & Cleanup show fictional areas instead of scanning this computer."""
    from . import diskclean as dc
    G = dc.GB
    it = dc._item
    areas = {
        "docker": {"id": "docker", "title": "Docker", "available": True, "message": None, "footprint": int(31 * G), "items": [
            it("docker:build-cache", "Build cache", int(14.2 * G), ["clean"], "Layers saved from image builds.", bulk=True,
               reclaim=int(12.9 * G)),
            it("docker:images", "4 unused images", int(2.4 * G), ["clean"], "Images no container uses.", bulk=True),
            it("docker:container:6f1c2a9d8e01", "pdf-render-test", 0, ["delete"], "Stopped container · acme/pdf-render:local"),
            it("docker:volume:api_pgdata_old", "api_pgdata_old", int(0.6 * G), ["delete"],
               "Volume no container uses. Deleting it is permanent.", meta={"name": "api_pgdata_old"})]},
        "xcode": {"id": "xcode", "title": "iOS simulators & Xcode", "available": True, "message": None, "footprint": int(19 * G), "items": [
            it("sim:unavailable", "5 simulators for removed iOS versions", int(1.1 * G), ["clean"],
               "Their iOS runtime is no longer installed.", bulk=True),
            it("xcode:derived_data", "Xcode DerivedData", int(6.3 * G), ["clean"], "Build products and indexes.", bulk=True),
            it("sim:device:5A1B0C9E-0000-4000-8000-000000000001", "iPhone 17 Pro (iOS 27.0)", int(7.8 * G), ["erase", "delete"],
               "Simulator · last used 2026-11-20.", blocked="Running: shut it down first"),
            it("sim:device:5A1B0C9E-0000-4000-8000-000000000002", "iPad Air (iOS 26.2)", int(3.4 * G), ["erase", "delete"],
               "Simulator · last used 2026-08-02.")]},
        "android": {"id": "android", "title": "Android emulators & Gradle", "available": True, "message": None, "footprint": int(14 * G), "items": [
            it("gradle:caches", "Gradle caches", int(8.1 * G), ["clean"], "Downloaded dependencies and build outputs.", bulk=True),
            it("android:avd:pixel_9_api36", "pixel_9_api36", int(6.2 * G), ["wipe", "delete"], "Emulator · last used 2026-11-24.",
               meta={"wipe_frees": int(4.9 * G)}),
            it("android:avd:old_api30", "old_api30", int(1.4 * G), ["wipe", "delete"], "Emulator · last used 2026-03-11.",
               meta={"wipe_frees": int(0.9 * G)})]},
        "caches": {"id": "caches", "title": "Package caches", "available": True, "message": None, "footprint": None, "items": [
            it("cache:uv", "uv cache", int(1.9 * G), ["clean"], "Python packages uv downloaded.", bulk=True),
            it("cache:npm", "npm cache", int(0.8 * G), ["clean"], "JavaScript packages npm downloaded.", bulk=True)]},
    }
    dc.DiskCleanup.scan_area = lambda self, area: json.loads(json.dumps(areas[area]))
    dc.DiskCleanup.disk = lambda self: {"total": int(994 * G), "used": int(871 * G), "free": int(123 * G)}
    dc.DiskCleanup._do = lambda self, area, item, action: self.running.pop(item["key"], None)   # demo: nothing happens


def install_fake_storage() -> None:
    """Make Storage show a fictional home folder instead of scanning this computer."""
    from . import storage as st
    G, M = st.GB, st.MB
    root = "/Users/demo"
    tree = {root: [("Library", 61 * G, "dir"), ("Development", 48 * G, "dir"), (".cache", 7.4 * G, "dir"),
                   (".ollama", 5.1 * G, "dir"), ("VMs", 22 * G, "dir"), ("Desktop", 0, "ask"), ("Documents", 0, "ask"),
                   ("Downloads", 0, "ask"), ("notes-export.zip", 1.3 * G, "file")],
            f"{root}/Development": [("storefront", 18.2 * G, "dir"), ("mobile-app", 12.6 * G, "dir"),
                                    ("api", 9.9 * G, "dir"), ("design-system", 4.1 * G, "dir"),
                                    ("prototype-2025", 3.2 * G, "dir")],
            f"{root}/VMs": [("Windows 11.utm", 21.4 * G, "dir"), ("readme.txt", 0.6 * M, "file")]}

    def item(key, path, label, size, detail, **k):
        return st._item(key, st.Path(path), label, int(size), detail, **k)

    finders = {
        "junk": {"id": "junk", "title": st.TITLES["junk"], "message": None, "items": [
            item(f"junk:{root}/Development/prototype-2025/node_modules", f"{root}/Development/prototype-2025/node_modules",
                 "prototype-2025/node_modules", 1.9 * G, "Ignored by git · repo untouched for 212 days · comes back with npm install", bulk=True),
            item(f"junk:{root}/Development/api/.venv", f"{root}/Development/api/.venv", "api/.venv", 0.7 * G,
                 "Ignored by git · repo untouched for 41 days · comes back with uv sync / pip install", bulk=True)]},
        "big": {"id": "big", "title": st.TITLES["big"], "message": None, "items": [
            item(f"big:{root}/VMs/Windows 11.utm", f"{root}/VMs/Windows 11.utm", "Windows 11.utm", 21.4 * G, "~/VMs",
                 actions=["trash", "reveal"]),
            item(f"big:{root}/.ollama/models/blobs/sha256-1", f"{root}/.ollama/models/blobs/sha256-1", "Ollama model data", 4.7 * G,
                 "~/.ollama/models", actions=["trash", "reveal"],
                 blocked="Part of an Ollama model: run `ollama list`, then `ollama rm <model>`."),
            item(f"big:{root}/notes-export.zip", f"{root}/notes-export.zip", "notes-export.zip", 1.3 * G, "~",
                 actions=["trash", "reveal"])]},
        "downloads": {"id": "downloads", "title": st.TITLES["downloads"], "items": [], "ask": "Downloads",
                      "message": "macOS asks before fltdck can look in Downloads. Click Measure, then Allow."},
        "trash": {"id": "trash", "title": st.TITLES["trash"], "message": None, "items": [
            item("trash:empty", f"{root}/.Trash", "38 items in the Trash", 3.6 * G, "Emptying the Trash deletes them for good.",
                 actions=["empty"])]},
        "backups": {"id": "backups", "title": st.TITLES["backups"], "message": None, "items": [
            item(f"backup:{root}/Library/Application Support/MobileSync/Backup/0001", f"{root}/Library/Application Support/MobileSync/Backup/0001",
                 "Sam's iPhone", 11.8 * G, "iPhone 15 · backed up 402 days ago · older backup")]},
    }

    def scan(self):
        self.root = st.Path(root)
        self.sizes = {root: int(sum(n for _, n, _ in tree[root]))}
        for parent, kids in tree.items():
            for name, n, _kind in kids:
                self.sizes[f"{parent}/{name}"] = int(n)
        self.finders = json.loads(json.dumps(finders))
        self.scanned_at = st._now()
        self.slow = []

    def browse(self, path):
        p = path or root
        if p not in tree:
            raise st.StorageError("Demo: only a few folders have contents.")
        crumbs, q = [], st.Path(p)
        while True:
            crumbs.insert(0, {"name": "Home" if str(q) == root else q.name, "path": str(q)})
            if str(q) == root:
                break
            q = q.parent
        entries = [{"name": n, "path": f"{p}/{n}", "kind": "dir" if k != "file" else "file", "size": int(sz),
                    "modified": None, "measured": True, "package": n.endswith(".utm"),
                    "private": "ask" if k == "ask" else None,
                    "blocked": st.trash_block(st.Path(f"{p}/{n}"), st.Path(root)) if k != "dir" or p != root
                    else "A main folder of your home folder: open it and pick what's inside."}
                   for n, sz, k in tree[p]]
        return {"path": p, "size": self.sizes.get(p, 0), "crumbs": crumbs, "entries": entries, "hidden": 0,
                "small": {"count": 4, "size": 120_000}, "scanned_at": self.scanned_at, "scanning": False}

    st.Storage.scan = scan
    st.Storage.start = lambda self, mode="auto", folder=None: (scan(self), True)[1]
    st.Storage.stale = lambda self, age=300: self.scanned_at is None
    st.Storage.browse = browse
    st.Storage.act = lambda self, key, action: {"started": True, "key": key, "action": action}   # demo: nothing happens
    st.Storage.private_skip = lambda self: set()
    _orig = st.Storage.overview

    def overview(self):
        if self.scanned_at is None:
            self.scan()
        o = _orig(self)
        o["private"] = [{"name": n, "path": f"{root}/{n}", "key": f"private:{n}"} for n in ("Desktop", "Documents", "Downloads")]
        return o

    st.Storage.overview = overview
    st.Storage.disk = lambda self: {"total": int(994 * G), "used": int(871 * G), "free": int(123 * G)}
