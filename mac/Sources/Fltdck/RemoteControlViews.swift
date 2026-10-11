import AppKit
import SwiftUI

struct HostDraft: Identifiable {
    let path: String
    var id: String { path }
}

// MARK: - Settings → Claude Code

struct ClaudeCodeSettings: View {
    @Environment(Store.self) private var store
    @State private var setup: ClaudeSetup?
    @State private var loadError: String?
    @State private var folder = ""
    @State private var watching = false

    var body: some View {
        Form {
            Section {
                step(1, "Install the Claude Code CLI", done: setup?.installed == true,
                     detail: setup?.installed == true ? "\(setup?.version ?? "installed") · \(store.tilde(setup?.path ?? ""))"
                                                      : "Needed to run Remote Control hosts.") {
                    Button("Install…") {
                        runStep(setup?.installCommands["native"] ?? "curl -fsSL https://claude.ai/install.sh | bash",
                                folder: nil, title: "Install Claude Code",
                                after: "Close this window; fltdck picks it up automatically.")
                    }
                    .help("Runs the official installer in Terminal. It installs to ~/.local/bin and keeps itself updated.")
                    if setup?.homebrewAvailable == true {
                        Button("Use Homebrew…") {
                            runStep(setup?.installCommands["homebrew"] ?? "brew install --cask claude-code", folder: nil,
                                    title: "Install Claude Code (Homebrew)", after: "Close this window.")
                        }
                        .help("brew install --cask claude-code (doesn't auto-update; use brew upgrade).")
                    }
                }
                step(2, "Sign in with an account that has Remote Control", done: setup?.eligible == true,
                     detail: signInDetail) {
                    Button("Sign In…") {
                        runStep("claude auth login", folder: folder, title: "Sign in to Claude Code",
                                after: "When the browser sign-in finishes, close this window and return to fltdck.")
                    }
                    .disabled(setup?.installed != true)
                    .help("Runs claude auth login in Terminal and finishes in your browser.")
                }
                step(3, "Accept Remote Control (one time)", done: setup?.remoteControlConfirmed == true,
                     detail: setup?.remoteControlConfirmed == true
                        ? "Done. A host has started successfully."
                        : "Answer “y” to “Enable Remote Control?”. When a session link appears, press Ctrl+C.") {
                    Button("Accept in Terminal…") {
                        runStep("claude remote-control", folder: folder, title: "Accept Remote Control",
                                after: "Close this window and create a host in fltdck (Claude Code → Sessions).")
                    }
                    .disabled(setup?.eligible != true)
                }
                Picker("Folder for steps 2 and 3", selection: $folder) {
                    ForEach(folders, id: \.self) { Text(store.tilde($0)).tag($0) }
                }
                HStack {
                    if watching { ProgressView().controlSize(.small); Text("Watching for changes…").foregroundStyle(.secondary) }
                    if let loadError { Text(loadError).foregroundStyle(.red).font(.caption) }
                    Spacer()
                    Button("Check Again") { Task { await load(refresh: true) } }
                }
            } header: {
                Text("Remote Control setup")
            } footer: {
                Text("Terminal opens for these steps because they're interactive (browser sign-in, prompts). fltdck checks each step afterwards.")
            }

            Section("Your desktop sessions") {
                LabeledContent("Auto-connect new sessions", value: setup?.remoteControlAtStartup == true ? "On" : "Off")
                Text("Set in Claude Code (/config → Enable Remote Control for all sessions). fltdck alerts you when a running session loses Remote Control; type /rc in that session to reconnect.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Session list") {
                Text("Live sessions are read from ~/.claude every 10 seconds (names, status and Remote Control only, never chat content). Turn this off with claude.enabled in config.yaml.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .task {
            if folder.isEmpty { folder = folders.first ?? NSHomeDirectory() }
            await load(refresh: false)
        }
    }

    private var folders: [String] {
        let paths = store.rows.filter { $0.bucket == .cloned }.flatMap { $0.clones.map(\.path) }
        return paths.isEmpty ? [NSHomeDirectory()] : paths
    }

    private var signInDetail: String {
        guard let s = setup, s.installed else { return "Install the CLI first." }
        switch s.eligible {
        case true?: return "Signed in, and Remote Control is available."
        case false?: return "Not available yet: \(s.eligibleDetail ?? "sign in first")"
        default: return "Checking…"
        }
    }

    @ViewBuilder
    private func step(_ n: Int, _ title: String, done: Bool, detail: String,
                      @ViewBuilder actions: () -> some View) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: done ? "checkmark.circle.fill" : "\(n).circle")
                .font(.title2).foregroundStyle(done ? .green : .secondary)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).fontWeight(.medium)
                Text(detail).font(.caption).foregroundStyle(.secondary).textSelection(.enabled)
            }
            Spacer()
            if !done { HStack { actions() } }
        }
    }

    private func runStep(_ cmd: String, folder: String?, title: String, after: String) {
        TerminalRunner.run(cmd, in: folder, title: title, after: after)
        guard !watching else { return }
        watching = true
        Task {
            // Re-check for a few minutes while the user works in Terminal.
            for _ in 0..<30 {
                try? await Task.sleep(for: .seconds(6))
                await load(refresh: true)
                if setup?.installed == true && setup?.eligible == true && setup?.remoteControlConfirmed == true { break }
            }
            watching = false
        }
    }

    private func load(refresh: Bool) async {
        do {
            setup = try await store.client.claudeSetup(refresh: refresh)
            loadError = nil
        } catch {
            loadError = "Couldn't read setup status: \(error.localizedDescription)"
        }
    }
}

