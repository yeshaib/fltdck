"""Regenerate the Mac app's decoding-test fixtures from fictional demo data (never real data).

    uv run python scripts/make_fixtures.py
"""
import json
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from fltdck import backup, cleanup, demo, github_activity
from fltdck.config import Config
from fltdck.events import EventEngine
from fltdck.federation import build_report
from fltdck.server import create_app
from fltdck.usage import UsageIndex

OUT = Path(__file__).resolve().parent.parent / "mac" / "Tests" / "FltdckTests" / "Fixtures"
ENV = {"GIT_AUTHOR_NAME": "Alex", "GIT_AUTHOR_EMAIL": "alex@example.com",
       "GIT_COMMITTER_NAME": "Alex", "GIT_COMMITTER_EMAIL": "alex@example.com"}


def write(name, data):
    (OUT / name).write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print("wrote", name)


def git(cwd, *args):
    import os
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, **ENV, "GIT_CONFIG_GLOBAL": os.devnull})


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp())
    snap = demo.snapshot()
    demo.install_fake_docker()
    demo.install_fake_disk()
    demo.install_fake_storage()
    (tmp / "snapshot.json").write_text(json.dumps(snap), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp], cache_path=tmp / "snapshot.json", claude_dir=tmp / "claude",
                            federation={"machine": "Studio Mac"},
                            integrations={"webhooks": [{"name": "n8n", "url": "http://localhost:5678/webhook/fltdck",
                                                        "enabled": False}]}))
    c = TestClient(app, client=("127.0.0.1", 1))

    write("snapshot.json", c.get("/api/snapshot").json())
    write("docker.json", c.get("/api/docker").json())
    c.get("/api/disk")   # kicks off the first scan
    import time
    for _ in range(50):
        if c.get("/api/disk").json()["scanned_at"]:
            break
        time.sleep(0.1)
    write("disk.json", c.get("/api/disk").json())
    write("storage.json", c.get("/api/storage").json())
    write("storage_browse.json", c.get("/api/storage/browse").json())
    write("overview.json", c.get("/api/overview").json())

    # a second machine reporting in (Windows paths)
    key = c.post("/api/federation/machines", json={"name": "Windows PC"}).json()["yaml"].split("key: ")[1].split("\n")[0]
    win = demo.snapshot(home="C:\\Users\\alex")
    for r in win["rows"]:
        for cl in r["clones"]:
            cl["path"] = cl["path"].replace("/", "\\")
    rep = build_report(win, "Windows PC", "0.1.0")
    rep["platform"] = "win32"
    c.post("/api/federation/report", content=json.dumps(rep), headers={"X-Fltdck-Key": key, "X-Fltdck-Machine": "Windows PC"})
    write("snapshot_with_machines.json", c.get("/api/snapshot").json())
    write("machine_detail.json", c.get("/api/federation/machines/Windows PC").json())

    engine = EventEngine(tmp / "ev.json")
    engine.emit("fltdck.test", "fltdck test event", "This is a test.", {})
    engine.emit("ci.failed", "Build failed: web", "acme/web (main): Checkout\nFailing: e2e", {"repo": "acme/web"})
    write("events.json", {"events": engine.since(0), "last_seq": engine.seq})
    write("integrations.json", c.get("/api/integrations").json())
    write("telegram_unconfigured.json", c.get("/api/telegram").json())

    gql = {"data": {"reviews": {"nodes": [{"number": 42, "title": "Add retries to webhook sender", "url": "https://github.com/acme/api/pull/42",
                                           "isDraft": False, "createdAt": "", "updatedAt": "", "author": {"login": "sam"},
                                           "repository": {"nameWithOwner": "acme/api"}}]},
                    "mine": {"nodes": [{"number": 7, "title": "Saved cards", "url": "https://github.com/acme/web/pull/7", "isDraft": False,
                                        "createdAt": "", "updatedAt": "", "author": {"login": "alex"}, "repository": {"nameWithOwner": "acme/web"},
                                        "reviewDecision": "APPROVED", "mergeable": "MERGEABLE",
                                        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]}}]}}}
    for i, (name, state) in enumerate([("api", "SUCCESS"), ("web", "FAILURE"), ("mobile", None)]):
        gql["data"][f"r{i}"] = {"nameWithOwner": f"acme/{name}", "url": f"https://github.com/acme/{name}",
                                "defaultBranchRef": {"name": "main", "target": {"oid": "3f9c2e1a7b0d", "committedDate": "2026-09-29T10:00:00Z",
                                "messageHeadline": "Latest change", "url": "u",
                                "statusCheckRollup": None if state is None else {"state": state, "contexts": {"nodes": [
                                    {"__typename": "CheckRun", "name": "test", "conclusion": state, "status": "COMPLETED", "detailsUrl": "https://ci.example/1"},
                                    {"__typename": "StatusContext", "context": "deploy/preview", "state": "SUCCESS", "targetUrl": None}]}}}}}
    act = github_activity.parse(gql, ["acme/api", "acme/web", "acme/mobile"])
    write("github_activity.json", {"activity": act, "error": None, "watched": act["watched"]})

    proj = tmp / "claude" / "projects" / "p"
    proj.mkdir(parents=True)
    now = datetime.now(timezone.utc)
    lines = [json.dumps({"type": "assistant", "cwd": "/Users/alex/code/api", "sessionId": "5d2a1c9e-0000-4000-8000-000000000001",
                         "timestamp": (now - timedelta(days=d)).isoformat(),
                         "message": {"id": f"msg_{d}", "model": "claude-sonnet-5", "content": [{"type": "text", "text": "(demo)"}],
                                     "usage": {"input_tokens": 1200, "output_tokens": 900, "cache_creation_input_tokens": 4000,
                                               "cache_read_input_tokens": 20000}}}) for d in range(0, 20, 2)]
    (proj / "s.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    idx = UsageIndex(tmp / "claude" / "projects", tmp / "usage.json")
    idx.update()
    write("usage.json", idx.summary(lambda cwd: ("acme/api", "api")))

    repo = tmp / "game"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "main.py").write_text("print('hi')\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    git(repo, "branch", "feature/done")
    write("cleanup.json", {"repos": cleanup.scan([str(repo)], set())})

    fresh = tmp / "fresh"
    fresh.mkdir()
    git(fresh, "init", "-q", "-b", "main")
    (fresh / "notes.md").write_text("draft\n")
    (fresh / ".env").write_text("TOKEN=demo\n")
    write("backup_preview.json", backup.preview(str(fresh), "alex", lambda _f: False))


if __name__ == "__main__":
    main()
