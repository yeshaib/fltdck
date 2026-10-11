import shutil
import os
import subprocess

import pytest

from fltdck import cleanup

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env={**ENV, "HOME": str(cwd)}).stdout


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / "f").write_text("1")
    git(r, "add", ".")
    git(r, "commit", "-qm", "init")
    git(r, "branch", "merged-feature")                              # merged (same commit)
    git(r, "checkout", "-q", "-b", "unmerged")
    (r / "g").write_text("2")
    git(r, "add", ".")
    git(r, "commit", "-qm", "wip")
    git(r, "checkout", "-q", "main")
    git(r, "worktree", "add", "-q", "-b", "wt-merged", str(tmp_path / "wt1"))       # merged, clean
    git(r, "worktree", "add", "-q", "-b", "wt-dirty", str(tmp_path / "wt2"))
    (tmp_path / "wt2" / "new").write_text("x")                                     # dirty
    git(r, "worktree", "add", "-q", "-b", "wt-gone", str(tmp_path / "wt3"))
    shutil.rmtree(tmp_path / "wt3")              # folder deleted
    return r


def test_scan_classifies(repo, tmp_path):
    res = cleanup.scan_repo(str(repo), in_use=set())
    wt = {os.path.basename(w["path"]): w for w in res["worktrees"]}
    assert wt["wt1"]["removable"] and "merged into main" in wt["wt1"]["reasons"]
    assert not wt["wt2"]["removable"] and wt["wt2"]["dirty"] == 1
    assert wt["wt3"]["prunable"] and not wt["wt3"]["removable"]
    names = {b["name"]: b for b in res["branches"]}
    assert names["merged-feature"]["deletable"] and "unmerged" not in names
    assert "wt-merged" not in names                                  # checked out in a worktree


def test_in_use_blocks_removal(repo, tmp_path):
    busy = {os.path.realpath(tmp_path / "wt1")}
    res = cleanup.scan_repo(str(repo), in_use=busy)
    assert not next(w for w in res["worktrees"] if w["path"].endswith("wt1"))["removable"]
    with pytest.raises(cleanup.CleanupError, match="using"):
        cleanup.remove_worktree(str(repo), str(tmp_path / "wt1"), busy)


def test_safe_actions(repo, tmp_path):
    with pytest.raises(cleanup.CleanupError):
        cleanup.remove_worktree(str(repo), str(tmp_path / "wt2"), set())      # dirty: git refuses
    assert (tmp_path / "wt2" / "new").exists()
    cleanup.remove_worktree(str(repo), str(tmp_path / "wt1"), set())
    assert not (tmp_path / "wt1").exists()
    assert "wt3" in cleanup.prune(str(repo)) or not any(w["path"].endswith("wt3") for w in cleanup.worktrees(str(repo)))
    cleanup.delete_branch(str(repo), "merged-feature")
    with pytest.raises(cleanup.CleanupError):
        cleanup.delete_branch(str(repo), "unmerged")                             # -d refuses unmerged
    with pytest.raises(cleanup.CleanupError):
        cleanup.remove_worktree(str(repo), "/etc", set())                        # not a worktree
