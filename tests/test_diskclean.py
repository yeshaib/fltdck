import json
import os

import pytest
from fastapi.testclient import TestClient

from fltdck import diskclean
from fltdck.config import Config
from fltdck.server import create_app

DF = {
    "BuildCache": [{"Size": "2GB", "InUse": "false", "Shared": "false"}, {"Size": "1GB", "InUse": "true", "Shared": "false"}],
    "Images": [{"Containers": "0", "Size": "500MB", "UniqueSize": "300MB"}, {"Containers": "2", "Size": "1GB", "UniqueSize": "1GB"}],
    "Volumes": [{"Name": "pgdata", "Size": "120MB", "Links": "0", "Labels": ""},
                {"Name": "inuse", "Size": "50MB", "Links": "1", "Labels": ""},
                {"Name": "a" * 64, "Size": "10MB", "Links": "0", "Labels": "com.docker.volume.anonymous="}],
}


def test_parse_docker_df():
    d = diskclean.parse_docker_df(DF)
    assert d["build_cache"] == 3_000_000_000 and d["build_cache_free"] == 2_000_000_000
    assert d["unused_images"] == 1 and d["unused_bytes"] == 300_000_000
    assert [(v["name"], v["links"]) for v in d["volumes"]][:2] == [("pgdata", 0), ("inuse", 1)]
    assert d["volumes"][2]["anonymous"]


def test_parse_simctl():
    data = {"devices": {"com.apple.CoreSimulator.SimRuntime.iOS-27-0": [
        {"udid": "U1", "name": "iPhone 17", "state": "Booted", "isAvailable": True, "dataPathSize": 5_000_000_000},
        {"udid": "U2", "name": "iPad", "state": "Shutdown", "isAvailable": False, "dataPathSize": 10}]}}
    s = diskclean.parse_simctl(data)
    assert s[0] == {"udid": "U1", "name": "iPhone 17", "runtime": "iOS 27.0", "state": "Booted", "available": True,
                    "size": 5_000_000_000, "last_booted": None}
    assert not s[1]["available"]


def test_clear_dir_stays_inside_root(tmp_path):
    root = tmp_path / "DerivedData"
    (root / "App-abc" / "Build").mkdir(parents=True)
    (root / "info.plist").write_text("x", encoding="utf-8")
    outside = tmp_path / "keep.txt"
    outside.write_text("keep", encoding="utf-8")
    (root / "link").symlink_to(outside)
    diskclean._clear_dir(root, root)
    assert root.is_dir() and not any(root.iterdir()) and outside.read_text(encoding="utf-8") == "keep"
    with pytest.raises(diskclean.CleanupError):
        diskclean._clear_dir(tmp_path, root)


def make_avd(root, name, pid=None):
    d = root / f"{name}.avd"
    (d / "snapshots" / "default_boot").mkdir(parents=True)
    for f in ("config.ini", "userdata-qemu.img", "userdata-qemu.img.qcow2", "cache.img"):
        (d / f).write_bytes(b"x" * 1000)
    (root / f"{name}.ini").write_text(f"path={d}\n", encoding="utf-8")
    if pid:
        (d / "hardware-qemu.ini.lock").write_text(str(pid), encoding="utf-8")
    return d


@pytest.fixture
def paths(tmp_path, monkeypatch):
    p = {"android_avd": tmp_path / "avd", "gradle_caches": tmp_path / "gradle" / "caches"}
    p["android_avd"].mkdir()
    monkeypatch.setattr(diskclean, "running_command_lines", lambda: [])
    monkeypatch.setattr(diskclean, "_which", lambda *a, **k: None)   # no avdmanager: delete files ourselves
    return p


def test_android_wipe_and_delete(paths):
    d = make_avd(paths["android_avd"], "pixel")
    area = diskclean.scan_android(paths)
    item = next(i for i in area["items"] if i["key"] == "android:avd:pixel")
    assert item["actions"] == ["wipe", "delete"] and item["blocked"] is None
    diskclean.android_action("android:avd:pixel", "wipe", paths)
    assert (d / "config.ini").exists() and not (d / "userdata-qemu.img").exists() and not (d / "snapshots").exists()
    diskclean.android_action("android:avd:pixel", "delete", paths)
    assert not d.exists() and not (paths["android_avd"] / "pixel.ini").exists()


def test_running_emulator_is_blocked_but_stale_lock_is_not(paths):
    make_avd(paths["android_avd"], "live", pid=os.getpid())
    make_avd(paths["android_avd"], "stale", pid=9_999_999)
    items = {i["key"]: i for i in diskclean.scan_android(paths)["items"]}
    assert items["android:avd:live"]["blocked"] and items["android:avd:stale"]["blocked"] is None
    with pytest.raises(diskclean.CleanupError):
        diskclean.android_action("android:avd:live", "delete", paths)
    with pytest.raises(diskclean.CleanupError):
        diskclean.android_action("android:avd:../../etc", "delete", paths)


def test_gradle_blocked_while_daemon_runs(paths, monkeypatch):
    (paths["gradle_caches"] / "modules-2").mkdir(parents=True)
    monkeypatch.setattr(diskclean, "running_command_lines", lambda: ["java ... org.gradle.launcher.daemon.bootstrap.GradleDaemon 8.10"])
    item = next(i for i in diskclean.scan_android(paths)["items"] if i["key"] == "gradle:caches")
    assert item["blocked"]
    with pytest.raises(diskclean.CleanupError):
        diskclean.android_action("gradle:caches", "clean", paths)


