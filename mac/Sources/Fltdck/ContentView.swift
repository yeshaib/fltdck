import SwiftUI

struct ContentView: View {
    @Environment(Store.self) private var store
    @State private var showInspector = true

    var body: some View {
        @Bindable var store = store
        NavigationSplitView {
            Sidebar()
                .navigationSplitViewColumnWidth(min: 190, ideal: 210, max: 280)
        } detail: {
            Group {
                switch store.connection {
                case .unreachable(let reason) where store.snapshot == nil:
                    BackendDownView(reason: reason)
                case .connecting where store.snapshot == nil:
                    ProgressView("Connecting to fltdck…")
                default:
                    if store.sidebar == .overview {
                        OverviewView()
                    } else if store.sidebar == .claude {
                        ClaudeSessionsView()
                    } else if store.sidebar == .pulls {
                        PullsAndBuildsView()
                    } else if case .machine(let name)? = store.sidebar {
                        MachineView(name: name)
                    } else if store.sidebar == .usage {
                        UsageView()
                    } else if store.sidebar == .cleanup {
                        CleanupView()
                    } else if store.sidebar == .docker {
                        DockerView()
                    } else if store.sidebar == .disk {
                        DiskView()
                    } else if store.sidebar == .storage {
                        StorageView()
                    } else {
                        VStack(spacing: 0) {
                            Banners()
                            RepoTable()
                        }
                    }
                }
            }
            // The repo inspector belongs to repo lists; dashboards like Overview and Docker use the full width.
            .inspector(isPresented: Binding(get: { showInspector && store.showsRepoList },
                                            set: { showInspector = $0 })) {
                InspectorView()
                    .inspectorColumnWidth(min: 280, ideal: 340, max: 480)
            }
        }
        .searchable(text: $store.search, placement: .toolbar, prompt: "Name, path, description")
        .toolbar { Toolbar(showInspector: $showInspector) }
        .navigationTitle(title)
        .navigationSubtitle(subtitle)
        .sheet(item: $store.cloneTarget) { row in CloneSheet(row: row) }
        .sheet(item: $store.hostDraft) { draft in NewHostSheet(draft: draft) }
        .sheet(item: $store.backupDraft) { draft in BackupSheet(draft: draft) }
        .alert("Something went wrong", isPresented: .init(
            get: { store.lastError != nil }, set: { if !$0 { store.lastError = nil } }
        )) {
            Button("OK") { store.lastError = nil }
        } message: {
            Text(store.lastError ?? "")
        }
    }

    private var title: String {
        switch store.sidebar ?? .all {
        case .overview: "Overview"
        case .all: "All Repos"
        case .cloned: "Cloned"
        case .notCloned: "Not Cloned"
        case .localOnly: "Local Only"
        case .dirty: "Uncommitted Changes"
        case .behind: "Behind Remote"
        case .claude: "Claude Sessions"
        case .pulls: "PRs & Builds"
        case .usage: "Claude Usage"
        case .cleanup: "Worktrees & Branches"
        case .docker: "Docker"
        case .disk: "Disk & Cleanup"
        case .storage: "Storage"
        case .machine(let n): n
        case .owner(let o): o
        }
    }

    private var subtitle: String {
        guard let snap = store.snapshot else { return "" }
        var parts = ["\(store.filteredRows.count) repos"]
        if let job = store.job, job.running {
            parts.append(job.kind == "fetch" ? "Fetching remotes…" : "Scanning…")
        } else {
            parts.append("scanned \(ISODate.parse(snap.generatedAt)?.relative ?? "?")")
        }
        return parts.joined(separator: " · ")
    }
}

// MARK: - Sidebar

struct Sidebar: View {
    @Environment(Store.self) private var store

