import SwiftUI

/// Detail pane for the "Claude Sessions" sidebar item.
struct ClaudeSessionsView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let info = store.claude, info.available {
            List {
                RemoteHostsSection()
                Section("Live now") {
                    if info.sessions.isEmpty {
                        Text("No Claude Code sessions running").foregroundStyle(.secondary)
                    }
                    ForEach(info.sessions) { s in ClaudeSessionRow(session: s) }
                }
                Section("Past 30 days") {
                    ForEach(info.history.filter { !$0.live }) { h in
                        HStack {
                            Image(systemName: "clock").foregroundStyle(.tertiary)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(store.row(forKey: h.repoKey)?.name ?? h.folder).fontWeight(.medium)
                                Text(store.tilde(h.cwd) + (h.branch.map { " · \($0)" } ?? ""))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            Text(ISODate.parse(h.lastActive)?.relative ?? "").foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .listStyle(.inset)
        } else {
            ContentUnavailableView {
                Label("Claude Sessions Unavailable", systemImage: "sparkles")
            } description: {
                Text(store.claude?.disabled == true
                     ? "Turned off in config.yaml (claude.enabled)."
                     : "No Claude Code data found in ~/.claude.")
            }
        }
    }
}

struct ClaudeSessionRow: View {
    @Environment(Store.self) private var store
    let session: ClaudeSession
    @State private var showQR = false

    var body: some View {
        HStack(spacing: 10) {
            ClaudeStatusDot(busy: session.isBusy)
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(session.title).fontWeight(.semibold).lineLimit(1)
                    if session.remoteControl { RemoteBadge() }
                }
                Text(subtitle).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer()
            if let url = session.remoteUrl {
                Button { showQR = true } label: { Image(systemName: "qrcode") }
                    .buttonStyle(.borderless).help("Open this session on your phone")
                    .popover(isPresented: $showQR) {
                        QRSheet(title: "Open \(session.title) on your phone", url: url,
                                note: "Opens in the Claude app or claude.ai/code (same account).")
                    }
            }
            VStack(alignment: .trailing, spacing: 2) {
                Text(session.isBusy ? "Working" : "Idle")
                    .foregroundStyle(session.isBusy ? .orange : .secondary)
                if let since = session.since {
                    Text("for \(since.elapsed)").font(.caption).foregroundStyle(.tertiary)
                }
            }
        }
        .padding(.vertical, 2)
        .contextMenu {
            if let url = session.remoteUrl {
                Button("Open Remote Session") { Actions.openURL(url) }
                Button("Copy Phone Link") { Actions.copyPath(url) }
                Button("Show QR Code") { showQR = true }
                Divider()
            }
            if let cwd = session.cwd {
                Button("Show Folder in Finder") { Actions.revealInFinder(cwd) }
                Button("Open Folder in VS Code") { Actions.openInVSCode(cwd) }
                Button("Copy Path") { Actions.copyPath(cwd) }
            }
        }
    }

    private var subtitle: String {
        let repo = store.row(forKey: session.repoKey)?.name ?? session.folder
        var parts = [repo]
        if let e = session.entrypoint { parts.append(e == "claude-desktop" ? "Desktop" : e) }
        if let s = session.started { parts.append("started \(s.relative)") }
        return parts.joined(separator: " · ")
    }
}

struct ClaudeStatusDot: View {
    let busy: Bool
    var size: CGFloat = 9
    var body: some View {
        Circle().fill(busy ? Color.orange : Color.green).frame(width: size, height: size)
            .help(busy ? "Claude is working" : "Idle, waiting for you")
    }
}

struct RemoteBadge: View {
    var body: some View {
        Label("Remote", systemImage: "antenna.radiowaves.left.and.right")
            .labelStyle(.titleAndIcon)
            .font(.caption2.weight(.medium))
            .padding(.horizontal, 5).padding(.vertical, 1)
            .foregroundStyle(.blue)
            .background(Color.blue.opacity(0.15), in: Capsule())
            .help("Remote Control is on: reachable from your phone or claude.ai")
            .fixedSize()
    }
}
