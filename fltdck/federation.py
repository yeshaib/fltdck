"""Multiple machines: each runs its own fltdck; secondaries report their repos to a primary.

Only repo state is shared (per the design): which repos are cloned where, branch, uncommitted /
unpushed counts, ahead/behind, last commit time. No commit messages, file contents, Claude data or
alerts. The primary is view-only for other machines' repos.

Secondaries push (the primary never connects to them), so a secondary needs no inbound ports.
Each secondary has its own key, issued on the primary (`fltdck federation add-machine NAME`).
Over different networks, use Tailscale: the traffic is then encrypted end to end.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
import socket
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

MAX_REPORT_BYTES = 5 * 1024 * 1024
CLONE_FIELDS = ("path", "branch", "detached", "head", "dirty", "modified", "untracked", "conflicts", "ahead",
                "behind", "upstream", "upstream_gone", "last_commit_date", "worktree")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "machine"


def machine_name(cfg_name: str | None = None) -> str:
    from .osplatform import local_hostname
    return cfg_name or local_hostname()


# --- secondary side

def build_report(snap: dict, machine: str, version: str) -> dict:
    repos = []
    for r in snap.get("rows", []):
        if not r.get("clones"):
            continue
        g = r.get("github") or {}
        repos.append({
            "key": r["key"], "name": r["name"], "owner": r.get("owner"), "bucket": r["bucket"],
            "name_with_owner": g.get("nameWithOwner"),
            "clones": [{k: c.get(k) for k in CLONE_FIELDS} for c in r["clones"]],
        })
    return {"machine": machine, "platform": sys.platform, "version": version, "generated_at": snap.get("generated_at"),
            "sent_at": now_iso(), "repos": repos}


class Reporter:
    """Pushes this machine's report to the primary after each scan and on a timer."""

    def __init__(self, primary_url: str, key: str, machine: str, version: str, post=None):
        self.url = primary_url.rstrip("/") + "/api/federation/report"
        self.key = key
        self.machine = machine
        self.version = version
        self._post = post or self._http_post
        self.status = {"primary": primary_url, "last_attempt": None, "last_ok": None, "error": None}
        self.lock = threading.Lock()

    def _http_post(self, url: str, body: bytes, headers: dict) -> int:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def push(self, snap: dict | None) -> bool:
        if not snap:
            return False
        body = json.dumps(build_report(snap, self.machine, self.version)).encode()
        headers = {"Content-Type": "application/json", "X-Fltdck-Key": self.key, "X-Fltdck-Machine": self.machine}
        with self.lock:
            self.status["last_attempt"] = now_iso()
            try:
                code = self._post(self.url, body, headers)
            except (OSError, urllib.error.URLError) as e:
                self.status["error"] = f"Can't reach the primary: {getattr(e, 'reason', e)}"
                return False
            if code == 200:
                self.status.update(last_ok=now_iso(), error=None)
                return True
            self.status["error"] = {401: "The primary rejected this machine's key.",
                                    413: "Report too large."}.get(code, f"Primary answered HTTP {code}")
            return False


# --- primary side