def test_start_only_acts_on_listed_items(tmp_path, monkeypatch):
    d = diskclean.DiskCleanup({}, tmp_path / "s.json")
    monkeypatch.setattr(d, "scan_area", lambda area: {"id": area, "items": [
        diskclean._item("android:avd:x", "x", 10, ["wipe", "delete"], blocked=None),
        diskclean._item("android:avd:busy", "busy", 10, ["delete"], blocked="Running")]})
    with pytest.raises(KeyError):
        d.start("android:avd:not-listed", "delete")
    with pytest.raises(diskclean.CleanupError):
        d.start("android:avd:busy", "delete")
    with pytest.raises(diskclean.CleanupError):
        d.start("android:avd:x", "erase")      # not an action this item offers
    with pytest.raises(KeyError):
        d.start("rm:-rf", "clean")


def test_alerts_fire_once_per_crossing(tmp_path, monkeypatch):
    fired = []
    d = diskclean.DiskCleanup({"alert_reclaimable_gb": 1, "low_disk_gb": 0}, tmp_path / "s.json",
                              emit=lambda *a: fired.append(a[0]))
    d.areas = {"caches": {"id": "caches", "title": "Package caches", "items": [
        diskclean._item("cache:uv", "uv", 2 * diskclean.GB, ["clean"], bulk=True)]}}
    d.scanned_at = "now"
    d.alerts()
    d.alerts()
    assert fired == ["disk.reclaimable"]
    assert json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["reclaimable"] is True


def test_api_view_remote_clean_local_only(tmp_path, monkeypatch):
    for name in ("scan_docker", "scan_xcode", "scan_android", "scan_caches"):
        monkeypatch.setattr(diskclean, name, lambda *a, n=name: {"id": n, "title": n, "available": True, "message": None,
                                                                  "items": [], "footprint": None})
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps({"generated_at": "t", "summary": {}, "rows": [], "github_repos": [], "local_repos": []}),
                     encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="t"))
    lan = TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "t"})
    assert lan.get("/api/disk").status_code == 200
    assert lan.post("/api/disk/clean", json={"key": "cache:uv", "action": "clean"}).status_code == 403
    assert lan.post("/api/disk/scan").status_code == 403
    local = TestClient(app, client=("127.0.0.1", 1))
    assert local.post("/api/disk/clean", json={"key": "cache:nope", "action": "clean"}).status_code == 404


def test_start_returns_at_once_and_a_second_click_is_refused(tmp_path, monkeypatch):
    import threading
    import time
    d = diskclean.DiskCleanup({}, tmp_path / "s.json")
    sim = diskclean._item("sim:device:ABC", "iPhone", 10, ["erase", "delete"])
    d.areas = {"xcode": {"id": "xcode", "items": [sim]}}
    gate, done = threading.Event(), []
    monkeypatch.setattr(d, "scan_area", lambda area: (gate.wait(5), {"id": area, "items": [sim]})[1])   # slow rescan
    monkeypatch.setattr(diskclean, "xcode_action", lambda key, action, paths: done.append(action) or "Done.")
    t = time.monotonic()
    assert d.start("sim:device:ABC", "erase")["started"]
    with pytest.raises(diskclean.CleanupError, match="Already running"):
        d.start("sim:device:ABC", "delete")
    assert time.monotonic() - t < 1 and done == []          # the slow recheck hasn't even finished
    gate.set()
    for _ in range(100):
        if not d.running:
            break
        time.sleep(0.05)
    assert done == ["erase"] and d.results[0]["ok"]
    # Gone by the time the background recheck runs: reported as a failed result, nothing is done.
    d.areas = {"xcode": {"id": "xcode", "items": [sim]}}
    monkeypatch.setattr(d, "scan_area", lambda area: {"id": area, "items": []})
    d.start("sim:device:ABC", "delete")
    for _ in range(100):
        if not d.running:
            break
        time.sleep(0.05)
    assert done == ["erase"] and not d.results[0]["ok"] and "isn't there" in d.results[0]["error"]


def test_progress_reports_the_scan_area_and_space_freed(tmp_path, monkeypatch):
    import threading
    import time
    d = diskclean.DiskCleanup({}, tmp_path / "s.json")
    item = diskclean._item("cache:uv", "uv", 1000, ["clean"], bulk=True)
    d.areas = {"caches": {"id": "caches", "items": [item]}}
    free = [5000]
    monkeypatch.setattr(d, "disk", lambda: {"total": 10_000, "used": 10_000 - free[0], "free": free[0]})
    gate, seen = threading.Event(), []
    monkeypatch.setattr(d, "scan_area", lambda area: {"id": area, "items": [item]})

    def clean(key):
        free[0] += 400                                     # 400 of the 1000 bytes back so far
        seen.append(d.overview()["progress"]["items"][key])
        gate.wait(5)
        return "Cleared."
    monkeypatch.setattr(diskclean, "cache_action", clean)
    d.start("cache:uv", "clean")
    first = d.overview()["progress"]["items"]["cache:uv"]
    assert first["step"] in ("checking", "clean")
    for _ in range(100):
        if seen:
            break
        time.sleep(0.02)
    assert seen[0]["label"] == "Cleaning" and seen[0]["freed"] == 400 and seen[0]["fraction"] == 0.4
    gate.set()
    for _ in range(100):
        if not d.running:
            break
        time.sleep(0.02)
    assert d.overview()["progress"]["items"] == {}
    d.scan_at, d.scanning = (1, "xcode", time.monotonic()), True
    assert d.progress({})["scan"]["title"] == "iOS simulators & Xcode" and d.progress({})["scan"]["index"] == 1
