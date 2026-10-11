"""Command line entry point: `fltdck serve | service | config | doctor | demo | scan | mcp | federation`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .collect import build_snapshot, fetch_all_and_rebuild, load_cache
from .config import load_config


def _ab(c: dict) -> str:
    if c.get("upstream_gone"):
        return "gone"
    if c.get("ahead") is None:
        return "-"
    return f"+{c['ahead']}/-{c['behind']}"


def print_report(snap: dict) -> None:
    s = snap["summary"]
    err = snap.get("github_error")
    meta = snap.get("github_meta") or {}
    print(f"Snapshot {snap['generated_at']}  (took {snap['timings'].get('total_s')}s)")
    print(f"GitHub: {meta.get('login', '?')}  orgs: {', '.join(meta.get('orgs') or []) or 'none'}")
    for w in meta.get("warnings") or []:
        print(f"  warning: {w}")
    if err:
        print(f"  GITHUB ERROR ({err['kind']}): {err['message']}")
    print("Scan roots: " + ", ".join(
        f"{r['path']}{'' if r['exists'] else ' (missing)'}" for r in snap["scan_roots"]))
    print()
    print(f"  GitHub repos {s['github_total']:>4}   cloned {s['cloned']:>4}   not cloned {s['not_cloned']:>4}")
    print(f"  local-only   {s['local_only']:>4}   dirty  {s['dirty']:>4}   behind     {s['behind']:>4}")
    print()

    for bucket, title in [("cloned", "CLONED"), ("not_cloned", "NOT CLONED"), ("local_only", "LOCAL ONLY")]:
        rows = [r for r in snap["rows"] if r["bucket"] == bucket]
        print(f"== {title} ({len(rows)})")
        for r in rows:
            g = r["github"] or {}
            flags = "".join([
                " [private]" if g.get("isPrivate") else "",
                " [archived]" if g.get("isArchived") else "",
                " [fork]" if g.get("isFork") else "",
            ])
            label = f"{r['owner']}/{r['name']}" if r["owner"] else r["name"]
            if not r["clones"]:
                print(f"  {label}{flags}  pushed {(g.get('pushedAt') or '')[:10]}")
                continue
            print(f"  {label}{flags}" + (f"  — {r['note']}" if r["note"] else ""))
            for c in r["clones"]:
                branch = c["branch"] or f"(detached {c['head']})"
                dirty = f"dirty {c['dirty']}" if c["dirty"] else "clean"
                err_ = f"  ERROR: {c['error']}" if c.get("error") else ""
                print(f"      {c['path']}  [{branch}] {dirty} {_ab(c)}  "
                      f"last {(c['last_commit_date'] or '')[:10]}{err_}")
        print()


def _version() -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("fltdck")
    except PackageNotFoundError:
        return "dev"


def cmd_service(args, cfg) -> int:
    from . import service
    from .osplatform import tool_env
    if args.scmd == "install":
        print("Installing the fltdck background service…" if not args.dry_run else "Dry run: nothing is changed.")
        # keep an explicitly chosen config (flag or FLTDCK_CONFIG) when running as a service
        service.install(args.config or os.environ.get("FLTDCK_CONFIG"), dry=args.dry_run)
        if args.dry_run:
            return 0
        h = service.wait_healthy(cfg.port)
        if not h:
            print(f"Installed, but it isn't answering yet. Check: fltdck service logs")
            return 1
        print(f"Running: http://127.0.0.1:{cfg.port}  (config: {cfg.source})")
        if hint := service.linger_hint():
            print(hint)
    elif args.scmd == "uninstall":
        service.uninstall(dry=args.dry_run)
        print("Removed the background service. Config and data are kept (fltdck config path).")
    elif args.scmd == "restart":
        service.restart()
        print("Restarted." if service.wait_healthy(cfg.port) else "Restarted, but not answering yet: fltdck service logs")
    elif args.scmd == "status":
        h = service.health(cfg.port)
        print(f"service installed: {'yes' if service.installed() else 'no'}")
        state = ("another program is using this port" if h and h.get("other")
                 else f"yes, v{h['server']['version']}" if h else "no")
        print(f"answering:         {state}  (http://127.0.0.1:{cfg.port})")
        return 0 if h and not h.get("other") else 1
    elif args.scmd == "logs":
        print(service.logs(args.lines))
    return 0


def cmd_config(args, cfg) -> int:
    from . import osplatform
    if args.ccmd == "path":
        print(f"config: {cfg.source}\ndata:   {cfg.cache_path.parent}\nlogs:   {osplatform.log_dir()}")
    elif args.ccmd == "show":
        print(cfg.source.read_text(encoding="utf-8") if cfg.source else "(no config file)")
    elif args.ccmd == "edit":
        osplatform.open_folder(str(cfg.source)) if cfg.source else print("(no config file)")
    return 0


def cmd_doctor(cfg) -> int:
    """Check everything fltdck depends on and say how to fix what's missing."""
    import shutil
    from . import claude_cli, osplatform, service
    ok = True

    def line(good: bool, what: str, fix: str = "") -> None:
        nonlocal ok
        ok &= good
        print(f"  {'✓' if good else '✗'} {what}" + (f"\n      → {fix}" if fix and not good else ""))

    path = osplatform.tool_env()["PATH"]
    print(f"fltdck {_version()} on {sys.platform}, Python {sys.version.split()[0]}")
    line(bool(shutil.which("git", path=path)), "git installed", "Install git (https://git-scm.com)")
    gh = shutil.which("gh", path=path)
    line(bool(gh), "GitHub CLI installed", "Install gh (https://cli.github.com)")
    if gh:
        from . import github
        try:
            line(True, f"gh signed in as {github.check_auth()}")
        except github.GitHubError as e:
            line(False, "gh signed in", "Run: gh auth login" if e.kind == "not_authenticated" else e.message)
    roots = cfg.existing_roots
    line(bool(roots), f"scan roots found: {', '.join(str(r) for r in roots) or 'none'}",
         f"Edit scan_roots in {cfg.source}")
    for r in cfg.scan_roots:
        rs = str(r).replace(str(Path.home()), "~")
        if osplatform.is_mac_protected(rs):
            print(f"  · {rs} is a macOS-protected folder: the first scan triggers a permission prompt for Python\n"
                  f"      (System Settings → Privacy & Security → Files and Folders). Allow it, or remove it from scan_roots.")
    cli = claude_cli.find_cli(cfg.claude_cli)
    print(f"  {'✓' if cli else '·'} Claude Code CLI: {cli or 'not installed (optional; needed for Remote Control hosts)'}")
    try:
        from .server import check_bind
        check_bind(cfg)
        line(True, f"listening on {cfg.host}:{cfg.port}")
    except SystemExit as e:
        line(False, "safe network settings", str(e))
    h = service.health(cfg.port)
    line(service.installed(), "background service installed", "Run: fltdck service install")
    if h and h.get("other"):
        line(False, f"port {cfg.port} is free for fltdck", f"Another program answers on {cfg.port}. Stop it, or set server.port.")
    else:
        line(bool(h), f"fltdck answering on http://127.0.0.1:{cfg.port}", "Run: fltdck service logs")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="fltdck", description="Your repos, builds, Claude Code sessions and machines on one deck.")
    ap.add_argument("--config", help="path to config.yaml (default: see `fltdck config path`)")
    ap.add_argument("--version", action="version", version=f"fltdck {_version()}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("scan", help="rescan GitHub + local and print a report")
    sub.add_parser("show", help="print the cached report without rescanning")
    sub.add_parser("fetch", help="git fetch all local clones, then print a report")
    sp = sub.add_parser("serve", help="run the dashboard in the foreground")
    sp.add_argument("--host", help="override server.host")
    sp.add_argument("--port", type=int, help="override server.port")
    sp.add_argument("--log-file", help="write logs to this file (used by the Windows service)")
    svc = sub.add_parser("service", help="run fltdck in the background at login (launchd / systemd / Task Scheduler)")
    ssub = svc.add_subparsers(dest="scmd", required=True)
    for name, help_ in [("install", "install and start the background service"), ("uninstall", "stop and remove it"),
                        ("restart", "restart it (e.g. after upgrading)"), ("status", "is it installed and answering?"),
                        ("logs", "show recent log lines")]:
        p = ssub.add_parser(name, help=help_)
        if name in ("install", "uninstall"):
            p.add_argument("--dry-run", action="store_true", help="print what would be done")
        if name == "logs":
            p.add_argument("-n", "--lines", type=int, default=40)
    cp = sub.add_parser("config", help="where config and data live")
    csub = cp.add_subparsers(dest="ccmd", required=True)
    csub.add_parser("path", help="print the config, data and log locations")
    csub.add_parser("show", help="print the config file")
    csub.add_parser("edit", help="open the config file")
    sub.add_parser("doctor", help="check git, gh, Claude Code, config and the service")
    dp = sub.add_parser("demo", help="run the dashboard on fictional data (no scanning, no GitHub calls)")
    dp.add_argument("--port", type=int, default=8799)
    sub.add_parser("mcp", help="run the MCP server on stdio (for Hermes Agent, Claude Code, n8n)")
    fp = sub.add_parser("federation", help="link machines: this one is the primary")
    fsub = fp.add_subparsers(dest="fcmd", required=True)
    fa = fsub.add_parser("add-machine", help="allow another machine to report here; prints its config")
    fa.add_argument("name")
    fr = fsub.add_parser("remove-machine", help="revoke a machine's key and drop its data")
    fr.add_argument("name")
    fsub.add_parser("list", help="machines reporting here")
    args = ap.parse_args(argv)

    if args.cmd == "demo":
        from .demo import run as run_demo
        run_demo(args.port)
        return
    cfg = load_config(args.config)

    if args.cmd == "scan":
        print_report(build_snapshot(cfg))
    elif args.cmd == "show":
        snap = load_cache(cfg)
        if not snap:
            sys.exit("No cache yet; run `fltdck scan`.")
        print_report(snap)
    elif args.cmd == "fetch":
        snap = load_cache(cfg) or build_snapshot(cfg)
        print_report(fetch_all_and_rebuild(cfg, snap))
    elif args.cmd == "serve":
        from .server import run
        cfg.host = args.host or cfg.host
        cfg.port = args.port or cfg.port
        run(cfg, log_file=args.log_file)
    elif args.cmd == "service":
        sys.exit(cmd_service(args, cfg))
    elif args.cmd == "config":
        sys.exit(cmd_config(args, cfg))
    elif args.cmd == "doctor":
        sys.exit(cmd_doctor(cfg))
    elif args.cmd == "federation":
        from .federation import Registry, machine_name, secondary_snippet
        reg = Registry(cfg.cache_path.parent / "federation", machine_name(cfg.federation.get("machine")))
        if args.fcmd == "add-machine":
            key = reg.add_machine(args.name)
            snip = secondary_snippet(args.name, key, cfg.port)
            print(f"Added {args.name!r}. Paste this into that machine's config (fltdck config path), then run "
                  f"`fltdck service restart` there:\n")
            print(snip["yaml"])
            if snip["note"]:
                print("Note: " + snip["note"])
        elif args.fcmd == "remove-machine":
            reg.remove_machine(args.name)
            print(f"Removed {args.name!r}; its key no longer works.")
        else:
            for m in reg.machines():
                print(f"{m['name']:20} last seen {m['last_seen'] or 'never'}{' (stale)' if m['stale'] else ''}"
                      f"  repos {m['repos']}  dirty {m['dirty']}  unpushed {m['unpushed']}")
    elif args.cmd == "mcp":
        from .mcp_server import run as run_mcp
        run_mcp(cfg)


if __name__ == "__main__":
    main()