class Registry:
    """Machines allowed to report, and their latest reports. Stored under .cache/federation/."""

    def __init__(self, folder: Path, self_name: str, stale_after_minutes: float = 30):
        self.folder = folder
        self.self_name = self_name
        self.stale_after = stale_after_minutes * 60
        self.lock = threading.Lock()
        self.peers: dict[str, dict] = self._read(folder / "peers.json").get("peers", {})

    def _read(self, p: Path) -> dict:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, p: Path, data: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        try:
            tmp.chmod(0o600)  # holds machine keys
        except OSError:
            pass
        tmp.replace(p)

    def add_machine(self, name: str) -> str:
        name = name.strip()
        if not name or len(name) > 60:
            raise ValueError("Give the machine a short name")
        if slug(name) == slug(self.self_name):
            raise ValueError("That's this machine's own name")
        key = secrets.token_urlsafe(32)
        with self.lock:
            self.peers[name] = {"key": key, "added_at": now_iso()}
            self._write(self.folder / "peers.json", {"peers": self.peers})
        return key

    def remove_machine(self, name: str) -> None:
        with self.lock:
            if self.peers.pop(name, None) is None:
                raise KeyError(name)
            self._write(self.folder / "peers.json", {"peers": self.peers})
            (self.folder / f"{slug(name)}.json").unlink(missing_ok=True)

    def accept(self, machine: str | None, key: str | None, body: bytes) -> None:
        """Verify and store a report. Raises PermissionError / ValueError."""
        if (machine or "") not in self.peers:  # added from the CLI while the server runs
            self.peers = self._read(self.folder / "peers.json").get("peers", {})
        peer = self.peers.get(machine or "")
        if not peer or not key or not hmac.compare_digest(peer["key"].encode(), key.encode()):
            raise PermissionError("unknown machine or wrong key")
        if len(body) > MAX_REPORT_BYTES:
            raise OverflowError("report too large")
        report = json.loads(body)
        if not isinstance(report, dict) or not isinstance(report.get("repos"), list):
            raise ValueError("malformed report")
        report["machine"] = machine  # trust the authenticated name, not the body
        report["received_at"] = now_iso()
        with self.lock:
            self._write(self.folder / f"{slug(machine)}.json", report)

    def reports(self) -> dict[str, dict]:
        out = {}
        for name in self.peers:
            r = self._read(self.folder / f"{slug(name)}.json")
            if r:
                out[name] = r
        return out

    def machines(self) -> list[dict]:
        reps = self.reports()
        out = []
        now = datetime.now(timezone.utc)
        for name, peer in self.peers.items():
            r = reps.get(name)
            seen = r.get("received_at") if r else None
            age = (now - datetime.fromisoformat(seen)).total_seconds() if seen else None
            clones = [c for repo in (r or {}).get("repos", []) for c in repo["clones"]]
            out.append({"name": name, "added_at": peer.get("added_at"), "last_seen": seen,
                        "stale": age is None or age > self.stale_after, "platform": (r or {}).get("platform"),
                        "version": (r or {}).get("version"), "repos": len((r or {}).get("repos", [])),
                        "dirty": sum(1 for c in clones if c.get("dirty")),
                        "unpushed": sum(1 for c in clones if (c.get("ahead") or 0) > 0)})
        return sorted(out, key=lambda m: m["name"].lower())

    def merge_into(self, rows: list[dict]) -> list[dict]:
        """Copies of rows with an `elsewhere` list: this repo's clones on other machines.

        Repos that exist only on another machine are not added as rows (clients decode buckets
        strictly); they're listed in that machine's detail (`machine_detail`)."""
        reps = self.reports()
        stale = {m["name"]: m["stale"] for m in self.machines()}
        by_key = {r["key"]: {**r, "elsewhere": []} for r in rows}
        for name, rep in reps.items():
            for repo in rep.get("repos", []):
                target = by_key.get(repo["key"])
                if target is None and repo.get("name_with_owner"):
                    target = by_key.get(repo["name_with_owner"].lower())
                if target is not None:
                    target["elsewhere"].extend(
                        {**c, "machine": name, "stale": stale.get(name, True), "seen_at": rep.get("received_at")}
                        for c in repo["clones"])
        return list(by_key.values())

    def machine_detail(self, name: str) -> dict | None:
        if name not in self.peers:
            return None
        info = next(m for m in self.machines() if m["name"] == name)
        rep = self.reports().get(name) or {}
        return {**info, "repos": rep.get("repos", []), "generated_at": rep.get("generated_at")}


def tailscale_name() -> str | None:
    """This machine's Tailscale MagicDNS name, if Tailscale is installed and connected."""
    import shutil
    import subprocess
    candidates = [shutil.which("tailscale"), "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                  r"C:\Program Files\Tailscale\tailscale.exe"]
    for exe in filter(None, candidates):
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                                 errors="replace", timeout=5)
            name = (json.loads(out.stdout).get("Self") or {}).get("DNSName", "").rstrip(".")
            if name:
                return name
        except (OSError, ValueError, subprocess.SubprocessError):
            continue
    return None


def secondary_snippet(machine: str, key: str, port: int) -> dict:
    ts = tailscale_name()
    from .osplatform import local_hostname
    host = ts or f"{local_hostname()}.local"
    yaml = (f"federation:\n  machine: \"{machine}\"\n  primary: http://{host}:{port}\n  key: {key}\n"
            f"  push_every_minutes: 5\n")
    note = None if ts else ("Tailscale isn't set up on this machine, so this uses its local network name, which only "
                            "works when both machines are on the same network. Install Tailscale on both and "
                            "use this machine's Tailscale name (e.g. studio.tailnet-name.ts.net) instead.")
    return {"yaml": yaml, "primary_url": f"http://{host}:{port}", "note": note}