// MARK: - Hosts list (Claude Code → Sessions)

/// What's still needed before fltdck can start Remote Control sessions, with the button that fixes it.
struct RemoteReadinessBanner: View {
    @Environment(Store.self) private var store
    @State private var checking = false

    var body: some View {
        if let s = store.claudeSetup, !store.remoteReady || !s.remoteControlConfirmed {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.orange).font(.title3)
                VStack(alignment: .leading, spacing: 4) {
                    Text(title(s)).fontWeight(.semibold)
                    Text(detail(s)).font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 6) {
                    action(s)
                    Button(checking ? "Checking…" : "Check Again") { recheck() }.controlSize(.small).disabled(checking)
                }
            }
            .padding(12)
            .background(Color.orange.opacity(0.1), in: RoundedRectangle(cornerRadius: 10))
        }
    }

    private func title(_ s: ClaudeSetup) -> String {
        if !s.installed { return "Install the Claude Code CLI to start remote sessions" }
        if s.eligible != true { return "Sign in the Claude Code CLI to start remote sessions" }
        return "Remote Control not accepted yet (optional check)"
    }

    private func detail(_ s: ClaudeSetup) -> String {
        if !s.installed { return "fltdck starts remote sessions with the terminal `claude` command, which isn't installed on this Mac." }
        if s.eligible != true {
            return "Your Claude desktop app is signed in, but the terminal `claude` command isn't (it has its own sign-in). "
                + "Sign In… opens Terminal and finishes in your browser with your claude.ai account."
        }
        return "If Claude asks “Enable Remote Control?” when a session starts, answer it once. Accept… opens Terminal for that: answer “y”, then press Ctrl+C when a session link appears. You can also just start a session."
    }

    @ViewBuilder private func action(_ s: ClaudeSetup) -> some View {
        let folder = store.rows.first { $0.bucket == .cloned }?.clones.first?.path
        if !s.installed {
            Button("Install…") {
                run(s.installCommands["native"] ?? "curl -fsSL https://claude.ai/install.sh | bash", nil, "Install Claude Code")
            }.buttonStyle(.borderedProminent)
        } else if s.eligible != true {
            Button("Sign In…") { run("claude auth login", folder, "Sign in to Claude Code") }.buttonStyle(.borderedProminent)
        } else {
            Button("Accept…") { run("claude remote-control", folder, "Accept Remote Control") }.buttonStyle(.borderedProminent)
        }
    }

    private func run(_ cmd: String, _ folder: String?, _ title: String) {
        TerminalRunner.run(cmd, in: folder, title: title,
                           after: "When it's done, close this window; fltdck notices on its own.")
        checking = true
        Task {
            for _ in 0..<40 {   // keep checking while the user works in Terminal
                try? await Task.sleep(for: .seconds(5))
                if let s = try? await store.client.claudeSetup(refresh: true) { store.claudeSetup = s }
                if store.remoteReady { break }
            }
            checking = false
        }
    }

    private func recheck() {
        checking = true
        Task {
            if let s = try? await store.client.claudeSetup(refresh: true) { store.claudeSetup = s }
            checking = false
        }
    }
}

