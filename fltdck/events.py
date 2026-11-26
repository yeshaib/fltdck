"""Change detection -> events -> webhooks (n8n etc.) and the Mac app's notifications.

The engine compares each new state (scan snapshot, Claude session list, the clock) with what it
saw before and emits an event for each *new* thing. State survives restarts, and the first look
after a start only primes the baseline, so a restart never replays old problems.
"""

from __future__ import annotations

import fnmatch
import hashlib
import hmac
import json
import queue
import socket
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import insights

EVENT_TYPES = {
    "claude.waiting": "A Claude Code session finished working and is waiting for you",
    "claude.remote_lost": "A running session lost its Remote Control connection",
    "claude.remote_restored": "A session's Remote Control connection came back",
    "remote.host_failed": "A supervised Remote Control host needs you",
    "remote.host_restarted": "A supervised Remote Control host restarted after dropping",
    "repo.not_backed_up": "A local repo has no remote",
    "repo.conflict": "A clone has merge conflicts",
    "repo.unpushed": "A clone has commits that aren't pushed",
    "repo.uncommitted": "A clone has uncommitted changes (noisy; off by default)",
    "repo.behind": "A clone is behind its remote",
    "github.pushed_elsewhere": "New pushes to a repo you haven't cloned",
    "ci.failed": "A watched repo's default branch build failed",
    "ci.fixed": "A watched repo's build is passing again",
    "pr.review_requested": "Someone requested your review on a PR",
    "pr.reviewed": "Your PR was approved or got changes requested",
    "docker.crashed": "A Docker container crashed or keeps restarting",
    "docker.unhealthy": "A Docker container fails its health check",
    "docker.recovered": "A Docker container is healthy again",
    "disk.reclaimable": "Lots of disk space can be freed (Disk & Cleanup)",
    "disk.low": "The disk is almost full",
    "digest.daily": "Daily summary",
    "fltdck.test": "Test event",
}
DEFAULT_WEBHOOK_EVENTS = [t for t in EVENT_TYPES
                          if t not in ("repo.uncommitted", "claude.remote_restored", "remote.host_restarted",
                                       "ci.fixed", "docker.recovered")]
KIND_TO_EVENT = {"not_backed_up": "repo.not_backed_up", "conflict": "repo.conflict", "unpushed": "repo.unpushed",
                 "uncommitted": "repo.uncommitted", "behind": "repo.behind"}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fmt_duration(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    if s < 3600:
        return f"{s // 60}m"
    return f"{s // 3600}h {s % 3600 // 60}m"


# MARK: - Webhooks

@dataclass
class Webhook:
    name: str
    url: str
    enabled: bool = True
    secret: str | None = None
    events: list[str] = field(default_factory=lambda: list(DEFAULT_WEBHOOK_EVENTS))
    headers: dict[str, str] = field(default_factory=dict)

    def wants(self, event_type: str) -> bool:
        if event_type == "fltdck.test":
            return True
        return any(fnmatch.fnmatch(event_type, pat) for pat in self.events)

    def public(self) -> dict:
        return {"name": self.name, "url": self.url, "enabled": self.enabled, "events": self.events,
                "signed": bool(self.secret), "headers": sorted(self.headers)}


def parse_webhooks(raw: list | None) -> list[Webhook]:
    hooks = []
    for i, h in enumerate(raw or []):
        if not isinstance(h, dict) or not h.get("url"):
            continue
        hooks.append(Webhook(
            name=str(h.get("name") or f"webhook{i + 1}"),
            url=str(h["url"]),
            enabled=bool(h.get("enabled", True)),
            secret=str(h["secret"]) if h.get("secret") else None,
            events=[str(e) for e in (h.get("events") or DEFAULT_WEBHOOK_EVENTS)],
            headers={str(k): str(v) for k, v in (h.get("headers") or {}).items()},
        ))
    return hooks


def sign(secret: str, body: bytes) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


class Dispatcher:
    """Delivers events to webhooks on a background thread, with retries and a delivery log."""

    RETRY_DELAYS = (0, 2, 10, 30)

    def __init__(self, webhooks: list[Webhook], version: str = "dev",
                 post: Callable[[str, bytes, dict], int] | None = None):
        self.webhooks = webhooks
        self.version = version
        self.deliveries: deque[dict] = deque(maxlen=50)
        self._post = post or self._http_post
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._worker, daemon=True, name="fltdck-webhooks")
            self._thread.start()

    def dispatch(self, event: dict) -> None:
        for hook in self.webhooks:
            if hook.enabled and hook.wants(event["type"]):
                self._q.put((hook, event))

    def body(self, event: dict) -> bytes:
        payload = {"event": event["type"], "id": event["id"], "ts": event["ts"], "title": event["title"],
                   "text": event["text"], "data": event["data"],
                   "source": {"app": "fltdck", "host": socket.gethostname(), "version": self.version}}
        return json.dumps(payload, separators=(",", ":")).encode()

    def deliver(self, hook: Webhook, event: dict) -> dict:
        body = self.body(event)
        headers = {"Content-Type": "application/json", "User-Agent": f"fltdck/{self.version}",
                   "X-Fltdck-Event": event["type"], "X-Fltdck-Delivery": event["id"], **hook.headers}
        if hook.secret:
            headers["X-Fltdck-Signature"] = sign(hook.secret, body)
        record = {"webhook": hook.name, "event": event["type"], "event_id": event["id"], "at": now_iso(),
                  "status": None, "ok": False, "error": None, "attempts": 0}
        for delay in self.RETRY_DELAYS:
            time.sleep(delay)
            record["attempts"] += 1
            try:
                record["status"] = self._post(hook.url, body, headers)
                record["ok"] = 200 <= record["status"] < 300
                record["error"] = None if record["ok"] else f"HTTP {record['status']}"
                if record["ok"] or 400 <= record["status"] < 500:  # 4xx won't fix itself
                    break
            except Exception as e:  # network errors: retry
                record["error"] = f"{type(e).__name__}: {e}"
        record["at"] = now_iso()
        self.deliveries.appendleft(record)
        return record

    def _worker(self) -> None:
        while True:
            hook, event = self._q.get()
            try:
                self.deliver(hook, event)
            except Exception:
                pass

    @staticmethod
    def _http_post(url: str, body: bytes, headers: dict) -> int:
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code