    var body: some View {
        @Bindable var store = store
        List(selection: $store.sidebar) {
            item(.overview, "Overview", "square.grid.2x2",
                 tint: (store.overview?.urgent ?? 0) > 0 ? .red : (store.overview?.attention.isEmpty == false ? .orange : nil))
            Section("Repos") {
                item(.all, "All", "square.stack.3d.up")
                item(.cloned, "Cloned", "checkmark.circle")
                item(.notCloned, "Not Cloned", "icloud.and.arrow.down")
                item(.localOnly, "Local Only", "laptopcomputer")
            }
            Section("Attention") {
                item(.dirty, "Uncommitted", "pencil.circle", tint: .orange)
                item(.behind, "Behind Remote", "arrow.down.circle", tint: .red)
            }
            Section("GitHub") {
                item(.pulls, "PRs & Builds", "arrow.triangle.pull",
                     tint: !store.failingBuilds.isEmpty ? .red : (store.reviewsWaiting > 0 ? .purple : nil))
            }
            if store.claude?.available == true {
                Section("Claude Code") {
                    item(.claude, "Sessions", "sparkles", tint: store.liveClaude.contains(where: \.isBusy) ? .orange : nil)
                    item(.usage, "Usage", "chart.bar.xaxis")
                    item(.cleanup, "Cleanup", "wand.and.stars")
                }
            }
            if store.dockerVisible {
                Section("Docker") {
                    item(.docker, "Containers", "shippingbox",
                         tint: store.docker?.problems.isEmpty == false ? .red : nil)
                }
            }
            Section("This Mac") {
                item(.disk, "Disk & Cleanup", "internaldrive",
                     tint: store.overview?.attention.contains { $0.kind == "disk" && $0.severity == 0 } == true ? .red : nil)
                item(.storage, "Storage", "folder.badge.gearshape")
            }
            if let machines = store.snapshot?.machines, !machines.isEmpty {
                Section("Machines") {
                    ForEach(machines) { m in
                        item(.machine(m.name), m.name, m.platform == "win32" ? "pc" : "desktopcomputer",
                             tint: m.stale ? .orange : nil)
                            .help(m.stale ? "No report for a while (last \(ISODate.parse(m.lastSeen)?.relative ?? "never"))" : "Reported \(ISODate.parse(m.lastSeen)?.relative ?? "")")
                    }
                }
            }
            Section("Owners") {
                ForEach(store.owners, id: \.name) { o in
                    item(.owner(o.name), o.name, o.name == "(none)" ? "questionmark.folder" : "person.crop.circle")
                }
            }
        }
        .listStyle(.sidebar)
        .overlay(alignment: .bottom) { SummaryFooter() }
    }

    private func item(_ tag: SidebarItem, _ title: String, _ icon: String, tint: Color? = nil) -> some View {
        Label {
            HStack {
                Text(title).lineLimit(1)
                Spacer()
                if let n = store.count(tag) {
                    Text("\(n)")
                        .monospacedDigit()
                        .foregroundStyle(n > 0 && tint != nil ? AnyShapeStyle(tint!) : AnyShapeStyle(.secondary))
                }
            }
        } icon: {
            Image(systemName: icon).foregroundStyle(tint ?? .accentColor)
        }
        .tag(tag)
    }
}

struct SummaryFooter: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let s = store.snapshot?.summary {
            VStack(alignment: .leading, spacing: 2) {
                Text("\(s.githubTotal) on GitHub · \(s.localTotal) local clones")
                if let login = store.snapshot?.githubMeta?.login { Text("Signed in as @\(login)") }
                StatusPill(style: .compact).padding(.top, 4)
            }
            .font(.caption)
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(10)
            .background(.bar)
        }
    }
}

// MARK: - Toolbar

struct Toolbar: ToolbarContent {
    @Environment(Store.self) private var store
    @Binding var showInspector: Bool

