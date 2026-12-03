"""Storage: see what fills the home folder and move what you don't need to the Trash.

- Browse: folder sizes from one `du` pass over the home folder (deeper folders are measured when opened).
- Finders: build folders git ignores in repos you haven't touched in a while (node_modules, .venv, build…),
  the biggest files, old installers in Downloads, the Trash, and old iPhone backups.

Rules:
- Only inside the home folder. Nothing is deleted: items go to the Trash, where Put Back works. Emptying the
  Trash is the one permanent action and is always confirmed.
- Never the home folder's standard folders themselves (Documents, Library…), top-level dot folders (settings,
  keys), anything inside ~/Library except listed iPhone backups, or app libraries (Photos, Music…).
- Repo folders are listed only when git ignores them, so tracked sources are never offered.
- Finder items are re-checked before anything is moved.
"""

from __future__ import annotations

import json
import os
import plistlib
import selectors
import shutil
import stat
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import osplatform as platform

GB = 1_000_000_000
MB = 1_000_000
SCAN_CACHE_VERSION = 2
KEEP_DIRS = 32 * 1024 * 1024    # deeper than DU_DEPTH, folders this big keep their size too (cheap deltas)
DU_DEPTH = 4
STANDARD = {"Applications", "Desktop", "Documents", "Downloads", "Library", "Movies", "Music", "Pictures", "Public",
            "Sites", "Dropbox", "OneDrive", "Google Drive", "iCloud Drive", "Creative Cloud Files"}
APP_LIBRARIES = (".photoslibrary", ".musiclibrary", ".tvlibrary", ".imovielibrary", ".fcpbundle", ".logicx",
                 ".photolibrary", ".aplibrary", ".migratedphotolibrary")
PACKAGES = APP_LIBRARIES + (".app", ".utm", ".pvm", ".vmwarevm", ".vbox", ".sparsebundle", ".bundle", ".framework",
                            ".xcarchive", ".pkg", ".band")
JUNK = {"node_modules": "npm install", ".venv": "uv sync / pip install", "venv": "pip install",
        "build": "the next build", "dist": "the next build", "target": "cargo / maven build", ".next": "next build",
        ".nuxt": "nuxt build", ".turbo": "turbo", ".gradle": "gradle", ".build": "swift build",
        "DerivedData": "Xcode", "Pods": "pod install", ".parcel-cache": "parcel", ".angular": "ng build",
        ".tox": "tox", ".mypy_cache": "mypy", ".pytest_cache": "pytest"}
# macOS asks before an app reads these (Music, Pictures and Movies hold the Music, Photos and TV libraries); a
# background scan would hang on that prompt, so they're measured only
# after the user clicks Measure (the prompt then shows while they're there) and macOS allows it.
PRIVATE = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Movies") if platform.IS_MAC else ()
# Other apps' data (macOS asks per app) and cloud folders (files may not be on this Mac): never scanned.
NEVER = (("Library/Containers", "Library/Group Containers", "Library/CloudStorage", "Library/Mobile Documents",
          "Library/Daemon Containers") if platform.IS_MAC else ())
INSTALLERS = (".dmg", ".pkg", ".zip", ".iso", ".xip", ".tar.gz", ".tgz", ".tar", ".7z", ".rar", ".exe", ".msi",
              ".appimage", ".deb", ".rpm", ".mpkg")


class StorageError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def disk_bytes(st: os.stat_result) -> int:
    """What a file occupies on disk (cloud-only and sparse files count what's actually stored)."""
    blocks = getattr(st, "st_blocks", None)
    return blocks * 512 if blocks is not None else st.st_size


def parse_du(text: str) -> dict[str, int]:
    """`du -k` output → {path: bytes}."""
    out = {}
    for line in text.splitlines():
        kb, _, path = line.partition("\t")
        if path and kb.strip().isdigit():
            out[path.rstrip("/") or "/"] = int(kb) * 1024
    return out


STALL = 25   # seconds without any output from du: it's waiting on a macOS permission prompt


def du(path: Path, depth: int, timeout: float = 1800, checked: bool = False, big: list | None = None,
       big_min: int = 0, stall: float = STALL, tick=None, keep_dirs: int = 0):
    """{path: bytes} for `path` and its folders down to `depth`. With `checked`, also whether access was denied.

    du streams a line per folder as it goes; if it goes quiet for `stall` seconds it's blocked (macOS asking for
    access to something inside), so it's stopped and the folder counts as not measured. With `big`, files of at
    least `big_min` bytes are collected too (one pass instead of a separate `find`).
    `tick(bytes)` is called as each direct child finishes, for progress. Folders of at least `keep_dirs` bytes are
    kept at any depth (so a later change deep down only re-measures the smallest known folder around it).
    """
    if platform.IS_WINDOWS or not shutil.which("du"):
        sizes = _walk_sizes(path, depth)
        return (sizes, False) if checked else sizes
    root = str(path).rstrip("/") or "/"
    base = root.count("/")
    cmd = ["du", "-x", "-k", *(["-a"] if big is not None else []), root]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    except OSError as e:
        raise StorageError(f"Couldn't measure {path}: {e}")
    sizes: dict[str, int] = {}
    err = bytearray()
    buf = b""
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    sel.register(proc.stderr, selectors.EVENT_READ)
    began = last = time.monotonic()

    def handle(line: bytes) -> None:
        kb, _, name = line.decode("utf-8", "replace").partition("\t")
        if not name or not kb.isdigit():
            return
        n = int(kb) * 1024
        d = name.count("/") - base
        if tick is not None and d == 1:
            tick(n)
        shallow, large = d <= depth, big is not None and n >= big_min
        big_dir = keep_dirs > 0 and n >= keep_dirs
        if not (shallow or large or big_dir):
            return
        is_dir = big is None or name == root
        if big is not None and not is_dir:
            try:
                is_dir = stat.S_ISDIR(os.lstat(name).st_mode)
            except OSError:
                return
        if is_dir and (shallow or big_dir):
            sizes[name] = n
        elif not is_dir and large:
            big.append(name)

    try:
        while sel.get_map():
            ready = sel.select(timeout=1)
            now = time.monotonic()
            if not ready:
                if now - last > stall or now - began > timeout:
                    raise StorageError(f"Measuring {path.name} stalled (macOS may be asking for access).")
                continue
            for key, _ in ready:
                data = os.read(key.fd, 65536)
                if not data:
                    sel.unregister(key.fileobj)
                    continue
                last = now
                if key.fileobj is proc.stderr:
                    if len(err) < 65536:
                        err += data
                    continue
                buf += data
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    handle(line)
        if buf:
            handle(buf)
    finally:
        sel.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()
    if checked:
        e = err.decode("utf-8", "replace")
        return sizes, f"{root}: Operation not permitted" in e or f"{root}: Permission denied" in e
    return sizes


