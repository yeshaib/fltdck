<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/out/logo-dark.svg">
    <img alt="fltdck: a flight deck for your code" src="brand/out/logo-light.svg" width="400">
  </picture>
</p>

<p align="center">A free app from <a href="https://appenablement.com"><b>App Enablement</b></a></p>

**A flight deck for your code.** One place that answers: which of my GitHub repos are on this machine, what's
uncommitted or unpushed, what's failing CI, which Claude Code sessions are working or waiting for me, and what's
going on across all my machines.

Runs on **macOS, Windows and Linux** as a small local service with a web dashboard. macOS also gets a native app
with a menu bar item and an ambient display mode for a spare screen.

![Web dashboard](docs/images/web-repos.png)

## What it does

- **Repos vs. clones:** every repo you can access on GitHub (personal, org, collaborator) next to the git clones
  found on disk: cloned / not cloned / local-only, uncommitted and unpushed work, ahead/behind, last commit.
  One-click clone, fetch-all, open in editor.
- **Back up local-only work:** create a private GitHub repo for a folder that has no remote, with a preview of
  exactly what gets pushed (secret-looking and oversized files flagged, your working copy untouched).
- **PRs and builds:** reviews requested from you, your open PRs, and the default-branch build status of repos you
  watch (GitHub Actions, Xcode Cloud, or anything that reports checks).
- **Claude Code:** live sessions (working / waiting), Remote Control status, supervised `claude remote-control`
  hosts that reconnect on their own, token usage per repo and session, and cleanup of leftover worktrees and
  merged branches. Metadata only: chat text is never read.
- **Alerts where you are:** macOS notifications, Telegram (with buttons like *Start Remote Control* and commands
  like `/status`), webhooks for n8n and friends, and a daily digest.
- **Agents:** an MCP server so Hermes Agent, Claude Code or any MCP client can ask "what's waiting on me?" and act.
- **Docker:** every container with its state, health, CPU/memory and published ports as clickable links,
  grouped by Compose project and linked to the repo it was started from. Start, stop, restart and logs on the
  machine itself; an alert when a container crashes or fails its health check.
- **Disk & Cleanup:** how much space Docker (build cache, unused images, stopped containers, unused volumes),
  iOS simulators and Xcode, Android emulators and Gradle, and package caches (uv, npm, pip, Homebrew) take, and
  what can go. Rebuildable caches clean in one click; simulators, emulators and volumes are picked one by one.
  Nothing is removed automatically; you get an alert when a lot can be freed or the disk is nearly full.
- **Storage:** what fills your home folder, folder by folder, plus finders for build folders git ignores in
  idle repos (node_modules, .venv, dist…), the biggest files, old installers in Downloads, the Trash and old
  iPhone backups. Things go to the Trash (Put Back works); only on the computer itself. On macOS, Desktop,
  Documents, Downloads, Music, Pictures and Movies are measured only after you click Measure (macOS asks once).
  Results are kept between restarts, and on macOS a rescan only re-measures the folders macOS's change log says
  changed since the last one (seconds instead of minutes); Full rescan and Rescan folder are there too.
- **Several machines:** each runs its own fltdck; a primary shows every machine's repos (view only).

The macOS ambient display, made for a small second screen:

| Overview | Commit activity | Claude Code sessions |
|---|---|---|
| ![](docs/images/ambient-status.png) | ![](docs/images/ambient-activity.png) | ![](docs/images/ambient-claude.png) |

## Install