struct RemoteHostsSection: View {
    @Environment(Store.self) private var store

    var body: some View {
        Section {
            RemoteReadinessBanner()
            if store.remoteHosts.isEmpty {
                HStack {
                    Text("No remote sessions yet. Start one in a repo, then open its link or QR code on your phone. fltdck keeps it running and reconnects it when it drops.")
                        .font(.callout).foregroundStyle(.secondary)
                    Spacer()
                }
            }
            ForEach(store.remoteHosts) { RemoteHostRow(host: $0) }
        } header: {
            HStack {
                Text("Remote Control sessions")
                Spacer()
                Button("Start Remote Session…") {
                    let first = store.rows.first { $0.bucket == .cloned }?.clones.first?.path
                    store.hostDraft = HostDraft(path: first ?? NSHomeDirectory())
                }
                .controlSize(.small)
                .disabled(store.claudeSetup != nil && !store.remoteReady)
                .help(store.remoteReady ? "Start a Remote Control session in a repo, then open it on your phone"
                                        : "Finish the step shown below first")
                SettingsLink { Text("Setup…") }.controlSize(.small)
            }
        }
    }
}

struct RemoteHostRow: View {
    @Environment(Store.self) private var store
    let host: RemoteHost
    @State private var showQR = false
    @State private var showLog = false
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 10) {
                Circle().fill(host.color).frame(width: 9, height: 9)
                VStack(alignment: .leading, spacing: 1) {
                    HStack(spacing: 6) {
                        Text(host.name).fontWeight(.semibold)
                        Text(host.spawn).font(.caption2).padding(.horizontal, 4)
                            .background(Color.secondary.opacity(0.15), in: Capsule())
                    }
                    Text(store.tilde(host.path)).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Text(host.statusLabel).foregroundStyle(host.color)
                if host.restarts > 0 {
                    Text("↻\(host.restarts)").font(.caption).foregroundStyle(.secondary)
                        .help("Restarted \(host.restarts) time(s) after dropping")
                }
            }
            if let d = host.detail {
                Text(d).font(.caption).foregroundStyle(host.status == "blocked" ? .red : .secondary)
                    .textSelection(.enabled)
            }
            if let error { Text(error).font(.caption).foregroundStyle(.red) }
            HStack(spacing: 6) {
                if let url = host.url {
                    Button { showQR = true } label: { Label("QR", systemImage: "qrcode") }
                        .popover(isPresented: $showQR) { QRPopover(host: host) }
                    Button("Open") { Actions.openURL(url) }
                    Button("Copy Link") { Actions.copyPath(url) }
                }
                if host.status == "blocked", host.detail?.contains("confirmation") == true {
                    Button("Accept in Terminal…") {
                        TerminalRunner.run("claude remote-control", in: host.path, title: "Accept Remote Control",
                                           after: "Close this window and press Retry in fltdck.")
                    }
                }
                if host.status == "blocked", host.detail?.contains("trusted") == true {
                    Button("Trust Folder…") {
                        TerminalRunner.run("claude", in: host.path, title: "Trust folder",
                                           after: "After accepting the trust prompt, type /exit and press Retry.")
                    }
                }
                Spacer()
                if busy { ProgressView().controlSize(.small) }
                if host.enabled && host.status != "blocked" {
                    Button("Stop") { act("stop") }
                } else {
                    Button(host.status == "blocked" ? "Retry" : "Start") { act("start") }
                }
                Menu {
                    Button("Restart") { act("restart") }
                    Button(showLog ? "Hide Output" : "Show Output") { showLog.toggle() }
                    Button("Open Log File") {
                        NSWorkspace.shared.open(URL(fileURLWithPath: NSHomeDirectory() + "/Library/Logs/fltdck/rc-\(host.id).log"))
                    }
                    Divider()
                    Button("Remove Host", role: .destructive) { remove() }
                } label: { Image(systemName: "ellipsis.circle") }
                .menuStyle(.borderlessButton).fixedSize()
            }
            .controlSize(.small)
            if showLog {
                ScrollView {
                    Text(host.output.suffix(25).joined(separator: "\n"))
                        .font(.caption.monospaced()).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(height: 140)
                .padding(6)
                .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 6))
            }
        }
        .padding(.vertical, 4)
    }

    private func act(_ action: String) {
        Task {
            busy = true; defer { busy = false }
            do { _ = try await store.client.hostAction(host.id, action); error = nil }
            catch { self.error = error.localizedDescription }
            await store.loadHosts()
        }
    }

    private func remove() {
        let a = NSAlert()
        a.messageText = "Remove the Remote Control host for \(host.name)?"
        a.informativeText = "Stops the host. Sessions it was serving go offline on your phone."
        a.addButton(withTitle: "Remove")
        a.addButton(withTitle: "Cancel")
        guard a.runModal() == .alertFirstButtonReturn else { return }
        Task {
            try? await store.client.removeHost(host.id)
            await store.loadHosts()
        }
    }
}