def _listable(p: Path, timeout: float = 10) -> bool:
    """Whether listing `p` returns promptly (in a child process: a blocked listing can be stopped)."""
    if platform.IS_WINDOWS:
        return True
    try:
        r = subprocess.run(["ls", "-A", str(p)], capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class ScanProgress:
    """How far a scan has got: bytes measured so far against the last scan's total (no estimate on the first)."""

    def __init__(self, root: Path, expected: int | None = None):
        self.root, self.expected = root, expected or None
        self.done, self.current, self.phase, self.step, self.of = 0, str(root), "measuring", 0, 0
        self.began = time.monotonic()

    def at(self, p: Path | str) -> None:
        self.current = str(p)

    def add(self, n: int) -> None:
        self.done = max(0, self.done + n)

    def finding(self, step: int) -> None:
        self.phase, self.step, self.current = "finding", step, ""

    def changes(self) -> None:
        self.phase, self.current = "changes", ""

    def delta(self, step: int, of: int) -> None:
        self.phase, self.step, self.of = "delta", step, of

    def as_dict(self) -> dict:
        # Measuring is most of the time; the cleanup finders after it share the rest.
        if self.phase == "finding":
            frac = 0.95 + 0.01 * self.step
        elif self.phase == "changes":
            frac = None
        elif self.phase == "delta":
            frac = 0.9 * self.step / max(1, self.of)
        else:
            frac = 0.95 * min(0.99, self.done / self.expected) if self.expected else None
        elapsed = time.monotonic() - self.began
        eta = elapsed * (1 - frac) / frac if frac and frac > 0.2 else None
        cur = self.current
        if cur and _inside(Path(cur), self.root):
            cur = "~" + cur[len(str(self.root)):]
        return {"phase": self.phase, "done": self.done, "expected": self.expected, "fraction": frac,
                "step": self.step, "of": self.of,
                "current": cur, "elapsed": round(elapsed), "eta": round(eta) if eta is not None else None}


def tree_sizes(root: Path, depth: int, skip: set[Path], slow: list[str] | None = None,
               big: list | None = None, big_min: int = 0, stall: float = STALL,
               progress: ScanProgress | None = None, keep_dirs: int = 0) -> dict[str, int]:
    """Folder sizes under `root` down to `depth`, leaving out `skip` (never opened, so macOS never prompts).
    Folders where du stalls are left unmeasured and added to `slow`. Big files are collected into `big`.
    `progress` is kept up to date as folders finish."""
    sizes: dict[str, int] = {}
    prog = progress or ScanProgress(root)

    def measure(p: Path, d: int) -> dict[str, int]:
        prog.at(p)
        streamed = 0

        def tick(n: int) -> None:
            nonlocal streamed
            streamed += n
            prog.add(n)
        try:
            sub = du(p, d, big=big, big_min=big_min, stall=stall, tick=tick, keep_dirs=keep_dirs)
        except StorageError:
            prog.add(-streamed)                            # measured again folder by folder, or left out
            raise
        prog.add(sub.get(str(p), 0) - streamed)            # files du doesn't list one by one
        return sub

    def walk(d: Path, level: int) -> int:
        try:
            entries = list(os.scandir(d))
            total = disk_bytes(d.stat())            # the folder itself, as du counts it (0 on macOS)
            prog.add(total)
        except OSError:
            return 0
        for e in entries:
            p = Path(e.path)
            if p in skip:
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    if any(_inside(s, p) for s in skip):
                        total += walk(p, level + 1)        # something below is skipped: list this level ourselves
                    else:
                        try:
                            sub = measure(p, max(0, depth - level - 1))
                        except StorageError:
                            # Something inside is blocked: measure its folders one by one, so only that one is left out.
                            if level < depth - 1 and _listable(p):
                                total += walk(p, level + 1)
                            elif slow is not None:
                                slow.append(str(p))
                            continue
                        sizes.update(sub)
                        total += sub.get(str(p), 0)
                else:
                    n = disk_bytes(e.stat(follow_symlinks=False))
                    total += n
                    prog.add(n)
                    if big is not None and n >= big_min and not e.is_symlink():
                        big.append(e.path)
            except OSError:
                pass
        sizes[str(d)] = total
        return total

    walk(root, 0)
    return sizes


def _walk_sizes(path: Path, depth: int) -> dict[str, int]:
    sizes: dict[str, int] = {}
    base = len(path.parts)
    for root, dirs, files in os.walk(path, followlinks=False):
        total = 0
        for f in files:
            try:
                total += disk_bytes(os.lstat(os.path.join(root, f)))
            except OSError:
                pass
        p = Path(root)
        while len(p.parts) >= base:
            if len(p.parts) - base <= depth:
                sizes[str(p)] = sizes.get(str(p), 0) + total
            if p == path:
                break
            p = p.parent
    return sizes


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _abs(p: str | Path) -> Path:
    """Absolute, `..`-free path without following the last component (a symlink stays a symlink)."""
    p = Path(os.path.abspath(os.path.expanduser(str(p))))
    return Path(os.path.realpath(p.parent)) / p.name if p.name else Path(os.path.realpath(p))


def home() -> Path:
    return Path(os.path.realpath(Path.home()))


def trash_block(path: Path, root: Path | None = None) -> str | None:
    """Why `path` can't be moved to the Trash from the browser (None when it can)."""
    root = root or home()
    if not _inside(path, root) or path == root:
        return "Outside your home folder."
    rel = path.relative_to(root).parts
    if len(rel) == 1 and (rel[0] in STANDARD or rel[0].startswith(".")):
        return "A standard folder of your home folder." if rel[0] in STANDARD else "Settings or keys folder."
    if len(rel) == 1 and path.is_dir() and not path.is_symlink():
        return "A main folder of your home folder: open it and pick what's inside."
    if rel[0] in (".ssh", ".gnupg", ".Trash", ".config", ".local"):
        return "Settings or keys folder."
    if ".git" in rel:
        return "Part of a git repository's history."
    if rel[:3] == ("Library", "Android", "sdk"):
        return "Part of the Android SDK: remove it in Android Studio → SDK Manager."
    if rel[0] == "Library":
        return "App and macOS data: open it in Finder to decide."
    for i, part in enumerate(rel[:-1]):
        if part.lower().endswith(APP_LIBRARIES):
            return f"Inside {part}: manage it in its app."
    if path.name.lower().endswith(APP_LIBRARIES):
        return "An app library: manage it in its app."
    for part in rel[:-1]:
        if part.lower().endswith(PACKAGES):
            return f"Inside {part}: move the whole package instead."
    return None


def move_to_trash(path: Path) -> None:
    try:
        platform.move_to_trash(path)
    except platform.PlatformError as e:
        raise StorageError(str(e))


def empty_trash() -> None:
    try:
        platform.empty_trash()
    except platform.PlatformError as e:
        raise StorageError(str(e))


def reveal(path: Path) -> None:
    if not os.path.lexists(path):
        raise StorageError(f"{path.name} isn't there anymore.")
    platform.reveal(path)


def trash_dir(root: Path | None = None) -> Path:
    root = root or home()
    if platform.IS_WINDOWS:
        return Path("C:/$Recycle.Bin")
    return root / ".Trash" if platform.IS_MAC else root / ".local" / "share" / "Trash"


# --- finders

def _item(key: str, path: Path, label: str, size: int, detail: str, *, bulk: bool = False,
          blocked: str | None = None, modified: float | None = None, actions: list[str] | None = None) -> dict:
    return {"key": key, "path": str(path), "label": label, "size": size, "detail": detail, "bulk": bulk,
            "blocked": blocked, "modified": _iso(modified) if modified else None,
            "actions": actions if actions is not None else ["trash"]}


def _age_days(ts: float) -> int:
    return int((time.time() - ts) // 86400)


def git_ignored(repo: Path, paths: list[Path]) -> set[str]:
    if not paths:
        return set()
    try:
        r = subprocess.run(["git", "-C", str(repo), "check-ignore", "--stdin", "-z"],
                           input="\0".join(str(p.relative_to(repo)) for p in paths) + "\0", capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {str(repo / p) for p in r.stdout.split("\0") if p}


def _repo_last_active(repo: Path, last_commit: str | None) -> float:
    ts = [0.0]
    if last_commit:
        try:
            ts.append(datetime.fromisoformat(last_commit).timestamp())
        except ValueError:
            pass
    for f in (".git/index", ".git/logs/HEAD", ".git/FETCH_HEAD"):
        try:
            ts.append(os.stat(repo / f).st_mtime)
        except OSError:
            pass
    return max(ts)


def find_repo_junk(repos: list[dict], stale_days: int, min_bytes: int = 50 * MB) -> list[dict]:
    """Rebuildable folders git ignores, in repos with no commit or checkout activity for `stale_days`."""
    items = []
    for r in repos:
        repo = Path(r["path"])
        if not (repo / ".git").exists():
            continue
        idle = _age_days(_repo_last_active(repo, r.get("last_commit_date")))
        if idle < stale_days:
            continue
        found: list[Path] = []
        for root, dirs, _files in os.walk(repo, followlinks=False):
            depth = len(Path(root).relative_to(repo).parts)
            keep = []
            for d in dirs:
                if d == ".git":
                    continue
                if d in JUNK:
                    found.append(Path(root) / d)
                elif depth < 4 and not d.startswith("."):
                    keep.append(d)
            dirs[:] = keep
        ignored = git_ignored(repo, found)
        for p in found:
            if str(p) not in ignored:
                continue
            size = sum(du(p, 0, timeout=300).values())
            if size >= min_bytes:
                items.append(_item(f"junk:{p}", p, f"{repo.name}/{p.relative_to(repo)}", size,
                                   f"Ignored by git · repo untouched for {idle} days · comes back with {JUNK[p.name]}",
                                   bulk=True, blocked=trash_block(p)))
    return sorted(items, key=lambda i: -i["size"])


def find_big_files(root: Path, min_bytes: int, skip: list[Path], candidates: list[str]) -> list[dict]:
    """Biggest files in the home folder (from the size scan); files inside a VM or disk-image package are shown
    as the package, Hugging Face blobs as their model."""
    seen: dict[str, dict] = {}
    for f in candidates:
        p = Path(f)
        if any(_inside(p, s) for s in skip):
            continue
        try:
            st = os.lstat(p)
        except OSError:
            continue
        size = disk_bytes(st)
        if size < min_bytes:
            continue
        pkg = next((Path(*p.parts[:i + 1]) for i, part in enumerate(p.parts[:-1])
                    if part.lower().endswith(PACKAGES) and not part.lower().endswith(APP_LIBRARIES)), None)
        rel = p.parts[len(root.parts):]
        if rel[:3] == (".cache", "huggingface", "hub") and len(rel) > 4 and rel[3].startswith("models--"):
            pkg = root.joinpath(*rel[:4])       # a Hugging Face model: the whole model folder
        target = pkg or p
        if str(target) in seen:
            continue
        if pkg:
            size = sum(du(pkg, 0, timeout=300).values())
        where = str(target.parent).replace(str(root), "~", 1)
        label, blocked = target.name, trash_block(target, root)
        if target.name.startswith("models--"):
            label, where = target.name[8:].replace("--", "/"), "Hugging Face model · downloaded again when used"
        elif rel[:2] == (".ollama", "models"):
            label, where = "Ollama model data", "~/.ollama/models"
            blocked = "Part of an Ollama model: run `ollama list`, then `ollama rm <model>`."
        seen[str(target)] = _item(f"big:{target}", target, label, size, where, modified=st.st_mtime,
                                  blocked=blocked, actions=["trash", "reveal"])
    return sorted(seen.values(), key=lambda i: -i["size"])[:40]


def find_old_downloads(downloads: Path, days: int) -> list[dict]:
    items = []
    try:
        entries = list(os.scandir(downloads))
    except OSError:
        return []
    for e in entries:
        name = e.name.lower()
        if not name.endswith(INSTALLERS) or e.is_symlink():
            continue
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            continue
        added = max(st.st_mtime, getattr(st, "st_birthtime", 0) or 0)
        if _age_days(added) < days:
            continue
        size = sum(du(Path(e.path), 0, timeout=120).values()) if e.is_dir() else disk_bytes(st)
        items.append(_item(f"dl:{e.path}", Path(e.path), e.name, size, f"Downloaded {_age_days(added)} days ago",
                           bulk=True, modified=added, blocked=trash_block(Path(e.path), downloads.parent)))
    return sorted(items, key=lambda i: -i["size"])


def backups_dir(root: Path) -> Path:
    if platform.IS_WINDOWS:
        return Path(os.environ.get("APPDATA", root)) / "Apple Computer" / "MobileSync" / "Backup"
    return root / "Library" / "Application Support" / "MobileSync" / "Backup"


def find_device_backups(bdir: Path) -> tuple[list[dict], str | None]:
    """iPhone/iPad backups; the newest one of each device is marked as such."""
    try:
        dirs = [Path(e.path) for e in os.scandir(bdir) if e.is_dir(follow_symlinks=False)]
    except FileNotFoundError:
        return [], None
    except PermissionError:
        return [], "fltdck can't read iPhone backups. Give it Full Disk Access in System Settings → Privacy & Security to see them."
    except OSError as e:
        return [], str(e)
    rows = []
    for d in dirs:
        info: dict = {}
        try:
            info = plistlib.loads((d / "Info.plist").read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError):
            pass
        when = info.get("Last Backup Date")
        ts = when.timestamp() if isinstance(when, datetime) else d.stat().st_mtime
        rows.append((d, info.get("Device Name") or info.get("Display Name") or "Device backup",
                     info.get("Product Name") or info.get("Product Type") or "", ts, info.get("Unique Identifier") or d.name))
    newest = {}
    for d, _n, _p, ts, dev in rows:
        newest[dev] = max(newest.get(dev, 0), ts)
    items = []
    for d, name, product, ts, dev in rows:
        latest = ts == newest[dev]
        items.append(_item(f"backup:{d}", d, name, sum(du(d, 0, timeout=600).values()),
                           " · ".join(filter(None, [product, f"backed up {_age_days(ts)} days ago",
                                                    "latest backup of this device" if latest else "older backup"])),
                           modified=ts))
    return sorted(items, key=lambda i: -i["size"]), None


# --- the service

FINDERS = ("junk", "big", "downloads", "trash", "backups")
TITLES = {"junk": "Build folders in idle repos", "big": "Biggest files", "downloads": "Old downloads",
          "trash": "Trash", "backups": "iPhone & iPad backups"}


class Storage:
    def __init__(self, cfg: dict, repos=lambda: [], skip: list[Path] | None = None, root: Path | None = None,
                 state_path: Path | None = None):
        self.cfg = cfg
        self.state_path = state_path
        self.repos = repos
        self.root = root or home()
        self.skip = skip if skip is not None else self._default_skip()
        self.lock = threading.Lock()
        self.sizes: dict[str, int] = {}
        self.extra: dict[str, dict[str, int]] = {}   # folders measured on demand below DU_DEPTH
        self.finders: dict[str, dict] = {}
        self.scanned_at: str | None = None
        self.scanning = False
        self.running: dict[str, str] = {}
        self.results: list[dict] = []
        self.allowed: set[str] = set(self._state().get("allowed", []))
        self.slow: list[str] = []
        self.big_candidates: list[str] = []
        self.progress: ScanProgress | None = None
        self.event_id: int | None = None       # change-log bookmark taken when the sizes were last brought up to date
        self.last_scan: dict | None = None     # {kind: full|delta|folder, changed, seconds}
        self.cache_path = state_path.with_name("storage_scan.json") if state_path else None
        self._load_scan()

    def _state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8")) if self.state_path else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        if self.state_path:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            state = {**self._state(), "allowed": sorted(self.allowed)}
            if self.sizes.get(str(self.root)):
                state["last_total"] = self.sizes[str(self.root)]   # what the next scan's progress is measured against
            self.state_path.write_text(json.dumps(state), encoding="utf-8")

    def _load_scan(self) -> None:
        """Pick up the last scan, so a restart doesn't measure everything again."""
        try:
            d = json.loads(self.cache_path.read_text(encoding="utf-8")) if self.cache_path else None
        except (OSError, ValueError):
            d = None
        if not d or d.get("version") != SCAN_CACHE_VERSION or d.get("root") != str(self.root):
            return
        self.sizes, self.slow = d.get("sizes") or {}, d.get("slow") or []
        self.big_candidates, self.finders = d.get("big_candidates") or [], d.get("finders") or {}
        self.scanned_at, self.event_id, self.last_scan = d.get("scanned_at"), d.get("event_id"), d.get("last_scan")

    def _save_scan(self) -> None:
        if not self.cache_path:
            return
        with self.lock:
            d = {"version": SCAN_CACHE_VERSION, "root": str(self.root), "sizes": self.sizes, "slow": self.slow,
                 "big_candidates": self.big_candidates, "finders": self.finders, "scanned_at": self.scanned_at,
                 "event_id": self.event_id, "last_scan": self.last_scan}
            text = json.dumps(d)
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cache_path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(self.cache_path)
        except OSError:
            pass

    def private_skip(self) -> set[Path]:
        """Folders the scan must not open: never-scanned ones, and private ones the user hasn't measured."""
        return {self.root / n for n in NEVER} | {self.root / n for n in PRIVATE if n not in self.allowed}

    def private_reason(self, p: Path) -> str | None:
        rel = str(p.relative_to(self.root)) if _inside(p, self.root) else ""
        if any(rel == n or rel.startswith(n + "/") for n in NEVER):
            return "app-data"
        top = rel.split("/")[0]
        return "ask" if top in PRIVATE and top not in self.allowed else None

    def _default_skip(self) -> list[Path]:
        r = self.root
        skip = [r / ".Trash", r / "Library" / "CloudStorage", r / "Library" / "Mobile Documents"]
        # Shown in Disk & Cleanup already.
        return skip + [p for p in platform.cleanup_paths().values() if p]

    def _n(self, key: str, default: float) -> float:
        try:
            return float(self.cfg.get(key, default))
        except (TypeError, ValueError):
            return default

    # --- scanning

    def scan(self, mode: str = "auto", folder: str | None = None) -> None:
        """Bring the sizes up to date. "auto" re-measures only what macOS says changed since the last scan (a full
        scan when there's no change log, no earlier scan, or the log has a gap); "full" measures everything;
        "folder" re-measures one folder."""
        if self._claim():
            self._scan(mode, folder)

    def start(self, mode: str = "auto", folder: str | None = None) -> bool:
        """Start a scan in the background (marked as scanning before this returns). False if one is running."""
        if not self._claim():
            return False
        threading.Thread(target=self._scan, args=(mode, folder), daemon=True, name="fltdck-storage-scan").start()
        return True

    def _claim(self) -> bool:
        with self.lock:
            if self.scanning:
                return False
            self.scanning = True
            self.progress = ScanProgress(self.root, self._state().get("last_total"))
            return True

    def _scan(self, mode: str, folder: str | None) -> None:
        prog = self.progress
        t0 = time.monotonic()
        try:
            kind, changed = mode, 0
            if mode == "folder" and folder:
                p = _abs(folder)
                if not _inside(p, self.root) or self.private_reason(p):
                    raise StorageError("That folder can't be measured.")
                changed = self._apply([(p, "full")], prog)
            elif mode == "auto" and self.sizes and self.event_id is not None:
                units = self._changed_units(prog)
                if units is None:
                    kind = "full"
                else:
                    kind, changed = "delta", self._apply(units, prog)
            else:
                kind = "full"
            if kind == "full":
                start_id = platform.fs_event_id(self.root)
                slow: list[str] = []
                big: list[str] = []
                sizes = tree_sizes(self.root, DU_DEPTH, self.private_skip(), slow, big, self.big_min(), progress=prog,
                                   keep_dirs=KEEP_DIRS)
                with self.lock:
                    self.sizes, self.extra, self.slow, self.big_candidates = sizes, {}, slow, big
                    self.event_id = start_id
            self._run_finders(prog)
            with self.lock:
                self.scanned_at = _now()
                self.last_scan = {"kind": kind, "changed": changed, "seconds": round(time.monotonic() - t0, 1)}
            self._save()
            self._save_scan()
        finally:
            self.scanning = False
            self.progress = None

    def _run_finders(self, prog: ScanProgress) -> None:
        out: dict[str, dict] = {}
        prog.finding(0)
        out["junk"] = self._finder("junk", lambda: find_repo_junk(self.repos(), int(self._n("stale_repo_days", 30))))
        prog.finding(1)
        out["downloads"] = self._downloads_finder()
        prog.finding(2)
        out["trash"] = self._trash_finder()
        items, msg = find_device_backups(backups_dir(self.root))
        out["backups"] = {"id": "backups", "title": TITLES["backups"], "items": items, "message": msg}
        prog.finding(3)
        out["big"] = self._big_finder()
        with self.lock:
            self.finders = out

    # --- delta: re-measure only what changed

    def _changed_units(self, prog: ScanProgress) -> list[tuple[Path, str]] | None:
        """Folders to re-measure since the last scan, or None if everything must be measured again.

        Each change re-lists the smallest known folder around it ("list": its own files, which subfolders exist,
        and the subfolders whose size isn't kept; the kept ones keep their size unless they changed too).
        "full" re-measures everything below (the change log said so).
        """
        prog.changes()
        start_id = platform.fs_event_id(self.root)
        got = platform.changed_dirs(self.root, self.event_id)
        if got is None or got[1] or start_id is None:
            return None
        dirs, _ = got
        skip = self.private_skip()
        slow = [Path(x) for x in self.slow]
        units: dict[Path, str] = {}
        with self.lock:
            known = set(self.sizes)
        for d in dirs:
            deep = d.endswith("/**")
            p = Path(d[:-3] if deep else d)
            if not _inside(p, self.root) or any(_inside(p, x) for x in skip) or any(_inside(p, x) for x in slow):
                continue
            # The smallest folder around the change whose size is known: list it again. A changed folder that
            # isn't known yet is new (or small and deep): the known folder above it measures it.
            while str(p) not in known and p != self.root:
                p, deep = p.parent, False
            units[p] = "full" if deep or units.get(p) == "full" else "list"
        # Nothing to do for folders inside one that's measured in full anyway.
        fulls = [p for p, how in units.items() if how == "full"]
        out = [(p, how) for p, how in units.items() if not any(f != p and _inside(p, f) for f in fulls)]
        self._pending_event_id = start_id
        return out

    def _apply(self, units: list[tuple[Path, str]], prog: ScanProgress) -> int:
        """Re-measure `units`, deepest first, and pass each folder's change in size up to its parents."""
        units = sorted(units, key=lambda u: -len(u[0].parts))
        skip = self.private_skip()
        big_min = self.big_min()
        for i, (p, how) in enumerate(units):
            prog.delta(i, len(units))
            prog.at(p)
            k = str(p)
            with self.lock:
                old = self.sizes.get(k, 0)
            if not p.is_dir() or p.is_symlink():
                with self.lock:
                    self._drop_tree(k)
                    self._bubble(p, -old)
                continue
            depth_left = max(0, DU_DEPTH - len(p.relative_to(self.root).parts))
            if how == "full":
                slow: list[str] = []
                big: list[str] = []
                sub = tree_sizes(p, depth_left, skip, slow, big, big_min, keep_dirs=KEEP_DIRS)
                with self.lock:
                    self._drop_tree(k)
                    self.slow = [x for x in self.slow if not _inside(Path(x), p)] + slow
                    self.big_candidates += big
                    self.sizes.update(sub)
                    self._bubble(p, sub.get(k, 0) - old)
                continue
            new = self._relist(p, depth_left, skip, big_min)
            with self.lock:
                self._bubble(p, new - old)
        prog.delta(len(units), len(units))
        with self.lock:
            self.extra.clear()
            pending = getattr(self, "_pending_event_id", None)
            if pending is not None:
                self.event_id, self._pending_event_id = pending, None
        return len(units)

    def _relist(self, p: Path, depth_left: int, skip: set[Path], big_min: int) -> int:
        """List one folder again: its files, which subfolders it has now (new ones measured), and its new size."""
        k = str(p)
        total, here, files_big = 0, set(), []
        try:
            entries = list(os.scandir(p))
            total = disk_bytes(p.stat())            # the folder itself: 0 on macOS, a block on Linux (du counts it)
        except OSError:
            with self.lock:
                return self.sizes.get(k, 0)
        for e in entries:
            q = Path(e.path)
            if q in skip:
                continue
            try:
                if e.is_dir(follow_symlinks=False):
                    here.add(e.path)
                    with self.lock:
                        known = self.sizes.get(e.path)
                    if known is None:                        # a new folder
                        slow: list[str] = []
                        big: list[str] = []
                        sub = tree_sizes(q, max(0, depth_left - 1), skip, slow, big, big_min, keep_dirs=KEEP_DIRS)
                        with self.lock:
                            self.sizes.update(sub)
                            self.slow += slow
                            self.big_candidates += big
                        known = sub.get(e.path, 0)
                    total += known
                else:
                    n = disk_bytes(e.stat(follow_symlinks=False))
                    total += n
                    if n >= big_min and not e.is_symlink():
                        files_big.append(e.path)
            except OSError:
                pass
        with self.lock:
            for gone in [x for x in self.sizes if x not in here and Path(x).parent == p]:
                self._drop_tree(gone)
            self.big_candidates = [b for b in self.big_candidates if Path(b).parent != p] + files_big
            self.sizes[k] = total
        return total

    def _drop_tree(self, k: str) -> None:
        """Forget a folder and everything measured inside it (call with the lock held)."""
        prefix = k.rstrip("/") + "/"
        self.sizes.pop(k, None)
        for x in [x for x in self.sizes if x.startswith(prefix)]:
            del self.sizes[x]
        self.big_candidates = [b for b in self.big_candidates if not b.startswith(prefix)]

    def _bubble(self, p: Path, delta: int) -> None:
        """Add `delta` bytes to every folder above `p` (call with the lock held)."""
        if not delta:
            return
        q = p.parent
        while _inside(q, self.root):
            if str(q) in self.sizes:
                self.sizes[str(q)] = max(0, self.sizes[str(q)] + delta)
            if q == self.root:
                break
            q = q.parent

    def stale(self, age: float = 300) -> bool:
        """Whether opening the screen should bring the sizes up to date: never scanned, or a cheap delta is due."""
        if self.scanning:
            return False
        if not self.scanned_at:
            return True
        if self.event_id is None or platform.fs_event_id() is None:
            return False                                     # no change log: only the Rescan button scans again
        try:
            then = datetime.fromisoformat(self.scanned_at).timestamp()
        except ValueError:
            return True
        return time.time() - then > age

    def _finder(self, fid: str, fn) -> dict:
        try:
            return {"id": fid, "title": TITLES[fid], "items": fn(), "message": None}
        except Exception as e:  # one finder failing shouldn't hide the others
            return {"id": fid, "title": TITLES[fid], "items": [], "message": f"Scan failed: {e}"}

    def big_min(self) -> int:
        return int(self._n("big_file_gb", 1) * GB)

    def _big_finder(self) -> dict:
        return self._finder("big", lambda: find_big_files(self.root, self.big_min(), self.skip, self.big_candidates))

    def _downloads_finder(self) -> dict:
        if "Downloads" in PRIVATE and "Downloads" not in self.allowed:
            return {"id": "downloads", "title": TITLES["downloads"], "items": [], "ask": "Downloads",
                    "message": "macOS asks before fltdck can look in Downloads. Click Measure, then Allow."}
        return self._finder("downloads", lambda: find_old_downloads(
            self.root / "Downloads", int(self._n("old_download_days", 30))))

    def _trash_finder(self) -> dict:
        t = trash_dir(self.root)
        f = {"id": "trash", "title": TITLES["trash"], "items": [], "message": None}
        try:
            n = len(os.listdir(t)) if t.exists() else 0
        except PermissionError:
            f["message"] = "fltdck can't see inside the Trash. Empty it from Finder, or give fltdck Full Disk Access."
            return f
        except OSError:
            n = 0
        if n:
            f["items"].append(_item("trash:empty", t, f"{n} item{'s' if n != 1 else ''} in the Trash",
                                    sum(du(t, 0, timeout=600).values()),
                                    "Emptying the Trash deletes them for good.", actions=["empty"]))
        return f

    # --- browsing

    def browse(self, path: str | None) -> dict:
        p = _abs(path) if path else self.root
        if not _inside(p, self.root):
            raise StorageError("Only your home folder can be browsed.")
        why = self.private_reason(p)
        if why == "ask":
            raise StorageError(f"Measure {p.relative_to(self.root).parts[0]} first: macOS asks before fltdck can read it.")
        if why:
            raise StorageError("Other apps' data and cloud folders aren't scanned (macOS asks for each app).")
        if not p.is_dir() or p.is_symlink():
            raise StorageError("That folder isn't there anymore.")
        with self.lock:
            sizes = self.sizes
            depth = len(p.relative_to(self.root).parts)
            if depth >= DU_DEPTH:
                sizes = self.extra.get(str(p)) or {}
        if depth >= DU_DEPTH and not sizes:
            sizes = du(p, 1, timeout=300)
            with self.lock:
                self.extra[str(p)] = sizes
                if len(self.extra) > 200:
                    self.extra.pop(next(iter(self.extra)))
        entries, small, small_bytes = [], 0, 0
        try:
            scan = list(os.scandir(p))
        except OSError as e:
            raise StorageError(f"Can't open {p.name}: {e.strerror or e}")
        for e in scan:
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            link = e.is_symlink()
            is_dir = e.is_dir(follow_symlinks=False)
            size = sizes.get(e.path, 0) if is_dir else (0 if link else disk_bytes(st))
            if not is_dir and size < MB and not link:
                small += 1
                small_bytes += size
                continue
            entries.append({"name": e.name, "path": e.path, "kind": "link" if link else "dir" if is_dir else "file",
                            "size": size, "modified": _iso(st.st_mtime), "measured": not is_dir or e.path in sizes,
                            "package": is_dir and e.name.lower().endswith(PACKAGES),
                            "private": self.private_reason(Path(e.path)) if is_dir else None,
                            "blocked": trash_block(Path(e.path), self.root)})
        entries.sort(key=lambda x: -x["size"])
        total = sizes.get(str(p)) or sum(x["size"] for x in entries) + small_bytes
        crumbs, q = [], p
        while True:
            crumbs.insert(0, {"name": "Home" if q == self.root else q.name, "path": str(q)})
            if q == self.root:
                break
            q = q.parent
        return {"path": str(p), "size": total, "crumbs": crumbs, "entries": entries[:300],
                "hidden": max(0, len(entries) - 300), "small": {"count": small, "size": small_bytes},
                "scanned_at": self.scanned_at, "scanning": self.scanning}

    # --- overview and actions

    def disk(self) -> dict:
        u = shutil.disk_usage(self.root)
        return {"total": u.total, "used": u.used, "free": u.free}

    def overview(self) -> dict:
        with self.lock:
            finders = [dict(self.finders[f]) for f in FINDERS if f in self.finders]
            running = dict(self.running)
            results = list(self.results[:10])
            home_size = self.sizes.get(str(self.root))
            top = sorted(((k, v) for k, v in self.sizes.items() if Path(k).parent == self.root), key=lambda kv: -kv[1])
        for f in finders:
            f["total"] = sum(i["size"] for i in f["items"] if not i["blocked"])
            f["bulk"] = sum(i["size"] for i in f["items"] if i["bulk"] and not i["blocked"])
        prog = self.progress
        return {"scanned_at": self.scanned_at, "scanning": self.scanning, "root": str(self.root),
                "progress": prog.as_dict() if prog and self.scanning else None,
                "last_scan": self.last_scan, "delta": platform.fs_event_id() is not None,
                "disk": self.disk(), "home": home_size,
                "top": [{"name": Path(k).name, "path": k, "size": v} for k, v in top[:8]],
                "finders": finders, "running": running, "results": results,
                "slow": [p.replace(str(self.root), "~", 1) for p in self.slow],
                "private": [{"name": n, "path": str(self.root / n), "key": f"private:{n}"}
                            for n in PRIVATE if n not in self.allowed and (self.root / n).exists()]}

    def _listed(self, key: str) -> dict | None:
        with self.lock:
            for f in self.finders.values():
                for i in f["items"]:
                    if i["key"] == key:
                        return i
        return None

    def resolve(self, key: str, action: str) -> list[dict]:
        """What an action would touch, re-checked now. Raises KeyError for things that aren't listed."""
        kind, _, rest = key.partition(":")
        if kind == "path":
            if action not in ("trash", "reveal"):
                raise StorageError("Folders can only be shown or moved to the Trash.")
            p = _abs(rest)
            why = trash_block(p, self.root) if action == "trash" else (None if _inside(p, self.root) else "Outside your home folder.")
            if why:
                raise StorageError(why)
            if not os.path.lexists(p):
                raise KeyError(key)
            return [{"key": key, "path": str(p), "label": p.name, "size": self._size_hint(p)}]
        if kind == "finder":
            f = self.finders.get(rest)
            if not f or action != "trash":
                raise KeyError(key)
            items = [i for i in f["items"] if i["bulk"] and not i["blocked"]]
            if not items:
                raise StorageError("Nothing to move.")
            return [self._recheck(i, action) for i in items]
        item = self._listed(key)
        if not item:
            raise KeyError(key)
        if action not in item["actions"] and not (action == "reveal" and kind != "trash"):
            raise StorageError(f"{item['label']} can't be {action}ed here.")
        return [self._recheck(item, action)]

    def _recheck(self, item: dict, action: str) -> dict:
        p = Path(item["path"])
        kind = item["key"].split(":", 1)[0]
        if kind == "trash":
            if p != trash_dir(self.root):
                raise StorageError("Unexpected Trash location.")
            return item
        if not os.path.lexists(p):
            raise StorageError(f"{item['label']} isn't there anymore. Rescan.")
        if action == "reveal":
            return item
        if kind == "backup":
            if p.parent != backups_dir(self.root) or p.is_symlink():
                raise StorageError("Unexpected backup location.")
        else:
            why = trash_block(p, self.root if kind != "dl" else (self.root / "Downloads").parent)
            if why:
                raise StorageError(why)
        if kind == "junk":
            repo = next((Path(r["path"]) for r in self.repos() if _inside(p, Path(r["path"]))), None)
            if not repo or str(p) not in git_ignored(repo, [p]):
                raise StorageError(f"{item['label']} is no longer ignored by git.")
        return item

    def _size_hint(self, p: Path) -> int:
        with self.lock:
            if str(p) in self.sizes:
                return self.sizes[str(p)]
        try:
            return disk_bytes(os.lstat(p)) if not p.is_dir() else 0
        except OSError:
            return 0

    def act(self, key: str, action: str) -> dict:
        if action not in ("trash", "reveal", "empty", "measure"):
            raise StorageError("Unknown action.")
        if action == "measure":
            name = key.removeprefix("private:")
            if not key.startswith("private:") or name not in PRIVATE:
                raise KeyError(key)
            targets = [{"key": key, "path": str(self.root / name), "label": name, "size": 0}]
        else:
            targets = self.resolve(key, action)
        if action == "reveal":
            reveal(Path(targets[0]["path"]))
            return {"done": True}
        with self.lock:
            if key in self.running:
                raise StorageError("Already running.")
            self.running[key] = action
        threading.Thread(target=self._do, args=(key, action, targets), daemon=True, name="fltdck-storage").start()
        return {"started": True, "key": key, "action": action}

    def _do(self, key: str, action: str, targets: list[dict]) -> None:
        before = self.disk()["free"]
        moved, errors = [], []
        if action == "measure":
            return self._measure(key, targets[0])
        for t in targets:
            try:
                if action == "empty":
                    empty_trash()
                else:
                    move_to_trash(Path(t["path"]))
                moved.append(t)
            except (StorageError, OSError, subprocess.SubprocessError) as e:
                errors.append(f"{t['label']}: {e}")
        with self.lock:
            for t in moved:
                self._forget(t, action)
            self.running.pop(key, None)
            n = len(moved)
            label = targets[0]["label"] if len(targets) == 1 else f"{n} of {len(targets)} items"
            msg = ("Trash emptied." if action == "empty" else
                   f"Moved to the Trash ({sum(t['size'] for t in moved) / GB:.1f} GB). Empty the Trash to free the space."
                   if n else None)
            self.results.insert(0, {"key": key, "label": label, "action": action, "ok": not errors,
                                    "message": msg, "error": "; ".join(errors[:3]) or None,
                                    "freed": max(0, self.disk()["free"] - before), "at": _now()})
            del self.results[20:]
        if moved and action == "trash":
            with self.lock:
                self.finders["trash"] = self._trash_finder()
        if moved:
            self._save_scan()

    def _measure(self, key: str, t: dict) -> None:
        """Measure a private folder now. macOS shows its prompt while the user is looking; a No is remembered by macOS."""
        p = Path(t["path"])
        try:
            found: list[str] = []
            sizes, denied = du(p, DU_DEPTH - 1, checked=True, big=found, big_min=self.big_min(), stall=600)
            error = ("macOS didn't allow it. Turn it on in System Settings → Privacy & Security → Files & Folders "
                     "(the fltdck service's Python), then Measure again.") if denied else None
        except StorageError as e:
            sizes, error = {}, str(e)
        with self.lock:
            if not error:
                self.allowed.add(t["label"])
                self._save()
                self.sizes.update(sizes)
                add = sizes.get(str(p), 0)
                if str(self.root) in self.sizes:
                    self.sizes[str(self.root)] += add
            self.running.pop(key, None)
            self.results.insert(0, {"key": key, "label": t["label"], "action": "measure", "ok": not error,
                                    "message": f"Measured: {sizes.get(str(p), 0) / GB:.1f} GB" if not error else None,
                                    "error": error, "freed": 0, "at": _now()})
        if not error:
            with self.lock:
                self.big_candidates += found
            f = self._downloads_finder() if t["label"] == "Downloads" else None
            b = self._big_finder()
            with self.lock:
                self.finders["big"] = b
                if f:
                    self.finders["downloads"] = f
            self._save_scan()

    def _forget(self, t: dict, action: str) -> None:
        """Drop moved items from the lists and folder sizes so the screen is right without a rescan."""
        p = t["path"]
        for f in self.finders.values():
            f["items"] = [i for i in f["items"] if i["path"] != p and not (action == "empty" and i["key"] == "trash:empty")
                          and not i["path"].startswith(p.rstrip("/") + "/")]
        size = self.sizes.pop(p, None)
        if size is None:
            size = t.get("size") or 0
        for k in [k for k in self.sizes if k.startswith(p.rstrip("/") + "/")]:
            del self.sizes[k]
        q = Path(p).parent
        while _inside(q, self.root):
            if str(q) in self.sizes:
                self.sizes[str(q)] = max(0, self.sizes[str(q)] - size)
            if q == self.root:
                break
            q = q.parent
        self.extra.clear()