You need [git](https://git-scm.com), the [GitHub CLI](https://cli.github.com) and [uv](https://docs.astral.sh/uv/).

```bash
uv tool install fltdck        # or: pipx install fltdck
gh auth login                 # once; fltdck uses your gh login
fltdck service install        # run in the background at login, restart on failure
```

Open **http://127.0.0.1:3583**. `fltdck service install` uses launchd on macOS, a systemd user service on Linux,
and Task Scheduler on Windows.

- **macOS app (optional):** download `fltdck-<version>-macos.zip` from
  [Releases](https://github.com/yeshaib/fltdck/releases), unzip into Applications. It uses the service above
  (and can install it for you).
- **Linux servers:** to keep it running while you're logged out: `sudo loginctl enable-linger $USER`.
- **Try it without touching anything:** `uvx fltdck demo` serves the dashboard on fictional data.

Useful commands:

```bash
fltdck doctor              # check git, gh, Claude Code, config and the service
fltdck config path         # where the config, data and logs live
fltdck service status      # installed? answering?
fltdck service logs
uv tool upgrade fltdck && fltdck service restart   # update
```

## Configure

The config is created on first run with the code folders found on your machine (`~/Development`, `~/code`,
`~/source/repos`, …). `fltdck config path` shows where it is; every option is documented inside it. The main ones:

| Key | Default | |
|---|---|---|
| `scan_roots` | detected | Folders searched for git repos |
| `max_depth` | `4` | Levels below each root |
| `server.host` / `port` | `127.0.0.1` / `3583` | Use `0.0.0.0` to open it to other devices (needs `token`) |
| `server.token` | none | Required for network access; open `http://host:3583/?token=…` once |
| `claude.enabled` | `true` | Read Claude Code session metadata from `~/.claude` |
| `integrations.*` | | Background rescans, GitHub polling, digest time, webhooks |
| `disk.*` | | Background scan interval and the alert thresholds for Disk & Cleanup; Storage finder limits |
| `docker.*` | on | Container list and alerts; `remote_actions: true` allows start/stop with the token |
| `federation.*` | | Report this machine's repos to a primary (see below) |

After editing: `fltdck service restart`.

## Using it

- **Overview** (the home screen, web and Mac): one ranked list of what needs you (Claude sessions waiting, failing
  builds, reviews, crashed containers, repos not backed up or unpushed), Claude sessions with Open buttons and token
  usage, Docker, builds, a 13-week commit heatmap and your machines.
- **Web dashboard** (all OSes, phones too): tabs for Overview, Repos, Claude, GitHub, Docker, Machines and Settings. Controls that
  act on the computer (Remote Control hosts, backups, cleanup, setup) only appear when you open the page on that
  computer itself.
- **macOS app:** sidebar with buckets, PRs & builds, Claude sessions, usage and cleanup; a menu bar item with what
  needs you; **Display → Ambient Dashboard** puts a rotating status board on a second screen.
- **Remote Control:** sessions in the Claude desktop app get an Open link and QR code. To *start* a session from
  fltdck, the terminal `claude` CLI must be signed in (it has its own sign-in); fltdck shows a Sign In button where
  you start sessions until it is. Settings → Claude Code walks through installing the Claude Code CLI, signing in and accepting
  Remote Control once. Then start a host on any repo; fltdck keeps it running and restarts it when it drops
  (server mode exits after ~10 minutes offline). Open the host's link or QR code on your phone.
- **Docker:** the Docker tab (web) or Containers (Mac app) lists every container, grouped by Compose project.
  Web ports are links; a port bound to `127.0.0.1` only opens on the machine itself. Add a `fltdck.url` label to
  a container to link a specific URL instead. Telegram: `/docker`, and a *Restart* button on crash alerts.
- **Telegram:** Settings → Telegram. Create a bot with @BotFather (use a separate bot from any other tool that
  reads the same bot), paste the token, message the bot, click *Find my chat*. No inbound connections needed.
- **Webhooks:** list them under `integrations.webhooks`; bodies are JSON with an optional HMAC signature
  (`X-Fltdck-Signature`). An importable n8n workflow is in [`integrations/n8n`](integrations/n8n).
- **MCP:** add `fltdck mcp` as a stdio server, e.g. for Hermes Agent in `~/.hermes/config.yaml`:

  ```yaml
  mcp_servers:
    fltdck:
      command: fltdck
      args: ["mcp"]
  ```

  Tools: `needs_attention`, `daily_summary`, `claude_sessions`, `repo_status`, `pull_requests_and_builds`,
  `claude_usage`, `activity_summary`, `recent_events`, `refresh`, `fetch_all`, `clone_repo`, `remote_hosts`,
  `start_remote_control`, `stop_remote_control`, `docker_containers`, `docker_container_action`.

## Several machines

Each machine runs its own fltdck. On the one you want as **primary**: Settings → Machines → Add (or
`fltdck federation add-machine "Laptop"`). Paste the printed block into the other machine's config and run
`fltdck service restart` there. It then reports its repos (clones, branch, uncommitted/unpushed, ahead/behind,
last commit time; nothing else) every few minutes, outbound only.

## On your phone

`/m` is a simple phone page: Claude sessions (each with an **Open** button when Remote Control is on), Docker apps
with their links, failing builds, reviews and repos that need you. Settings → Phone (web: Settings → Phone & Tailscale)
shows ready-made links with QR codes:

- **Tailscale:** with [Tailscale](https://tailscale.com) on the computer and the phone, `http://<machine>.<tailnet>.ts.net:3583/m`
  works from anywhere (needs `server.host: 0.0.0.0` and a token). **Set up HTTPS** runs `tailscale serve`, giving a
  private `https://<machine>.<tailnet>.ts.net` address (turn on HTTPS Certificates in the Tailscale admin console first).
- **Home network:** `http://<machine>.local:3583/m` on the same Wi-Fi.

Scan the QR once; the phone keeps the sign-in. Controls that act on the computer stay on the computer.

On different networks, put both machines on [Tailscale](https://tailscale.com) and use the primary's tailnet
name; the add-machine snippet picks it up automatically. Don't expose fltdck to the internet.

## Privacy and security

Everything stays on your machines; fltdck talks only to GitHub (through `gh`), to Telegram if you set it up, and to
webhooks you configure. See [SECURITY.md](SECURITY.md) for the network model and what the service can do.

## Develop

See [CONTRIBUTING.md](CONTRIBUTING.md). `uv run fltdck demo` gives you the UI on fictional data.

## License

fltdck is a free app from [App Enablement](https://appenablement.com), open source under the [MIT License](LICENSE).
