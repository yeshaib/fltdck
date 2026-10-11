"""Supervised Remote Control hosts: `claude remote-control` (server mode) processes run by the service.

Per the Remote Control docs, server mode exits after ~10 minutes without a connection, and running
`claude remote-control` again in the same folder brings its sessions back (for ~4 hours). So the
supervisor's job is simple: keep the process running, restart it with backoff when it exits, and stop
retrying (and tell the user) when it needs a human, e.g. the one-time "Enable Remote Control? (y/n)".
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import osplatform as platform
from .claude_cli import cli_env

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
URL = re.compile(r"https://claude\.ai/code[^\s\"'<>)\]]*")
NEEDS_CONFIRM = re.compile(r"Enable Remote Control\?|\(y/n\)", re.I)
NEEDS_TRUST = re.compile(r"trust (this|the) (folder|directory|workspace)|workspace trust", re.I)
NEEDS_LOGIN = re.compile(r"/login|not (signed|logged) in|eligible", re.I)

BACKOFF = [5, 10, 30, 60, 120, 300]
STABLE_AFTER = 60       # a run this long counts as "was working"; resets backoff
FAST_FAIL_LIMIT = 4     # this many quick exits in a row -> blocked until the user retries
SPAWN_MODES = ("worktree", "same-dir", "session")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Host:
    def __init__(self, spec: dict):
        self.id: str = spec["id"]
        self.path: str = spec["path"]
        self.name: str = spec["name"]
        self.spawn: str = spec.get("spawn", "worktree")
        self.enabled: bool = spec.get("enabled", True)
        self.proc: subprocess.Popen | None = None
        self.status = "stopped"      # stopped | starting | running | backoff | blocked
        self.detail: str | None = None
        self.url: str | None = None
        self.started_at: str | None = None
        self.restarts = 0
        self.fast_fails = 0
        self.last_exit: int | None = None
        self.next_try: float | None = None
        self.output: deque[str] = deque(maxlen=200)
        self.ever_ran = False

    def spec(self) -> dict:
        return {"id": self.id, "path": self.path, "name": self.name, "spawn": self.spawn, "enabled": self.enabled}

    def public(self) -> dict:
        return {**self.spec(), "status": self.status, "detail": self.detail, "url": self.url,
                "pid": self.proc.pid if self.proc and self.proc.poll() is None else None,
                "started_at": self.started_at, "restarts": self.restarts, "last_exit": self.last_exit,
                "retry_in": max(0, int(self.next_try - time.monotonic())) if self.next_try else None,
                "output": list(self.output)[-40:]}


class HostManager:
    def __init__(self, state_path: Path, log_dir: Path, cli: Callable[[], str | None], *,
                 use_pty: bool = True, on_event: Callable[[str, str, str, dict], None] | None = None,
                 backoff: list[float] | None = None, stable_after: float = STABLE_AFTER):
        self.state_path = state_path
        self.log_dir = log_dir
        self.cli = cli
        self.use_pty = use_pty
        self.on_event = on_event or (lambda *a: None)
        self.backoff = backoff or BACKOFF
        self.stable_after = stable_after
        self.lock = threading.RLock()
        self.hosts: dict[str, Host] = {}
        self.confirmed = False  # a host has reached "running": the one-time confirmation is done
        self._stop = threading.Event()
        self._load()

    # --- persistence
    def _load(self) -> None:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.confirmed = bool(data.get("confirmed"))
        for spec in data.get("hosts", []):
            if isinstance(spec, dict) and spec.get("id") and spec.get("path"):
                self.hosts[spec["id"]] = Host(spec)

    def _save(self) -> None:
        data = {"confirmed": self.confirmed, "hosts": [h.spec() for h in self.hosts.values()]}
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    # --- public API
    def list(self) -> list[dict]:
        with self.lock:
            return [h.public() for h in self.hosts.values()]

    def add(self, path: str, name: str | None, spawn: str) -> dict:
        path = os.path.realpath(os.path.expanduser(path))
        key = platform.normpath(path)
        if not os.path.isdir(path):
            raise ValueError(f"{path} isn't a folder")
        if spawn not in SPAWN_MODES:
            raise ValueError(f"spawn must be one of {', '.join(SPAWN_MODES)}")
        if spawn == "worktree" and not os.path.exists(os.path.join(path, ".git")):
            raise ValueError("worktree mode needs a git repository; use same-dir")
        with self.lock:
            if any(platform.normpath(h.path) == key for h in self.hosts.values()):
                raise ValueError("There's already a Remote Control host for this folder")
            h = Host({"id": uuid.uuid4().hex[:10], "path": path, "name": name or os.path.basename(path),
                      "spawn": spawn, "enabled": True})
            self.hosts[h.id] = h
            self._save()
            self._start(h)
            return h.public()

    def start(self, host_id: str) -> dict:
        with self.lock:
            h = self._get(host_id)
            h.enabled, h.fast_fails, h.next_try = True, 0, None
            self._save()
            if not (h.proc and h.proc.poll() is None):
                self._start(h)
            return h.public()

    def stop(self, host_id: str) -> dict:
        with self.lock:
            h = self._get(host_id)
            h.enabled = False
            self._save()
            self._kill(h)
            h.status, h.detail, h.next_try, h.url = "stopped", None, None, None
            return h.public()

    def restart(self, host_id: str) -> dict:
        self.stop(host_id)
        return self.start(host_id)

    def remove(self, host_id: str) -> None:
        with self.lock:
            h = self._get(host_id)
            self._kill(h)
            del self.hosts[host_id]
            self._save()

    def log_path(self, h: Host) -> Path:
        return self.log_dir / f"rc-{h.id}.log"

    # --- supervision
    def run_forever(self) -> None:
        with self.lock:
            for h in self.hosts.values():
                if h.enabled:
                    self._start(h)
        while not self._stop.wait(1):
            self.tick()

    def shutdown(self) -> None:
        self._stop.set()
        with self.lock:
            for h in self.hosts.values():
                self._kill(h)

    def tick(self) -> None:
        with self.lock:
            for h in self.hosts.values():
                if h.proc and h.proc.poll() is not None:
                    self._on_exit(h)
                elif h.status == "running" and h.started_at and h.fast_fails and self._uptime(h) > self.stable_after:
                    h.fast_fails = 0
                elif h.status == "starting" and h.proc and self._uptime(h) > 20:
                    # Alive but no session link recognised in the output (format may differ): still running.
                    h.status, h.detail = "running", "Running, but no session link seen in its output yet (see log)."
                    h.ever_ran = True
                if h.status == "backoff" and h.enabled and h.next_try and time.monotonic() >= h.next_try:
                    h.restarts += 1
                    self._start(h)

    def _get(self, host_id: str) -> Host:
        h = self.hosts.get(host_id)
        if not h:
            raise KeyError(host_id)
        return h

    def _uptime(self, h: Host) -> float:
        try:
            return (datetime.now(timezone.utc) - datetime.fromisoformat(h.started_at)).total_seconds()
        except (TypeError, ValueError):
            return 0

    def _command(self, cli: str, h: Host) -> list[str]:
        cmd = [cli, "remote-control", "--name", h.name, "--spawn", h.spawn]
        # Server mode is designed for a terminal; give it a pseudo-terminal where the OS allows.
        return platform.pty_wrap(cmd) if self.use_pty else cmd

    def _start(self, h: Host) -> None:
        cli = self.cli()
        if not cli:
            h.status, h.detail = "blocked", "Claude Code CLI isn't installed (Settings → Claude Code)."
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        h.url, h.detail, h.next_try = None, None, None
        try:
            h.proc = subprocess.Popen(self._command(cli, h), cwd=h.path, env=cli_env(), stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **platform.new_group_kwargs())
        except OSError as e:
            h.status, h.detail = "blocked", f"Couldn't start: {e}"
            return
        h.status, h.started_at = "starting", now_iso()
        threading.Thread(target=self._read_output, args=(h, h.proc), daemon=True, name=f"rc-{h.id}").start()

    def _read_output(self, h: Host, proc: subprocess.Popen) -> None:
        with open(self.log_path(h), "a", encoding="utf-8", errors="replace") as log:
            log.write(f"\n--- {now_iso()} start: {' '.join(self._command('claude', h))} (in {h.path})\n")
            buf = ""
            while True:
                chunk = proc.stdout.read1(4096) if proc.stdout else b""
                if not chunk:
                    break
                text = ANSI.sub("", chunk.decode(errors="replace"))
                log.write(text)
                log.flush()
                buf += text
                lines = buf.split("\n")
                buf = lines.pop()
                for line in lines + ([buf] if NEEDS_CONFIRM.search(buf) else []):
                    self._on_line(h, proc, line.strip())

    def _on_line(self, h: Host, proc: subprocess.Popen, line: str) -> None:
        if not line:
            return
        with self.lock:
            if h.proc is not proc:
                return
            if not h.output or h.output[-1] != line:
                h.output.append(line)
            if m := URL.search(line):
                was_down = h.status != "running"
                h.url, h.status, h.detail = m.group(0), "running", None
                h.ever_ran = True
                if not self.confirmed:
                    self.confirmed = True
                    self._save()
                if was_down and h.restarts:
                    self.on_event("remote.host_restarted", f"Remote Control back: {h.name}",
                                  f"The Remote Control host for {h.name} restarted and is reachable again.",
                                  {"host": h.name, "host_id": h.id, "path": h.path, "url": h.url})
            elif NEEDS_CONFIRM.search(line):
                self._block(h, "Needs the one-time Remote Control confirmation. Use “Accept in Terminal…”, "
                               "answer y, then press Retry.")
            elif NEEDS_TRUST.search(line) and h.status != "running":
                self._block(h, "This folder hasn't been trusted yet. Run `claude` in it once from Terminal, "
                               "accept the trust prompt, then press Retry.")

    def _block(self, h: Host, why: str) -> None:
        h.status, h.detail, h.next_try = "blocked", why, None
        self._kill(h)
        self.on_event("remote.host_failed", f"Remote Control needs you: {h.name}", why,
                      {"host": h.name, "host_id": h.id, "path": h.path})

    def _on_exit(self, h: Host) -> None:
        code = h.proc.poll()
        h.last_exit, h.proc = code, None
        h.url = None  # the old session link is dead until the restarted host prints a new one
        if h.status == "blocked" or not h.enabled:
            return
        ran = self._uptime(h)
        h.fast_fails = 0 if ran >= self.stable_after else h.fast_fails + 1
        tail = " ".join(list(h.output)[-3:])
        if h.fast_fails >= FAST_FAIL_LIMIT:
            why = "It keeps exiting right after start."
            if NEEDS_LOGIN.search(tail):
                why = "Claude Code isn't signed in with an account that has Remote Control. Use “Sign In…”."
            self._block(h, f"{why} Last output: {tail[-200:] or '(none)'}")
            return
        # First retry uses the shortest delay; each further quick failure in a row waits longer.
        delay = self.backoff[min(max(h.fast_fails - 1, 0), len(self.backoff) - 1)]
        h.status, h.next_try = "backoff", time.monotonic() + delay
        h.detail = f"Exited (code {code}) after {int(ran)}s; restarting in {int(delay)}s."

    def _kill(self, h: Host) -> None:
        p = h.proc
        if not p or p.poll() is not None:
            h.proc = None
            return
        try:
            platform.interrupt(p)   # like Ctrl+C: lets the server stop cleanly
            p.wait(timeout=8)
        except (ProcessLookupError, subprocess.TimeoutExpired, PermissionError, OSError):
            try:
                platform.kill_tree(p)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        h.proc = None
