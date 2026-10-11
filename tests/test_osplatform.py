import os
import re
from pathlib import Path

import pytest

from fltdck import osplatform

SRC = Path(__file__).resolve().parent.parent / "fltdck"


@pytest.fixture
def windows(monkeypatch, tmp_path):
    monkeypatch.setattr(osplatform, "IS_WINDOWS", True)
    monkeypatch.setattr(osplatform, "IS_MAC", False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppData" / "Local"))
    monkeypatch.setenv("ProgramFiles", r"C:\Program Files")


def test_windows_paths_and_defaults(windows, tmp_path):
    assert osplatform.claude_candidates()[0].endswith(os.path.join(".local", "bin", "claude.exe"))
    assert osplatform.log_dir() == tmp_path / "AppData" / "Local" / "fltdck" / "logs"
    assert "~/source/repos" in osplatform.COMMON_ROOTS
    assert osplatform.pty_default() is False
    assert osplatform.pty_wrap(["claude", "remote-control"]) == ["claude", "remote-control"]
    assert any("GitHub CLI" in d for d in osplatform.extra_bin_dirs())


def test_tool_env_uses_os_pathsep():
    env = osplatform.tool_env({"PATH": "/usr/bin"})
    parts = env["PATH"].split(os.pathsep)
    assert parts[-1] == "/usr/bin" and len(parts) > 2


def test_mac_defaults():
    if not osplatform.IS_MAC:
        pytest.skip("macOS only")
    assert osplatform.pty_wrap(["x"])[0] == "/usr/bin/script"
    assert osplatform.log_dir().parts[-3:] == ("Library", "Logs", "fltdck")


def test_pid_alive_posix():
    if osplatform.IS_WINDOWS:
        pytest.skip("posix")
    assert osplatform.pid_alive(os.getpid())
    assert not osplatform.pid_alive(0) and not osplatform.pid_alive(2 ** 22 + 12345)


def test_normpath_is_stable():
    assert osplatform.normpath("/tmp/../tmp") == osplatform.normpath("/tmp")


# --- guards: keep Windows support from regressing during macOS-only work

def _sources():
    for p in SRC.glob("*.py"):
        if p.name != "osplatform.py":
            yield p, p.read_text(encoding="utf-8")


def test_no_os_specific_calls_outside_osplatform():
    banned = [r"\bos\.kill\(", r"\bkillpg\b", r"/opt/homebrew", r"/usr/bin/script", r"Library/Logs",
              r"start_new_session", r'\["open"', r"signal\.SIG"]
    hits = [f"{p.name}: {pat}" for p, s in _sources() for pat in banned
            if re.search(pat, re.sub(r"#.*", "", s))]
    assert not hits, hits


def test_all_text_io_is_explicit_utf8():
    hits = []
    for p, s in _sources():
        for pat in (r"\.read_text\(\)", r"\.write_text\([^\n]*\)\n", r"text=True(?!, encoding)"):
            for m in re.finditer(pat, s):
                if "encoding" not in m.group(0):
                    hits.append(f"{p.name}: {m.group(0)[:60]}")
    assert not hits, hits


def test_default_scan_roots_detects_existing(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on Windows
    (tmp_path / "Development").mkdir()
    (tmp_path / "src").mkdir()
    assert osplatform.default_scan_roots() == ["~/Development", "~/src"]
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("HOME", str(empty))
    monkeypatch.setenv("USERPROFILE", str(empty))
    assert osplatform.default_scan_roots() == ["~/code", "~/Projects"]      # nothing found: sensible defaults


def test_mac_protected_folders_never_auto_detected(monkeypatch, tmp_path):
    monkeypatch.setattr(osplatform, "IS_MAC", True)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Path.home() on Windows
    (tmp_path / "Documents" / "GitHub").mkdir(parents=True)
    (tmp_path / "code").mkdir()
    assert osplatform.default_scan_roots() == ["~/code"]
    assert osplatform.is_mac_protected("~/Documents/GitHub") and not osplatform.is_mac_protected("~/Documentsx")
