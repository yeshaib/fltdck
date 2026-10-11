"""Docker containers on this machine: state, health, published ports (as links), Compose project and the repo
it came from, CPU/memory. Uses the `docker` CLI, so it works with Docker Desktop, OrbStack, Colima and Linux
dockerd alike.

Environment variables and labels other than Compose's are never returned: they often hold secrets.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import osplatform as platform

ACTIONS = ("start", "stop", "restart", "pause", "unpause")
ID_RE = re.compile(r"^[0-9a-f]{12,64}$")

# Container ports that are almost never a web page; they're listed as ports but not as links.
NON_HTTP_PORTS = {21, 22, 25, 53, 110, 143, 465, 587, 993, 995, 1433, 1521, 1883, 2181, 3306, 4222, 5432, 5672,
                  6379, 6380, 6543, 8883, 9000, 9042, 9092, 9093, 11211, 26257, 27017, 27018, 28015}
HTTPS_PORTS = {443, 8443, 9443}
# Exit codes from a normal stop (SIGINT/SIGKILL/SIGTERM) or a clean exit: not a crash.
CLEAN_EXITS = {0, 130, 137, 143}
# Labels that point at the folder an app was started from.
WORKDIR_LABELS = ("com.docker.compose.project.working_dir", "com.supabase.cli.workdir", "dev.fltdck.workdir")


class DockerError(Exception):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status  # not_installed | not_running | error


def find_cli(override: str | None = None) -> str | None:
    if override:
        p = os.path.expanduser(override)
        return p if os.access(p, os.X_OK) else shutil.which(override, path=platform.tool_env()["PATH"])
    found = shutil.which("docker", path=platform.tool_env()["PATH"])
    return found or next((p for p in platform.docker_candidates() if os.access(p, os.X_OK)), None)


def _env(cli: str) -> dict:
    env = platform.tool_env()
    # Docker Desktop's credential helpers live next to the CLI; launchd's PATH doesn't include them.
    env["PATH"] = os.pathsep.join([str(Path(cli).parent), env["PATH"]])
    return env


def _run(cli: str, args: list[str], timeout: float = 15, both: bool = False) -> str:
    try:
        r = subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=_env(cli), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise DockerError("error", f"docker {args[0]} timed out") from None
    except OSError as e:
        raise DockerError("not_installed", str(e)) from None
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip()
        low = err.lower()
        if "cannot connect to the docker daemon" in low or "error during connect" in low \
                or "is the docker daemon running" in low or "docker_engine" in low:
            raise DockerError("not_running", "Docker isn't running. Start Docker Desktop (or your Docker engine).")
        raise DockerError("error", err.splitlines()[-1] if err else f"docker {args[0]} failed")
    return r.stdout + r.stderr if both else r.stdout


# --- parsing (pure; unit-tested)

def _short(cid: str) -> str:
    return cid[:12]


def ports_of(inspect: dict) -> list[dict]:
    """Published ports, one entry per (host port, protocol); IPv4 and IPv6 bindings are merged."""
    out: dict[tuple, dict] = {}
    for key, binds in ((inspect.get("NetworkSettings") or {}).get("Ports") or {}).items():
        private, _, proto = key.partition("/")
        for b in binds or []:
            ip, hp = b.get("HostIp") or "", b.get("HostPort")
            if not hp:
                continue
            scope = "local" if ip in ("127.0.0.1", "::1", "localhost") else "all" if ip in ("", "0.0.0.0", "::") else "ip"
            k = (int(hp), proto or "tcp")
            prev = out.get(k)
            # "all" beats "local" if the same port is bound both ways
            if prev and not (prev["scope"] == "local" and scope != "local"):
                continue
            out[k] = {"private": int(private), "public": int(hp), "proto": proto or "tcp", "scope": scope,
                      "ip": ip if scope == "ip" else None}
    return sorted(out.values(), key=lambda p: (p["public"], p["proto"]))


def links_of(ports: list[dict], labels: dict) -> list[dict]:
    """Ports that probably serve a web page, as URLs on this machine. A `fltdck.url` label overrides them."""
    if labels.get("fltdck.url"):
        return [{"url": labels["fltdck.url"], "port": None, "scope": "custom", "label": labels.get("fltdck.url.label")}]
    links = []
    for p in ports:
        if p["proto"] != "tcp" or p["private"] in NON_HTTP_PORTS or p["public"] in NON_HTTP_PORTS:
            continue
        scheme = "https" if p["private"] in HTTPS_PORTS else "http"
        host = p["ip"] if p["scope"] == "ip" else "localhost"
        if ":" in host:
            host = f"[{host}]"
        links.append({"url": f"{scheme}://{host}:{p['public']}", "scheme": scheme, "port": p["public"],
                      "scope": p["scope"], "label": None})
    return links


def _ts(v: str | None) -> str | None:
    return None if not v or v.startswith("0001-") else v


def parse_container(d: dict) -> dict:
    cfg, st, hc = d.get("Config") or {}, d.get("State") or {}, d.get("HostConfig") or {}
    labels = cfg.get("Labels") or {}
    health = (st.get("Health") or {}).get("Status")
    last_check = ((st.get("Health") or {}).get("Log") or [{}])[-1] if health else {}
    ports = ports_of(d)
    workdir = next((labels[k] for k in WORKDIR_LABELS if labels.get(k)), None)
    status = st.get("Status") or "unknown"
    return {
        "id": _short(d.get("Id", "")),
        "name": (d.get("Name") or "").lstrip("/"),
        "image": cfg.get("Image") or d.get("Image", ""),
        "state": status,                       # running | exited | paused | restarting | created | dead
        "health": health,                      # healthy | unhealthy | starting | None
        "health_output": (last_check.get("Output") or "").strip()[-300:] if health == "unhealthy" else None,
        "created": _ts(d.get("Created")),
        "started_at": _ts(st.get("StartedAt")),
        "finished_at": _ts(st.get("FinishedAt")),
        "exit_code": st.get("ExitCode") if status in ("exited", "dead") else None,
        "oom_killed": bool(st.get("OOMKilled")),
        "error": st.get("Error") or None,
        "restart_count": d.get("RestartCount", 0),
        "restart_policy": (hc.get("RestartPolicy") or {}).get("Name") or "no",
        "command": " ".join([*(cfg.get("Entrypoint") or []), *(cfg.get("Cmd") or [])])[:300],
        "ports": ports,
        "links": links_of(ports, labels),
        "project": labels.get("com.docker.compose.project") or labels.get("com.supabase.cli.project"),
        "service": labels.get("com.docker.compose.service"),
        "working_dir": workdir,
        "compose_files": [f for f in (labels.get("com.docker.compose.project.config_files") or "").split(",") if f],
        "mounts": [{"source": m.get("Source") or m.get("Name"), "target": m.get("Destination"), "type": m.get("Type"),
                    "rw": bool(m.get("RW"))} for m in d.get("Mounts") or []],
        "networks": sorted(((d.get("NetworkSettings") or {}).get("Networks") or {}).keys()),
        "platform": d.get("Platform"),
    }


def _pct(v: str | None) -> float | None:
    try:
        return round(float((v or "").strip().rstrip("%")), 1)
    except ValueError:
        return None


_UNITS = {"b": 1, "kb": 1e3, "kib": 1024, "mb": 1e6, "mib": 1024 ** 2, "gb": 1e9, "gib": 1024 ** 3, "tb": 1e12,
          "tib": 1024 ** 4}


def _bytes(v: str) -> int | None:
    m = re.match(r"^\s*([\d.]+)\s*([a-zA-Z]+)\s*$", v or "")
    if not m or m.group(2).lower() not in _UNITS:
        return None
    return int(float(m.group(1)) * _UNITS[m.group(2).lower()])


def parse_stats(lines: str) -> dict[str, dict]:
    """`docker stats --no-stream --format '{{json .}}'` → {short id: {cpu, mem, mem_limit, mem_pct}}."""
    out = {}
    for line in lines.splitlines():
        try:
            s = json.loads(line)
        except ValueError:
            continue
        used, _, limit = (s.get("MemUsage") or "").partition("/")
        out[_short(s.get("ID") or s.get("Container") or "")] = {
            "cpu": _pct(s.get("CPUPerc")), "mem": _bytes(used), "mem_limit": _bytes(limit),
            "mem_pct": _pct(s.get("MemPerc"))}
    return out


def parse_df(lines: str) -> dict:
    """`docker system df --format '{{json .}}'` → bytes used by images, containers, volumes and build cache."""
    keys = {"Images": "images", "Containers": "containers", "Local Volumes": "volumes", "Build Cache": "build_cache"}
    out: dict = {}
    for line in lines.splitlines():
        try:
            d = json.loads(line)
        except ValueError:
            continue
        k = keys.get(d.get("Type"))
        if k:
            out[k] = {"size": _bytes(d.get("Size") or "") or 0, "count": int(d.get("TotalCount") or 0),
                      "reclaimable": _bytes((d.get("Reclaimable") or "").split(" ")[0]) or 0}
    if out:
        out["total"] = sum(v["size"] for v in out.values())
    return out


def totals(stats: dict[str, dict]) -> dict:
    vals = list(stats.values())
    limit = max((v.get("mem_limit") or 0 for v in vals), default=0)
    return {"cpu": round(sum(v.get("cpu") or 0 for v in vals), 1), "mem": sum(v.get("mem") or 0 for v in vals),
            "mem_limit": limit or None}


def attach_repos(containers: list[dict], clones: list[tuple[str, str, str]]) -> None:
    """Link each container to the scanned repo its working folder is in. `clones` = [(path, repo key, name)]."""
    norm = sorted(((platform.normpath(p), k, n) for p, k, n in clones), key=lambda t: -len(t[0]))
    for c in containers:
        c["repo_key"] = c["repo_name"] = None
        if not c.get("working_dir"):
            continue
        wd = platform.normpath(c["working_dir"])
        for path, key, name in norm:
            if wd == path or wd.startswith(path.rstrip(os.sep) + os.sep):
                c["repo_key"], c["repo_name"] = key, name
                break


def summarize(containers: list[dict]) -> dict:
    return {"total": len(containers),
            "running": sum(c["state"] == "running" for c in containers),
            "stopped": sum(c["state"] in ("exited", "created", "dead") for c in containers),
            "unhealthy": sum(c["health"] == "unhealthy" for c in containers),
            "crashed": sum(is_crashed(c) for c in containers),
            "projects": len({c["project"] for c in containers if c["project"]})}


def is_crashed(c: dict) -> bool:
    return (c["state"] in ("exited", "dead") and (c.get("exit_code") not in CLEAN_EXITS or c.get("oom_killed"))) \
        or c["state"] == "restarting"


def group_projects(containers: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for c in containers:
        groups.setdefault(c["project"] or "", []).append(c)
    out = []
    for name, cs in groups.items():
        first = next((c for c in cs if c.get("working_dir")), cs[0])
        out.append({"name": name or None, "working_dir": first.get("working_dir"), "repo_key": first.get("repo_key"),
                    "repo_name": first.get("repo_name"), "containers": [c["id"] for c in cs],
                    "running": sum(c["state"] == "running" for c in cs), "total": len(cs)})
    return sorted(out, key=lambda g: (g["name"] is None, -g["running"], (g["name"] or "").lower()))


_lan_host: str | None = None


def lan_host() -> str:
    """This machine's name on the local network, for links opened on other devices."""
    global _lan_host
    if _lan_host is None:
        name = platform.local_hostname()
        _lan_host = name if platform.IS_WINDOWS or "." in name else f"{name}.local"
    return _lan_host


