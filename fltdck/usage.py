"""Claude Code token usage per session, repo, day and model, from ~/.claude/projects transcripts.

Privacy: each transcript line is scanned for a handful of metadata fields (the `usage` object, message
id, model, timestamp, session id, cwd) with substring/regex matching. The line is never JSON-parsed as
a whole, and message text is never extracted or stored. Only the small `usage` object is parsed.

Incremental: remembers a byte offset per file, so later updates only read what was appended.
Subagent transcripts (nested folders) count toward the session id recorded in their lines.
"""

from __future__ import annotations

import json
import re
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Whitespace-tolerant: Claude Code writes compact JSON today, but don't depend on it.
RE_ASSISTANT = re.compile(r'"type"\s*:\s*"assistant"')
RE_USAGE = re.compile(r'"usage"\s*:\s*\{')
RE_ID = re.compile(r'"id"\s*:\s*"(msg_[A-Za-z0-9_-]+)"')
RE_MODEL = re.compile(r'"model"\s*:\s*"([A-Za-z0-9._\-\[\]]+)"')
RE_TS = re.compile(r'"timestamp"\s*:\s*"([0-9T:\-.+Z]+)"')
RE_SESSION = re.compile(r'"sessionId"\s*:\s*"([0-9a-fA-F-]{8,})"')
RE_CWD = re.compile(r'"cwd"\s*:\s*"((?:[^"\\]|\\.)*)"')
FIELDS = ("input", "output", "cache_write", "cache_read")


def _usage_object(line: str) -> dict | None:
    m = RE_USAGE.search(line)
    if not m:
        return None
    start = m.end() - 1
    depth = 0
    for j in range(start, min(len(line), start + 4000)):
        c = line[j]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(line[start:j + 1])
                except ValueError:
                    return None
    return None


def extract(line: str) -> dict | None:
    """Metadata of one assistant line, or None. Never returns message content."""
    if not RE_ASSISTANT.search(line):
        return None
    u = _usage_object(line)
    if not u:
        return None
    mid, model, ts, sid, cwd = (RE_ID.search(line), RE_MODEL.search(line), RE_TS.search(line),
                                RE_SESSION.search(line), RE_CWD.search(line))
    return {
        "id": mid.group(1) if mid else None,
        "model": model.group(1) if model else "unknown",
        "ts": ts.group(1) if ts else None,
        "session": sid.group(1) if sid else None,
        "cwd": json.loads(f'"{cwd.group(1)}"') if cwd else None,
        "input": int(u.get("input_tokens") or 0),
        "output": int(u.get("output_tokens") or 0),
        "cache_write": int(u.get("cache_creation_input_tokens") or 0),
        "cache_read": int(u.get("cache_read_input_tokens") or 0),
    }


