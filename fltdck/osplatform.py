"""Everything that differs between macOS, Windows and Linux lives here.

Callers never branch on the OS themselves. The Windows code uses only the standard library
(ctypes, subprocess flags), so there are no extra dependencies.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"


# --- processes

def pid_alive(pid: int) -> bool:
    """Whether a process exists. Never signals it.

    On POSIX `os.kill(pid, 0)` only checks. On Windows os.kill with any signal other than the two
    CTRL events calls TerminateProcess, so it must not be used there.
    """
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ctypes.get_last_error() == 5  # ERROR_ACCESS_DENIED: exists, not ours
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def new_group_kwargs() -> dict:
    """Popen kwargs that put a child in its own process group, so it can be interrupted as a unit."""
    if IS_WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}


def interrupt(proc: subprocess.Popen) -> None:
    """Ctrl+C-like stop for a process started with new_group_kwargs()."""
    if IS_WINDOWS:
        proc.send_signal(signal.CTRL_BREAK_EVENT)
    else:
        os.killpg(proc.pid, signal.SIGINT)


def kill_tree(proc: subprocess.Popen) -> None:
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        os.killpg(proc.pid, signal.SIGKILL)


def pty_wrap(cmd: list[str]) -> list[str]:
    """Run cmd under a pseudo-terminal where that's possible without extra dependencies."""
    if IS_WINDOWS:
        return cmd  # no stdlib pty; run directly
    if IS_MAC:
        return ["/usr/bin/script", "-q", "/dev/null", *cmd]
    if sys.platform.startswith("linux"):
        return ["script", "-qfec", subprocess.list2cmdline(cmd), "/dev/null"]
    return cmd  # Windows: no stdlib pty; run directly


def pty_default() -> bool:
    return not IS_WINDOWS


# --- tools and paths

