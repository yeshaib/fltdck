"""Load config.yaml with defaults."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import osplatform as platform

TEMPLATE = Path(__file__).resolve().parent / "config_template.yaml"


def default_config_path() -> Path:
    return platform.config_dir() / "config.yaml"


def write_default_config(path: Path) -> Path:
    """Create a documented config with the code folders found on this machine."""
    roots = "\n".join(f"  - {r}" for r in platform.default_scan_roots())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.read_text(encoding="utf-8").replace("__SCAN_ROOTS__", roots), encoding="utf-8")
    return path

DEFAULT_ROOTS = platform.default_scan_roots()
# "FLTD" on a phone keypad. 8765 was the default until it collided with other local tools.
DEFAULT_PORT = 3583
DEFAULT_SKIP = ["node_modules", ".venv", "Library"]


@dataclass
class Config:
    scan_roots: list[Path]
    max_depth: int = 4
    skip_dirs: set[str] = field(default_factory=lambda: set(DEFAULT_SKIP))
    clone_root: Path | None = None
    workers: int = 16
    cache_path: Path = field(default_factory=lambda: platform.data_dir() / "snapshot.json")
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    token: str | None = None
    claude_enabled: bool = True
    claude_dir: Path = Path.home() / ".claude"
    integrations: dict = field(default_factory=dict)
    claude_cli: str | None = None           # override path to the `claude` binary
    federation: dict = field(default_factory=dict)
    docker: dict = field(default_factory=dict)
    disk: dict = field(default_factory=dict)
    remote_host_pty: bool = platform.pty_default()  # run `claude remote-control` under a pseudo-terminal
    source: Path | None = None

    @property
    def existing_roots(self) -> list[Path]:
        return [r for r in self.scan_roots if r.is_dir()]

    @property
    def default_clone_root(self) -> Path:
        if self.clone_root:
            return self.clone_root
        roots = self.existing_roots
        return roots[0] if roots else self.scan_roots[0]


def _path(value: str, base: Path) -> Path:
    p = Path(os.path.expanduser(str(value)))
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: str | os.PathLike | None = None, create: bool = True) -> Config:
    explicit = path or os.environ.get("FLTDCK_CONFIG")
    path = Path(explicit or default_config_path())
    if not path.exists() and create and not explicit:
        write_default_config(path)
    data: dict = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    base = path.parent.resolve()
    server = data.get("server") or {}
    claude = data.get("claude") or {}

    cfg = Config(
        scan_roots=[_path(r, base) for r in (data.get("scan_roots") or DEFAULT_ROOTS)],
        max_depth=int(data.get("max_depth", 4)),
        skip_dirs=set(data.get("skip_dirs") or DEFAULT_SKIP),
        clone_root=_path(data["clone_root"], base) if data.get("clone_root") else None,
        workers=max(1, int(data.get("workers", 16))),
        cache_path=(_path(data["cache_path"], base) if data.get("cache_path")
                    else platform.data_dir() / "snapshot.json"),
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", DEFAULT_PORT)),
        token=(str(server["token"]) if server.get("token") else None),
        claude_enabled=bool(claude.get("enabled", True)),
        claude_dir=_path(claude.get("dir", "~/.claude"), base),
        integrations=data.get("integrations") or {},
        federation=data.get("federation") or {},
        docker=data.get("docker") or {},
        disk=data.get("disk") or {},
        claude_cli=str(claude["cli"]) if claude.get("cli") else None,
        remote_host_pty=bool(claude.get("remote_host_pty", platform.pty_default())),
        source=path if path.exists() else None,
    )
    if os.environ.get("FLTDCK_TOKEN"):
        cfg.token = os.environ["FLTDCK_TOKEN"]
    return cfg
