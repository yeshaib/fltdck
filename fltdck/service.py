"""`fltdck service install|uninstall|restart|status|logs`: run fltdck in the background at login.

- macOS: a launchd user agent (~/Library/LaunchAgents/dev.fltdck.agent.plist)
- Linux: a systemd user unit (~/.config/systemd/user/fltdck.service)
- Windows: a Task Scheduler task ("fltdck"), started hidden at logon

All three restart fltdck if it crashes. The service runs the same Python that is running this command
(e.g. the `uv tool install fltdck` environment), so upgrades only need `fltdck service restart`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from xml.sax.saxutils import escape

from . import osplatform as platform

LABEL = "dev.fltdck.agent"   # launchd label
UNIT = "fltdck.service"      # systemd unit
TASK = "fltdck"              # Windows task name


class ServiceError(Exception):
    pass


def log_file() -> Path:
    return platform.log_dir() / "fltdck.log"


def serve_command(config: str | None) -> list[str]:
    """How the service starts fltdck: this interpreter, so it uses this install's environment."""
    py = sys.executable
    if platform.IS_WINDOWS:
        pyw = Path(py).with_name("pythonw.exe")  # no console window
        py = str(pyw) if pyw.exists() else py
        cmd = [py, "-X", "utf8", "-m", "fltdck"]
    else:
        cmd = [py, "-m", "fltdck"]
    if config:
        cmd += ["--config", config]
    cmd += ["serve"]
    if platform.IS_WINDOWS:
        cmd += ["--log-file", str(log_file())]
    return cmd


# --- file generators (pure: unit-tested on every OS)

def launchd_plist(cmd: list[str], log: Path, path_env: str) -> str:
    args = "\n".join(f"    <string>{escape(a)}</string>" for a in cmd)
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key><string>{escape(path_env)}</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>{escape(str(log))}</string>
  <key>StandardErrorPath</key><string>{escape(str(log))}</string>
</dict>
</plist>
"""


def systemd_unit(cmd: list[str], path_env: str) -> str:
    exec_start = " ".join(_systemd_quote(a) for a in cmd)
    return f"""[Unit]
Description=fltdck dashboard
After=network-online.target

[Service]
ExecStart={exec_start}
Environment=PATH={path_env}
Environment=PYTHONUNBUFFERED=1
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
"""


def _systemd_quote(a: str) -> str:
    return f'"{a}"' if any(c in a for c in ' "\\') else a


def windows_task_xml(cmd: list[str], user: str) -> str:
    exe, args = cmd[0], subprocess.list2cmdline(cmd[1:])
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>fltdck dashboard</Description></RegistrationInfo>
  <Triggers><LogonTrigger><Enabled>true</Enabled><UserId>{escape(user)}</UserId></LogonTrigger></Triggers>
  <Principals><Principal id="Author"><UserId>{escape(user)}</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <RestartOnFailure><Interval>PT1M</Interval><Count>999</Count></RestartOnFailure>
    <Hidden>true</Hidden>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author"><Exec><Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments></Exec></Actions>
</Task>
"""


# --- per-OS operations

def _run(cmd: list[str], check: bool = True, dry: bool = False) -> subprocess.CompletedProcess | None:
    if dry:
        print("  $ " + subprocess.list2cmdline(cmd))
        return None
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode != 0:
        raise ServiceError(f"{' '.join(cmd[:3])} failed: {(r.stderr or r.stdout).strip()}")
    return r


