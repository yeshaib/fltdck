# Changelog

## 0.1 (unreleased)

Versions are `0.1.<commit count>` (e.g. 0.1.14): every commit gets the next number.

First public release.

- Dashboard of GitHub repos vs. local clones across Windows, macOS and Linux: cloned / not cloned / local-only,
  uncommitted and unpushed work, ahead/behind, one-click clone and **backup to a new private GitHub repo**.
- PRs, review requests and build status (GitHub Actions, Xcode Cloud, any check provider) for repos you watch.
- Claude Code: live sessions, Remote Control status and supervised `claude remote-control` hosts that reconnect,
  token usage per repo, and cleanup of leftover worktrees and merged branches.
- Events to macOS notifications, webhooks (n8n) and Telegram (with action buttons and commands); daily digest.
- Docker: every container's state, health, CPU/memory and published ports as links, grouped by Compose
  project and linked to its repo; start/stop/restart and logs on the host; alerts when one crashes or turns
  unhealthy.
- Disk & Cleanup: Docker, iOS simulators / Xcode, Android emulators / Gradle and package caches, with alerts.
- Storage: browse the home folder by size and move idle build folders, big files, old downloads and old
  device backups to the Trash. A progress bar shows the folder being measured, how far along the scan is and
  about how long is left. Results are kept between restarts; on macOS a rescan only re-measures what changed
  (from the system's change log, FSEvents), with Full rescan and Rescan folder as options.
- The macOS service now runs at normal priority instead of "Background", which throttled every scan 4–5×.
- Overview home screen (web and Mac) with one ranked "needs attention" list across everything.
- Phone page (`/m`) and Tailscale setup with QR codes; Claude desktop sessions get Remote Control links.
- MCP server for agents (Hermes Agent, Claude Code).
- Multiple machines: each runs its own fltdck; a primary shows everyone's repos.
- Web dashboard for every OS, native macOS app with menu bar item and an ambient display mode.
- `fltdck service install` for launchd, systemd and Task Scheduler; `fltdck doctor`; `fltdck demo`.
