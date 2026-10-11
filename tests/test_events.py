import json
from datetime import datetime, timedelta, timezone

from fltdck.events import Dispatcher, EventEngine, Webhook, parse_webhooks, sign


def clone(path, **kw):
    base = {"path": path, "name": path.rsplit("/", 1)[-1], "remotes": {"origin": "x"}, "dirty": 0, "ahead": 0,
            "behind": 0, "conflicts": 0, "last_commit_date": "2026-09-01T00:00:00Z"}
    return {**base, **kw}


def snap(rows):
    return {"rows": rows, "summary": {"github_total": 1, "cloned": 1, "local_only": 0}}


def row(key, bucket="cloned", clones=(), github=None):
    return {"key": key, "name": key.split("/")[-1], "bucket": bucket, "clones": list(clones), "github": github}


def engine(tmp_path, **kw):
    return EventEngine(tmp_path / "state.json", None, **kw)


def test_first_snapshot_primes_then_only_new_problems_fire(tmp_path):
    e = engine(tmp_path)
    s1 = snap([row("me/a", clones=[clone("/c/a", ahead=2)])])
    assert e.on_snapshot(s1) == []                      # baseline, even though a problem exists
    assert e.on_snapshot(s1) == []                      # unchanged
    s2 = snap([row("me/a", clones=[clone("/c/a", ahead=2, behind=1)])])
    out = e.on_snapshot(s2)
    assert [x["type"] for x in out] == ["repo.behind"]
    e.on_snapshot(s1)                                   # behind resolved...
    assert [x["type"] for x in e.on_snapshot(s2)] == ["repo.behind"]  # ...and can fire again


def test_state_survives_restart(tmp_path):
    s1 = snap([row("me/a", clones=[clone("/c/a", ahead=2)])])
    engine(tmp_path).on_snapshot(s1)
    assert engine(tmp_path).on_snapshot(s1) == []       # restarted engine doesn't replay


def test_local_only_without_remote(tmp_path):
    e = engine(tmp_path)
    e.on_snapshot(snap([]))
    out = e.on_snapshot(snap([row("local:/c/x", "local_only", [clone("/c/x", remotes={})])]))
    assert out[0]["type"] == "repo.not_backed_up" and "no remote" in out[0]["text"]


def test_pushed_elsewhere(tmp_path):
    e = engine(tmp_path)
    gh = lambda t: {"nameWithOwner": "me/b", "url": "https://github.com/me/b", "pushedAt": t}
    e.on_snapshot(snap([row("me/b", "not_cloned", github=gh("2026-09-01T00:00:00Z"))]))
    assert e.on_snapshot(snap([row("me/b", "not_cloned", github=gh("2026-09-01T00:00:00Z"))])) == []
    out = e.on_snapshot(snap([row("me/b", "not_cloned", github=gh("2026-09-02T00:00:00Z"))]))
    assert out[0]["type"] == "github.pushed_elsewhere"


def claude_info(status, since, remote=False):
    return {"available": True, "sessions": [{"session_id": "s1", "name": "web app", "status": status,
                                             "status_since": since, "remote_control": remote,
                                             "repo_key": "me/web", "cwd": "/c/web"}]}


def test_claude_waiting_after_real_work(tmp_path):
    e = engine(tmp_path, claude_min_busy=30)
    t0 = datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)
    iso = lambda d: d.isoformat()
    assert e.on_claude(claude_info("busy", iso(t0))) == []          # prime
    out = e.on_claude(claude_info("idle", iso(t0 + timedelta(minutes=12)), remote=True), {"me/web": "web"})
    assert len(out) == 1 and out[0]["type"] == "claude.waiting"
    assert "12m" in out[0]["text"] and "Remote Control" in out[0]["text"]
    assert e.on_claude(claude_info("idle", iso(t0 + timedelta(minutes=12)))) == []   # no repeat


def test_claude_blip_is_ignored(tmp_path):
    e = engine(tmp_path, claude_min_busy=30)
    t0 = datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)
    e.on_claude(claude_info("idle", t0.isoformat()))
    e.on_claude(claude_info("busy", (t0 + timedelta(seconds=1)).isoformat()))
    assert e.on_claude(claude_info("idle", (t0 + timedelta(seconds=10)).isoformat())) == []


