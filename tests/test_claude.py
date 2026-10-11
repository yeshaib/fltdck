import json
import os

from fltdck.claude import collect, live_sessions, repo_for


def write_session(d, pid, **kw):
    rec = {"pid": pid, "sessionId": f"s{pid}", "cwd": "/c/app", "status": "idle", "name": f"n{pid}",
           "startedAt": 1790000000000, "peerToken": "SECRET", "messagingSocketPath": "/tmp/sock", **kw}
    (d / "sessions").mkdir(parents=True, exist_ok=True)
    (d / "sessions" / f"{pid}.json").write_text(json.dumps(rec))


def test_live_sessions_skip_dead_and_hide_secrets(tmp_path):
    me = os.getpid()
    write_session(tmp_path, me, status="busy", bridgeSessionId="b1")
    write_session(tmp_path, 999_999_9)  # no such process
    (tmp_path / "sessions" / "junk.json").write_text("{not json")
    s = live_sessions(tmp_path)
    assert [x["pid"] for x in s] == [me]
    assert s[0]["remote_control"] is True and s[0]["status"] == "busy"
    blob = json.dumps(s)
    assert "SECRET" not in blob and "/tmp/sock" not in blob


def test_repo_for_deepest_match():
    paths = {"/c": "outer", "/c/app": "me/app"}
    assert repo_for("/c/app/src", paths) == "me/app"
    assert repo_for("/c/other", paths) == "outer"
    assert repo_for("/elsewhere", paths) is None
    assert repo_for("/c/application", {"/c/app": "me/app"}) is None  # prefix isn't containment


def test_collect_history_and_by_repo(tmp_path):
    write_session(tmp_path, os.getpid(), cwd="/c/app", bridgeSessionId="b")
    proj = tmp_path / "projects" / "-c-app"
    proj.mkdir(parents=True)
    (proj / f"s{os.getpid()}.jsonl").write_text(
        json.dumps({"type": "queue-operation"}) + "\n"
        + json.dumps({"type": "user", "cwd": "/c/app", "gitBranch": "main", "message": {"content": "PRIVATE"}}) + "\n")
    rows = [{"key": "me/app", "clones": [{"path": "/c/app"}]}]
    out = collect(tmp_path, rows)
    assert out["available"]
    assert out["history"][0]["branch"] == "main" and out["history"][0]["live"] is True
    assert out["by_repo"][0] == {**out["by_repo"][0], "key": "me/app", "recent_sessions": 1, "live": 1, "remote": 1}
    assert "PRIVATE" not in json.dumps(out)


def test_missing_dir(tmp_path):
    assert collect(tmp_path / "nope", [])["available"] is False


def test_remote_url_only_for_well_formed_ids(tmp_path):
    from fltdck.claude import remote_url
    assert remote_url("session_01AbCdEf23456789") == "https://claude.ai/code/session_01AbCdEf23456789"
    assert remote_url("b1") is None and remote_url(None) is None
    assert remote_url("session_x/../../evil") is None
    write_session(tmp_path, os.getpid(), bridgeSessionId="session_01AbCdEf23456789")
    assert live_sessions(tmp_path)[0]["remote_url"].endswith("/session_01AbCdEf23456789")


def test_remote_control_accepted_reads_claude_json(tmp_path):
    from fltdck.claude_cli import remote_control_accepted
    claude_dir = tmp_path / ".claude"
    claude_dir.mkdir()
    assert remote_control_accepted(claude_dir) is False
    (tmp_path / ".claude.json").write_text('{"remoteDialogSeen": true}', encoding="utf-8")
    assert remote_control_accepted(claude_dir) is True
