import json

import pytest
from fastapi.testclient import TestClient

from fltdck import docker
from fltdck.config import Config
from fltdck.server import create_app

WEB_ID = "a1" * 32
DB_ID = "b2" * 32
JOB_ID = "c3" * 32


def inspect(cid, name, *, status="running", health=None, ports=None, project="shop", service=None, workdir="/c/shop",
            exit_code=0, restarts=0, oom=False, env=None, labels=None):
    lab = {"com.docker.compose.project": project, "com.docker.compose.service": service or name,
           "com.docker.compose.project.working_dir": workdir} if project else {}
    lab.update(labels or {})
    st = {"Status": status, "ExitCode": exit_code, "OOMKilled": oom, "StartedAt": "2026-10-01T10:00:00Z",
          "FinishedAt": "0001-01-01T00:00:00Z"}
    if health:
        st["Health"] = {"Status": health, "Log": [{"Output": "curl: (7) connection refused\n"}]}
    return {"Id": cid, "Name": "/" + name, "Created": "2026-09-30T10:00:00Z", "State": st, "RestartCount": restarts,
            "Config": {"Image": f"acme/{name}:1", "Labels": lab, "Env": env or [], "Cmd": ["serve"], "Entrypoint": None},
            "HostConfig": {"RestartPolicy": {"Name": "unless-stopped"}},
            "NetworkSettings": {"Ports": ports or {}, "Networks": {"shop_default": {}}},
            "Mounts": [{"Type": "bind", "Source": "/c/shop/data", "Destination": "/data", "RW": True}]}


WEB = inspect(WEB_ID, "shop-web-1", health="healthy", service="web", env=["SECRET_KEY=hunter2"],
              ports={"3000/tcp": [{"HostIp": "0.0.0.0", "HostPort": "3000"}, {"HostIp": "::", "HostPort": "3000"}],
                     "9229/tcp": [{"HostIp": "127.0.0.1", "HostPort": "9229"}]})
DB = inspect(DB_ID, "shop-db-1", service="db", ports={"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5432"}]})
JOB = inspect(JOB_ID, "nightly", status="exited", exit_code=1, project=None)


class FakeCLI:
    def __init__(self, containers):
        self.containers = containers
        self.calls = []

    def __call__(self, cli, args, timeout=15, both=False):
        self.calls.append(args)
        if args[0] == "ps":
            return "\n".join(c["Id"] for c in self.containers)
        if args[0] == "inspect":
            return json.dumps([c for c in self.containers if c["Id"] in args[1:]])
        if args[0] == "stats":
            return json.dumps({"ID": WEB_ID[:12], "CPUPerc": "1.50%", "MemUsage": "120MiB / 7.7GiB", "MemPerc": "1.52%"})
        if args[0] == "version":
            return "29.0.0\n"
        if args[0] == "logs":
            return "line 1\nline 2\n"
        if args[0] in docker.ACTIONS:
            for c in self.containers:
                if any(c["Id"].startswith(a) for a in args[1:]):
                    c["State"]["Status"] = "exited" if args[0] == "stop" else "running"
            return ""
        raise AssertionError(args)


@pytest.fixture
def fake(monkeypatch):
    f = FakeCLI([json.loads(json.dumps(c)) for c in (WEB, DB, JOB)])
    monkeypatch.setattr(docker, "_run", f)
    monkeypatch.setattr(docker, "find_cli", lambda override=None: "docker")
    monkeypatch.setattr(docker, "_lan_host", "studio.local")
    return f


def test_parse_hides_env_and_merges_ipv6():
    c = docker.parse_container(WEB)
    assert c["id"] == WEB_ID[:12] and c["name"] == "shop-web-1" and c["health"] == "healthy"
    assert "hunter2" not in json.dumps(c)
    assert c["ports"] == [{"private": 3000, "public": 3000, "proto": "tcp", "scope": "all", "ip": None},
                          {"private": 9229, "public": 9229, "proto": "tcp", "scope": "local", "ip": None}]
    assert [l["url"] for l in c["links"]] == ["http://localhost:3000", "http://localhost:9229"]
    assert c["project"] == "shop" and c["service"] == "web" and c["working_dir"] == "/c/shop"
    assert c["started_at"] and c["finished_at"] is None and c["exit_code"] is None


def test_non_http_ports_are_not_links():
    c = docker.parse_container(DB)
    assert c["ports"][0]["public"] == 5432 and c["links"] == []


def test_url_label_overrides_links():
    c = docker.parse_container(inspect(WEB_ID, "x", labels={"fltdck.url": "https://app.test"},
                                       ports={"80/tcp": [{"HostIp": "", "HostPort": "8080"}]}))
    assert [l["url"] for l in c["links"]] == ["https://app.test"]