def _day(ts: str | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return None


class UsageIndex:
    def __init__(self, projects_dir: Path, index_path: Path):
        self.projects_dir = projects_dir
        self.index_path = index_path
        self.lock = threading.Lock()
        try:
            data = json.loads(index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        self.files: dict[str, dict] = data.get("files", {})
        # sessions[sid] = {cwd, first, last, messages, models{m: n}, days{date: {field: n}}}
        self.sessions: dict[str, dict] = data.get("sessions", {})
        self.updated_at: str | None = data.get("updated_at")

    def _save(self) -> None:
        self.index_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"files": self.files, "sessions": self.sessions, "updated_at": self.updated_at}), encoding="utf-8")
        tmp.replace(self.index_path)

    def update(self) -> dict:
        """Read new bytes from every transcript. Returns {files, lines, messages} scanned."""
        stats = {"files": 0, "bytes": 0, "messages": 0}
        if not self.projects_dir.is_dir():
            return stats
        with self.lock:
            for f in self.projects_dir.rglob("*.jsonl"):
                try:
                    st = f.stat()
                except OSError:
                    continue
                key = str(f)
                meta = self.files.get(key) or {"offset": 0, "last_id": None}
                if st.st_size < meta["offset"]:
                    meta = {"offset": 0, "last_id": None}  # rewritten (rare; transcripts are append-only)
                if st.st_size == meta["offset"]:
                    continue
                stats["files"] += 1
                with f.open("rb") as fh:
                    fh.seek(meta["offset"])
                    data = fh.read()
                end = data.rfind(b"\n") + 1  # only complete lines; the rest is read next time
                if end == 0:
                    continue
                stats["bytes"] += end
                for raw in data[:end].split(b"\n"):
                    rec = extract(raw.decode("utf-8", errors="replace")) if raw else None
                    if not rec or not rec["session"]:
                        continue
                    # a message is written once per content block with the same id and usage: count it once
                    if rec["id"] and rec["id"] == meta.get("last_id"):
                        continue
                    meta["last_id"] = rec["id"]
                    self._add(rec)
                    stats["messages"] += 1
                meta["offset"] += end
                self.files[key] = meta
            self.updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self._save()
        return stats

    def _add(self, rec: dict) -> None:
        s = self.sessions.setdefault(rec["session"], {"cwd": rec["cwd"], "first": rec["ts"], "last": rec["ts"],
                                                      "messages": 0, "models": {}, "days": {}})
        if rec["cwd"] and not s.get("cwd"):
            s["cwd"] = rec["cwd"]
        if rec["ts"]:
            s["first"] = min(filter(None, [s["first"], rec["ts"]]))
            s["last"] = max(filter(None, [s["last"], rec["ts"]]))
        s["messages"] += 1
        s["models"][rec["model"]] = s["models"].get(rec["model"], 0) + rec["output"]
        day = _day(rec["ts"])
        if day:
            d = s["days"].setdefault(day, {k: 0 for k in FIELDS})
            for k in FIELDS:
                d[k] += rec[k]

    def summary(self, repo_for, names: dict[str, str] | None = None, days: int = 30) -> dict:
        """Aggregates for the app. repo_for(cwd) -> (key, display name)."""
        today = datetime.now().astimezone().date()
        start = (today - timedelta(days=days - 1)).isoformat()
        week_start = (today - timedelta(days=6)).isoformat()
        series = {(today - timedelta(days=i)).isoformat(): {k: 0 for k in FIELDS} for i in range(days)}
        repos: dict[str, dict] = defaultdict(lambda: {"week": 0, "month": 0, "sessions": 0, "output_month": 0})
        models: dict[str, int] = defaultdict(int)
        sessions = []
        with self.lock:
            for sid, s in self.sessions.items():
                month = {k: sum(d[k] for day, d in s["days"].items() if day >= start) for k in FIELDS}
                week = sum(d["input"] + d["output"] + d["cache_write"] for day, d in s["days"].items() if day >= week_start)
                total_month = month["input"] + month["output"] + month["cache_write"]
                if not total_month and not month["cache_read"]:
                    continue
                for day, d in s["days"].items():
                    if day in series:
                        for k in FIELDS:
                            series[day][k] += d[k]
                key, label = repo_for(s.get("cwd"))
                r = repos[key]
                r["label"] = label
                r["week"] += week
                r["month"] += total_month
                r["output_month"] += month["output"]
                r["sessions"] += 1
                for m, n in s["models"].items():
                    models[m] += n
                sessions.append({"session": sid, "name": (names or {}).get(sid), "repo": label, "cwd": s.get("cwd"),
                                 "first": s["first"], "last": s["last"], "messages": s["messages"],
                                 "tokens_month": total_month, "tokens_week": week, "output_month": month["output"],
                                 "cache_read_month": month["cache_read"]})
        daily = [{"date": d, "tokens": v["input"] + v["output"] + v["cache_write"], "output": v["output"],
                  "cache_read": v["cache_read"]} for d, v in sorted(series.items())]
        return {
            "updated_at": self.updated_at,
            "today": daily[-1]["tokens"] if daily else 0,
            "week": sum(d["tokens"] for d in daily if d["date"] >= week_start),
            "month": sum(d["tokens"] for d in daily),
            "daily": daily,
            "repos": sorted(({"key": k, **v} for k, v in repos.items()), key=lambda r: -r["month"]),
            "sessions": sorted(sessions, key=lambda s: s["last"] or "", reverse=True)[:40],
            "models": sorted(({"model": m, "output": n} for m, n in models.items()), key=lambda x: -x["output"]),
            "note": "Tokens = input + output + cache writes. Cache reads are shown separately.",
        }