# MARK: - Engine

class EventEngine:
    def __init__(self, state_path: Path, dispatcher: Dispatcher | None = None, *,
                 claude_min_busy: float = 30, digest_time: str | None = "08:30", remote_grace: float = 120,
                 clock: Callable[[], datetime] | None = None):
        self.state_path = state_path
        self.dispatcher = dispatcher
        self.claude_min_busy = claude_min_busy
        self.remote_grace = remote_grace
        self.digest_time = digest_time
        self.clock = clock or (lambda: datetime.now().astimezone())
        self.buffer: deque[dict] = deque(maxlen=200)
        self.seq = 0
        self.lock = threading.Lock()
        self._claude: dict[str, dict] | None = None  # session_id -> {status, since}; None = not primed
        st = self._load()
        self.seen_items: set[str] | None = set(st["seen_items"]) if "seen_items" in st else None
        self.pushed: dict[str, str] = st.get("pushed", {})
        self.last_digest: str | None = st.get("last_digest")
        self.gh: dict | None = st.get("gh")  # {"ci": {repo: {state, sha}}, "reviews": [urls], "decisions": {url: d}}

    # --- persistence
    def _load(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        data = {"seen_items": sorted(self.seen_items or []), "pushed": self.pushed, "last_digest": self.last_digest,
                "gh": self.gh}
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    # --- emitting
    def emit(self, type_: str, title: str, text: str, data: dict | None = None) -> dict:
        with self.lock:
            self.seq += 1
            event = {"seq": self.seq, "id": uuid.uuid4().hex, "type": type_, "ts": now_iso(),
                     "title": title, "text": text, "data": data or {}}
            self.buffer.append(event)
        if self.dispatcher:
            self.dispatcher.dispatch(event)
        return event

    def since(self, after: int, limit: int = 100) -> list[dict]:
        with self.lock:
            return [e for e in self.buffer if e["seq"] > after][:limit]

    # --- detectors
    def on_snapshot(self, snap: dict | None) -> list[dict]:
        if not snap:
            return []
        out = []
        current = {i["id"]: i for i in insights.attention_items(snap["rows"])}
        if self.seen_items is not None:
            for iid, item in current.items():
                if iid not in self.seen_items and item["kind"] in KIND_TO_EVENT:
                    title = {"not_backed_up": "Not backed up", "conflict": "Merge conflicts",
                             "unpushed": "Unpushed commits", "uncommitted": "Uncommitted changes",
                             "behind": "Behind remote"}[item["kind"]]
                    out.append(self.emit(KIND_TO_EVENT[item["kind"]], f"{title}: {item['repo']}",
                                         f"{item['repo']}: {item['detail']}\n{item['path']}",
                                         {"repo": item["repo"], "repo_key": item["row_key"],
                                          "path": item["path"], "detail": item["detail"]}))
        self.seen_items = set(current)  # resolved problems drop out, so they can fire again later

        for r in snap["rows"]:
            g = r.get("github")
            if r["bucket"] != "not_cloned" or not g or not g.get("pushedAt"):
                continue
            prev = self.pushed.get(r["key"])
            if prev and g["pushedAt"] > prev:
                out.append(self.emit("github.pushed_elsewhere", f"New pushes: {r['name']}",
                                     f"{g['nameWithOwner']} was pushed {insights.ago(g['pushedAt'])}, "
                                     f"and it isn't cloned on this Mac.\n{g['url']}",
                                     {"repo": r["name"], "name_with_owner": g["nameWithOwner"],
                                      "url": g["url"], "pushed_at": g["pushedAt"]}))
            self.pushed[r["key"]] = g["pushedAt"]
        self._save()
        return out

    def on_claude(self, info: dict | None, repo_names: dict[str, str] | None = None) -> list[dict]:
        if not info or not info.get("available"):
            return []
        out = []
        now = self.clock()
        current = {s["session_id"]: s for s in info.get("sessions", []) if s.get("session_id")}
        if self._claude is not None:
            for sid, s in current.items():
                prev = self._claude.get(sid)
                if prev and prev["status"] == "busy" and s["status"] != "busy":
                    start = insights._parse(prev.get("since"))
                    end = insights._parse(s.get("status_since")) or now
                    worked = (end - start).total_seconds() if start else None
                    if worked is not None and worked < self.claude_min_busy:
                        continue
                    repo = (repo_names or {}).get(s.get("repo_key") or "") or (s.get("cwd") or "").rsplit("/", 1)[-1]
                    name = s.get("name") or repo or "Claude session"
                    took = f" after {_fmt_duration(worked)}" if worked else ""
                    remote = " Reply from your phone: Remote Control is on." if s.get("remote_control") else ""
                    out.append(self.emit("claude.waiting", f"Claude is waiting: {name}",
                                         f"{name} ({repo}) finished working{took} and is waiting for you.{remote}",
                                         {"session": name, "repo": repo, "repo_key": s.get("repo_key"),
                                          "cwd": s.get("cwd"), "worked_seconds": worked,
                                          "remote_control": s.get("remote_control")}))
            # Remote Control dropped while the session is still running. The session retries by itself for
            # network outages, so only report after it has stayed off for `remote_grace` seconds.
            for sid, s in current.items():
                prev = self._claude.get(sid)
                if not prev:
                    continue
                name = s.get("name") or (s.get("cwd") or "").rsplit("/", 1)[-1] or "Claude session"
                if prev["remote"] and not s.get("remote_control"):
                    s["_lost_at"] = prev.get("lost_at") or now.timestamp()
                elif not prev["remote"] and prev.get("lost_at") and not s.get("remote_control"):
                    s["_lost_at"] = prev["lost_at"]
                    if not prev.get("lost_reported") and now.timestamp() - prev["lost_at"] >= self.remote_grace:
                        s["_lost_reported"] = True
                        out.append(self.emit("claude.remote_lost", f"Remote Control dropped: {name}",
                                             f"{name} is still running but lost its Remote Control connection. "
                                             f"Type /rc in it, or from your phone ask a session that has Remote Control on "
                                             f"to turn it back on for “{name}”.",
                                             {"session": name, "cwd": s.get("cwd"), "repo_key": s.get("repo_key")}))
                    else:
                        s["_lost_reported"] = prev.get("lost_reported", False)
                elif not prev["remote"] and s.get("remote_control") and prev.get("lost_reported"):
                    out.append(self.emit("claude.remote_restored", f"Remote Control back: {name}",
                                         f"{name} is reachable from your phone again.",
                                         {"session": name, "cwd": s.get("cwd"), "repo_key": s.get("repo_key")}))
        self._claude = {sid: {"status": s["status"], "since": s.get("status_since"),
                              "remote": bool(s.get("remote_control")), "lost_at": s.pop("_lost_at", None),
                              "lost_reported": s.pop("_lost_reported", False)}
                        for sid, s in current.items()}
        return out

    def on_github(self, act: dict | None) -> list[dict]:
        """Builds breaking/recovering on watched repos, new review requests, decisions on my PRs."""
        if not act:
            return []
        out = []
        prev = self.gh
        ci = {b["repo"]: {"state": b["state"], "sha": b.get("sha")} for b in act.get("builds", [])}
        reviews = [p["url"] for p in act.get("reviews", [])]
        decisions = {p["url"]: p.get("review_decision") for p in act.get("mine", [])}
        if prev is not None:
            from .github_activity import FAILING
            for b in act.get("builds", []):
                was = (prev.get("ci") or {}).get(b["repo"])
                if not was:
                    continue  # newly watched: baseline only
                failing_now, failing_before = b["state"] in FAILING, was["state"] in FAILING
                failed = [c["name"] for c in b.get("checks", []) if (c.get("state") or "") in FAILING]
                if failing_now and (not failing_before or was.get("sha") != b.get("sha")):
                    out.append(self.emit("ci.failed", f"Build failed: {b['repo'].split('/')[-1]}",
                                         f"{b['repo']} ({b.get('branch')}): {b.get('commit_title') or b.get('sha')}\n"
                                         f"Failing: {', '.join(failed[:4]) or 'see GitHub'}",
                                         {"repo": b["repo"], "sha": b.get("sha"), "checks": failed,
                                          "url": next((c["url"] for c in b.get("checks", [])
                                                       if (c.get("state") or "") in FAILING and c.get("url")),
                                                      b.get("commit_url"))}))
                elif failing_before and b["state"] == "SUCCESS":
                    out.append(self.emit("ci.fixed", f"Build fixed: {b['repo'].split('/')[-1]}",
                                         f"{b['repo']} is passing again.", {"repo": b["repo"], "sha": b.get("sha")}))
            seen = set(prev.get("reviews") or [])
            for p in act.get("reviews", []):
                if p["url"] not in seen:
                    out.append(self.emit("pr.review_requested", f"Review requested: {p['repo'].split('/')[-1]} #{p['number']}",
                                         f"{p.get('author') or 'Someone'} asked for your review: {p['title']}\n{p['url']}",
                                         {"repo": p["repo"], "number": p["number"], "url": p["url"]}))
            old = prev.get("decisions") or {}
            for p in act.get("mine", []):
                d = p.get("review_decision")
                if d in ("APPROVED", "CHANGES_REQUESTED") and old.get(p["url"]) != d:
                    word = "approved" if d == "APPROVED" else "changes requested"
                    out.append(self.emit("pr.reviewed", f"PR {word}: {p['repo'].split('/')[-1]} #{p['number']}",
                                         f"{p['title']}: {word}.\n{p['url']}",
                                         {"repo": p["repo"], "number": p["number"], "url": p["url"], "decision": d}))
            # keep baselines for repos that dropped out of this fetch (e.g. temporarily unavailable)
            ci = {**(prev.get("ci") or {}), **ci}
        self.gh = {"ci": ci, "reviews": reviews, "decisions": decisions}
        self._save()
        return out

    def maybe_digest(self, snap: dict | None, claude_info: dict | None, gh: dict | None = None) -> dict | None:
        """Send once a day, within 3 hours after digest_time (so a late start doesn't send at midnight)."""
        if not self.digest_time or not snap:
            return None
        now = self.clock()
        try:
            hh, mm = (int(x) for x in self.digest_time.split(":"))
        except ValueError:
            return None
        due = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        today = now.date().isoformat()
        if self.last_digest == today or not (due <= now < due.replace(hour=min(hh + 3, 23))):
            return None
        self.last_digest = today
        self._save()
        return self.emit("digest.daily", "fltdck daily summary", insights.digest_text(snap, claude_info, gh),
                         {"summary": snap.get("summary"), "attention": insights.attention_by_repo(snap["rows"])})