def test_https_port_and_specific_ip():
    c = docker.parse_container(inspect(WEB_ID, "x", ports={"443/tcp": [{"HostIp": "192.168.1.5", "HostPort": "8443"}]}))
    assert c["links"][0]["url"] == "https://192.168.1.5:8443" and c["links"][0]["scope"] == "ip"


def test_crash_detection_and_summary():
    cs = [docker.parse_container(x) for x in (WEB, DB, JOB)]
    assert [docker.is_crashed(c) for c in cs] == [False, False, True]
    clean = docker.parse_container(inspect(JOB_ID, "j", status="exited", exit_code=143))
    assert not docker.is_crashed(clean)
    s = docker.summarize(cs)
    assert s == {"total": 3, "running": 2, "stopped": 1, "unhealthy": 0, "crashed": 1, "projects": 1}


def test_stats_parsing():
    s = docker.parse_stats(json.dumps({"ID": "abc", "CPUPerc": "12.25%", "MemUsage": "1.5GiB / 8GiB",
                                       "MemPerc": "18.75%"}) + "\nnot json")
    assert s["abc"] == {"cpu": 12.2, "mem": int(1.5 * 1024 ** 3), "mem_limit": 8 * 1024 ** 3, "mem_pct": 18.8}


def test_attach_repos_uses_longest_match():
    cs = [docker.parse_container(WEB), docker.parse_container(JOB)]
    docker.attach_repos(cs, [("/c", "me/c", "c"), ("/c/shop", "me/shop", "shop"), ("/c/shopping", "me/x", "x")])
    assert (cs[0]["repo_key"], cs[0]["repo_name"]) == ("me/shop", "shop")
    assert cs[1]["repo_key"] is None


def test_projects_grouped():
    cs = [docker.parse_container(x) for x in (WEB, DB, JOB)]
    g = docker.group_projects(cs)
    assert [(p["name"], p["running"], p["total"]) for p in g] == [("shop", 2, 2), (None, 0, 1)]


def test_with_host():
    assert docker.with_host("http://localhost:3000", "mac.local") == "http://mac.local:3000"
    assert docker.with_host("https://localhost", "m") == "https://m"
    assert docker.with_host("http://localhostx:1", "m") == "http://localhostx:1"


def test_events_crash_unhealthy_and_restart_loop():
    events = []
    d = docker.Docker(emit=lambda *a: events.append(a) or a)
    web, db = docker.parse_container(WEB), docker.parse_container(DB)
    assert d.detect([web, db]) == []                  # first poll only records state
    web2 = {**web, "health": "unhealthy", "health_output": "refused"}
    db2 = {**db, "state": "exited", "exit_code": 1}
    d.detect([web2, db2])
    assert sorted(e[0] for e in events) == ["docker.crashed", "docker.unhealthy"]
    events.clear()
    d.detect([{**web, "restart_count": 5}, db2])
    assert sorted(e[0] for e in events) == ["docker.crashed", "docker.recovered"]


def test_stop_by_fltdck_is_not_a_crash(fake):
    events = []
    d = docker.Docker(emit=lambda *a: events.append(a) or a)
    d.detect(d.containers())
    d.act("shop-db-1", "stop")
    for c in fake.containers:
        if c["Id"] == DB_ID:
            c["State"]["ExitCode"] = 1
    d.detect(d.containers())
    assert events == []


def test_act_validates(fake):
    d = docker.Docker()
    with pytest.raises(ValueError):
        d.act("shop-web-1", "rm")
    with pytest.raises(KeyError):
        d.act("--help", "stop")
    assert d.act(WEB_ID[:12], "restart")["state"] == "running"
    assert ["restart", WEB_ID[:12]] in fake.calls


def test_not_running_is_reported(monkeypatch):
    def boom(cli, args, timeout=15, both=False):
        raise docker.DockerError("not_running", "Docker isn't running.")
    monkeypatch.setattr(docker, "_run", boom)
    monkeypatch.setattr(docker, "find_cli", lambda override=None: "docker")
    o = docker.Docker().overview()
    assert o["available"] is False and o["status"] == "not_running" and o["containers"] == []


def make_app(tmp_path, **docker_cfg):
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps({"generated_at": "t", "summary": {}, "github_repos": [], "local_repos": [],
                                 "rows": [{"key": "acme/shop", "name": "shop", "clones": [{"path": "/c/shop"}]}]}))
    return create_app(Config(scan_roots=[tmp_path], cache_path=cache, token="s3cret", docker=docker_cfg))


def test_api_lists_and_links_repo(tmp_path, fake):
    app = make_app(tmp_path)
    body = TestClient(app, client=("127.0.0.1", 1)).get("/api/docker").json()
    assert body["available"] and body["can_act"] and body["can_read_logs"]
    web = next(c for c in body["containers"] if c["name"] == "shop-web-1")
    assert web["repo_key"] == "acme/shop" and body["lan_host"] == "studio.local"
    assert "hunter2" not in json.dumps(body)


