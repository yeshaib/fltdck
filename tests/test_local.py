import os
import subprocess
from pathlib import Path

import pytest

from fltdck.local import find_repos, inspect_repo, parse_status


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "PATH": os.environ["PATH"],
                        "GIT_CONFIG_GLOBAL": os.devnull, "HOME": str(cwd)})


def make_repo(path: Path, commit=True) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    if commit:
        (path / "f.txt").write_text("x")
        git(path, "add", ".")
        git(path, "commit", "-qm", "init")
    return path


def test_parse_status_full():
    out = "\0".join([
        "# branch.oid abcdef1234567890",
        "# branch.head main",
        "# branch.upstream origin/main",
        "# branch.ab +2 -3",
        "1 .M N... 100644 100644 100644 a b file1",
        "2 R. N... 100644 100644 100644 a b R100 new", "old",
        "u UU N... 1 2 3 4 a b c conflict",
        "? new.txt",
        "",
    ])
    s = parse_status(out)
    assert s["branch"] == "main" and not s["detached"]
    assert (s["ahead"], s["behind"]) == (2, 3)
    assert (s["modified"], s["untracked"], s["conflicts"]) == (2, 1, 1)


def test_parse_status_detached_and_gone_upstream():
    s = parse_status("# branch.oid abc\0# branch.head (detached)\0")
    assert s["detached"] and s["branch"] is None and s["ahead"] is None
    s = parse_status("# branch.oid abc\0# branch.head main\0# branch.upstream origin/main\0")
    assert s["upstream_gone"]


def test_find_repos_skips_and_depth(tmp_path):
    make_repo(tmp_path / "a")
    make_repo(tmp_path / "group" / "b")
    make_repo(tmp_path / "node_modules" / "dep")
    make_repo(tmp_path / ".hidden" / "c")
    make_repo(tmp_path / "x" / "y" / "z" / "deep")
    found = [Path(r["path"]).name for r in find_repos([tmp_path], 2, {"node_modules"})]
    assert found == ["a", "b"]


def test_submodule_not_double_counted(tmp_path):
    lib = make_repo(tmp_path / "src" / "lib")
    app = make_repo(tmp_path / "root" / "app")
    git(app, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "vendor/lib")
    found = find_repos([tmp_path / "root"], 4, set())
    assert [Path(r["path"]).name for r in found] == ["app"]


def test_inspect_no_remote_detached_empty(tmp_path):
    r = make_repo(tmp_path / "r")
    info = inspect_repo(str(r))
    assert info["branch"] == "main" and info["remotes"] == {} and info["upstream"] is None
    assert info["ahead"] is None and info["last_commit_msg"] == "init" and info["dirty"] == 0

    (r / "new.txt").write_text("y")
    (r / "f.txt").write_text("changed")
    git(r, "checkout", "-q", "--detach")
    info = inspect_repo(str(r))
    assert info["detached"] and info["head"] and info["dirty"] == 2

    empty = make_repo(tmp_path / "empty", commit=False)
    info = inspect_repo(str(empty))
    assert info["error"] is None and info["last_commit_date"] is None and info["head"] is None


def test_inspect_remote_and_upstream(tmp_path):
    upstream = make_repo(tmp_path / "up")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", str(upstream), str(clone))
    git(clone, "remote", "add", "gh", "git@github.com:Me/Thing.git")
    (upstream / "f.txt").write_text("new")
    git(upstream, "commit", "-qam", "more")
    git(clone, "fetch", "-q", "origin")
    info = inspect_repo(str(clone))
    assert info["upstream"] == "origin/main"
    assert (info["ahead"], info["behind"]) == (0, 1)
    assert info["github_keys"] == ["me/thing"]


def test_blocked_root_does_not_stall_the_scan(tmp_path, monkeypatch):
    import threading
    import time as _t
    from fltdck import local
    good = make_repo(tmp_path / "good" / "app").parent
    stuck_root = tmp_path / "stuck"
    stuck_root.mkdir()
    release = threading.Event()
    real_walk = local._walk

    def walk(root, *a):
        if root == stuck_root:
            release.wait(30)          # like opendir waiting on a macOS permission prompt
        return real_walk(root, *a)

    monkeypatch.setattr(local, "_walk", walk)
    t0 = _t.monotonic()
    found = local.find_repos([good, stuck_root], 4, set(), timeout=1)
    assert _t.monotonic() - t0 < 5
    assert [Path(r["path"]).name for r in found] == ["app"]
    status = {s["path"]: s["status"] for s in local.root_status([good, stuck_root])}
    assert status == {str(good): "ok", str(stuck_root): "blocked"}
    # while the first walk is still stuck, it isn't retried (no thread pile-up)
    assert local.find_repos([stuck_root], 4, set(), timeout=1) == []
    release.set()
    local._blocked_at.clear()
    _t.sleep(0.2)
    local.find_repos([stuck_root], 4, set(), timeout=1)
    assert local.root_status([stuck_root])[0]["status"] == "ok"


def test_same_repo_through_two_roots_counts_once(tmp_path):
    from fltdck.local import find_repos
    make_repo(tmp_path / "code" / "app")
    (tmp_path / "alias").symlink_to(tmp_path / "code")       # second root pointing at the same folder
    found = find_repos([tmp_path / "code", tmp_path / "alias"], 4, set(), timeout=5)
    assert len(found) == 1
