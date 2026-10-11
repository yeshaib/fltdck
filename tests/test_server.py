import json

from fastapi.testclient import TestClient

from fltdck.config import Config
from fltdck.server import create_app

SNAP = {"generated_at": "t", "summary": {}, "rows": [], "github_repos": [{"nameWithOwner": "me/a"}],
        "local_repos": [{"path": "/c/a"}], "github_error": None, "timings": {}}


def make(tmp_path, token=None, client=("127.0.0.1", 5000)):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP))
    cfg = Config(scan_roots=[tmp_path], cache_path=cache, token=token)
    return TestClient(create_app(cfg), client=client)


def test_snapshot_strips_raw_lists(tmp_path):
    body = make(tmp_path).get("/api/snapshot").json()
    assert body["snapshot"]["generated_at"] == "t"
    assert "github_repos" not in body["snapshot"] and "local_repos" not in body["snapshot"]


def test_token_required(tmp_path):
    c = make(tmp_path, token="s3cret", client=("192.168.1.20", 5000))
    assert c.get("/api/snapshot").status_code == 401
    assert c.get("/").status_code == 401
    assert c.get("/api/snapshot", headers={"X-Token": "s3cret"}).status_code == 200
    assert c.get("/?token=s3cret").status_code == 200   # sets cookie
    assert c.get("/api/snapshot").status_code == 200    # cookie now carries it


def test_open_rejects_unknown_path(tmp_path):
    r = make(tmp_path).post("/api/open", json={"path": "/etc", "app": "finder"})
    assert r.status_code == 404


def test_clone_rejects_unknown_repo(tmp_path):
    r = make(tmp_path).post("/api/clone", json={"nameWithOwner": "evil/x", "dest": str(tmp_path / "x")})
    assert r.status_code == 404


def test_clone_rejects_relative_and_existing(tmp_path):
    c = make(tmp_path)
    r = c.post("/api/clone", json={"nameWithOwner": "me/a", "dest": "relative/a"})
    assert r.status_code == 400
    (tmp_path / "a").mkdir()
    r = c.post("/api/clone", json={"nameWithOwner": "me/a", "dest": str(tmp_path / "a")})
    assert r.status_code == 409


def test_loopback_skips_token(tmp_path):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP))
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, token="s3cret"))
    local = TestClient(app, client=("127.0.0.1", 5000))
    remote = TestClient(app, client=("192.168.1.20", 5000))
    assert local.get("/api/snapshot").status_code == 200
    assert remote.get("/api/snapshot").status_code == 401


def test_reports_server_version(tmp_path):
    body = make(tmp_path).get("/api/status").json()
    assert body["server"]["version"] and body["server"]["started_at"]


def test_remote_endpoints_are_local_only(tmp_path):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP))
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "claude"))
    remote = TestClient(app, client=("192.168.1.20", 5000))
    local = TestClient(app, client=("127.0.0.1", 5000))
    assert remote.get("/api/remote/hosts").status_code == 403
    assert remote.post("/api/remote/hosts", json={"path": str(tmp_path)}).status_code == 403
    assert local.get("/api/remote/hosts").json()["hosts"] == []
    r = local.post("/api/remote/hosts", json={"path": str(tmp_path), "spawn": "worktree"})
    assert r.status_code == 400 and "git" in r.json()["detail"]


def test_telegram_end_to_end_through_app(tmp_path, monkeypatch):
    import time as _t
    from fltdck import telegram
    from tests.test_telegram import FakeTelegram

    fake = FakeTelegram()
    monkeypatch.setattr(telegram.Bot, "_post", lambda self, url, payload, timeout: fake(url, payload, timeout))
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP))
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "claude"))
    c = TestClient(app, client=("127.0.0.1", 5000))
    assert c.post("/api/telegram/token", json={"token": "1:SECRET"}).json()["bot"] == "fltdck_bot"
    fake.updates = [{"update_id": 1, "message": {"chat": {"id": 42, "type": "private", "first_name": "Y"}, "text": "hi"}}]
    chat = c.post("/api/telegram/detect").json()
    assert chat["chat_id"] == 42
    assert c.post("/api/telegram/chat", json=chat).json()["enabled"] is True
    assert "SECRET" not in c.get("/api/telegram").text
    assert TestClient(app, client=("10.0.0.5", 1)).get("/api/telegram").status_code == 403

    c.post("/api/integrations/test")
    for _ in range(50):
        if any("reply_markup" in m for m in fake.sent):
            break
        _t.sleep(0.05)
    msg = next(m for m in fake.sent if "reply_markup" in m)
    data = msg["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    app.state.telegram.handle_update({"callback_query": {"id": "q", "data": data,
                                                         "message": {"chat": {"id": 42}, "message_id": 1}}})
    assert fake.answers[-1]["text"] == "Buttons work ✓"


