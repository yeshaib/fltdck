# Security

fltdck runs a small web server on your machine and can act on your repos, so its defaults are conservative.

## What it can do

- Read your GitHub repos through your `gh` login, and git state of local clones.
- Read Claude Code session **metadata** from `~/.claude` (names, status, token counts). It never reads chat text.
- Read Docker container state through the `docker` CLI. Environment variables are never read or returned
  (they often hold secrets); container logs are only served to the machine itself.
- On request: clone repos, `git fetch`, create a GitHub repo and push (backup), remove merged branches/worktrees
  (git's safe commands only), start `claude remote-control` hosts, and start/stop/restart/pause containers
  (never remove them). Container actions are local-only unless `docker.remote_actions` is turned on.
- Disk & Cleanup, only on request and only from the computer itself: prune Docker build cache and unused images,
  remove a stopped container or unused volume you picked, delete simulators whose iOS version is gone, erase or
  delete a simulator you picked, wipe or delete an Android emulator you picked, and clear Xcode DerivedData, Gradle
  and package-manager caches. Running simulators/emulators, in-use volumes and a running Gradle daemon are refused,
  and file deletions stay inside each tool's own folder.

## Network exposure

- By default the server listens on `127.0.0.1` only.
- To open it to other devices, set `server.host: 0.0.0.0` **and** `server.token`. fltdck refuses to listen on the
  network without a token. Requests from the machine itself are trusted.
- Actions that control the machine (Remote Control hosts, backups, cleanup, Claude setup, Telegram setup, adding
  machines) only accept requests from the machine itself, even with a valid token.
- Multi-machine reports use a separate key per machine, issued by the primary and revocable. Use a private
  network such as Tailscale between machines; don't expose fltdck to the internet.
- The Telegram integration uses long polling (no inbound connections). Buttons carry random single-use tokens that
  expire after 48 hours, and only the linked chat is served.

Requests forwarded by a reverse proxy on the same machine (for example `tailscale serve`, which connects from
127.0.0.1) are recognised by their forwarding headers and treated like any other remote request: they need the
token and can't use this-computer-only actions. Without a token, fltdck refuses every request that isn't from the
computer itself.

## Secrets on disk

Bot tokens and machine keys live in the data folder (`fltdck config path`) with owner-only permissions where the OS
supports it. They are never sent to the web UI.

## Reporting a vulnerability

Please use GitHub's **Report a vulnerability** (Security → Advisories) on this repository instead of a public issue.
