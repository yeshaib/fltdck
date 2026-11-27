import os
import subprocess
import time

import pytest

from fltdck import storage


@pytest.fixture
def home(tmp_path):
    h = tmp_path / "home"
    (h / "Library" / "Caches").mkdir(parents=True)
    (h / "Documents").mkdir()
    (h / "Downloads").mkdir()
    (h / ".ssh").mkdir()
    return h


def test_parse_du():
    assert storage.parse_du("10\t/a\n2048\t/a/b\nbad line\n") == {"/a": 10240, "/a/b": 2097152}


def test_trash_block_rules(home):
    tb = lambda *p: storage.trash_block(home.joinpath(*p), home)
    assert tb() and tb("..") and tb("Documents") and tb("Library") and tb(".ssh") and tb(".ssh", "id_rsa")
    assert tb("Library", "Caches", "x")                        # inside ~/Library: Finder only
    assert tb("Pictures", "Photos Library.photoslibrary")     # app libraries
    assert tb("Pictures", "Photos Library.photoslibrary", "originals", "a.heic")
    assert tb("VMs", "Win.utm", "Data", "disk.qcow2")         # move the whole package instead
    assert tb("VMs", "Win.utm") is None
    (home / "Projects").mkdir()
    (home / "big.zip").write_bytes(b"x")
    assert tb("Projects") and tb("big.zip") is None
    assert tb("Projects", "app", ".git", "objects", "pack", "p.pack") and tb("Projects", "app", ".git")             # main folders: open them; loose files are fine
    assert tb("Documents", "old.zip") is None and tb("Development", "app", "node_modules") is None
    assert storage.trash_block(home.parent / "elsewhere", home)


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_DATE": "2020-01-01T00:00:00", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00",
                        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@example.com"})


def _old(path):
    t = time.time() - 90 * 86400
    os.utime(path, (t, t))


def make_repo(root, ignored=("node_modules", "dist"), tracked=("build",)):
    repo = root / "app"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("".join(f"{d}/\n" for d in ignored), encoding="utf-8")
    for d in (*ignored, *tracked):
        (repo / d).mkdir()
        (repo / d / "blob").write_bytes(os.urandom(64 * 1024))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    for f in (".git/index", ".git/logs/HEAD"):
        _old(repo / f)
    return repo


def test_repo_junk_only_lists_git_ignored_folders_in_idle_repos(home):
    repo = make_repo(home / "Development")
    rows = [{"path": str(repo), "last_commit_date": "2020-01-01T00:00:00+00:00"}]
    items = storage.find_repo_junk(rows, stale_days=30, min_bytes=1)
    assert sorted(i["label"] for i in items) == ["app/dist", "app/node_modules"]   # build/ is tracked: never offered
    assert all(i["bulk"] and "untouched" in i["detail"] for i in items)
    os.utime(repo / ".git" / "index")                         # touched today: not idle
    assert storage.find_repo_junk(rows, stale_days=30, min_bytes=1) == []


def test_old_downloads(home):
    dl = home / "Downloads"
    for n in ("Setup.dmg", "notes.txt", "new.zip"):
        (dl / n).write_bytes(b"x" * 5000)
    _old(dl / "Setup.dmg")
    _old(dl / "notes.txt")
    items = storage.find_old_downloads(dl, 30)
    # Only the old installer; birth time can't be set back, so a filesystem that tracks it may skip it.
    assert [i["label"] for i in items] in (["Setup.dmg"], [])


@pytest.fixture
def store(home, monkeypatch):
    moved = []

    def fake_trash(p):
        moved.append(p.name)
        if p.is_dir():
            import shutil
            shutil.rmtree(p)
        else:
            p.unlink()

    monkeypatch.setattr(storage, "move_to_trash", fake_trash)
    monkeypatch.setattr(storage, "find_big_files", lambda *a: [])
    repo = make_repo(home / "Development")
    s = storage.Storage({}, repos=lambda: [{"path": str(repo), "last_commit_date": "2020-01-01T00:00:00+00:00"}],
                        skip=[], root=home)
    s.moved = moved
    s.repo = repo
    return s


def _wait(s):
    for _ in range(100):
        if not s.running:
            return
        time.sleep(0.05)