def with_host(url: str, host: str) -> str:
    return re.sub(r"^(\w+://)localhost(?=[:/]|$)", lambda m: m.group(1) + host, url)


WEB_SERVICES = ("web", "app", "frontend", "ui", "client", "site", "nginx", "server", "api")


def main_container(name: str, cs: list[dict]) -> dict:
    """The container people mean by "open the app": named like the project, a web-ish service, or the first with a link."""
    linked = [c for c in cs if c["links"]]
    return (next((c for c in linked if c.get("service") == name or c["name"] == name), None)
            or next((c for w in WEB_SERVICES for c in linked if c.get("service") == w), None)
            or (linked[0] if linked else cs[0]))


def app_summaries(overview: dict) -> list[dict]:
    """One line per app (Compose project, or a standalone container) for compact views like the phone page."""
    by_id = {c["id"]: c for c in overview.get("containers", [])}
    apps = []
    for p in overview.get("projects", []):
        cs = [by_id[i] for i in p["containers"] if i in by_id]
        groups = [(p["name"], cs)] if p["name"] else [(c["name"], [c]) for c in cs]
        for name, group in groups:
            if not group:
                continue
            running = sum(c["state"] == "running" for c in group)
            problem = any(is_crashed(c) or c["health"] == "unhealthy" for c in group)
            main = main_container(name, group)
            apps.append({"name": name, "running": running, "total": len(group), "problem": problem,
                         "status": ("unhealthy" if any(c["health"] == "unhealthy" for c in group) else "crashed")
                         if problem else "running" if running == len(group) else "partial" if running else "stopped",
                         "links": main["links"] or next((c["links"] for c in group if c["links"]), []),
                         "repo_key": p.get("repo_key") or main.get("repo_key")})
    order = {"unhealthy": 0, "crashed": 0, "running": 1, "partial": 2, "stopped": 3}
    return sorted(apps, key=lambda a: (order[a["status"]], a["name"].lower()))


