"""Disk & Cleanup: find space taken by developer tools and free it on request.

Areas: Docker (build cache, unused images, stopped containers, unused volumes), iOS simulators and Xcode
(DerivedData, device support), Android emulators and Gradle caches, and package manager caches (uv, npm, pip,
Homebrew).

Rules:
- Nothing is removed unless the user asks, one item at a time, and only items from a fresh scan.
- Bulk actions are limited to things tools rebuild or re-download (caches, build cache, unused images,
  simulators whose iOS version is gone). Data (Docker volumes, stopped containers, simulators, emulators) is
  always listed individually.
- Running things are never touched: booted simulators, running emulators, in-use volumes, a running Gradle daemon.
- File deletions are confined to the known tool folders (no symlinks followed out of them).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from . import docker as dk
from . import osplatform as platform

GB = 1_000_000_000


class CleanupError(Exception):
    pass


def _run(args: list[str], timeout: float = 60, extra_path: list[str] | None = None) -> subprocess.CompletedProcess:
    env = platform.tool_env()
    if extra_path:
        env["PATH"] = os.pathsep.join([*extra_path, env["PATH"]])
    return subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          env=env, stdin=subprocess.DEVNULL)


def _which(name: str, extra: list[str] | None = None) -> str | None:
    return shutil.which(name, path=os.pathsep.join([*(extra or []), platform.tool_env()["PATH"]]))


def size_of(path: Path) -> int:
    """Bytes actually used on disk (sparse files and clones count what they occupy)."""
    if not path.exists():
        return 0
    if not platform.IS_WINDOWS and shutil.which("du"):
        try:
            r = subprocess.run(["du", "-sk", str(path)], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=300)
            if r.stdout.split():
                return int(r.stdout.split()[0]) * 1024
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
    total = 0
    for root, dirs, files in os.walk(path, followlinks=False):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
                total += getattr(st, "st_blocks", 0) * 512 or st.st_size
            except OSError:
                pass
    return total


def _item(key: str, label: str, size: int, actions: list[str], detail: str = "", *, bulk: bool = False,
          reclaim: int | None = None, blocked: str | None = None, meta: dict | None = None) -> dict:
    """One cleanable thing. `reclaim` is what cleaning it frees (defaults to its size)."""
    return {"key": key, "label": label, "size": size, "reclaimable": size if reclaim is None else reclaim,
            "actions": actions, "detail": detail, "bulk": bulk, "blocked": blocked, "meta": meta or {}}


# --- Docker

def parse_docker_df(data: dict) -> dict:
    """`docker system df -v --format '{{json .}}'` → build cache, image, volume and container figures."""
    b = dk._bytes
    cache = [c for c in data.get("BuildCache") or []]
    cache_total = sum(b(c.get("Size") or "") or 0 for c in cache)
    cache_free = sum(b(c.get("Size") or "") or 0 for c in cache if str(c.get("InUse")).lower() != "true"
                     and str(c.get("Shared")).lower() != "true")
    images = data.get("Images") or []
    unused = [i for i in images if str(i.get("Containers") or "0") in ("0", "")]
    # An unused image frees its unique layers; shared layers stay with images still in use.
    unused_bytes = sum(b(i.get("UniqueSize") or "") or 0 for i in unused)
    volumes = [{"name": v["Name"], "size": b(v.get("Size") or "") or 0, "links": int(v.get("Links") or 0),
                "anonymous": "com.docker.volume.anonymous" in (v.get("Labels") or "")}
               for v in data.get("Volumes") or [] if v.get("Name")]
    return {"build_cache": cache_total, "build_cache_free": cache_free or cache_total,
            "images_total": sum(b(i.get("Size") or "") or 0 for i in images), "unused_images": len(unused),
            "unused_bytes": unused_bytes, "volumes": volumes}


def scan_docker(disk_file: Path | None) -> dict:
    area = {"id": "docker", "title": "Docker", "available": False, "message": None, "items": [],
            "footprint": size_of(disk_file) if disk_file and disk_file.exists() else None}
    cli = dk.find_cli()
    if not cli:
        area["message"] = "Docker isn't installed."
        return area
    try:
        data = json.loads(dk._run(cli, ["system", "df", "-v", "--format", "{{json .}}"], timeout=120) or "{}")
        ps = [json.loads(line) for line in dk._run(cli, ["ps", "-a", "--filter", "status=exited", "--filter",
                                                          "status=created", "--format", "{{json .}}"]).splitlines() if line]
    except dk.DockerError as e:
        area["message"] = str(e)
        return area
    except ValueError as e:
        area["message"] = f"Unexpected docker output: {e}"
        return area
    d = parse_docker_df(data)
    area["available"] = True
    items = area["items"]
    if d["build_cache"]:
        items.append(_item("docker:build-cache", "Build cache", d["build_cache"], ["clean"],
                           "Layers saved from image builds. Docker rebuilds them on the next build (slower once).",
                           bulk=True, reclaim=d["build_cache_free"]))
    if d["unused_images"]:
        items.append(_item("docker:images", f"{d['unused_images']} unused image{'s' if d['unused_images'] != 1 else ''}",
                           d["unused_bytes"], ["clean"],
                           "Images no container uses (running or stopped). Pulled or rebuilt again when needed.",
                           bulk=True))
    for c in ps:
        name = (c.get("Names") or "").split(",")[0]
        items.append(_item(f"docker:container:{c['ID'][:12]}", name or c["ID"][:12], dk._bytes(
            (c.get("Size") or "0B").split(" ")[0]) or 0, ["delete"],
            f"Stopped container · {c.get('Image', '')} · {c.get('Status', '')}. Removing it deletes its "
            "writable layer; volumes stay.", meta={"image": c.get("Image")}))
    for v in d["volumes"]:
        if v["links"] == 0:
            items.append(_item(f"docker:volume:{v['name']}", v["name"] if not v["anonymous"] else v["name"][:12] + "…",
                               v["size"], ["delete"],
                               ("Anonymous volume" if v["anonymous"] else "Volume") + " no container uses. "
                               "Volumes hold data (e.g. databases); deleting it is permanent.",
                               meta={"name": v["name"]}))
    return area


def docker_action(key: str, action: str) -> str:
    cli = dk.find_cli()
    if not cli:
        raise CleanupError("Docker isn't installed.")
    if key == "docker:build-cache":
        out = dk._run(cli, ["builder", "prune", "-f"], timeout=900)
    elif key == "docker:images":
        out = dk._run(cli, ["image", "prune", "-a", "-f"], timeout=900)
    elif key.startswith("docker:container:") and action == "delete":
        out = dk._run(cli, ["rm", key.split(":", 2)[2]], timeout=120)   # no -f: refuses a running container
    elif key.startswith("docker:volume:") and action == "delete":
        out = dk._run(cli, ["volume", "rm", key.split(":", 2)[2]], timeout=120)   # refuses an in-use volume
    else:
        raise CleanupError("Unknown Docker cleanup.")
    return (out.strip().splitlines() or ["Done."])[-1]


# --- iOS simulators and Xcode

def parse_simctl(data: dict) -> list[dict]:
    out = []
    for runtime, devs in (data.get("devices") or {}).items():
        m = re.search(r"SimRuntime\.(\w+)-([\d-]+)$", runtime)
        rt = f"{m.group(1)} {m.group(2).replace('-', '.')}" if m else runtime.rsplit(".", 1)[-1]
        for d in devs:
            out.append({"udid": d["udid"], "name": d.get("name", "?"), "runtime": rt, "state": d.get("state"),
                        "available": bool(d.get("isAvailable")), "size": int(d.get("dataPathSize") or 0),
                        "last_booted": d.get("lastBootedAt")})
    return out


def scan_xcode(paths: dict) -> dict:
    area = {"id": "xcode", "title": "iOS simulators & Xcode", "available": False, "message": None, "items": [],
            "footprint": None}
    if not platform.IS_MAC:
        area["message"] = "Only on macOS."
        return area
    if not _which("xcrun"):
        area["message"] = "Xcode isn't installed."
        return area
    try:
        sims = parse_simctl(json.loads(_run(["xcrun", "simctl", "list", "devices", "-j"], timeout=60).stdout or "{}"))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        area["message"] = f"Couldn't list simulators: {e}"
        return area
    area["available"] = True
    area["footprint"] = size_of(paths["sim_devices"])
    gone = [s for s in sims if not s["available"]]
    if gone:
        area["items"].append(_item("sim:unavailable", f"{len(gone)} simulator{'s' if len(gone) != 1 else ''} for removed iOS versions",
                                   sum(s["size"] for s in gone), ["clean"],
                                   "Their iOS runtime is no longer installed, so they can't run anymore.", bulk=True,
                                   meta={"names": [s["name"] for s in gone][:12]}))
    for key, label, detail in (("derived_data", "Xcode DerivedData", "Build products and indexes. Xcode rebuilds them."),
                               ("device_support", "iOS DeviceSupport", "Debug symbols copied from connected devices. "
                                                                       "Copied again when you connect a device.")):
        p = paths.get(key)
        if p and p.exists():
            n = size_of(p)
            if n:
                area["items"].append(_item(f"xcode:{key}", label, n, ["clean"], detail, bulk=True))
    for s in sorted((s for s in sims if s["available"]), key=lambda s: -s["size"]):
        if s["size"] < 50_000_000:   # never-used simulators: nothing to gain
            continue
        booted = s["state"] == "Booted"
        last = f" · last used {s['last_booted'][:10]}" if s.get("last_booted") else ""
        area["items"].append(_item(f"sim:device:{s['udid']}", f"{s['name']} ({s['runtime']})", s["size"],
                                   ["erase", "delete"], f"Simulator{last}. Erase resets it to new; Delete removes it.",
                                   blocked="Running: shut it down first" if booted else None,
                                   meta={"udid": s["udid"], "state": s["state"]}))
    return area


def _clear_dir(path: Path, root: Path) -> None:
    """Delete everything inside `path`, which must be `root` or inside it."""
    real, base = path.resolve(), root.resolve()
    if not (real == base or base in real.parents):
        raise CleanupError("Refusing to delete outside the tool's folder.")
    if path.is_symlink():
        raise CleanupError("Refusing to follow a symlink.")
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def xcode_action(key: str, action: str, paths: dict) -> str:
    if key == "sim:unavailable":
        r = _run(["xcrun", "simctl", "delete", "unavailable"], timeout=300)
    elif key.startswith("sim:device:") and action in ("erase", "delete"):
        r = _run(["xcrun", "simctl", action, key.split(":", 2)[2]], timeout=300)
    elif key in ("xcode:derived_data", "xcode:device_support"):
        p = paths[key.split(":", 1)[1]]
        _clear_dir(p, p)
        return "Cleared."
    else:
        raise CleanupError("Unknown Xcode cleanup.")
    if r.returncode != 0:
        raise CleanupError((r.stderr or r.stdout).strip() or "simctl failed")
    return "Done."


# --- Android emulators and Gradle

def running_command_lines() -> list[str]:
    if platform.IS_WINDOWS:
        return []
    try:
        return _run(["ps", "-axo", "command="], timeout=10).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []


def avd_running(name: str, avd_dir: Path, procs: list[str]) -> bool:
    if any(re.search(rf"(-avd\s+|@){re.escape(name)}(\s|$)", p) and ("emulator" in p or "qemu" in p) for p in procs):
        return True
    lock = avd_dir / "hardware-qemu.ini.lock"   # the emulator writes its process id here while running
    try:
        pid = int(lock.read_text(encoding="utf-8", errors="replace").strip() or "0")
    except (OSError, ValueError):
        return False
    return pid > 0 and platform.pid_alive(pid)   # a crash leaves the file behind with a dead pid


def scan_android(paths: dict) -> dict:
    area = {"id": "android", "title": "Android emulators & Gradle", "available": False, "message": None,
            "items": [], "footprint": None}
    root, gradle = paths["android_avd"], paths["gradle_caches"]
    if not root.is_dir() and not gradle.is_dir():
        area["message"] = "No Android emulators or Gradle caches found."
        return area
    area["available"] = True
    procs = running_command_lines()
    if gradle.is_dir():
        n = size_of(gradle)
        daemon = any("GradleDaemon" in p for p in procs)
        area["items"].append(_item("gradle:caches", "Gradle caches", n, ["clean"],
                                   "Downloaded dependencies and build outputs. Gradle downloads them again on the next build.",
                                   bulk=True, blocked="A Gradle daemon is running: run ./gradlew --stop first" if daemon else None))
    if root.is_dir():
        total = 0
        for ini in sorted(root.glob("*.ini")):
            name = ini.stem
            d = root / f"{name}.avd"
            if not d.is_dir():
                continue
            n = size_of(d)
            total += n
            data = sum(size_of(p) for p in _avd_data_files(d))
            last = datetime.fromtimestamp(d.stat().st_mtime).strftime("%Y-%m-%d")
            area["items"].append(_item(f"android:avd:{name}", name, n, ["wipe", "delete"],
                                       f"Emulator · last used {last}. Wipe data resets it (frees about "
                                       f"{data / GB:.1f} GB); Delete removes it.",
                                       reclaim=n, blocked="Running: close the emulator first" if avd_running(name, d, procs) else None,
                                       meta={"wipe_frees": data, "last_used": last}))
        area["footprint"] = total
    return area


def _avd_data_files(d: Path) -> list[Path]:
    """What `emulator -wipe-data` throws away: user data, cache and snapshots."""
    return [p for p in d.iterdir() if p.name.startswith(("userdata-qemu.img", "cache.img")) or p.name == "snapshots"]


def android_action(key: str, action: str, paths: dict) -> str:
    root = paths["android_avd"]
    if key == "gradle:caches":
        g = paths["gradle_caches"]
        if any("GradleDaemon" in p for p in running_command_lines()):
            raise CleanupError("A Gradle daemon is running. Stop it (./gradlew --stop) and try again.")
        _clear_dir(g, g)
        return "Cleared."
    if not key.startswith("android:avd:"):
        raise CleanupError("Unknown Android cleanup.")
    name = key.split(":", 2)[2]
    d = root / f"{name}.avd"
    if not re.fullmatch(r"[\w.-]+", name) or not d.is_dir():
        raise CleanupError("No such emulator.")
    if avd_running(name, d, running_command_lines()):
        raise CleanupError("That emulator is running. Close it first.")
    if action == "wipe":
        for p in _avd_data_files(d):
            if p.is_dir() and not p.is_symlink():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)
        return "Data wiped; it starts like new next time."
    if action == "delete":
        tool = _which("avdmanager", platform.android_tool_dirs())
        if tool:
            r = _run([tool, "delete", "avd", "-n", name], timeout=120, extra_path=platform.android_tool_dirs())
            if r.returncode == 0:
                return "Deleted."
        _clear_dir(d, root)   # no avdmanager (or it failed): remove the files ourselves
        d.rmdir()
        (root / f"{name}.ini").unlink(missing_ok=True)
        return "Deleted."
    raise CleanupError("Unknown action.")


# --- Package caches

CACHES = {   # key: (tool, label, how to find the folder, how to clean, detail)
    "uv": ("uv", "uv cache", ["uv", "cache", "dir"], ["uv", "cache", "clean"], "Python packages uv downloaded."),
    "npm": ("npm", "npm cache", ["npm", "config", "get", "cache"], ["npm", "cache", "clean", "--force"],
            "JavaScript packages npm downloaded."),
    "pip": ("pip3", "pip cache", ["pip3", "cache", "dir"], ["pip3", "cache", "purge"], "Python packages pip downloaded."),
    "brew": ("brew", "Homebrew downloads", ["brew", "--cache"], ["brew", "cleanup", "--prune=all", "-s"],
             "Installers and old versions Homebrew kept."),
}


def scan_caches() -> dict:
    area = {"id": "caches", "title": "Package caches", "available": True, "message": None, "items": [], "footprint": None}
    for key, (tool, label, where, _clean, detail) in CACHES.items():
        if not _which(tool):
            continue
        try:
            out = _run(where, timeout=30).stdout.strip().splitlines()
        except (OSError, subprocess.SubprocessError):
            continue
        p = Path(out[-1]) if out else None
        if p and p.is_dir():
            n = size_of(p)
            if n > 20_000_000:
                area["items"].append(_item(f"cache:{key}", label, n, ["clean"], detail + " Downloaded again when needed.",
                                           bulk=True, meta={"path": str(p)}))
    if not area["items"]:
        area["message"] = "Nothing worth cleaning."
    return area


def cache_action(key: str) -> str:
    entry = CACHES.get(key.split(":", 1)[1])
    if not entry:
        raise CleanupError("Unknown cache.")
    r = _run(entry[3], timeout=600)
    if r.returncode != 0:
        raise CleanupError((r.stderr or r.stdout).strip()[-300:] or "failed")
    return "Cleared."


# --- Orchestration

SCANNERS = ("docker", "xcode", "android", "caches")
AREA_TITLES = {"docker": "Docker", "xcode": "iOS simulators & Xcode", "android": "Android emulators & Gradle", "caches": "Package caches"}


class DiskCleanup:
    def __init__(self, cfg: dict, state_path: Path, emit=None):
        self.cfg = cfg
        self.paths = platform.cleanup_paths()
        self.state_path = state_path
        self.emit = emit or (lambda *a, **k: None)
        self.lock = threading.Lock()
        self.areas: dict[str, dict] = {}
        self.scanned_at: str | None = None
        self.scanning = False
        self.running: dict[str, str] = {}      # key -> action in progress
        self.steps: dict[str, dict] = {}       # key -> {step, began, free_before, expected} for progress
        self.scan_at: tuple[int, str, float] | None = None   # (area index, area id, began) while scanning
        self.results: list[dict] = []           # recent cleanups, newest first

    def scan_area(self, area: str) -> dict:
        return {"docker": lambda: scan_docker(self.paths.get("docker_disk")), "xcode": lambda: scan_xcode(self.paths),
                "android": lambda: scan_android(self.paths), "caches": scan_caches}[area]()

    def scan(self) -> None:
        with self.lock:
            if self.scanning:
                return
            self.scanning = True
        try:
            began = time.monotonic()
            for n, a in enumerate(SCANNERS):
                self.scan_at = (n, a, began)
                try:
                    res = self.scan_area(a)
                except Exception as e:  # one broken tool shouldn't hide the others
                    res = {"id": a, "title": a, "available": False, "message": f"Scan failed: {e}", "items": [],
                           "footprint": None}
                with self.lock:
                    self.areas[a] = res
            self.scanned_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.alerts()
        finally:
            self.scanning = False
            self.scan_at = None

    def disk(self) -> dict:
        u = shutil.disk_usage(Path.home())
        return {"total": u.total, "used": u.used, "free": u.free}

    def overview(self) -> dict:
        with self.lock:
            areas = [self.areas[a] for a in SCANNERS if a in self.areas]
            running = dict(self.running)
            results = list(self.results[:10])
        progress = self.progress(running)
        for a in areas:
            a["reclaimable"] = sum(i["reclaimable"] for i in a["items"] if i["bulk"] and not i["blocked"])
            a["listed"] = sum(i["reclaimable"] for i in a["items"] if not i["bulk"])
        return {"scanned_at": self.scanned_at, "scanning": self.scanning, "disk": self.disk(), "areas": areas,
                "reclaimable": sum(a["reclaimable"] for a in areas), "running": running, "progress": progress, "results": results,
                "thresholds": self.thresholds()}

    def thresholds(self) -> dict:
        return {"alert_reclaimable": float(self.cfg.get("alert_reclaimable_gb", 10)) * GB,
                "low_disk": float(self.cfg.get("low_disk_gb", 20)) * GB}

    # --- actions

    def _area_of(self, key: str) -> str:
        area = {"docker": "docker", "sim": "xcode", "xcode": "xcode", "android": "android", "gradle": "android",
                "cache": "caches"}.get(key.split(":", 1)[0])
        if not area:
            raise KeyError(key)
        return area

    def _check(self, area: str, key: str, action: str, items: list[dict]) -> dict:
        item = next((i for i in items if i["key"] == key), None)
        if not item:
            raise KeyError(key)
        if action not in item["actions"]:
            raise CleanupError(f"{item['label']} can't be {action}d.")
        if item["blocked"]:
            raise CleanupError(item["blocked"])
        return item

    def find(self, key: str, action: str) -> tuple[str, dict]:
        """Rescan the item's area and check it's still there and still allowed (slow: simulators run du)."""
        area = self._area_of(key)
        fresh = self.scan_area(area)          # act only on what's there right now
        with self.lock:
            self.areas[area] = fresh
        return area, self._check(area, key, action, fresh["items"])

    def start(self, key: str, action: str) -> dict:
        """Check against the last scan and return at once; the slow recheck and the cleanup run in the background."""
        area = self._area_of(key)
        with self.lock:
            cached = self.areas.get(area)
        if cached is None:
            cached = self.scan_area(area)
            with self.lock:
                self.areas[area] = cached
        item = self._check(area, key, action, cached["items"])
        with self.lock:
            if key in self.running:           # checked and claimed together: a second click can't start a second run
                raise CleanupError("Already running.")
            self.running[key] = action
            self.steps[key] = {"step": "checking", "began": time.monotonic(), "free_before": self.disk()["free"],
                               "expected": item["reclaimable"] if action not in ("erase", "wipe") else
                               ((item.get("meta") or {}).get("wipe_frees") if action == "wipe" else item["size"])}
        threading.Thread(target=self._do, args=(key, action, item), daemon=True, name="fltdck-cleanup").start()
        return {"started": True, "key": key, "action": action}

    def _do(self, key: str, action: str, listed: dict) -> None:
        t0, before, area, item = time.time(), self.disk()["free"], self._area_of(key), listed
        try:
            area, item = self.find(key, action)
            self.steps.get(key, {})["step"] = action
            if area == "docker":
                msg = docker_action(key, action)
            elif area == "xcode":
                msg = xcode_action(key, action, self.paths)
            elif area == "android":
                msg = android_action(key, action, self.paths)
            else:
                msg = cache_action(key)
            ok, error = True, None
        except KeyError:
            ok, msg, error = False, None, "It isn't there anymore."
        except (CleanupError, dk.DockerError, OSError, subprocess.SubprocessError) as e:
            ok, msg, error = False, None, str(e)
        freed = max(0, self.disk()["free"] - before)
        with self.lock:
            if ok and action != "erase" and area in self.areas:   # gone: hide it now, the rescan below confirms
                a = self.areas[area]
                self.areas[area] = {**a, "items": [i for i in a["items"] if i["key"] != key]}
            self.running.pop(key, None)
            self.steps.pop(key, None)
            self.results.insert(0, {"key": key, "label": item["label"], "action": action, "ok": ok, "message": msg,
                                    "error": error, "freed": freed, "expected": item["reclaimable"] if action != "erase" else None,
                                    "seconds": round(time.time() - t0, 1),
                                    "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
            del self.results[20:]
        try:
            fresh = self.scan_area(area)
            with self.lock:
                self.areas[area] = fresh
        except Exception:
            pass

    STEP_LABELS = {"checking": "Checking it's still there", "clean": "Cleaning", "delete": "Deleting",
                   "erase": "Erasing", "wipe": "Wiping data"}

    def progress(self, running: dict[str, str]) -> dict:
        """What's happening right now: the scan's area, and for each cleanup its step, time and space freed so far."""
        now, free = time.monotonic(), None
        out: dict = {"scan": None, "items": {}}
        at = self.scan_at
        if at and self.scanning:
            n, a, began = at
            out["scan"] = {"area": a, "title": AREA_TITLES.get(a, a), "index": n, "of": len(SCANNERS),
                           "fraction": n / len(SCANNERS), "elapsed": round(now - began)}
        for key in running:
            st = self.steps.get(key)
            if not st:
                continue
            if free is None:
                free = self.disk()["free"]
            freed = max(0, free - st["free_before"])
            exp = st["expected"] or 0
            out["items"][key] = {"step": st["step"], "label": self.STEP_LABELS.get(st["step"], st["step"].capitalize()),
                                 "elapsed": round(now - st["began"]), "freed": freed, "expected": exp or None,
                                 "fraction": min(0.99, freed / exp) if exp > 0 and freed > 0 and st["step"] != "checking" else None}
        return out

    # --- alerts (each fires once per crossing; the state survives restarts)

    def _state(self) -> dict:
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def alerts(self) -> None:
        st, t = self._state(), self.thresholds()
        o = self.overview()
        rec, free = o["reclaimable"], o["disk"]["free"]
        new = dict(st)
        if t["alert_reclaimable"] > 0:
            if rec >= t["alert_reclaimable"] and not st.get("reclaimable"):
                self.emit("disk.reclaimable", f"{rec / GB:.0f} GB can be freed",
                          "Caches and build leftovers you can clean up in fltdck → Disk & Cleanup: "
                          + ", ".join(f"{a['title']} {a['reclaimable'] / GB:.1f} GB" for a in o["areas"] if a["reclaimable"] > GB / 2),
                          {"reclaimable": rec})
                new["reclaimable"] = True
            elif rec < t["alert_reclaimable"] * 0.5:
                new["reclaimable"] = False
        if t["low_disk"] > 0:
            if free < t["low_disk"] and not st.get("low"):
                self.emit("disk.low", f"Disk almost full: {free / GB:.0f} GB free",
                          f"{rec / GB:.0f} GB can be freed in fltdck → Disk & Cleanup.", {"free": free, "reclaimable": rec})
                new["low"] = True
            elif free > t["low_disk"] * 1.5:
                new["low"] = False
        if new != st:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(new), encoding="utf-8")

    def run_forever(self, stop: threading.Event) -> None:
        stop.wait(30)   # let startup settle
        while not stop.is_set():
            self.scan()
            stop.wait(max(1.0, float(self.cfg.get("scan_hours", 6))) * 3600)