def test_browse_and_trash_a_folder(store, home):
    store.scan()
    b = store.browse(None)
    names = {e["name"]: e for e in b["entries"]}
    assert b["crumbs"] == [{"name": "Home", "path": str(home)}]
    assert names["Library"]["blocked"] and names["Development"]["blocked"]
    dev = store.browse(str(home / "Development"))
    assert dev["crumbs"][-1]["name"] == "Development" and dev["entries"][0]["name"] == "app"
    assert dev["entries"][0]["blocked"] is None
    with pytest.raises(storage.StorageError):
        store.browse(str(home.parent))
    with pytest.raises(storage.StorageError):
        store.act(f"path:{home / 'Library'}", "trash")
    with pytest.raises(storage.StorageError):
        store.act(f"path:{home / 'Development' / '..' / 'Documents'}", "trash")
    with pytest.raises(KeyError):
        store.act(f"path:{home / 'nope'}", "trash")
    before = store.sizes[str(home)]
    store.act(f"path:{store.repo / 'node_modules'}", "trash")
    _wait(store)
    assert store.moved == ["node_modules"] and store.results[0]["ok"]
    assert store.sizes[str(home)] < before


def test_finder_items_are_rechecked(store, home, monkeypatch):
    p = store.repo / "dist"
    store.finders = {"junk": {"id": "junk", "title": "t", "message": None, "items": [
        storage._item(f"junk:{p}", p, "app/dist", 10, "", bulk=True),
        storage._item(f"junk:{store.repo / 'build'}", store.repo / "build", "app/build", 10, "", bulk=True)]}}
    with pytest.raises(KeyError):
        store.act("junk:/etc", "trash")                     # not listed
    with pytest.raises(storage.StorageError):
        store.act(f"junk:{store.repo / 'build'}", "trash")  # tracked by git now: refused
    with pytest.raises(storage.StorageError):
        store.act("finder:junk", "trash")                   # bulk stops on the same check
    store.finders["junk"]["items"].pop()
    store.act("finder:junk", "trash")
    _wait(store)
    assert store.moved == ["dist"] and store.finders["junk"]["items"] == []


def test_api_is_local_only(tmp_path):
    import json

    from fastapi.testclient import TestClient

    from fltdck.config import Config
    from fltdck.server import create_app
    cache = tmp_path / "snap.json"
    cache.write_text(json.dumps({"generated_at": "t", "summary": {}, "rows": [], "github_repos": [], "local_repos": []}),
                     encoding="utf-8")
    app = create_app(Config(scan_roots=[tmp_path], cache_path=cache, claude_dir=tmp_path / "c", token="t"))
    lan = TestClient(app, client=("192.168.1.9", 1), headers={"X-Token": "t"})
    for r in (lan.get("/api/storage"), lan.get("/api/storage/browse"), lan.post("/api/storage/scan"),
              lan.post("/api/storage/act", json={"key": "trash:empty", "action": "empty"})):
        assert r.status_code == 403
    local = TestClient(app, client=("127.0.0.1", 1))
    assert local.post("/api/storage/act", json={"key": "junk:/nope", "action": "trash"}).status_code == 404
    assert local.get("/api/storage/browse", params={"path": "/"}).status_code == 400


def test_tree_sizes_never_opens_skipped_folders(home, monkeypatch):
    (home / "Documents" / "secret").mkdir()
    (home / "Library" / "Containers" / "app").mkdir(parents=True)
    (home / "Library" / "Caches" / "big").write_bytes(b"x" * 100_000)
    opened = []
    real = storage.du
    monkeypatch.setattr(storage, "du", lambda p, d, **k: (opened.append(p), real(p, d, **k))[1])
    sizes = storage.tree_sizes(home, 4, {home / "Documents", home / "Library" / "Containers"})
    assert not any(storage._inside(p, home / "Documents") or storage._inside(p, home / "Library" / "Containers")
                   for p in opened)
    assert sizes[str(home / "Library" / "Caches")] >= 100_000 and sizes[str(home)] >= 100_000
    assert str(home / "Documents") not in sizes