def _write(path: Path, text: str, dry: bool, encoding: str = "utf-8") -> None:
    if dry:
        print(f"--- {path}\n{text}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding=encoding)


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def unit_path() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd" / "user" / UNIT


def install(config: str | None = None, dry: bool = False) -> None:
    cmd = serve_command(config)
    if not dry:
        platform.log_dir().mkdir(parents=True, exist_ok=True)
    path_env = platform.tool_env()["PATH"]
    if platform.IS_MAC:
        domain = f"gui/{os.getuid()}"
        _write(plist_path(), launchd_plist(cmd, log_file(), path_env), dry)
        # bootout returns before the old instance is gone; bootstrapping too early fails with error 5
        if dry or _run(["launchctl", "print", f"{domain}/{LABEL}"], check=False).returncode == 0:
            _run(["launchctl", "bootout", f"{domain}/{LABEL}"], check=False, dry=dry)
            for _ in range(50 if not dry else 0):
                if _run(["launchctl", "print", f"{domain}/{LABEL}"], check=False).returncode != 0:
                    break
                time.sleep(0.2)
        _run(["launchctl", "enable", f"{domain}/{LABEL}"], check=False, dry=dry)
        for attempt in range(5 if not dry else 1):
            r = _run(["launchctl", "bootstrap", domain, str(plist_path())], check=False, dry=dry)
            if dry or r.returncode == 0:
                break
            if attempt == 4:
                raise ServiceError(f"launchctl bootstrap failed: {r.stderr.strip()}")
            time.sleep(1)
        _run(["launchctl", "kickstart", "-k", f"{domain}/{LABEL}"], check=False, dry=dry)
    elif platform.IS_WINDOWS:
        user = f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
        xml_file = platform.data_dir() / "task.xml"
        _write(xml_file, windows_task_xml(cmd, user), dry, encoding="utf-16")  # schtasks expects UTF-16
        _run(["schtasks", "/Create", "/TN", TASK, "/XML", str(xml_file), "/F"], dry=dry)
        _run(["schtasks", "/Run", "/TN", TASK], dry=dry)
    else:
        _write(unit_path(), systemd_unit(cmd, path_env), dry)
        _run(["systemctl", "--user", "daemon-reload"], dry=dry)
        _run(["systemctl", "--user", "enable", "--now", UNIT], dry=dry)
        _run(["systemctl", "--user", "restart", UNIT], dry=dry)


def uninstall(dry: bool = False) -> None:
    if platform.IS_MAC:
        _run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], check=False, dry=dry)
        if not dry:
            plist_path().unlink(missing_ok=True)
    elif platform.IS_WINDOWS:
        _run(["schtasks", "/End", "/TN", TASK], check=False, dry=dry)
        _run(["schtasks", "/Delete", "/TN", TASK, "/F"], check=False, dry=dry)
    else:
        _run(["systemctl", "--user", "disable", "--now", UNIT], check=False, dry=dry)
        if not dry:
            unit_path().unlink(missing_ok=True)
            _run(["systemctl", "--user", "daemon-reload"], check=False)


def restart() -> None:
    if platform.IS_MAC:
        _run(["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/{LABEL}"])
    elif platform.IS_WINDOWS:
        _run(["schtasks", "/End", "/TN", TASK], check=False)
        _run(["schtasks", "/Run", "/TN", TASK])
    else:
        _run(["systemctl", "--user", "restart", UNIT])


def installed() -> bool:
    if platform.IS_MAC:
        return plist_path().exists()
    if platform.IS_WINDOWS:
        return _run(["schtasks", "/Query", "/TN", TASK], check=False).returncode == 0
    return unit_path().exists()


def health(port: int) -> dict | None:
    """fltdck's status if fltdck answers on this port; {"other": True} if something else holds the port."""
    try:
        import json
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
            data = json.loads(r.read())
    except (OSError, ValueError):
        return None
    if (data.get("server") or {}).get("app") != "fltdck":
        return {"other": True}
    return data


def wait_healthy(port: int, seconds: float = 20) -> dict | None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        h = health(port)
        if h and not h.get("other"):
            return h
        time.sleep(0.5)
    return None


def logs(lines: int = 40) -> str:
    if not (platform.IS_MAC or platform.IS_WINDOWS):  # systemd keeps the log in the journal
        r = _run(["journalctl", "--user", "-u", UNIT, "-n", str(lines), "--no-pager"], check=False)
        return (r.stdout or r.stderr) if r else ""
    try:
        return "".join(log_file().read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)[-lines:])
    except OSError:
        return f"(no log yet at {log_file()})"


def linger_hint() -> str | None:
    """On Linux, user services stop at logout unless lingering is enabled."""
    if platform.IS_WINDOWS or platform.IS_MAC:
        return None
    user = os.environ.get("USER", "")
    r = subprocess.run(["loginctl", "show-user", user, "-p", "Linger"], capture_output=True, text=True, encoding="utf-8",
                       errors="replace")
    if "Linger=yes" in r.stdout:
        return None
    return f"To keep fltdck running when you're logged out: sudo loginctl enable-linger {user}"
