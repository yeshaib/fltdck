import json

import pytest
from fastapi.testclient import TestClient

from fltdck.config import Config
from fltdck.federation import Registry, Reporter, build_report
from fltdck.server import create_app

SNAP = {"generated_at": "2026-09-29T10:00:00+00:00", "rows": [
    {"key": "me/app", "name": "app", "owner": "me", "bucket": "cloned",
     "github": {"nameWithOwner": "me/app"}, "clones": [
        {"path": "C:\\\\Users\\\\y\\\\source\\\\repos\\\\app", "branch": "main", "dirty": 3, "ahead": 1, "behind": 0,
         "last_commit_date": "2026-09-28T10:00:00+00:00", "last_commit_msg": "PRIVATE message"}]},
    {"key": "local:C:/x/tool", "name": "tool", "owner": None, "bucket": "local_only", "github": None,
     "clones": [{"path": "C:\\\\x\\\\tool", "dirty": 0}]},
    {"key": "me/web", "name": "web", "owner": "me", "bucket": "not_cloned", "github": {"nameWithOwner": "me/web"},
     "clones": []},
]}


def test_report_is_repos_only():
    r = build_report(SNAP, "Windows PC", "0.1.0")
    assert [x["name"] for x in r["repos"]] == ["app", "tool"]          # not-cloned repos omitted
    assert "PRIVATE" not in json.dumps(r) and r["repos"][0]["clones"][0]["ahead"] == 1


def test_registry_keys(tmp_path):
    reg = Registry(tmp_path / "fed", "Mac mini")
    key = reg.add_machine("Windows PC")
    body = json.dumps(build_report(SNAP, "spoofed-name", "0.1.0")).encode()
    with pytest.raises(PermissionError):
        reg.accept("Windows PC", "wrong", body)
    with pytest.raises(PermissionError):
        reg.accept("Other PC", key, body)
    reg.accept("Windows PC", key, body)
    assert reg.reports()["Windows PC"]["machine"] == "Windows PC"     # authenticated name wins over body
    m = reg.machines()[0]
    assert m["repos"] == 2 and m["dirty"] == 1 and m["unpushed"] == 1 and not m["stale"]
    with pytest.raises(ValueError):
        reg.add_machine("mac-mini")                                  # own name (slug match)
    reg.remove_machine("Windows PC")
    with pytest.raises(PermissionError):
        reg.accept("Windows PC", key, body)                          # revoked


def test_merge_into_rows(tmp_path):
    reg = Registry(tmp_path / "fed", "Mac mini")
    key = reg.add_machine("Windows PC")
    reg.accept("Windows PC", key, json.dumps(build_report(SNAP, "Windows PC", "v")).encode())
    mac_rows = [{"key": "me/app", "name": "app", "bucket": "not_cloned", "clones": []},
                {"key": "me/web", "name": "web", "bucket": "cloned", "clones": [{"path": "/c/web"}]}]
    merged = {r["key"]: r for r in reg.merge_into(mac_rows)}
    assert merged["me/app"]["elsewhere"][0]["machine"] == "Windows PC"
    assert merged["me/web"]["elsewhere"] == []
    assert len(merged) == 2                                          # other-machine-only repos not added
    assert mac_rows[0].get("elsewhere") is None                      # input not mutated
    assert [r["name"] for r in reg.machine_detail("Windows PC")["repos"]] == ["app", "tool"]


def test_reporter_status():
    calls = []
    rep = Reporter("http://mac:8765/", "k", "Windows PC", "v", post=lambda u, b, h: calls.append((u, h)) or 401)
    assert rep.push(SNAP) is False and "rejected" in rep.status["error"]
    assert calls[0][0] == "http://mac:8765/api/federation/report" and calls[0][1]["X-Fltdck-Key"] == "k"
    ok = Reporter("http://mac:8765", "k", "W", "v", post=lambda u, b, h: 200)
    assert ok.push(SNAP) and ok.status["error"] is None


def test_server_endpoints(tmp_path):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps({**SNAP, "rows": [{"key": "me/app", "name": "app", "bucket": "not_cloned",
                                                   "github": None, "clones": []}], "summary": {}}), encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="dash-token"))
    local = TestClient(app, client=("127.0.0.1", 1))
    lan = TestClient(app, client=("100.64.0.7", 1))                  # e.g. a Tailscale address
    assert lan.post("/api/federation/machines", json={"name": "Windows PC"}).status_code in (401, 403)
    added = local.post("/api/federation/machines", json={"name": "Windows PC"}).json()
    key = added["yaml"].split("key: ")[1].split("\n")[0]
    body = json.dumps(build_report(SNAP, "Windows PC", "v"))
    hdr = {"X-Fltdck-Machine": "Windows PC", "Content-Type": "application/json"}
    assert lan.post("/api/federation/report", content=body, headers={**hdr, "X-Fltdck-Key": "nope"}).status_code == 401
    assert lan.post("/api/federation/report", content=body, headers={**hdr, "X-Fltdck-Key": key}).status_code == 200
    assert lan.get("/api/snapshot").status_code == 401               # dashboard still needs the token
    snap = local.get("/api/snapshot").json()["snapshot"]
    assert snap["rows"][0]["elsewhere"][0]["machine"] == "Windows PC" and snap["machines"][0]["repos"] == 2
