"""Find the Claude Code CLI and report setup status for the app's checklist.

Only documented behaviour is relied on:
- the native installer puts the launcher at ~/.local/bin/claude
- `claude --version` prints the version
- `claude remote-control --help` errors when the account isn't eligible for Remote Control
- `remoteControlAtStartup` in ~/.claude/settings.json turns on auto-connect for new sessions
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import osplatform as platform


INSTALL_NATIVE = "curl -fsSL https://claude.ai/install.sh | bash"
INSTALL_BREW = "brew install --cask claude-code"

_cache: dict = {}
_lock = threading.Lock()


def find_cli(override: str | None = None) -> str | None:
    if override:
        p = os.path.expanduser(override)
        return p if os.access(p, os.X_OK) else None
    for p in platform.claude_candidates():
        if os.access(p, os.X_OK):
            return p
    return shutil.which("claude", path=cli_env()["PATH"])


def cli_env() -> dict:
    return platform.tool_env()


def _run(args: list[str], timeout: float = 30) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=cli_env(),
                           stdin=subprocess.DEVNULL)
        return r.returncode, (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return -1, "timed out"
    except OSError as e:
        return -1, str(e)


def remote_control_accepted(claude_dir: Path) -> bool:
    """Claude Code records that its one-time "Enable Remote Control?" dialog was answered (in ~/.claude.json,
    next to ~/.claude). Not a documented field: treat a missing or unreadable file as "not yet"."""
    try:
        data = json.loads((claude_dir.parent / ".claude.json").read_text(encoding="utf-8"))
        return bool(data.get("remoteDialogSeen"))
    except (OSError, ValueError, AttributeError):
        return False


def remote_control_at_startup(claude_dir: Path) -> bool | None:
    try:
        return json.loads((claude_dir / "settings.json").read_text(encoding="utf-8")).get("remoteControlAtStartup")
    except (OSError, ValueError, AttributeError):
        return None


def status(claude_dir: Path, override: str | None = None, max_age: float = 60, force: bool = False) -> dict:
    """Setup checklist state. Eligibility spawns the CLI, so results are cached for `max_age` seconds."""
    with _lock:
        cached = _cache.get("status")
        if cached and not force and time.monotonic() - cached[0] < max_age:
            return cached[1]
    path = find_cli(override)
    out: dict = {"installed": bool(path), "path": path, "version": None, "eligible": None, "eligible_detail": None,
                 "remote_control_at_startup": remote_control_at_startup(claude_dir),
                 "install_commands": {"native": INSTALL_NATIVE, "homebrew": INSTALL_BREW},
                 "homebrew_available": bool(shutil.which("brew", path=cli_env()["PATH"]))}
    if path:
        code, text = _run([path, "--version"], timeout=20)
        out["version"] = text.splitlines()[0] if code == 0 and text else None
        code, text = _run([path, "remote-control", "--help"], timeout=30)
        out["eligible"] = code == 0
        if code != 0:
            out["eligible_detail"] = text.splitlines()[-1][:300] if text else f"exit {code}"
    with _lock:
        _cache["status"] = (time.monotonic(), out)
    return out