def extra_bin_dirs() -> list[str]:
    home = Path.home()
    if IS_WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        return [str(home / ".local" / "bin"), str(pf / "GitHub CLI"), str(pf / "Git" / "cmd"),
                str(local / "Programs" / "Microsoft VS Code" / "bin"), str(home / ".cargo" / "bin")]
    return [str(home / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin"]


def tool_env(base: dict | None = None) -> dict:
    """Environment with the usual install locations of git, gh, claude and code on PATH (services
    such as launchd and Task Scheduler start with a minimal PATH)."""
    env = dict(base or os.environ)
    env["PATH"] = os.pathsep.join([*extra_bin_dirs(), env.get("PATH", "")])
    return env


def claude_candidates() -> list[str]:
    home = Path.home()
    if IS_WINDOWS:
        return [str(home / ".local" / "bin" / "claude.exe")]
    return [str(home / ".local" / "bin" / "claude"), "/opt/homebrew/bin/claude", "/usr/local/bin/claude"]


def tailscale_candidates() -> list[str]:
    """Where the Tailscale apps keep their CLI when it isn't on PATH."""
    if IS_WINDOWS:
        return [str(Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe")]
    return ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale", "/usr/bin/tailscale"]


def cleanup_paths() -> dict[str, Path]:
    """Where developer tools keep caches, simulators and emulators (only the ones that exist are shown)."""
    home = Path.home()
    android = Path(os.environ.get("ANDROID_AVD_HOME") or (home / ".android" / "avd"))
    gradle = Path(os.environ.get("GRADLE_USER_HOME") or (home / ".gradle")) / "caches"
    out = {"android_avd": android, "gradle_caches": gradle}
    if IS_MAC:
        dev = home / "Library" / "Developer"
        out |= {"sim_devices": dev / "CoreSimulator" / "Devices", "derived_data": dev / "Xcode" / "DerivedData",
                "device_support": dev / "Xcode" / "iOS DeviceSupport",
                "docker_disk": home / "Library" / "Containers" / "com.docker.docker" / "Data" / "vms" / "0" / "data" / "Docker.raw"}
    elif IS_WINDOWS:
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        out |= {"docker_disk": local / "Docker" / "wsl" / "disk" / "docker_data.vhdx"}
    return out


def android_tool_dirs() -> list[str]:
    """Android SDK cmdline-tools locations (avdmanager), when they aren't on PATH."""
    home = Path.home()
    sdk = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or str(
        (Path(os.environ.get("LOCALAPPDATA", home)) / "Android" / "Sdk") if IS_WINDOWS
        else (home / "Library" / "Android" / "sdk") if IS_MAC else (home / "Android" / "Sdk"))
    tools = Path(sdk) / "cmdline-tools"
    return [str(p / "bin") for p in sorted(tools.glob("*"), reverse=True)] if tools.is_dir() else []


def docker_candidates() -> list[str]:
    """Where Docker Desktop, OrbStack and distro packages put the docker CLI, if it isn't on PATH."""
    home = Path.home()
    if IS_WINDOWS:
        pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        return [str(pf / "Docker" / "Docker" / "resources" / "bin" / "docker.exe")]
    return [str(home / ".docker" / "bin" / "docker"), str(home / ".orbstack" / "bin" / "docker"),
            "/Applications/Docker.app/Contents/Resources/bin/docker", "/usr/local/bin/docker",
            "/opt/homebrew/bin/docker", "/usr/bin/docker"]


APP = "fltdck"


def config_dir() -> Path:
    """Where config.yaml lives (created on first run)."""
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP
    if IS_WINDOWS:
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP


def data_dir() -> Path:
    """Cache, state and keys (snapshot, events, usage index, federation, Telegram)."""
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP / "data"
    if IS_WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / APP / "data"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP


def log_dir() -> Path:
    if IS_MAC:
        return Path.home() / "Library" / "Logs" / "fltdck"
    if IS_WINDOWS:
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "fltdck" / "logs"
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "fltdck"


COMMON_ROOTS = ["~/Development", "~/Developer", "~/code", "~/Code", "~/dev", "~/src", "~/Projects", "~/projects",
                "~/GitHub", "~/Documents/GitHub", "~/source/repos", "~/workspace", "~/repos", "~/git"]


# Reading these on macOS triggers a permission prompt (and blocks until it's answered), so they're never
# picked automatically there; `fltdck doctor` points them out so users can opt in.
MAC_PROTECTED = ("~/Documents", "~/Desktop", "~/Downloads", "~/Library/Mobile Documents")


def is_mac_protected(root: str) -> bool:
    return IS_MAC and any(root == p or root.startswith(p + "/") for p in MAC_PROTECTED)


def default_scan_roots() -> list[str]:
    """Common code folders that exist on this machine (all of them if none exist yet)."""
    found = [r for r in COMMON_ROOTS if not is_mac_protected(r) and Path(os.path.expanduser(r)).is_dir()]
    seen, unique = set(), []
    for r in found:  # case-insensitive filesystems: ~/code and ~/Code are one folder
        key = same_file_key(os.path.expanduser(r))
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique or ["~/code", "~/Projects"]


def same_file_key(p: str) -> tuple | str:
    """Identity of a file or folder on disk: equal for ~/code and ~/Code on case-insensitive filesystems,
    which path strings (even realpath) don't guarantee."""
    try:
        st = os.stat(p)
        return (st.st_dev, st.st_ino)
    except OSError:
        return normpath(p)


def normpath(p: str) -> str:
    """Canonical form for comparing paths (case-insensitive on Windows)."""
    return os.path.normcase(os.path.realpath(p))


def local_hostname() -> str:
    """Name other machines can use on the local network (macOS: the Bonjour name, e.g. Studio-Mac)."""
    import socket
    if IS_MAC:
        try:
            out = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True,
                                 encoding="utf-8", errors="replace", timeout=5).stdout.strip()
            if out:
                return out
        except (OSError, subprocess.SubprocessError):
            pass
    if IS_WINDOWS and os.environ.get("COMPUTERNAME"):
        return os.environ["COMPUTERNAME"]
    return socket.gethostname().split(".")[0]


# --- opening things on this machine

def open_folder(path: str) -> None:
    if IS_WINDOWS:
        os.startfile(path)  # type: ignore[attr-defined]  # Explorer
    elif IS_MAC:
        subprocess.run(["open", path], check=True, timeout=30)
    else:
        subprocess.run(["xdg-open", path], check=True, timeout=30)


def open_in_vscode(path: str) -> None:
    code = shutil.which("code", path=tool_env()["PATH"])
    if code:
        # code.cmd on Windows is a batch file: it needs the shell to run
        subprocess.run([code, path], check=True, timeout=30, shell=IS_WINDOWS and code.lower().endswith(".cmd"))
    elif IS_MAC:
        subprocess.run(["open", "-a", "Visual Studio Code", path], check=True, timeout=30)
    else:
        raise FileNotFoundError("VS Code's `code` command isn't on PATH")


def open_terminal(command: str, cwd: str | None, title: str) -> None:
    """Open a visible terminal window running `command` (for interactive steps such as sign-in)."""
    cwd = cwd or str(Path.home())
    if IS_WINDOWS:
        ps = f"$Host.UI.RawUI.WindowTitle = '{title}'; Set-Location -LiteralPath '{cwd}'; {command}"
        subprocess.Popen(["powershell", "-NoExit", "-NoProfile", "-Command", ps],
                         creationflags=subprocess.CREATE_NEW_CONSOLE, env=tool_env())
    elif IS_MAC:
        import shlex
        import tempfile
        script = Path(tempfile.gettempdir()) / f"fltdck-{abs(hash(title))}.command"
        script.write_text(f"#!/bin/zsh\ncd {shlex.quote(cwd)} || exit 1\necho {shlex.quote(title)}\n{command}\n",
                          encoding="utf-8")
        script.chmod(0o755)
        subprocess.run(["open", "-a", "Terminal", str(script)], check=True, timeout=30)
    else:
        raise OSError("Opening a terminal isn't supported on this platform")


def move_to_trash(path: Path) -> None:
    if not os.path.lexists(path):
        raise PlatformError(f"{path.name} isn't there anymore.")
    if IS_MAC:
        if Path("/usr/bin/trash").exists():
            cmd = ["/usr/bin/trash", str(path)]
        else:
            cmd = ["osascript", "-e", "on run a", "-e", 'tell application "Finder" to delete (POSIX file (item 1 of a) as alias)',
                   "-e", "end run", str(path)]
    elif IS_WINDOWS:
        kind = "DeleteDirectory" if path.is_dir() else "DeleteFile"
        cmd = ["powershell", "-NoProfile", "-Command",
               f"Add-Type -AssemblyName Microsoft.VisualBasic; [Microsoft.VisualBasic.FileIO.FileSystem]::{kind}("
               "$args[0], 'OnlyErrorDialogs', 'SendToRecycleBin')", str(path)]
    elif shutil.which("gio"):
        cmd = ["gio", "trash", str(path)]
    else:
        raise PlatformError("No Trash is available on this computer.")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0 or os.path.lexists(path):
        raise PlatformError((r.stderr or r.stdout).strip() or f"Couldn't move {path.name} to the Trash.")


def empty_trash() -> None:
    if IS_MAC:
        cmd = ["osascript", "-e", 'tell application "Finder" to empty trash']
    elif IS_WINDOWS:
        cmd = ["powershell", "-NoProfile", "-Command", "Clear-RecycleBin -Force"]
    elif shutil.which("gio"):
        cmd = ["gio", "trash", "--empty"]
    else:
        raise PlatformError("No Trash is available on this computer.")
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                       stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if "-1743" in msg or "not allowed" in msg.lower():
            msg = "macOS didn't allow fltdck to control Finder. Allow it in System Settings → Privacy & Security → Automation."
        raise PlatformError(msg or "Couldn't empty the Trash.")


def reveal(path: Path) -> None:
    if not os.path.lexists(path):
        raise PlatformError(f"{path.name} isn't there anymore.")
    if IS_MAC:
        cmd = ["open", "-R", str(path)]
    elif IS_WINDOWS:
        cmd = ["explorer", f"/select,{path}"]
    else:
        cmd = ["xdg-open", str(path if path.is_dir() else path.parent)]
    subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class PlatformError(Exception):
    pass


# --- What changed on disk (macOS FSEvents: the system keeps a log of changed folders, even across restarts)

_FSE: dict = {}

# FSEventStream flags that mean the log can't be trusted for this range: measure everything again.
FSE_MUST_SCAN, FSE_USER_DROPPED, FSE_KERNEL_DROPPED, FSE_IDS_WRAPPED = 0x1, 0x2, 0x4, 0x8
FSE_HISTORY_DONE, FSE_ROOT_CHANGED, FSE_MOUNT, FSE_UNMOUNT = 0x10, 0x20, 0x40, 0x80


def _fsevents():
    """CoreServices' FSEvents functions through ctypes (loaded once), or None off macOS."""
    if not IS_MAC:
        return None
    if "cs" in _FSE:
        return _FSE
    import ctypes
    import ctypes.util
    c = ctypes
    try:
        cs = c.CDLL(c.util.find_library("CoreServices"))
        cf = c.CDLL(c.util.find_library("CoreFoundation"))
        sysl = c.CDLL("/usr/lib/libSystem.B.dylib")
    except OSError:
        return None
    callback = c.CFUNCTYPE(None, c.c_void_p, c.c_void_p, c.c_size_t, c.POINTER(c.c_char_p),
                           c.POINTER(c.c_uint32), c.POINTER(c.c_uint64))
    cs.FSEventsGetCurrentEventId.restype = c.c_uint64
    cf.CFStringCreateWithCString.restype = c.c_void_p
    cf.CFStringCreateWithCString.argtypes = [c.c_void_p, c.c_char_p, c.c_uint32]
    cf.CFArrayCreate.restype = c.c_void_p
    cf.CFArrayCreate.argtypes = [c.c_void_p, c.POINTER(c.c_void_p), c.c_long, c.c_void_p]
    cf.CFRelease.argtypes = [c.c_void_p]
    cs.FSEventStreamCreate.restype = c.c_void_p
    cs.FSEventStreamCreate.argtypes = [c.c_void_p, callback, c.c_void_p, c.c_void_p, c.c_uint64, c.c_double, c.c_uint32]
    cs.FSEventStreamStart.restype = c.c_bool
    for f in ("FSEventStreamStart", "FSEventStreamStop", "FSEventStreamInvalidate", "FSEventStreamRelease"):
        getattr(cs, f).argtypes = [c.c_void_p]
    cs.FSEventStreamSetDispatchQueue.argtypes = [c.c_void_p, c.c_void_p]
    sysl.dispatch_queue_create.restype = c.c_void_p
    sysl.dispatch_queue_create.argtypes = [c.c_char_p, c.c_void_p]
    sysl.dispatch_release.argtypes = [c.c_void_p]
    _FSE.update(cs=cs, cf=cf, sys=sysl, callback=callback, ctypes=c)
    return _FSE


def fs_event_id(root: Path | None = None) -> int | None:
    """A bookmark in the system's change log (now), or None where there isn't one (Linux, Windows)."""
    f = _fsevents()
    return int(f["cs"].FSEventsGetCurrentEventId()) if f else None


def changed_dirs(root: Path, since: int, timeout: float = 120, settle: float = 1.5) -> tuple[set[str], bool] | None:
    """Folders under `root` with something added, removed or changed since the bookmark `since`.

    Returns (folders, everything): `everything` means the log has a gap (events dropped, ids wrapped, a volume
    mounted over it), so all of `root` must be measured again. None if there's no change log here or it didn't
    answer within `timeout`. Changes reach the saved log a moment after they happen, so after the saved part it
    keeps listening for `settle` seconds: anything up to the bookmark taken before asking is then included.
    """
    f = _fsevents()
    if not f:
        return None
    import threading
    import time
    c, cs, cf, sysl = f["ctypes"], f["cs"], f["cf"], f["sys"]
    dirs: set[str] = set()
    state = {"everything": False}
    done = threading.Event()
    bad = FSE_USER_DROPPED | FSE_KERNEL_DROPPED | FSE_IDS_WRAPPED | FSE_ROOT_CHANGED | FSE_MOUNT | FSE_UNMOUNT
    root_s = str(root).rstrip("/")

    def on_events(_stream, _info, n, paths, flags, _ids):
        for i in range(n):
            fl = flags[i]
            if fl & FSE_HISTORY_DONE:
                done.set()
                continue
            p = paths[i].decode("utf-8", "replace").rstrip("/") or "/"
            if fl & bad or (fl & FSE_MUST_SCAN and p == root_s):
                state["everything"] = True
            dirs.add(p + ("/**" if fl & FSE_MUST_SCAN else ""))   # "/**": everything below changed too

    cb = f["callback"](on_events)
    s = cf.CFStringCreateWithCString(None, root_s.encode("utf-8"), 0x08000100)   # kCFStringEncodingUTF8
    vals = (c.c_void_p * 1)(s)
    arr = cf.CFArrayCreate(None, vals, 1, c.addressof(c.c_void_p.in_dll(cf, "kCFTypeArrayCallBacks")))
    stream = cs.FSEventStreamCreate(None, cb, None, arr, since, 0.0, 0)
    q = sysl.dispatch_queue_create(b"dev.fltdck.fsevents", None)
    try:
        if not stream:
            return None
        cs.FSEventStreamSetDispatchQueue(stream, q)
        if not cs.FSEventStreamStart(stream):
            return None
        answered = done.wait(timeout)
        if answered and settle:
            time.sleep(settle)
        cs.FSEventStreamStop(stream)
        cs.FSEventStreamInvalidate(stream)
        if not answered:
            return None
        return dirs, state["everything"]
    finally:
        if stream:
            cs.FSEventStreamRelease(stream)
        sysl.dispatch_release(q)
        cf.CFRelease(arr)
        cf.CFRelease(s)