def test_api_remote_is_view_only(tmp_path, fake):
    app = make_app(tmp_path)
    lan = TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "s3cret"})
    body = lan.get("/api/docker").json()
    assert body["available"] and not body["can_act"] and not body["can_read_logs"]
    assert lan.post(f"/api/docker/containers/{WEB_ID[:12]}/stop").status_code == 403
    assert lan.get(f"/api/docker/containers/{WEB_ID[:12]}/logs").status_code == 403
    assert TestClient(app, client=("192.168.1.9", 1)).get("/api/docker").status_code == 401


def test_api_remote_actions_opt_in(tmp_path, fake):
    app = make_app(tmp_path, remote_actions=True)
    lan = TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "s3cret"})
    r = lan.post(f"/api/docker/containers/{DB_ID[:12]}/stop")
    assert r.status_code == 200 and r.json()["container"]["state"] == "exited"
    assert lan.get(f"/api/docker/containers/{WEB_ID[:12]}/logs").status_code == 403  # logs stay local


def test_api_actions_and_errors(tmp_path, fake):
    c = TestClient(make_app(tmp_path), client=("127.0.0.1", 1))
    assert c.post("/api/docker/containers/nope/stop").status_code == 404
    assert c.post(f"/api/docker/containers/{WEB_ID[:12]}/kill").status_code == 400
    r = c.post("/api/docker/projects/shop/stop")
    assert r.status_code == 200 and {x["state"] for x in r.json()["containers"]} == {"exited"}
    assert c.post("/api/docker/projects/nope/start").status_code == 404


def test_api_disabled(tmp_path, fake):
    c = TestClient(make_app(tmp_path, enabled=False), client=("127.0.0.1", 1))
    assert c.get("/api/docker").json()["status"] == "disabled"
    assert c.post(f"/api/docker/containers/{WEB_ID[:12]}/stop").status_code == 404


def test_logs_local_only_endpoint(tmp_path, fake):
    c = TestClient(make_app(tmp_path), client=("127.0.0.1", 1))
    assert c.get(f"/api/docker/containers/{WEB_ID[:12]}/logs?tail=5").json()["logs"] == "line 1\nline 2\n"
    assert ["logs", "--tail", "5", "--timestamps", WEB_ID[:12]] in fake.calls


def test_demo_docker_is_fictional_and_consistent(monkeypatch):
    from fltdck import demo
    monkeypatch.setattr(docker, "_run", docker._run)
    monkeypatch.setattr(docker, "find_cli", docker.find_cli)
    monkeypatch.setattr(docker, "_lan_host", None)
    monkeypatch.setattr(docker.Docker, "__init__", docker.Docker.__init__)
    demo.install_fake_docker()
    o = docker.Docker(clones=lambda: [("/Users/alex/code/api", "acme/api", "api")]).overview()
    assert o["available"] and o["summary"]["unhealthy"] == 1 and o["summary"]["crashed"] == 1
    assert {c["repo_name"] for c in o["containers"] if c["project"] == "api"} == {"api"}
    assert len(o["history"]) == 120 and o["disk"] is None


def test_disk_and_totals():
    df = "\n".join(json.dumps(x) for x in [
        {"Type": "Images", "Size": "11.27GB", "TotalCount": "25", "Reclaimable": "1.974GB (17%)"},
        {"Type": "Local Volumes", "Size": "288.6MB", "TotalCount": "7", "Reclaimable": "48.64MB (16%)"}])
    d = docker.parse_df(df)
    assert d["images"] == {"size": 11_270_000_000, "count": 25, "reclaimable": 1_974_000_000}
    assert d["total"] == 11_270_000_000 + 288_600_000
    t = docker.totals({"a": {"cpu": 1.5, "mem": 100, "mem_limit": 1000}, "b": {"cpu": 2.0, "mem": 50, "mem_limit": 1000}})
    assert t == {"cpu": 3.5, "mem": 150, "mem_limit": 1000}


def test_poll_records_history(fake):
    fake_df = '{"Type": "Images", "Size": "1GB", "TotalCount": "1", "Reclaimable": "0B"}'
    orig = fake.__call__
    d = docker.Docker()
    docker._run = lambda cli, args, timeout=15, both=False: fake_df if args[:2] == ["system", "df"] else orig(cli, args, timeout, both)
    d.poll()
    d.poll()
    o = d.overview()
    assert len(o["history"]) == 2 and o["history"][0]["cpu"] == 1.5
    assert o["disk"]["images"]["size"] == 1_000_000_000 and o["totals"]["mem"] == 120 * 1024 ** 2