    var body: some ToolbarContent {
        @Bindable var store = store
        ToolbarItemGroup(placement: .primaryAction) {
            if store.isBusy {
                ProgressView().controlSize(.small)
            }
            Button { store.fetchAll() } label: {
                Label("Fetch All", systemImage: "arrow.down.circle")
            }
            .help("git fetch every local clone, then recompute ahead/behind (⇧⌘R)")
            .disabled(store.isBusy || store.snapshot == nil)

            Button { store.refresh() } label: {
                Label("Refresh", systemImage: "arrow.clockwise")
            }
            .help("Rescan GitHub and local folders (⌘R)")
            .disabled(store.isBusy)

            Menu {
                Toggle("Hide Archived", isOn: $store.hideArchived)
                Toggle("Hide Forks", isOn: $store.hideForks)
            } label: {
                Label("Filter", systemImage: store.hideArchived || store.hideForks
                      ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
            }
            .help("Filter options")

            Button { showInspector.toggle() } label: {
                Label("Inspector", systemImage: "sidebar.right")
            }
            .help("Show or hide details")
        }
    }
}

// MARK: - Table

struct RepoTable: View {
    @Environment(Store.self) private var store

    var body: some View {
        @Bindable var store = store
        let rows = store.filteredRows
        Table(rows, selection: $store.selection, sortOrder: $store.sortOrder) {
            TableColumn("Repo", value: \.sortName) { r in
                HStack(spacing: 5) {
                    Text(r.name).fontWeight(.medium).lineLimit(1)
                    if r.isArchived { Badge("archived", .orange) }
                    if r.isFork { Badge("fork", .gray) }
                    if let b = store.build(for: r), b.failing || b.state == "PENDING" {
                        Image(systemName: b.failing ? "xmark.octagon.fill" : "clock.fill")
                            .foregroundStyle(b.color)
                            .help("\(b.label): " + b.checks.filter(\.failing).compactMap(\.name).joined(separator: ", "))
                    }
                    if let other = r.elsewhere, !other.isEmpty {
                        Image(systemName: "pc").foregroundStyle(.secondary)
                            .help("Also on " + other.map { "\($0.machine) (\($0.branch ?? "?")\(($0.dirty ?? 0) > 0 ? ", \($0.dirty!) dirty" : ""))" }.joined(separator: ", "))
                    }
                    let cs = store.claudeSessions(for: r)
                    if !cs.isEmpty {
                        Image(systemName: "sparkles")
                            .foregroundStyle(cs.contains(where: \.isBusy) ? .orange : .purple)
                            .help("\(cs.count) live Claude session\(cs.count == 1 ? "" : "s")"
                                  + (cs.contains(where: \.remoteControl) ? " (Remote Control on)" : ""))
                    }
                }
                .help(r.github?.description ?? r.note ?? "")
            }
            .width(min: 140, ideal: 200)

            TableColumn("Owner", value: \.sortOwner) { r in
                Text(r.owner ?? "—").foregroundStyle(.secondary).lineLimit(1)
            }
            .width(min: 60, ideal: 90)

            TableColumn("Visibility", value: \.sortVisibility) { r in
                if let g = r.github {
                    Badge(g.isPrivate ? "private" : "public", g.isPrivate ? .gray : .green)
                } else {
                    Text("—").foregroundStyle(.tertiary)
                }
            }
            .width(70)

            TableColumn("Status", value: \.sortStatus) { r in StatusBadge(row: r) }
                .width(90)

            TableColumn("Local Path", value: \.sortPath) { r in
                if let c = r.clones.first {
                    HStack(spacing: 4) {
                        Text(store.tilde(c.path)).font(.system(.body, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                        if r.clones.count > 1 { Badge("+\(r.clones.count - 1)", .blue) }
                    }
                    .help(r.clones.map(\.path).joined(separator: "\n"))
                } else {
                    if let dest = store.cloning[r.key] {
                        HStack(spacing: 6) {
                            ProgressView().controlSize(.small)
                            Text("Cloning…").foregroundStyle(.secondary)
                        }
                        .help("Cloning into \(dest)")
                    } else {
                        Button("Clone…") { store.cloneTarget = r }
                            .controlSize(.small)
                    }
                }
            }
            .width(min: 140, ideal: 230)

            TableColumn("Branch", value: \.sortBranch) { r in
                if let c = r.clones.first {
                    Text(c.branchLabel)
                        .font(.system(.body, design: .monospaced))
                        .foregroundStyle(c.detached ? .orange : .primary)
                        .lineLimit(1)
                }
            }
            .width(min: 60, ideal: 90)

            TableColumn("Dirty", value: \.maxDirty) { r in
                if !r.clones.isEmpty {
                    Text("\(r.maxDirty)")
                        .monospacedDigit()
                        .fontWeight(r.maxDirty > 0 ? .semibold : .regular)
                        .foregroundStyle(r.maxDirty > 0 ? .orange : .secondary)
                        .frame(maxWidth: .infinity, alignment: .trailing)
                }
            }
            .width(50)

            TableColumn("Ahead/Behind", value: \.sortAheadBehind) { r in
                if let c = r.clones.first { AheadBehind(clone: c).frame(maxWidth: .infinity, alignment: .trailing) }
            }
            .width(90)

            TableColumn("Last Pushed", value: \.lastPushed) { r in
                Text(r.lastPushed.relative).foregroundStyle(.secondary)
            }
            .width(min: 70, ideal: 90)

            TableColumn("Last Commit", value: \.lastCommit) { r in
                Text(r.clones.isEmpty ? "—" : r.lastCommit.relative).foregroundStyle(.secondary)
                    .help(r.clones.first?.lastCommitMsg ?? "")
            }
            .width(min: 70, ideal: 90)
        }
        .contextMenu(forSelectionType: Row.ID.self) { ids in
            if let id = ids.first, let row = store.rows.first(where: { $0.id == id }) {
                RowMenu(row: row)
            }
        } primaryAction: { ids in
            guard let id = ids.first, let row = store.rows.first(where: { $0.id == id }) else { return }
            if let c = row.clones.first { Actions.openInVSCode(c.path) } else { store.cloneTarget = row }
        }
        .overlay {
            if rows.isEmpty && store.snapshot != nil {
                ContentUnavailableView.search(text: store.search)
            }
        }
    }
}

struct RowMenu: View {
    @Environment(Store.self) private var store
    let row: Row

    var body: some View {
        if let url = row.github?.url {
            Button("Open on GitHub") { Actions.openURL(url) }
        }
        if row.clones.isEmpty {
            Button("Clone…") { store.cloneTarget = row }
        }
        if row.bucket == .localOnly, let c = row.clones.first, c.remotes.isEmpty {
            Button("Back Up to GitHub…") { store.backupDraft = BackupDraft(path: c.path) }
        }
        ForEach(row.clones) { c in
            if row.clones.count > 1 { Section(store.tilde(c.path)) { cloneItems(c) } } else { cloneItems(c) }
        }
    }

    @ViewBuilder private func cloneItems(_ c: Clone) -> some View {
        Divider()
        Button("Open in VS Code") { Actions.openInVSCode(c.path) }
        Button("Show in Finder") { Actions.revealInFinder(c.path) }
        Button("Open in Terminal") { Actions.openInTerminal(c.path) }
        Button("Copy Path") { Actions.copyPath(c.path) }
    }
}

// MARK: - Small pieces

struct Badge: View {
    let text: String
    let color: Color
    init(_ text: String, _ color: Color) { self.text = text; self.color = color }

    var body: some View {
        Text(text)
            .font(.caption2.weight(.medium))
            .padding(.horizontal, 5)
            .padding(.vertical, 1)
            .foregroundStyle(color)
            .background(color.opacity(0.15), in: Capsule())
            .fixedSize()
    }
}

struct StatusBadge: View {
    let row: Row
    var body: some View {
        switch row.bucket {
        case .cloned: Badge(row.clones.count > 1 ? "cloned ×\(row.clones.count)" : "cloned", .green)
        case .notCloned: Badge("not cloned", .gray)
        case .localOnly: Badge("local only", .purple).help(row.note ?? "")
        }
    }
}

struct AheadBehind: View {
    let clone: Clone
    var body: some View {
        if clone.upstreamGone == true {
            Badge("gone", .orange).help("Upstream \(clone.upstream ?? "") no longer exists")
        } else if let a = clone.ahead, let b = clone.behind {
            if a == 0 && b == 0 {
                Image(systemName: "checkmark").foregroundStyle(.secondary).help("In sync with \(clone.upstream ?? "upstream")")
            } else {
                HStack(spacing: 4) {
                    if a > 0 { Text("↑\(a)").foregroundStyle(.purple) }
                    if b > 0 { Text("↓\(b)").foregroundStyle(.red) }
                }
                .monospacedDigit().fontWeight(.semibold)
            }
        } else {
            Text("—").foregroundStyle(.tertiary).help("No upstream branch")
        }
    }
}

struct Banners: View {
    @Environment(Store.self) private var store

    var body: some View {
        VStack(spacing: 0) {
            if let e = store.snapshot?.githubError {
                banner(message(for: e), icon: "exclamationmark.triangle.fill", color: .red)
            }
            let blocked = (store.snapshot?.scanRoots ?? []).filter { $0.status == "blocked" }.map { store.tilde($0.path) }
            if !blocked.isEmpty {
                banner("Waiting for permission to read \(blocked.joined(separator: ", ")). Answer the macOS prompt, or allow it in System Settings → Privacy & Security → Files and Folders. Other folders were scanned.",
                       icon: "lock.trianglebadge.exclamationmark", color: .orange)
            }
            ForEach(store.snapshot?.githubMeta?.warnings ?? [], id: \.self) { w in
                banner(w, icon: "exclamationmark.circle", color: .orange)
            }
            if case .unreachable(let why) = store.connection {
                banner("Lost connection to the backend (\(why)). Showing the last data received.",
                       icon: "bolt.horizontal.circle", color: .orange)
            }
        }
    }

    private func message(for e: GitHubErrorInfo) -> String {
        switch e.kind {
        case "not_authenticated": "GitHub CLI isn't signed in. Run `gh auth login` in Terminal, then Refresh."
        case "not_installed": "The gh CLI isn't installed. Run `brew install gh` and `gh auth login`."
        case "rate_limited": "GitHub rate limit hit. Showing GitHub data from the previous scan."
        default: "GitHub error: \(e.message)"
        }
    }

    private func banner(_ text: String, icon: String, color: Color) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon).foregroundStyle(color)
            Text(LocalizedStringKey(text)).textSelection(.enabled)
            Spacer()
        }
        .font(.callout)
        .padding(.horizontal, 12)
        .padding(.vertical, 7)
        .background(color.opacity(0.12))
        .overlay(alignment: .bottom) { Divider() }
    }
}

