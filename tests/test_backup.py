import os
import subprocess
from pathlib import Path

import pytest

from fltdck import backup

ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
       "PATH": os.environ["PATH"], "GIT_CONFIG_GLOBAL": os.devnull}


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True,
                          env={**ENV, "HOME": str(cwd)}).stdout


def state(repo):
    """Everything a backup must not change: HEAD, branches, index, and working tree contents."""
    files = {str(p.relative_to(repo)): p.read_bytes() for p in sorted(repo.rglob("*"))
             if p.is_file() and ".git" not in p.parts}
    return (git(repo, "rev-parse", "HEAD") if (repo / ".git" / "refs" / "heads" / "main").exists() else None,
            git(repo, "branch", "-a"), (repo / ".git" / "index").read_bytes() if (repo / ".git" / "index").exists() else b"",
            files)


@pytest.fixture
def work(tmp_path):
    repo = tmp_path / "My Game"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "main.py").write_text("print(1)\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "first")
    (repo / "main.py").write_text("print(2)\n")          # modified
    (repo / "new.txt").write_text("hello")               # untracked
    (repo / ".env").write_text("TOKEN=abc")              # secret-looking
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "i.js").write_text("//")
    (repo / "staged.txt").write_text("s")
    git(repo, "add", "staged.txt")                        # something already staged
    return repo


def fake_github(tmp_path):
    created = {}

    def create(full_name, private, description):
        bare = tmp_path / "gh" / (full_name.replace("/", "__") + ".git")
        subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
        created[full_name] = {"private": private, "path": bare}
        return str(bare)
    return create, created


def test_preview_flags_and_names(work):
    p = backup.preview(str(work), "me", exists=lambda full: full == "me/My-Game")
    assert p["name_taken"] == "me/My-Game" and p["suggested_name"] == "My-Game-backup"
    by_path = {e["path"]: e for e in p["uncommitted"]}
    assert "secret" in by_path[".env"]["flags"]
    assert "junk" in by_path["node_modules/"]["flags"] and by_path["node_modules/"]["is_dir"]
    assert by_path["main.py"]["status"] == "modified" and by_path["new.txt"]["flags"] == []
    assert p["commits"] == 1 and p["branch"] == "main" and p["remote_name"] == "origin"


def test_backup_pushes_history_and_selected_files_without_touching_working_copy(work, tmp_path):
    before = state(work)
    create, created = fake_github(tmp_path)
    res = backup.run(str(work), name="My-Game", owner="me", private=True, include=["main.py", "new.txt"],
                     description=None, create_repo=create)
    assert created["me/My-Game"]["private"] is True
    after = state(work)
    assert after[0] == before[0] and after[2] == before[2] and after[3] == before[3]   # HEAD, index, files
    bare = created["me/My-Game"]["path"]
    branches = git(bare, "branch", "--format=%(refname:short)").split()
    assert "main" in branches and any(b.startswith("backup/") for b in branches)
    snap = next(b for b in branches if b.startswith("backup/"))
    tree = git(bare, "ls-tree", "-r", "--name-only", snap).split()
    assert sorted(tree) == ["main.py", "new.txt"]                   # .env, node_modules, staged.txt excluded
    assert git(bare, "show", f"{snap}:main.py") == "print(2)\n"     # the uncommitted version
    assert git(bare, "show", "main:main.py") == "print(1)\n"        # history as committed
    assert git(work, "rev-parse", "--abbrev-ref", "main@{upstream}").strip() == "origin/main"
    assert res["branches"][0] == "main" and res["backup_commit"]


def test_repo_without_commits_needs_selection(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "a.txt").write_text("a")
    create, created = fake_github(tmp_path)
    with pytest.raises(backup.BackupError, match="no commits"):
        backup.run(str(repo), name="fresh", owner="me", private=True, include=[], description=None, create_repo=create)
    assert created == {}                                           # nothing created on failure
    res = backup.run(str(repo), name="fresh", owner="me", private=True, include=["a.txt"], description=None,
                     create_repo=create)
    assert res["branches"][0].startswith("backup/")
    assert not (repo / ".git" / "refs" / "heads" / "main").exists()   # local branch still unborn


def test_existing_origin_uses_github_remote_name(work):
    git(work, "remote", "add", "origin", "https://gitlab.com/me/x.git")
    assert backup.preview(str(work), "me", exists=lambda f: False)["remote_name"] == "github"


def test_rejects_bad_names_and_oversized_history(work, tmp_path, monkeypatch):
    create, created = fake_github(tmp_path)
    with pytest.raises(backup.BackupError, match="letters"):
        backup.run(str(work), name="bad name", owner="me", private=True, include=[], description=None,
                   create_repo=create)
    monkeypatch.setattr(backup, "GITHUB_FILE_LIMIT", 5)
    with pytest.raises(backup.BackupError, match="100 MB"):
        backup.run(str(work), name="ok", owner="me", private=True, include=[], description=None, create_repo=create)
    assert created == {}


def test_suggest_name():
    assert backup.suggest_name("My Game V3") == "My-Game-V3"
    assert backup.suggest_name("  weird//name!! ") == "weird-name"


def test_classify_local_config():
    assert "local" in backup.classify(".claude/")
    assert "local" in backup.classify("app/.claude/settings.local.json")
    assert backup.classify("src/main.py") == []
