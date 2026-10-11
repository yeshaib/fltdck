import os
import stat
import time

import pytest

from fltdck import osplatform

pytestmark = pytest.mark.skipif(osplatform.IS_WINDOWS, reason="stand-in CLI is a POSIX shell script")

from fltdck.remote_hosts import HostManager


def fake_cli(tmp_path, body):
    p = tmp_path / "claude"
    p.write_text("#!/bin/sh\n" + body + "\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def wait_for(fn, timeout=8):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "repo"
    (d / ".git").mkdir(parents=True)
    return d


def manager(tmp_path, cli, events=None, **kw):
    return HostManager(tmp_path / "hosts.json", tmp_path / "logs", lambda: cli, use_pty=False,
                       on_event=(lambda *a: events.append(a)) if events is not None else None, **kw)


def test_running_host_reports_url_and_persists(tmp_path, repo):
    cli = fake_cli(tmp_path, 'echo "Session: https://claude.ai/code/session_abc?x=1"; sleep 30')
    m = manager(tmp_path, cli)
    h = m.add(str(repo), "demo", "worktree")
    assert wait_for(lambda: m.list()[0]["status"] == "running")
    assert m.list()[0]["url"] == "https://claude.ai/code/session_abc?x=1"
    assert m.confirmed
    m.shutdown()
    m2 = manager(tmp_path, cli)
    assert [x["name"] for x in m2.list()] == ["demo"] and m2.confirmed


def test_restarts_after_exit_with_backoff(tmp_path, repo):
    cli = fake_cli(tmp_path, 'echo "https://claude.ai/code/s1"; sleep 0.3; exit 1')
    events = []
    m = manager(tmp_path, cli, events, backoff=[0.2], stable_after=0.1)
    m.add(str(repo), "demo", "same-dir")
    assert wait_for(lambda: (m.tick() or True) and m.list()[0]["restarts"] >= 1 and m.list()[0]["status"] == "running")
    assert any(e[0] == "remote.host_restarted" for e in events)
    m.shutdown()


def test_confirmation_prompt_blocks_instead_of_looping(tmp_path, repo):
    cli = fake_cli(tmp_path, 'printf "Enable Remote Control? (y/n) "; read ans; sleep 30')
    events = []
    m = manager(tmp_path, cli, events)
    m.add(str(repo), "demo", "worktree")
    assert wait_for(lambda: m.list()[0]["status"] == "blocked")
    assert "confirmation" in m.list()[0]["detail"] and m.list()[0]["pid"] is None
    assert events[-1][0] == "remote.host_failed"
    m.shutdown()


def test_fast_failures_end_blocked_with_login_hint(tmp_path, repo):
    cli = fake_cli(tmp_path, 'echo "Remote Control requires a claude.ai login. Run /login"; exit 1')
    m = manager(tmp_path, cli, backoff=[0.05], stable_after=60)
    m.add(str(repo), "demo", "same-dir")
    assert wait_for(lambda: (m.tick() or True) and m.list()[0]["status"] == "blocked")
    assert "Sign In" in m.list()[0]["detail"]
    m.shutdown()


def test_stop_start_and_validation(tmp_path, repo):
    cli = fake_cli(tmp_path, 'echo "https://claude.ai/code/s"; sleep 30')
    m = manager(tmp_path, cli)
    h = m.add(str(repo), None, "worktree")
    assert h["name"] == "repo"
    with pytest.raises(ValueError):
        m.add(str(repo), "dup", "worktree")
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ValueError):
        m.add(str(plain), "x", "worktree")          # not a git repo
    assert wait_for(lambda: m.list()[0]["url"])
    stopped = m.stop(h["id"])
    assert stopped["status"] == "stopped" and stopped["url"] is None
    assert wait_for(lambda: m.start(h["id"]) and m.list()[0]["status"] == "running")
    m.remove(h["id"])
    assert m.list() == []
    m.shutdown()


def test_missing_cli_blocks(tmp_path, repo):
    m = manager(tmp_path, None)
    assert m.add(str(repo), "x", "same-dir")["status"] == "blocked"


def test_pty_mode_strips_terminal_codes(tmp_path, repo):
    cli = fake_cli(tmp_path, r'printf "\033[1mReady\033[0m https://claude.ai/code/s_pty\r\n"; sleep 30')
    m = HostManager(tmp_path / "hosts.json", tmp_path / "logs", lambda: cli, use_pty=True)
    m.add(str(repo), "demo", "same-dir")
    assert wait_for(lambda: m.list()[0]["url"] == "https://claude.ai/code/s_pty")
    assert all("\x1b" not in line for line in m.list()[0]["output"])
    m.shutdown()
    assert wait_for(lambda: m.list()[0]["pid"] is None)


def test_backoff_starts_short_and_clears_stale_link(tmp_path, repo):
    cli = fake_cli(tmp_path, 'echo "https://claude.ai/code/s"; sleep 0.2; exit 1')
    m = manager(tmp_path, cli, backoff=[5, 10, 30], stable_after=60)
    m.add(str(repo), "demo", "same-dir")
    assert wait_for(lambda: (m.tick() or True) and m.list()[0]["status"] == "backoff")
    h = m.list()[0]
    assert h["url"] is None and 4 <= h["retry_in"] <= 5
    m.shutdown()
