import json

from fltdck import version


def test_checkout_version_is_numeric():
    v = version.checkout_version()
    assert v and all(p.isdigit() for p in v.split(".")) and len(v.split(".")) == 3
    assert version.build_info()["label"] == version.build_info()["version"]


def test_project_version_script_matches(tmp_path):
    import subprocess
    import sys
    from pathlib import Path
    root = Path(version.__file__).resolve().parent.parent
    out = subprocess.run([sys.executable, str(root / "scripts" / "project_version.py")], capture_output=True, text=True).stdout.strip()
    assert out == version.checkout_version()


def test_parse_compare():
    assert version.parse_compare({"ahead_by": 0, "behind_by": 0})["status"] == "latest"
    r = version.parse_compare({"ahead_by": 3, "behind_by": 0, "commits": [{"sha": "aaa"}, {"sha": "bbbbbbbbb"}]})
    assert r == {"status": "behind", "behind": 3, "ahead": 0, "latest_commit": "bbbbbbb"}


def test_check_updates(monkeypatch):
    monkeypatch.setattr(version, "_info", {"version": "0.1.0", "commit": "abc1234", "commit_full": "abc1234ffff",
                                           "dirty": False, "commit_date": None, "built_at": None, "label": "0.1.0"})
    calls = []

    def gh(args, timeout=0):
        calls.append(args[1])
        if "releases/latest" in args[1]:
            raise RuntimeError("HTTP 404: Not Found")
        return json.dumps({"ahead_by": 2, "behind_by": 0, "commits": [{"sha": "f00dbabe123"}]})

    r = version.check_updates(gh)
    assert r["status"] == "behind" and r["behind"] == 2 and r["latest_commit"] == "f00dbab"
    assert f"repos/{version.REPO}/compare/abc1234ffff...main" in calls
    assert version.update_status()["behind"] == 2

    def gh_missing(args, timeout=0):
        raise RuntimeError("gh: No commit found for SHA: abc1234ffff (HTTP 404)")
    assert version.check_updates(gh_missing)["status"] == "unpushed"


def test_status_reports_build(tmp_path):
    from fastapi.testclient import TestClient
    from fltdck.config import Config
    from fltdck.server import create_app
    app = create_app(Config(scan_roots=[tmp_path], cache_path=tmp_path / "s.json", claude_dir=tmp_path / "c"))
    s = TestClient(app, client=("127.0.0.1", 1)).get("/api/status").json()["server"]
    assert s["label"].startswith(s["version"]) and "update" in s