def test_private_folders_need_measure(home, monkeypatch):
    monkeypatch.setattr(storage, "PRIVATE", ("Documents",))
    (home / "Documents" / "secret").mkdir()
    s = storage.Storage({}, skip=[], root=home, state_path=home / "state.json")
    assert home / "Documents" in s.private_skip()
    with pytest.raises(storage.StorageError):
        s.browse(str(home / "Documents"))
    s.act("private:Documents", "measure")
    _wait(s)
    assert "Documents" in s.allowed and s.browse(str(home / "Documents"))["entries"][0]["name"] == "secret"
    assert storage.Storage({}, skip=[], root=home, state_path=home / "state.json").allowed == {"Documents"}
    with pytest.raises(KeyError):
        s.act("private:Library", "measure")


@pytest.mark.skipif(os.name == "nt", reason="uses du")
def test_du_streams_big_files_and_gives_up_when_stalled(home, tmp_path, monkeypatch):
    (home / "Library" / "Caches" / "blob").write_bytes(b"x" * 300_000)
    big: list[str] = []
    sizes = storage.du(home, 2, big=big, big_min=200_000)
    assert sizes[str(home / "Library" / "Caches")] >= 300_000 and str(home / "Library") in sizes
    assert big == [str(home / "Library" / "Caches" / "blob")]
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "du").write_text("#!/bin/sh\necho '4\t'\"$4\"\nsleep 30\n", encoding="utf-8")
    (fake / "du").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    t = time.monotonic()
    with pytest.raises(storage.StorageError, match="stalled"):
        storage.du(home, 1, stall=1)
    assert time.monotonic() - t < 10
    slow: list[str] = []
    storage.tree_sizes(home, 2, set(), slow, stall=1)
    assert len(slow) >= 1


@pytest.mark.skipif(os.name == "nt", reason="uses du")
def test_scan_progress_counts_bytes_against_the_last_total(home, monkeypatch):
    monkeypatch.setattr(storage, "find_big_files", lambda *a: [])
    (home / "Library" / "Caches" / "blob").write_bytes(b"x" * 400_000)
    (home / "loose").write_bytes(b"x" * 100_000)
    prog = storage.ScanProgress(home)
    sizes = storage.tree_sizes(home, 4, set(), progress=prog)
    assert prog.done == sizes[str(home)] and prog.as_dict()["fraction"] is None   # first scan: no estimate
    s = storage.Storage({}, skip=[], root=home, state_path=home.parent / "state.json")
    seen = []
    real = storage.du
    monkeypatch.setattr(storage, "du", lambda *a, **k: (seen.append(s.overview()["progress"]), real(*a, **k))[1])
    s.scan()
    assert seen[0]["phase"] == "measuring" and seen[0]["fraction"] is None and s.overview()["progress"] is None
    seen.clear()
    s.scan("full")                                             # second scan measures against the first one's total
    assert seen[0]["expected"] == s.sizes[str(home)] and 0 <= seen[-1]["fraction"] < 0.95


@pytest.fixture
def changelog(monkeypatch):
    """A fake macOS change log: tests say which folders changed."""
    log = {"id": 100, "dirs": set(), "gap": False}
    monkeypatch.setattr(storage.platform, "fs_event_id", lambda root=None: log["id"])
    monkeypatch.setattr(storage.platform, "changed_dirs", lambda root, since: (set(log["dirs"]), log["gap"]))
    return log


def _tree(home):
    (home / "Development" / "app" / "src").mkdir(parents=True)
    (home / "Development" / "app" / "src" / "a.bin").write_bytes(b"x" * 200_000)
    (home / "Development" / "app" / "deep" / "er" / "still" / "more").mkdir(parents=True)
    (home / "Development" / "old").mkdir()
    (home / "Development" / "old" / "o.bin").write_bytes(b"x" * 300_000)