# --- live access

class Docker:
    """Lists containers on demand and polls in the background for CPU/memory and change events."""

    def __init__(self, cli_override: str | None = None, emit=None, clones=lambda: [], stats_every: float = 30):
        self.cli_override = cli_override
        self.emit = emit or (lambda *a, **k: None)
        self.clones = clones
        self.stats_every = stats_every
        self.lock = threading.Lock()
        self.stats: dict[str, dict] = {}
        self.stats_at: float = 0
        self.prev: dict[str, dict] | None = None   # last seen state per container, for events
        self.user_stopped: dict[str, float] = {}   # id -> when fltdck stopped it (not a crash)
        self.server_version: str | None = None
        self.history: list[dict] = []           # [{t, cpu, mem}] for the last hour, for sparklines
        self.disk: dict | None = None
        self.disk_at: float = 0

    def cli(self) -> str:
        cli = find_cli(self.cli_override)
        if not cli:
            raise DockerError("not_installed", "The docker command isn't installed (or not on PATH).")
        return cli

    def containers(self) -> list[dict]:
        cli = self.cli()
        ids = _run(cli, ["ps", "-a", "-q", "--no-trunc"]).split()
        if not ids:
            return []
        data = json.loads(_run(cli, ["inspect", *ids], timeout=20) or "[]")
        out = [parse_container(d) for d in data]
        attach_repos(out, self.clones())
        with self.lock:
            stats = dict(self.stats)
        for c in out:
            c["stats"] = stats.get(c["id"]) if c["state"] == "running" else None
        return sorted(out, key=lambda c: ((c["project"] or "~").lower(), c["name"].lower()))

    def overview(self) -> dict:
        try:
            cs = self.containers()
        except DockerError as e:
            return {"available": False, "status": e.status, "message": str(e), "containers": [], "projects": [],
                    "summary": summarize([])}
        except ValueError as e:
            return {"available": False, "status": "error", "message": f"Unexpected docker output: {e}",
                    "containers": [], "projects": [], "summary": summarize([])}
        return {"available": True, "status": "ok", "message": None, "containers": cs, "projects": group_projects(cs),
                "summary": summarize(cs), "stats_at": self.stats_at or None, "engine": self.server_version,
                "lan_host": lan_host(), "totals": totals(self.stats), "history": list(self.history),
                "disk": self.disk}

    def find(self, ref: str) -> dict:
        """A container by id prefix or exact name; only ones Docker lists can be acted on."""
        ref = ref.strip()
        for c in self.containers():
            if c["name"] == ref or (ID_RE.match(ref) and c["id"].startswith(ref[:12])):
                return c
        raise KeyError(ref)

    def act(self, ref: str, action: str) -> dict:
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIONS)}")
        c = self.find(ref)
        if action == "stop":
            self.user_stopped[c["id"]] = time.time()
        _run(self.cli(), [action, c["id"]], timeout=60)
        return self.find(c["id"])

    def act_project(self, project: str, action: str) -> list[dict]:
        if action not in ("start", "stop", "restart"):
            raise ValueError("action must be start, stop or restart")
        cs = [c for c in self.containers() if c["project"] == project]
        if not cs:
            raise KeyError(project)
        if action == "stop":
            self.user_stopped.update({c["id"]: time.time() for c in cs})
        _run(self.cli(), [action, *[c["id"] for c in cs]], timeout=120)
        return [c for c in self.containers() if c["project"] == project]

    def logs(self, ref: str, tail: int = 200) -> str:
        c = self.find(ref)
        # containers write to both streams; `docker logs` replays them separately, so show stdout then stderr
        out = _run(self.cli(), ["logs", "--tail", str(max(1, min(tail, 2000))), "--timestamps", c["id"]], timeout=20,
                   both=True)
        return out[-200_000:]

    # --- background polling

    def poll(self) -> None:
        try:
            cli = self.cli()
            if self.server_version is None:
                self.server_version = _run(cli, ["version", "--format", "{{.Server.Version}}"]).strip() or None
            stats = parse_stats(_run(cli, ["stats", "--no-stream", "--format", "{{json .}}"], timeout=30))
            now = time.time()
            with self.lock:
                self.stats, self.stats_at = stats, now
                t = totals(stats)
                self.history = [*self.history, {"t": int(now), "cpu": t["cpu"], "mem": t["mem"]}][-120:]
            if now - self.disk_at > 600:  # `system df` walks every image layer; every 10 minutes is plenty
                self.disk_at = now
                try:
                    self.disk = parse_df(_run(cli, ["system", "df", "--format", "{{json .}}"], timeout=60)) or None
                except DockerError:
                    pass
            self.detect(self.containers())
        except DockerError:
            self.server_version = None
            self.prev = None  # Docker stopped: start over, so its shutdown isn't reported as crashes
        except ValueError:
            pass

    def detect(self, cs: list[dict]) -> list[dict]:
        """Emit events for containers that crashed or turned unhealthy since the last poll."""
        now = {c["id"]: c for c in cs}
        fired = []
        if self.prev is not None:
            for cid, c in now.items():
                p = self.prev.get(cid)
                if not p:
                    continue
                data = {"container_id": cid, "name": c["name"], "project": c["project"], "repo_key": c.get("repo_key"),
                        "exit_code": c.get("exit_code")}
                label = f"{c['name']}" + (f" ({c['project']})" if c["project"] and c["project"] not in c["name"] else "")
                stopped_by_us = time.time() - self.user_stopped.get(cid, 0) < 300
                if p["state"] == "running" and c["state"] in ("exited", "dead") and is_crashed(c) and not stopped_by_us:
                    why = "ran out of memory" if c["oom_killed"] else f"exit code {c['exit_code']}"
                    fired.append(self.emit("docker.crashed", f"Container stopped: {label}", f"{label} exited ({why}).",
                                           data))
                elif c["restart_count"] - p["restart_count"] >= 3:
                    fired.append(self.emit("docker.crashed", f"Container keeps restarting: {label}",
                                           f"{label} restarted {c['restart_count'] - p['restart_count']} times "
                                           "in the last few minutes.", data))
                if c["health"] == "unhealthy" and p["health"] != "unhealthy":
                    fired.append(self.emit("docker.unhealthy", f"Container unhealthy: {label}",
                                           f"{label} is failing its health check."
                                           + (f"\n{c['health_output']}" if c.get("health_output") else ""), data))
                elif c["health"] == "healthy" and p["health"] == "unhealthy":
                    fired.append(self.emit("docker.recovered", f"Container healthy again: {label}",
                                           f"{label} passes its health check again.", data))
        self.prev = {cid: {"state": c["state"], "health": c["health"], "restart_count": c["restart_count"]}
                     for cid, c in now.items()}
        return [e for e in fired if e]

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            self.poll()
            stop.wait(self.stats_every)