// MARK: - New host sheet

struct NewHostSheet: View {
    @Environment(Store.self) private var store
    @Environment(\.dismiss) private var dismiss
    let draft: HostDraft
    @State private var path = ""
    @State private var name = ""
    @State private var spawn = "worktree"
    @State private var busy = false
    @State private var error: String?

    private var isGit: Bool { FileManager.default.fileExists(atPath: (path as NSString).appendingPathComponent(".git")) }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("New Remote Control Host").font(.headline)
            Text("fltdck runs `claude remote-control` in this folder, keeps it running, and restarts it if it drops. Connect from the Claude app on your phone or claude.ai/code.")
                .font(.callout).foregroundStyle(.secondary)
            Form {
                HStack {
                    TextField("Folder", text: $path).font(.system(.body, design: .monospaced))
                    Button("Choose…") { choose() }
                }
                TextField("Name", text: $name)
                Picker("New sessions", selection: $spawn) {
                    Text("Own git worktree each (recommended)").tag("worktree")
                    Text("Share this folder").tag("same-dir")
                    Text("Single session only").tag("session")
                }
                .onChange(of: path) { if !isGit && spawn == "worktree" { spawn = "same-dir" } }
                if spawn == "worktree" && !isGit {
                    Text("Worktree mode needs a git repository.").font(.caption).foregroundStyle(.orange)
                }
            }
            .formStyle(.columns)
            if let error { Label(error, systemImage: "xmark.octagon").foregroundStyle(.red).font(.callout) }
            HStack {
                if busy { ProgressView().controlSize(.small) }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Create and Start") { Task { await create() } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(busy || path.isEmpty || (spawn == "worktree" && !isGit))
            }
        }
        .padding(20)
        .frame(width: 520)
        .onAppear {
            path = draft.path
            name = store.rows.first { $0.clones.contains { $0.path == draft.path } }?.name
                ?? (draft.path as NSString).lastPathComponent
            spawn = isGit ? "worktree" : "same-dir"
        }
    }

    private func choose() {
        let p = NSOpenPanel()
        p.canChooseDirectories = true
        p.canChooseFiles = false
        if p.runModal() == .OK, let url = p.url {
            path = url.path
            name = url.lastPathComponent
        }
    }

    private func create() async {
        busy = true; defer { busy = false }
        do {
            _ = try await store.client.addHost(path: (path as NSString).expandingTildeInPath,
                                               name: name.isEmpty ? (path as NSString).lastPathComponent : name,
                                               spawn: spawn)
            await store.loadHosts()
            store.sidebar = .claude
            dismiss()
        } catch {
            self.error = error.localizedDescription
        }
    }
}