@pytest.mark.skipif(os.name == "nt", reason="uses du")
def test_delta_rescan_only_measures_what_changed(home, monkeypatch, changelog):
    monkeypatch.setattr(storage, "find_big_files", lambda *a: [])
    _tree(home)
    s = storage.Storage({}, skip=[], root=home, state_path=home.parent / "state.json")
    s.scan()
    assert s.last_scan["kind"] == "full" and s.event_id == 100
    full = dict(s.sizes)
    dev = home / "Development"
    # Changes: a file grows deep down (depth 6), a folder is added, one is removed, a file appears in Development.
    more = dev / "app" / "deep" / "er" / "still" / "more"
    (more / "m.bin").write_bytes(b"x" * 500_000)
    (dev / "app" / "new").mkdir()
    (dev / "app" / "new" / "n.bin").write_bytes(b"x" * 100_000)
    import shutil
    shutil.rmtree(dev / "old")
    (dev / "loose.bin").write_bytes(b"x" * 50_000)
    changelog.update(id=200, dirs={str(more), str(dev / "app"), str(dev / "app" / "new"), str(dev), str(dev / "old")})
    opened = []
    real = storage.du
    monkeypatch.setattr(storage, "du", lambda p, d, **k: (opened.append(str(p)), real(p, d, **k))[1])
    s.scan()
    assert s.last_scan["kind"] == "delta" and s.event_id == 200
    assert str(dev / "app" / "src") not in opened and str(dev / "app" / "src") in s.sizes   # unchanged: kept
    assert str(dev / "old") not in s.sizes
    # Same numbers as measuring everything again.
    again = storage.tree_sizes(home, storage.DU_DEPTH, s.private_skip())
    for k in (str(home), str(dev), str(dev / "app"), str(dev / "app" / "new"), str(dev / "app" / "deep" / "er")):
        assert s.sizes[k] == again[k], k
    assert s.sizes[str(home)] > full[str(home)] - 300_000
    # Saved: a new service picks it up without scanning.
    t = storage.Storage({}, skip=[], root=home, state_path=home.parent / "state.json")
    assert t.sizes == s.sizes and t.event_id == 200 and t.scanned_at == s.scanned_at


@pytest.mark.skipif(os.name == "nt", reason="uses du")
def test_gap_in_the_change_log_means_a_full_scan(home, monkeypatch, changelog):
    monkeypatch.setattr(storage, "find_big_files", lambda *a: [])
    _tree(home)
    s = storage.Storage({}, skip=[], root=home, state_path=home.parent / "state.json")
    s.scan()
    changelog.update(id=300, gap=True)
    s.scan()
    assert s.last_scan["kind"] == "full" and s.event_id == 300
    monkeypatch.setattr(storage.platform, "changed_dirs", lambda root, since: None)   # no change log: full too
    s.scan()
    assert s.last_scan["kind"] == "full"
    s.scan("folder", str(home / "Development"))
    assert s.last_scan == {**s.last_scan, "kind": "folder", "changed": 1}
    with pytest.raises(storage.StorageError):
        s._scan("folder", str(home.parent))


@pytest.mark.skipif(os.name == "nt", reason="uses du")
def test_deep_change_only_relists_the_smallest_known_folder(home, monkeypatch, changelog):
    monkeypatch.setattr(storage, "find_big_files", lambda *a: [])
    monkeypatch.setattr(storage, "KEEP_DIRS", 150_000)
    sims = home / "Library" / "Developer" / "Sims" / "Devices"            # depth 4
    busy = sims / "A" / "data" / "Containers" / "app"                     # depth 8: big, so its size is kept
    quiet = sims / "B" / "data"
    busy.mkdir(parents=True)
    quiet.mkdir(parents=True)
    (busy / "db").write_bytes(b"x" * 200_000)
    (quiet / "big").write_bytes(b"x" * 400_000)
    s = storage.Storage({}, skip=[], root=home, state_path=home.parent / "state.json")
    s.scan()
    assert str(busy) in s.sizes and str(quiet) in s.sizes
    (busy / "tmp").mkdir()
    (busy / "tmp" / "log").write_bytes(b"x" * 50_000)
    changelog.update(id=500, dirs={str(busy / "tmp"), str(busy)})
    opened = []
    real = storage.du
    monkeypatch.setattr(storage, "du", lambda p, d, **k: (opened.append(str(p)), real(p, d, **k))[1])
    s.scan()
    assert s.last_scan["changed"] == 1 and all(storage._inside(storage.Path(o), busy) for o in opened)   # not Devices
    again = storage.tree_sizes(home, storage.DU_DEPTH, s.private_skip(), keep_dirs=150_000)
    for k in (str(busy), str(sims), str(home)):
        assert s.sizes[k] == again[k], k
