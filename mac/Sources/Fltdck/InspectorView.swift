import SwiftUI

struct InspectorView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let row = store.selectedRow {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    header(row)
                    if row.clones.isEmpty {
                        notCloned(row)
                    } else {
                        ForEach(row.clones) { CloneCard(clone: $0) }
                    }
                    let containers = store.containers(for: row)
                    if !containers.isEmpty { RepoDockerBox(containers: containers) }
                    let live = store.claudeSessions(for: row)
                    if !live.isEmpty || store.claudeRepo(for: row) != nil {
                        GroupBox {
                            VStack(alignment: .leading, spacing: 8) {
                                Label("Claude Code", systemImage: "sparkles").font(.headline)
                                ForEach(live) { ClaudeSessionRow(session: $0) }
                                if let r = store.claudeRepo(for: row) {
                                    Text("\(r.recentSessions) session\(r.recentSessions == 1 ? "" : "s") in 30 days"
                                         + (ISODate.parse(r.lastActive).map { " · last \($0.relative)" } ?? ""))
                                        .font(.caption).foregroundStyle(.secondary)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                    }
                }
                .padding(16)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        } else {
            ContentUnavailableView("No Selection", systemImage: "sidebar.right",
                                   description: Text("Select a repo to see its clones and actions."))
        }
    }