struct BackendDownView: View {
    @Environment(Store.self) private var store
    let reason: String
    @State private var starting = false
    @State private var output: String?

    var body: some View {
        ContentUnavailableView {
            Label("Backend Not Running", systemImage: "bolt.horizontal.circle")
        } description: {
            VStack(spacing: 8) {
                Text(Service.cli == nil
                     ? "This app shows data from the fltdck service, which isn't installed yet. Install it once (it also serves the dashboard to your phone and other devices)."
                     : "This app shows data from the fltdck service, which also serves the dashboard to your phone and other devices.")
                Text(reason).font(.caption).foregroundStyle(.secondary)
                if let output {
                    ScrollView { Text(output).font(.caption.monospaced()).textSelection(.enabled) }
                        .frame(maxHeight: 120)
                }
            }
        } actions: {
            HStack {
                Button {
                    Task {
                        starting = true
                        defer { starting = false }
                        do {
                            output = try await Service.start()
                            try? await Task.sleep(for: .seconds(2))
                            await store.load()
                        } catch {
                            output = error.localizedDescription
                        }
                    }
                } label: {
                    if starting { ProgressView().controlSize(.small) }
                    Text(Service.isInstalled ? "Start Service" : "Install & Start Service")
                }
                .buttonStyle(.borderedProminent)
                .disabled(starting)
                Button("Retry") { Task { await store.load() } }
                if Service.cli == nil {
                    Button("Install fltdck in Terminal…") { Service.installInTerminal() }
                        .help(Service.installCommand)
                }
            }
        }
    }
}
