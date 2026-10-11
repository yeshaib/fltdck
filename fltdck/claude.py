"""Claude Code sessions on this Mac: live ones from the session registry, past ones from transcripts.

These are Claude Code's internal files, not a public API, so every field is read defensively and
anything unexpected is skipped rather than raised. Only metadata is read: never transcript message
content, and never secrets from the registry (peer tokens, key files, socket paths).

- ~/.claude/sessions/<pid>.json   one per running session: name, cwd, status (busy/idle), and a
                                   bridgeSessionId when the session is reachable via Remote Control
- ~/.claude/projects/<dir>/<id>.jsonl   transcripts (can be huge; we only read the first lines)
"""

from __future__ import annotations

import json
import re
import os
from datetime import datetime, timezone
from pathlib import Path

from . import osplatform as platform

HEAD_LINES = 40  # enough to find the first record that carries cwd/gitBranch
HISTORY_DAYS = 30


def _iso(ms_or_s: float | None) -> str | None:
    if not ms_or_s:
        return None
    ts = ms_or_s / 1000 if ms_or_s > 1e11 else ms_or_s
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _alive(pid: int) -> bool:
    return platform.pid_alive(pid)  # never os.kill(pid, 0): on Windows that terminates the process


def live_sessions(claude_dir: Path) -> list[dict]:
    out = []
    for f in sorted((claude_dir / "sessions").glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            pid = int(d["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if not _alive(pid):
            continue  # stale registry entry from a crashed/closed session
        out.append({
            "pid": pid,
            "session_id": d.get("sessionId"),
            "name": d.get("name") or None,
            "cwd": d.get("cwd"),
            "status": d.get("status") or "unknown",
            "kind": d.get("kind"),
            "entrypoint": d.get("entrypoint"),
            "version": d.get("version"),
            "started_at": _iso(d.get("startedAt")),
            "status_since": _iso(d.get("statusUpdatedAt") or d.get("updatedAt")),
            # Inferred: present exactly on sessions with Remote Control on. Not a documented field.
            "remote_control": bool(d.get("bridgeSessionId")),
            "remote_url": remote_url(d.get("bridgeSessionId")),
        })
    out.sort(key=lambda s: (s["status"] != "busy", s["started_at"] or ""), reverse=False)
    return out


_BRIDGE_ID = re.compile(r"^session_[A-Za-z0-9]{8,64}$")


def remote_url(bridge_id: str | None) -> str | None:
    """The claude.ai link that opens a Remote Control session (it only works for the signed-in account)."""
    return f"https://claude.ai/code/{bridge_id}" if bridge_id and _BRIDGE_ID.match(bridge_id) else None


def _head_meta(path: Path) -> dict:
    meta: dict = {}
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for _ in range(HEAD_LINES):
                line = fh.readline()
                if not line:
                    break
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                if isinstance(o, dict) and o.get("cwd"):
                    meta = {"cwd": o["cwd"], "branch": o.get("gitBranch") or None,
                            "entrypoint": o.get("entrypoint")}
                    break
    except OSError:
        pass
    return meta


def history(claude_dir: Path, days: int = HISTORY_DAYS) -> list[dict]:
    """Transcripts touched in the last `days`, newest first (metadata only)."""
    cutoff = datetime.now(timezone.utc).timestamp() - days * 86400
    out = []
    for f in (claude_dir / "projects").glob("*/*.jsonl"):
        try:
            st = f.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            continue
        meta = _head_meta(f)
        if not meta.get("cwd"):
            continue
        out.append({
            "session_id": f.stem,
            "cwd": meta["cwd"],
            "branch": meta.get("branch"),
            "entrypoint": meta.get("entrypoint"),
            "started_at": _iso(getattr(st, "st_birthtime", None) or st.st_ctime),
            "last_active": _iso(st.st_mtime),
        })
    out.sort(key=lambda h: h["last_active"], reverse=True)
    return out


def repo_for(cwd: str | None, clone_paths: dict[str, str]) -> str | None:
    """Row key for the clone that contains cwd (deepest match wins)."""
    if not cwd:
        return None
    cwd = platform.normpath(cwd)
    best = None
    for path, key in clone_paths.items():
        real = platform.normpath(path)
        if cwd == real or cwd.startswith(real + os.sep):
            if best is None or len(real) > len(best[0]):
                best = (real, key)
    return best[1] if best else None


def collect(claude_dir: Path, rows: list[dict]) -> dict:
    if not (claude_dir / "sessions").is_dir() and not (claude_dir / "projects").is_dir():
        return {"available": False, "sessions": [], "history": [], "by_repo": []}
    clone_paths = {c["path"]: r["key"] for r in rows for c in r["clones"]}
    sessions = live_sessions(claude_dir)
    hist = history(claude_dir)
    for s in sessions:
        s["repo_key"] = repo_for(s["cwd"], clone_paths)
    live_ids = {s["session_id"] for s in sessions}
    for h in hist:
        h["repo_key"] = repo_for(h["cwd"], clone_paths)
        h["live"] = h["session_id"] in live_ids

    by_repo: dict[str, dict] = {}
    for h in hist:
        if h["repo_key"]:
            b = by_repo.setdefault(h["repo_key"], {"key": h["repo_key"], "recent_sessions": 0, "last_active": None,
                                                   "live": 0, "busy": 0, "remote": 0})
            b["recent_sessions"] += 1
            b["last_active"] = max(b["last_active"] or "", h["last_active"])
    for s in sessions:
        if s["repo_key"]:
            b = by_repo.setdefault(s["repo_key"], {"key": s["repo_key"], "recent_sessions": 0, "last_active": None,
                                                   "live": 0, "busy": 0, "remote": 0})
            b["live"] += 1
            b["busy"] += s["status"] == "busy"
            b["remote"] += s["remote_control"]
    return {
        "available": True,
        "sessions": sessions,
        "history": hist[:50],
        "by_repo": sorted(by_repo.values(), key=lambda b: b["last_active"] or "", reverse=True),
        "read_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