    @ViewBuilder private func header(_ row: Row) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(row.name).font(.title2.weight(.semibold)).textSelection(.enabled)
            if let owner = row.owner { Text(owner).foregroundStyle(.secondary) }
            HStack(spacing: 4) {
                StatusBadge(row: row)
                if let g = row.github { Badge(g.isPrivate ? "private" : "public", g.isPrivate ? .gray : .green) }
                if row.isArchived { Badge("archived", .orange) }
                if row.isFork { Badge("fork", .gray) }
            }
            if let d = row.github?.description, !d.isEmpty {
                Text(d).font(.callout)
            }
            if let note = row.note {
                Label(note, systemImage: "info.circle").font(.callout).foregroundStyle(.secondary)
            }
            if row.bucket == .localOnly, let c = row.clones.first, c.remotes.isEmpty {
                Button { store.backupDraft = BackupDraft(path: c.path) } label: {
                    Label("Back Up to GitHub…", systemImage: "icloud.and.arrow.up")
                }
                .buttonStyle(.borderedProminent)
                .help("Create a private GitHub repo for this folder and push it. You choose what's included.")
            }
            if let other = row.elsewhere, !other.isEmpty {
                GroupBox {
                    VStack(alignment: .leading, spacing: 6) {
                        Label("On other machines", systemImage: "pc").font(.callout.weight(.medium))
                        ForEach(other) { c in
                            VStack(alignment: .leading, spacing: 1) {
                                HStack {
                                    Text(c.machine).fontWeight(.medium)
                                    Text(c.branch ?? "").font(.system(.caption, design: .monospaced))
                                    if (c.dirty ?? 0) > 0 { Text("\(c.dirty!) dirty").foregroundStyle(.orange).font(.caption) }
                                    if (c.ahead ?? 0) > 0 { Text("↑\(c.ahead!)").foregroundStyle(.purple).font(.caption) }
                                    if (c.behind ?? 0) > 0 { Text("↓\(c.behind!)").foregroundStyle(.red).font(.caption) }
                                    if c.stale { Text("stale").foregroundStyle(.secondary).font(.caption) }
                                }
                                Text(c.path).font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            if let b = store.build(for: row) {
                GroupBox {
                    VStack(alignment: .leading, spacing: 4) {
                        Label("Build on \(b.branch ?? "default branch"): \(b.label)", systemImage: "hammer")
                            .foregroundStyle(b.color).font(.callout.weight(.medium))
                        BuildRow(build: b)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            if let g = row.github {
                Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 3) {
                    GridRow { Text("Default branch").foregroundStyle(.secondary); Text(g.defaultBranch ?? "—") }
                    GridRow { Text("Last pushed").foregroundStyle(.secondary); Text(row.lastPushed.relative) }
                }
                .font(.callout)
                Button { Actions.openURL(g.url) } label: {
                    Label("Open on GitHub", systemImage: "arrow.up.right.square")
                }
            }
        }
    }

    @ViewBuilder private func notCloned(_ row: Row) -> some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                Text("Not on this Mac yet.").foregroundStyle(.secondary)
                if let dest = store.cloning[row.key] {
                    HStack(spacing: 8) {
                        ProgressView().controlSize(.small)
                        Text("Cloning into \(store.tilde(dest))…").foregroundStyle(.secondary)
                    }
                } else {
                    Button { store.cloneTarget = row } label: {
                        Label("Clone…", systemImage: "icloud.and.arrow.down")
                    }
                    .buttonStyle(.borderedProminent)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}

struct CloneCard: View {
    @Environment(Store.self) private var store
    let clone: Clone

    var body: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 10) {
                Text(store.tilde(clone.path))
                    .font(.system(.callout, design: .monospaced))
                    .textSelection(.enabled)

                Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 4) {
                    GridRow {
                        Text("Branch").foregroundStyle(.secondary)
                        Text(clone.branchLabel).font(.system(.callout, design: .monospaced))
                            .foregroundStyle(clone.detached ? .orange : .primary)
                    }
                    GridRow {
                        Text("Upstream").foregroundStyle(.secondary)
                        HStack(spacing: 6) {
                            Text(clone.upstream ?? "none").font(.system(.callout, design: .monospaced))
                            AheadBehind(clone: clone)
                        }
                    }
                    GridRow {
                        Text("Changes").foregroundStyle(.secondary)
                        changes
                    }
                    GridRow {
                        Text("Last commit").foregroundStyle(.secondary)
                        Text(ISODate.parse(clone.lastCommitDate)?.relative ?? "no commits")
                    }
                }
                .font(.callout)

                if let msg = clone.lastCommitMsg {
                    Text(msg).font(.callout).foregroundStyle(.secondary).lineLimit(3).textSelection(.enabled)
                }
                if !clone.remotes.isEmpty {
                    VStack(alignment: .leading, spacing: 2) {
                        ForEach(clone.remotes.sorted(by: { $0.key < $1.key }), id: \.key) { name, url in
                            Text("\(name)  \(url)").font(.caption.monospaced()).foregroundStyle(.secondary)
                                .lineLimit(1).truncationMode(.middle).textSelection(.enabled)
                        }
                    }
                }
                if let err = clone.error {
                    Label(err, systemImage: "xmark.octagon").font(.caption).foregroundStyle(.red)
                }
                if let err = clone.fetchError {
                    Label("Fetch failed: \(err)", systemImage: "exclamationmark.triangle").font(.caption).foregroundStyle(.orange)
                }

                HStack {
                    Button("VS Code") { Actions.openInVSCode(clone.path) }
                    Button("Finder") { Actions.revealInFinder(clone.path) }
                    Button("Terminal") { Actions.openInTerminal(clone.path) }
                    Button { Actions.copyPath(clone.path) } label: { Image(systemName: "doc.on.doc") }
                        .help("Copy path")
                }
                .controlSize(.small)
                if let h = store.host(forPath: clone.path) {
                    HStack(spacing: 6) {
                        Circle().fill(h.color).frame(width: 8, height: 8)
                        Text("Remote Control host: \(h.statusLabel)").font(.caption)
                        Spacer()
                        Button("Show") { store.sidebar = .claude }.controlSize(.small)
                    }
                } else {
                    Button { store.hostDraft = HostDraft(path: clone.path) } label: {
                        Label("Start Remote Control Host…", systemImage: "antenna.radiowaves.left.and.right")
                    }
                    .controlSize(.small)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder private var changes: some View {
        if clone.dirty == 0 {
            Text("clean").foregroundStyle(.secondary)
        } else {
            HStack(spacing: 6) {
                if clone.modified > 0 { Text("\(clone.modified) modified").foregroundStyle(.orange) }
                if clone.untracked > 0 { Text("\(clone.untracked) untracked").foregroundStyle(.orange) }
                if clone.conflicts > 0 { Text("\(clone.conflicts) conflicted").foregroundStyle(.red) }
            }
        }
    }
}

struct CloneSheet: View {
    @Environment(Store.self) private var store
    @Environment(\.dismiss) private var dismiss
    let row: Row
    @State private var dest = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Clone \(row.github?.nameWithOwner ?? row.name)").font(.headline)
            Text("The repo will be cloned into this folder on this Mac. The folder must not exist yet.")
                .font(.callout).foregroundStyle(.secondary)
            HStack {
                TextField("Destination", text: $dest)
                    .font(.system(.body, design: .monospaced))
                    .textFieldStyle(.roundedBorder)
                Button("Choose…", action: choose)
            }
            if let error {
                Label(error, systemImage: "xmark.octagon").foregroundStyle(.red).font(.callout).textSelection(.enabled)
            }
            HStack {
                if busy { ProgressView().controlSize(.small); Text("Cloning…").foregroundStyle(.secondary) }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction).disabled(busy)
                Button("Clone") { Task { await run() } }
                    .keyboardShortcut(.defaultAction)
                    .disabled(busy || dest.trimmingCharacters(in: .whitespaces).isEmpty)
            }
        }
        .padding(20)
        .frame(width: 520)
        .onAppear { dest = store.defaultCloneDest(for: row) }
    }

    private func choose() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = true
        panel.prompt = "Clone Here"
        panel.message = "Choose the parent folder. \(row.name) will be created inside it."
        if panel.runModal() == .OK, let url = panel.url {
            dest = store.tilde(url.appending(path: row.name).path)
        }
    }

    private func run() async {
        // Close right away; the row shows "Cloning…" and a notification (or an alert) reports the result.
        store.startClone(row, to: dest.trimmingCharacters(in: .whitespaces))
        dismiss()
    }
}
