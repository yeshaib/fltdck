"""Tailscale: this machine's tailnet name and addresses, and optional HTTPS via `tailscale serve`.

fltdck doesn't need Tailscale to be reachable over it: when it listens on 0.0.0.0 (with a token), other devices on
the tailnet reach it at http://<machine>.<tailnet>.ts.net:<port>, encrypted by WireGuard. `tailscale serve` adds a
proper https:// address on port 443, private to the tailnet. It needs HTTPS certificates turned on for the tailnet
(admin console → DNS → HTTPS Certificates).

Requests that `tailscale serve` forwards arrive from 127.0.0.1; server.request_is_local() treats them as remote.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time

from . import osplatform as platform

_cache: dict = {}
_lock = threading.Lock()


def find_cli() -> str | None:
    return shutil.which("tailscale", path=platform.tool_env()["PATH"]) or next(
        (p for p in platform.tailscale_candidates() if shutil.which(p)), None)


def _run(cli: str, args: list[str], timeout: float = 10) -> subprocess.CompletedProcess:
    return subprocess.run([cli, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, stdin=subprocess.DEVNULL)


def parse_status(status: dict, serve: dict, port: int) -> dict:
    """Pure: `tailscale status --json` and `tailscale serve status --json` → what fltdck shows."""
    me = status.get("Self") or {}
    name = (me.get("DNSName") or "").rstrip(".") or None
    running = status.get("BackendState") == "Running"
    https_ok = bool(status.get("CertDomains"))
    serve_url = None
    for hostport, web in (serve.get("Web") or {}).items():
        for path, h in (web.get("Handlers") or {}).items():
            proxy = h.get("Proxy") or ""
            if proxy.rstrip("/").endswith(f":{port}") and ("127.0.0.1" in proxy or "localhost" in proxy):
                host, _, p = hostport.rpartition(":")
                serve_url = f"https://{host}" + ("" if p == "443" else f":{p}") + (path if path != "/" else "")
    return {"installed": True, "running": running, "dns_name": name, "ips": me.get("TailscaleIPs") or [],
            "https_available": https_ok, "serve_url": serve_url,
            "direct_url": f"http://{name}:{port}" if name else None}


def status(port: int, max_age: float = 30, force: bool = False) -> dict:
    with _lock:
        c = _cache.get(port)
        if c and not force and time.time() - c[0] < max_age:
            return c[1]
    cli = find_cli()
    if not cli:
        out = {"installed": False, "running": False, "dns_name": None, "ips": [], "https_available": False,
               "serve_url": None, "direct_url": None}
    else:
        try:
            st = json.loads(_run(cli, ["status", "--json"]).stdout or "{}")
            sv = json.loads(_run(cli, ["serve", "status", "--json"]).stdout or "{}")
            out = parse_status(st, sv, port)
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            out = {"installed": True, "running": False, "dns_name": None, "ips": [], "https_available": False,
                   "serve_url": None, "direct_url": None, "error": str(e)}
    with _lock:
        _cache[port] = (time.time(), out)
    return out


class TailscaleError(Exception):
    def __init__(self, message: str, approve_url: str | None = None):
        super().__init__(message)
        self.approve_url = approve_url


def set_serve(port: int, on: bool) -> dict:
    """Turn `tailscale serve` (https on 443 → this fltdck) on or off."""
    cli = find_cli()
    if not cli:
        raise TailscaleError("Tailscale isn't installed.")
    args = ["serve", "--bg", "--https=443", f"http://127.0.0.1:{port}"] if on else ["serve", "--https=443", "off"]
    try:
        r = _run(cli, args, timeout=20)
    except subprocess.TimeoutExpired as e:
        # When Serve isn't enabled for the tailnet yet, tailscale prints an approval link and waits for it.
        out = (e.stdout or b"").decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        link = re.search(r"https://login\.tailscale\.com/\S+", out)
        raise TailscaleError("Tailscale needs you to allow Serve for your tailnet"
                             + (f": open {link.group(0)}, approve, then try again." if link else
                                ". Open the Tailscale admin console, enable HTTPS Certificates, then try again."),
                             link.group(0) if link else None) from None
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if "https" in msg.lower() and ("cert" in msg.lower() or "enable" in msg.lower()):
            msg = ("HTTPS isn't enabled for your tailnet. In the Tailscale admin console open DNS and turn on "
                   "HTTPS Certificates, then try again.\n\n" + msg)
        raise TailscaleError(msg or "tailscale serve failed")
    return status(port, force=True)