def test_digest_once_per_day_within_window(tmp_path):
    now = {"t": datetime(2026, 9, 26, 7, 0).astimezone()}
    e = engine(tmp_path, digest_time="08:30", clock=lambda: now["t"])
    s = snap([row("me/a", clones=[clone("/c/a")])])
    assert e.maybe_digest(s, None) is None                          # too early
    now["t"] = now["t"].replace(hour=8, minute=45)
    d = e.maybe_digest(s, None)
    assert d and d["type"] == "digest.daily" and "All clear" in d["text"]
    assert e.maybe_digest(s, None) is None                          # already sent today
    e2 = engine(tmp_path, digest_time="08:30", clock=lambda: now["t"].replace(hour=23))
    assert e2.maybe_digest(s, None) is None                         # outside the 3h window


def test_events_buffer_since(tmp_path):
    e = engine(tmp_path)
    a = e.emit("fltdck.test", "t", "x")
    b = e.emit("fltdck.test", "t", "y")
    assert [x["seq"] for x in e.since(a["seq"])] == [b["seq"]]


def test_dispatcher_signs_filters_and_retries():
    calls = []
    codes = iter([503, 200])

    def post(url, body, headers):
        calls.append((url, body, headers))
        return next(codes)

    hook = Webhook("n8n", "http://x/hook", secret="s3", events=["claude.*"], headers={"X-Fltdck-Token": "t"})
    d = Dispatcher([hook], post=post)
    d.RETRY_DELAYS = (0, 0, 0)
    e = {"type": "claude.waiting", "id": "i1", "ts": "t", "title": "T", "text": "x", "data": {}}
    rec = d.deliver(hook, e)
    assert rec["ok"] and rec["attempts"] == 2
    body, headers = calls[-1][1], calls[-1][2]
    assert headers["X-Fltdck-Signature"] == sign("s3", body)
    assert headers["X-Fltdck-Token"] == "t" and json.loads(body)["event"] == "claude.waiting"
    assert hook.wants("claude.waiting") and not hook.wants("repo.behind") and hook.wants("fltdck.test")


def test_dispatcher_no_retry_on_4xx():
    n = []
    d = Dispatcher([], post=lambda *a: n.append(1) or 404)
    d.RETRY_DELAYS = (0, 0, 0)
    rec = d.deliver(Webhook("h", "http://x"), {"type": "fltdck.test", "id": "i", "ts": "", "title": "",
                                                "text": "", "data": {}})
    assert not rec["ok"] and rec["attempts"] == 1 and rec["error"] == "HTTP 404"


def test_parse_webhooks_skips_invalid():
    hooks = parse_webhooks([{"url": "http://a"}, {"name": "no-url"}, "junk", {"url": "http://b", "enabled": False}])
    assert [h.url for h in hooks] == ["http://a", "http://b"] and hooks[1].enabled is False


def rc_info(remote, status="idle"):
    return {"available": True, "sessions": [{"session_id": "s1", "name": "API work", "status": status,
                                             "status_since": None, "remote_control": remote, "cwd": "/c/api"}]}


def test_remote_lost_after_grace_then_restored(tmp_path):
    now = {"t": datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)}
    e = engine(tmp_path, remote_grace=120, clock=lambda: now["t"])
    e.on_claude(rc_info(True))                       # prime
    assert e.on_claude(rc_info(False)) == []         # just dropped: session retries on its own
    now["t"] += timedelta(seconds=60)
    assert e.on_claude(rc_info(False)) == []         # still within grace
    now["t"] += timedelta(seconds=90)
    lost = e.on_claude(rc_info(False))
    assert [x["type"] for x in lost] == ["claude.remote_lost"] and "/rc" in lost[0]["text"]
    now["t"] += timedelta(seconds=30)
    assert e.on_claude(rc_info(False)) == []         # reported once
    back = e.on_claude(rc_info(True))
    assert [x["type"] for x in back] == ["claude.remote_restored"]


def test_brief_remote_blip_is_silent(tmp_path):
    now = {"t": datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)}
    e = engine(tmp_path, remote_grace=120, clock=lambda: now["t"])
    e.on_claude(rc_info(True))
    e.on_claude(rc_info(False))
    now["t"] += timedelta(seconds=20)
    assert e.on_claude(rc_info(True)) == []          # came back by itself, never reported


def test_session_never_on_remote_is_not_reported(tmp_path):
    now = {"t": datetime(2026, 9, 26, 12, 0, tzinfo=timezone.utc)}
    e = engine(tmp_path, remote_grace=1, clock=lambda: now["t"])
    e.on_claude(rc_info(False))
    now["t"] += timedelta(seconds=600)
    assert e.on_claude(rc_info(False)) == []