def test_status_reports_local_and_terminal_is_fixed(tmp_path, monkeypatch):
    from fltdck import osplatform
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="t"))
    local = TestClient(app, client=("127.0.0.1", 1))
    lan = TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "t"})
    assert local.get("/api/status").json()["local"] is True
    assert lan.get("/api/status").json()["local"] is False
    opened = []
    monkeypatch.setattr(osplatform, "open_terminal", lambda cmd, folder, title: opened.append(cmd))
    assert lan.post("/api/terminal", json={"step": "signin"}).status_code == 403
    assert local.post("/api/terminal", json={"step": "rm -rf ~"}).status_code == 400
    assert local.post("/api/terminal", json={"step": "signin", "folder": "/etc"}).status_code == 404
    assert local.post("/api/terminal", json={"step": "signin"}).status_code == 200 and opened == ["claude auth login"]


def test_icons_and_manifest_are_public(tmp_path):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, token="secret", claude_dir=tmp_path / "c"))
    lan = TestClient(app, client=("192.168.1.9", 1))
    for path in ("/favicon.ico", "/icons/favicon.svg", "/icons/icon-512.png", "/apple-touch-icon.png", "/manifest.webmanifest"):
        r = lan.get(path)
        assert r.status_code == 200 and len(r.content) > 200, path
    assert lan.get("/icons/../server.py").status_code != 200     # never served (normalized to /server.py)
    assert lan.get("/icons/nope.png").status_code == 404
    assert lan.get("/api/snapshot").status_code == 401          # still protected
    assert json.loads(lan.get("/manifest.webmanifest").content)["icons"][2]["purpose"] == "maskable"


def test_proxied_requests_are_not_local(tmp_path):
    """`tailscale serve` forwards from 127.0.0.1; those requests must need the token and lose local-only access."""
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="t"))
    proxied = TestClient(app, client=("127.0.0.1", 1), headers={"Tailscale-User-Login": "alex@example.com"})
    assert proxied.get("/api/snapshot").status_code == 401
    authed = TestClient(app, client=("127.0.0.1", 1), headers={"X-Forwarded-For": "100.64.0.7", "X-Token": "t"})
    assert authed.get("/api/status").json()["local"] is False
    assert authed.get("/api/phone").status_code == 403
    assert authed.post("/api/tailscale/serve", json={"on": False}).status_code == 403


def test_no_token_means_this_computer_only(tmp_path):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c"))
    assert TestClient(app, client=("127.0.0.1", 1), headers={"X-Forwarded-For": "1.2.3.4"}).get("/api/snapshot").status_code == 403
    assert TestClient(app, client=("10.0.0.2", 1)).get("/").status_code == 403
    local = TestClient(app, client=("127.0.0.1", 1))
    assert local.get("/api/snapshot").status_code == 200
    assert local.post("/api/tailscale/serve", json={"on": True}).status_code == 400   # needs a token first


def test_phone_page_and_glance(tmp_path, monkeypatch):
    from fltdck import tailscale
    monkeypatch.setattr(tailscale, "status", lambda port, **kw: {"installed": True, "running": True, "dns_name": "mac.tail1.ts.net",
        "ips": [], "https_available": False, "serve_url": None, "direct_url": f"http://mac.tail1.ts.net:{port}"})
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(SNAP), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="t",
                            host="0.0.0.0", port=3583, docker={"enabled": False}))
    local = TestClient(app, client=("127.0.0.1", 1))
    assert "<title>" in local.get("/m").text
    g = local.get("/api/glance").json()
    assert set(g) >= {"attention", "claude", "docker", "builds_failing", "reviews", "machine"}
    links = local.get("/api/phone").json()["links"]
    assert links["tailscale"] == "http://mac.tail1.ts.net:3583/m?token=t" and links["lan"].endswith(":3583/m?token=t")
    assert TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "t"}).get("/api/glance").status_code == 200


def test_overview_ranks_attention(tmp_path):
    snap = {**SNAP, "rows": [{"key": "me/a", "name": "a", "bucket": "local_only", "clones": [
        {"path": "/c/a", "name": "a", "remotes": {}, "last_commit_date": None, "dirty": 3}]}],
        "summary": {"github_total": 1, "cloned": 0}}
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps(snap), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", docker={"enabled": False}))
    o = TestClient(app, client=("127.0.0.1", 1)).get("/api/overview").json()
    assert set(o) >= {"attention", "claude", "docker", "github", "activity", "machines", "summary"}
    assert o["attention"][0]["kind"] == "repo" and o["attention"][0]["severity"] == 0
    assert o["docker"] is None and o["github"]["watched"] == 0
