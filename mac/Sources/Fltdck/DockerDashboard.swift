import AppKit
import Charts
import SwiftUI

// MARK: - Apps (Compose projects, and each standalone container)

struct DockerApp: Identifiable {
    let id: String
    let name: String
    let project: String?
    let containers: [DockerContainer]
    let workingDir: String?
    let repoKey: String?
    let repoName: String?
    let standalone: Bool

    var running: Int { containers.filter(\.isRunning).count }
    var problem: Bool { containers.contains(where: \.isProblem) }
    var cpu: Double { containers.compactMap { $0.stats?.cpu }.reduce(0, +) }
    var mem: Int { containers.compactMap { $0.stats?.mem }.reduce(0, +) }
    var title: String { repoName.flatMap { $0.lowercased() == name.lowercased() ? $0 : nil } ?? name }

    enum Status { case running, partial, stopped, unhealthy, crashed }
    var status: Status {
        if containers.contains(where: { $0.health == "unhealthy" }) { return .unhealthy }
        if problem { return .crashed }
        if running == containers.count { return .running }
        return running > 0 ? .partial : .stopped
    }
    var statusLabel: String {
        switch status {
        case .running: "Running"
        case .partial: "\(running)/\(containers.count) running"
        case .stopped: "Stopped"
        case .unhealthy: "Unhealthy"
        case .crashed: "Crashed"
        }
    }
    var statusColor: Color {
        switch status {
        case .running: .green
        case .partial: .orange
        case .stopped: .secondary
        case .unhealthy, .crashed: .red
        }
    }

    /// The container people mean by "open the app": named like the project, a web-ish service, or the first with a link.
    var main: DockerContainer {
        let web = ["web", "app", "frontend", "ui", "client", "site", "nginx", "server", "api"]
        return containers.first { !$0.links.isEmpty && ($0.service == name || $0.name == name) }
            ?? web.lazy.compactMap { w in containers.first { !$0.links.isEmpty && $0.service == w } }.first
            ?? containers.first { !$0.links.isEmpty } ?? containers[0]
    }

    var lastExit: Date? { containers.compactMap { ISODate.parse($0.finishedAt) }.max() }
}

extension Store {
    func dockerApps(_ d: DockerOverview) -> [DockerApp] {
        let byId = Dictionary(d.containers.map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
        var apps: [DockerApp] = []
        for p in d.projects {
            let cs = p.containers.compactMap { byId[$0] }
            guard !cs.isEmpty else { continue }
            if let name = p.name {
                apps.append(DockerApp(id: "p:" + name, name: name, project: name, containers: cs, workingDir: p.workingDir,
                                      repoKey: p.repoKey, repoName: p.repoName, standalone: false))
            } else {
                apps += cs.map { c in DockerApp(id: "c:" + c.name, name: c.name, project: nil, containers: [c], workingDir: c.workingDir,
                                                repoKey: c.repoKey, repoName: c.repoName, standalone: true) }
            }
        }
        func rank(_ a: DockerApp) -> Int {
            switch a.status { case .unhealthy, .crashed: 0; case .running: 1; case .partial: 2; case .stopped: 3 }
        }
        return apps.sorted { (rank($0), $0.title.lowercased()) < (rank($1), $1.title.lowercased()) }
    }

    func dockerDescription(_ a: DockerApp) -> String {
        if let d = row(forKey: a.repoKey)?.github?.description, !d.isEmpty { return d }
        let image = a.containers[0].image.split(separator: "/").last.map(String.init) ?? a.containers[0].image
        return a.standalone ? "Standalone · \(image)" : a.containers.prefix(4).map(\.title).joined(separator: " · ")
    }

    /// The app's URL as it opens from here, or nil when it has none (or only 127.0.0.1 ports while viewing remotely).
    func dockerAppURL(_ a: DockerApp) -> URL? {
        a.main.links.lazy.compactMap { self.dockerURL($0) }.first
            ?? a.containers.lazy.flatMap(\.links).compactMap { self.dockerURL($0) }.first
    }

    func dockerActApp(_ a: DockerApp, _ action: String) {
        if a.project != nil, let p = docker?.projects.first(where: { $0.name == a.project }) {
            dockerActProject(p, action)
        } else {
            dockerAct(a.containers[0], action)
        }
    }
}

private func bytes(_ n: Int) -> String { ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .memory) }

private let palette: [(Color, Color)] = [
    (Color(red: 0.55, green: 0.36, blue: 0.96), Color(red: 0.65, green: 0.55, blue: 0.98)),
    (Color(red: 0.23, green: 0.51, blue: 0.96), Color(red: 0.38, green: 0.65, blue: 0.98)),
    (Color(red: 0.93, green: 0.28, blue: 0.60), Color(red: 0.96, green: 0.45, blue: 0.71)),
    (Color(red: 0.96, green: 0.62, blue: 0.04), Color(red: 0.98, green: 0.75, blue: 0.14)),
    (Color(red: 0.06, green: 0.73, blue: 0.51), Color(red: 0.20, green: 0.83, blue: 0.60)),
    (Color(red: 0.94, green: 0.27, blue: 0.27), Color(red: 0.97, green: 0.44, blue: 0.44)),
    (Color(red: 0.02, green: 0.71, blue: 0.83), Color(red: 0.13, green: 0.83, blue: 0.93)),
    (Color(red: 0.39, green: 0.40, blue: 0.95), Color(red: 0.51, green: 0.55, blue: 0.97)),
]

struct AppAvatar: View {
    let name: String
    var size: CGFloat = 40

    var body: some View {
        let h = name.unicodeScalars.reduce(UInt32(7)) { ($0 &* 31) &+ $1.value } % UInt32(palette.count)
        let (a, b) = palette[Int(h)]
        RoundedRectangle(cornerRadius: size * 0.25)
            .fill(LinearGradient(colors: [a, b], startPoint: .topLeading, endPoint: .bottomTrailing))
            .frame(width: size, height: size)
            .overlay(Text(String(name.first(where: { $0.isLetter || $0.isNumber }) ?? "?").uppercased())
                .font(.system(size: size * 0.43, weight: .bold)).foregroundStyle(.white))
    }
}

struct AppStatusPill: View {
    let text: String
    let color: Color
    var body: some View {
        Text(text)
            .font(.caption.weight(.semibold))
            .padding(.horizontal, 8).padding(.vertical, 2)
            .foregroundStyle(color == .secondary ? Color.secondary : color)
            .background((color == .secondary ? Color.gray : color).opacity(0.15), in: Capsule())
            .fixedSize()
    }
}

/// Rounded card surface used across the dashboard.
private struct CardStyle: ViewModifier {
    var selected = false
    func body(content: Content) -> some View {
        content
            .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 14))
            .overlay(RoundedRectangle(cornerRadius: 14)
                .strokeBorder(selected ? Color.accentColor : Color(nsColor: .separatorColor), lineWidth: selected ? 2 : 1))
            .shadow(color: .black.opacity(0.04), radius: 2, y: 1)
    }
}

private extension View {
    func card(selected: Bool = false) -> some View { modifier(CardStyle(selected: selected)) }
}

// MARK: - Dashboard

/// Detail pane for the "Containers" sidebar item.
struct DockerView: View {
    @Environment(Store.self) private var store
    @AppStorage("dockerLayout") private var layout = "cards"
    @AppStorage("dockerFilter") private var filter = "all"
    @AppStorage("dockerSelected") private var selected = ""

    var body: some View {
        Group {
            if let d = store.docker, d.available {
                dashboard(d)
            } else if let d = store.docker {
                ContentUnavailableView {
                    Label(d.status == "not_running" ? "Docker Isn't Running" : "Docker Unavailable", systemImage: "shippingbox")
                } description: {
                    Text(d.message ?? "")
                } actions: {
                    if d.status == "not_running", FileManager.default.fileExists(atPath: "/Applications/Docker.app") {
                        Button("Open Docker Desktop") { NSWorkspace.shared.open(URL(fileURLWithPath: "/Applications/Docker.app")) }
                    }
                }
            } else {
                ProgressView("Loading containers…")
            }
        }
        .task {
            while !Task.isCancelled {   // faster than the background poll while this view is open
                await store.loadDocker()
                try? await Task.sleep(for: .seconds(5))
            }
        }
    }

    private func dashboard(_ d: DockerOverview) -> some View {
        let apps = store.dockerApps(d)
        let shown = apps.filter(matches)
        let sel = apps.first { $0.id == selected }
        return ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    DockerStats(d: d, apps: apps)
                    HStack(alignment: .bottom, spacing: 12) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("My Apps").font(.title2.weight(.bold))
                            Text("Your Docker Compose projects and standalone containers" + (d.canAct ? "" : " · view only"))
                                .foregroundStyle(.secondary)
                        }
                        Spacer()
                        EngineChip(d: d, apps: apps.count)
                        Picker("", selection: $layout) {
                            Label("Cards", systemImage: "square.grid.2x2").tag("cards")
                            Label("Table", systemImage: "tablecells").tag("table")
                        }
                        .pickerStyle(.segmented).labelsHidden().fixedSize()
                        Picker("", selection: $filter) {
                            Text("All Apps").tag("all")
                            Text("Running").tag("running")
                            Text("Stopped").tag("stopped")
                            Text("Needs Attention").tag("problems")
                        }
                        .labelsHidden().fixedSize()
                    }
                    if shown.isEmpty {
                        Text(apps.isEmpty ? "No containers." : "No apps match.").foregroundStyle(.secondary)
                            .frame(maxWidth: .infinity).padding(40).card()
                    } else if layout == "table" {
                        AppsTable(apps: shown, selected: $selected)
                    } else {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 290), spacing: 14)], spacing: 14) {
                            ForEach(shown) { a in
                                AppCard(app: a, d: d, selected: a.id == selected) { select(a, proxy) }
                            }
                        }
                    }
                    if let sel {
                        AppDetail(app: sel, d: d).id("detail")
                    }
                }
                .padding(20)
            }
        }
        .background(Color(nsColor: .windowBackgroundColor))
    }

    private func select(_ a: DockerApp, _ proxy: ScrollViewProxy) {
        selected = a.id
        withAnimation(.easeInOut(duration: 0.25)) { proxy.scrollTo("detail", anchor: .top) }
    }

    private func matches(_ a: DockerApp) -> Bool {
        switch filter {
        case "running": if a.running == 0 { return false }
        case "stopped": if a.running == a.containers.count { return false }
        case "problems": if !a.problem { return false }
        default: break
        }
        let q = store.search.trimmingCharacters(in: .whitespaces).lowercased()
        guard !q.isEmpty else { return true }
        let hay = [a.name, a.repoName ?? "", store.dockerDescription(a)]
            + a.containers.flatMap { [$0.name, $0.image, $0.service ?? ""] + $0.ports.map { String($0.hostPort) } }
        return hay.joined(separator: " ").lowercased().contains(q)
    }
}

private struct EngineChip: View {
    let d: DockerOverview
    let apps: Int
    var body: some View {
        HStack(spacing: 6) {
            Circle().fill(.green).frame(width: 8, height: 8)
            Text("Docker Engine").fontWeight(.semibold)
            if let e = d.engine { Text(e).foregroundStyle(.secondary) }
        }
        .font(.caption)
        .padding(.horizontal, 10).padding(.vertical, 6)
        .card()
        .help("\(d.summary.total) containers · \(apps) apps")
    }
}

// MARK: Stats

private struct DockerStats: View {
    let d: DockerOverview
    let apps: [DockerApp]

    var body: some View {
        let s = d.summary
        let running = apps.filter { $0.running > 0 }.count
        let problems = s.unhealthy + s.crashed
        let hist = d.history ?? []
        HStack(alignment: .top, spacing: 12) {
            StatCard(icon: "square.grid.2x2", tint: problems > 0 ? .orange : .green, value: "\(running)", label: "Apps running",
                     sub: "\(apps.count - running) stopped", alert: problems > 0 ? "\(problems) need attention" : nil)
            StatCard(icon: "shippingbox", tint: .blue, value: "\(s.total)", label: "Containers",
                     sub: "\(s.running) running · \(s.stopped) stopped")
            StatCard(icon: "cpu", tint: .purple, value: String(format: "%.1f%%", d.totals?.cpu ?? 0), label: "CPU usage",
                     spark: hist.map(\.cpu), sparkColor: .green)
            StatCard(icon: "memorychip", tint: .blue, value: d.totals.map { bytes($0.mem) } ?? "—", label: "Memory usage",
                     sub: d.totals?.memLimit.map { "of \(bytes($0))" }, spark: hist.map { Double($0.mem) }, sparkColor: .blue)
            StatCard(icon: "internaldrive", tint: .gray, value: d.disk?.total.map(bytes) ?? "—", label: "Disk usage",
                     sub: d.disk.map { "\(bytes($0.images?.size ?? 0)) images · \(bytes($0.volumes?.size ?? 0)) volumes" } ?? "measuring…")
                .help(d.disk.map { "Build cache \(bytes($0.buildCache?.size ?? 0)). Reclaimable: "
                    + bytes(($0.images?.reclaimable ?? 0) + ($0.buildCache?.reclaimable ?? 0) + ($0.volumes?.reclaimable ?? 0)) } ?? "")
        }
        .fixedSize(horizontal: false, vertical: true)
    }
}

private struct StatCard: View {
    let icon: String
    let tint: Color
    let value: String
    let label: String
    var sub: String? = nil
    var alert: String? = nil
    var spark: [Double] = []
    var sparkColor: Color = .blue

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            RoundedRectangle(cornerRadius: 10).fill(tint.opacity(0.14)).frame(width: 40, height: 40)
                .overlay(Image(systemName: icon).font(.system(size: 17, weight: .medium)).foregroundStyle(tint))
            VStack(alignment: .leading, spacing: 1) {
                Text(value).font(.system(size: 22, weight: .bold)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.7)
                Text(label).foregroundStyle(.secondary)
                if let sub { Text(sub).font(.caption).foregroundStyle(.secondary).lineLimit(2) }
                if let alert { Text(alert).font(.caption.weight(.medium)).foregroundStyle(.red) }
                if spark.count >= 4 { Sparkline(values: spark, color: sparkColor).frame(height: 28).padding(.top, 4) }
            }
            Spacer(minLength: 0)
        }
        .padding(14)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .card()
    }
}

struct Sparkline: View {
    let values: [Double]
    let color: Color

    var body: some View {
        let lo = values.min() ?? 0, hi = values.max() ?? 1
        let pad = max((hi - lo) * 0.15, hi == lo ? max(hi * 0.05, 1) : 0)
        Chart(Array(values.enumerated()), id: \.offset) { i, v in
            AreaMark(x: .value("t", i), yStart: .value("min", lo - pad), yEnd: .value("v", v))
                .foregroundStyle(color.opacity(0.12))
            LineMark(x: .value("t", i), y: .value("v", v))
                .foregroundStyle(color).lineStyle(StrokeStyle(lineWidth: 1.5))
        }
        .chartXAxis(.hidden).chartYAxis(.hidden).chartLegend(.hidden)
        .chartYScale(domain: (lo - pad)...(hi + pad))
        .chartXScale(domain: 0...max(1, values.count - 1))
    }
}

// MARK: Cards and table

private struct AppURLLabel: View {
    @Environment(Store.self) private var store
    let app: DockerApp

    var body: some View {
        if let url = store.dockerAppURL(app) {
            Button { NSWorkspace.shared.open(url) } label: {
                HStack(spacing: 4) {
                    Text(url.absoluteString).lineLimit(1).truncationMode(.middle)
                    Image(systemName: "arrow.up.right.square")
                }
                .font(.callout.weight(.medium))
            }
            .buttonStyle(.link)
            .help("Open \(url.absoluteString)")
        } else if let local = app.containers.flatMap(\.links).first(where: { $0.scope == "local" }) {
            Label("localhost:\(local.port ?? 0) (Docker machine only)", systemImage: "nosign")
                .font(.callout).foregroundStyle(.secondary)
        } else {
            Label("No URL", systemImage: "nosign").font(.callout).foregroundStyle(.secondary)
        }
    }
}

private struct AppMenu: View {
    @Environment(Store.self) private var store
    let app: DockerApp
    let d: DockerOverview
    var onLogs: (() -> Void)? = nil

    var body: some View {
        if let url = store.dockerAppURL(app) {
            Button("Open App") { NSWorkspace.shared.open(url) }
            Button("Copy URL") { Actions.copyPath(url.absoluteString) }
        }
        if let onLogs, d.canReadLogs { Button("View Logs", action: onLogs) }
        if let key = app.repoKey { Button("Show Repo") { store.sidebar = .all; store.selection = key } }
        if let dir = app.workingDir { Button("Show Folder in Finder") { Actions.revealInFinder(dir) } }
        if d.canAct {
            Divider()
            let many = app.containers.count > 1
            if app.running < app.containers.count { Button(many ? "Start All" : "Start") { store.dockerActApp(app, "start") } }
            if app.running > 0 {
                Button(many ? "Restart All" : "Restart") { store.dockerActApp(app, "restart") }
                Button(many ? "Stop All…" : "Stop…", role: .destructive) { confirmStop() }
            }
        }
    }

    private func confirmStop() {
        let a = NSAlert()
        a.messageText = "Stop \(app.title)?"
        a.informativeText = "Stops \(app.running) running container\(app.running == 1 ? "" : "s"). Nothing is removed; Start brings it back."
        a.addButton(withTitle: "Stop")
        a.addButton(withTitle: "Cancel")
        if a.runModal() == .alertFirstButtonReturn { store.dockerActApp(app, "stop") }
    }
}

private struct AppCard: View {
    @Environment(Store.self) private var store
    let app: DockerApp
    let d: DockerOverview
    let selected: Bool
    let open: () -> Void
    @State private var hover = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(alignment: .top, spacing: 12) {
                AppAvatar(name: app.name)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 8) {
                        Text(app.title).font(.headline).lineLimit(1)
                        AppStatusPill(text: app.statusLabel, color: app.statusColor)
                    }
                    Text(store.dockerDescription(app)).foregroundStyle(.secondary).lineLimit(1)
                    AppURLLabel(app: app).padding(.top, 3)
                }
                Spacer(minLength: 0)
                Menu { AppMenu(app: app, d: d) } label: { Image(systemName: "ellipsis") }
                    .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            }
            Divider()
            HStack(alignment: .bottom) {
                Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 4) {
                    GridRow {
                        meta("square.3.layers.3d", "\(app.containers.count) container\(app.containers.count == 1 ? "" : "s")")
                        if app.running > 0 { meta("memorychip", "\(bytes(app.mem)) RAM") }
                        else { meta("clock", app.lastExit.map { "Exited \($0.relative)" } ?? "Not started") }
                    }
                    if app.running > 0 {
                        GridRow {
                            meta("cpu", String(format: "%.1f%% CPU", app.cpu))
                            if let r = app.repoName { meta("folder", r) } else { Color.clear.frame(width: 1, height: 1) }
                        }
                    }
                }
                Spacer()
                if store.dockerBusy.contains(where: { id in app.containers.contains { $0.id == id } }) {
                    ProgressView().controlSize(.small)
                }
                Button(action: open) {
                    Image(systemName: "chevron.right").font(.system(size: 12, weight: .bold))
                        .frame(width: 28, height: 28)
                        .background(Color.accentColor.opacity(0.14), in: Circle())
                        .foregroundStyle(Color.accentColor)
                }
                .buttonStyle(.plain).help("Show services")
            }
        }
        .padding(16)
        .card(selected: selected)
        .shadow(color: .black.opacity(hover ? 0.08 : 0), radius: 8, y: 3)
        .contentShape(Rectangle())
        .onTapGesture(perform: open)
        .onHover { hover = $0 }
        .contextMenu { AppMenu(app: app, d: d) }
    }

    private func meta(_ icon: String, _ text: String) -> some View {
        Label(text, systemImage: icon).font(.caption).foregroundStyle(.secondary).lineLimit(1)
    }
}

private struct AppsTable: View {
    @Environment(Store.self) private var store
    let apps: [DockerApp]
    @Binding var selected: String

    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 0) {
            GridRow {
                ForEach(["App", "Status", "URL", "Containers", "CPU", "Memory"], id: \.self) { h in
                    Text(h).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                }
            }
            .padding(.vertical, 10)
            ForEach(apps) { a in
                Divider()
                GridRow {
                    HStack(spacing: 10) {
                        AppAvatar(name: a.name, size: 30)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(a.title).fontWeight(.semibold)
                            Text(store.dockerDescription(a)).font(.caption).foregroundStyle(.secondary).lineLimit(1)
                        }
                    }
                    AppStatusPill(text: a.statusLabel, color: a.statusColor)
                    AppURLLabel(app: a)
                    Text("\(a.running)/\(a.containers.count)").monospacedDigit()
                    Text(a.running > 0 ? String(format: "%.1f%%", a.cpu) : "—").monospacedDigit()
                    Text(a.running > 0 ? bytes(a.mem) : "—").monospacedDigit()
                }
                .padding(.vertical, 8)
                .background(selected == a.id ? Color.accentColor.opacity(0.1) : .clear)
                .contentShape(Rectangle())
                .onTapGesture { selected = a.id }
            }
        }
        .padding(.horizontal, 16)
        .card()
    }
}

// MARK: Detail

private struct AppDetail: View {
    @Environment(Store.self) private var store
    let app: DockerApp
    let d: DockerOverview
    @State private var tab = "services"
    @State private var expanded = false
    @State private var logsFor: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top, spacing: 14) {
                AppAvatar(name: app.name, size: 48)
                VStack(alignment: .leading, spacing: 3) {
                    HStack(spacing: 10) {
                        Text(app.title).font(.title2.weight(.bold))
                        AppStatusPill(text: app.statusLabel, color: app.statusColor)
                    }
                    if let dir = app.workingDir {
                        Text(store.tilde(dir)).font(.caption.monospaced()).foregroundStyle(.secondary)
                    }
                    Text(store.dockerDescription(app)).foregroundStyle(.secondary)
                }
                Spacer()
                HStack(spacing: 8) {
                    if let url = store.dockerAppURL(app) {
                        Button { NSWorkspace.shared.open(url) } label: { Label("Open App", systemImage: "arrow.up.right.square") }
                            .buttonStyle(.borderedProminent)
                    }
                    if let key = app.repoKey {
                        Button { store.sidebar = .all; store.selection = key } label: { Label("Repo", systemImage: "folder") }
                    }
                    if d.canReadLogs {
                        Button { tab = "logs" } label: { Label("View Logs", systemImage: "doc.text") }
                    }
                    Menu { AppMenu(app: app, d: d) } label: { Image(systemName: "ellipsis") }
                        .menuIndicator(.hidden).fixedSize()
                }
                .controlSize(.large)
            }
            .padding(20)

            HStack(spacing: 4) {
                tabButton("services", "Services", "square.3.layers.3d", count: app.containers.count)
                tabButton("logs", "Logs", "doc.text")
            }
            .padding(.horizontal, 14)
            Divider()

            if tab == "logs" {
                if d.canReadLogs {
                    DockerLogsPanel(containers: app.containers, selected: Binding(get: { logsFor ?? app.main.id },
                                                                                 set: { logsFor = $0 }))
                } else {
                    Text("Logs are only shown on the Mac running Docker (they can contain secrets).")
                        .foregroundStyle(.secondary).padding(20)
                }
            } else {
                ServicesTable(containers: expanded ? app.containers : Array(app.containers.prefix(6)), d: d) { id in
                    logsFor = id
                    tab = "logs"
                }
                if app.containers.count > 6 {
                    Button { expanded.toggle() } label: {
                        Label(expanded ? "Show fewer" : "\(app.containers.count - 6) more containers",
                              systemImage: expanded ? "chevron.up" : "plus")
                            .fontWeight(.semibold)
                    }
                    .buttonStyle(.link).padding(.horizontal, 24).padding(.bottom, 16)
                }
            }
        }
        .card()
        .onChange(of: app.id) { tab = "services"; expanded = false; logsFor = nil }
    }

    private func tabButton(_ id: String, _ title: String, _ icon: String, count: Int? = nil) -> some View {
        Button { tab = id } label: {
            VStack(spacing: 8) {
                HStack(spacing: 6) {
                    Image(systemName: icon)
                    Text(title).fontWeight(.semibold)
                    if let count { Text("\(count)").foregroundStyle(.secondary) }
                }
                .padding(.horizontal, 8)
                Rectangle().fill(tab == id ? Color.accentColor : .clear).frame(height: 2)
            }
            .foregroundStyle(tab == id ? Color.accentColor : .secondary)
            .fixedSize()
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private struct ServicesTable: View {
    @Environment(Store.self) private var store
    let containers: [DockerContainer]
    let d: DockerOverview
    let showLogs: (String) -> Void

    var body: some View {
        Grid(alignment: .leading, horizontalSpacing: 18, verticalSpacing: 0) {
            GridRow {
                ForEach(["Name", "Image", "Status", "Ports", "CPU", "Memory", "Uptime", "Actions"], id: \.self) { h in
                    Text(h).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                }
            }
            .padding(.vertical, 10)
            ForEach(containers) { c in
                Divider()
                GridRow {
                    HStack(spacing: 8) {
                        Image(systemName: "shippingbox").foregroundStyle(.secondary)
                        Text(c.title).fontWeight(.semibold).foregroundStyle(Color.accentColor).lineLimit(1)
                        if c.restartCount > 0 { Text("↻\(c.restartCount)").font(.caption).foregroundStyle(.secondary) }
                    }
                    .help(c.name)
                    Text(c.image.replacingOccurrences(of: #"^(public\.ecr\.aws|docker\.io|ghcr\.io)/"#, with: "", options: .regularExpression))
                        .foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle).frame(maxWidth: 220, alignment: .leading)
                        .help("\(c.image)\n\(c.command)")
                    HStack(spacing: 6) {
                        Circle().fill(c.color).frame(width: 8, height: 8)
                        Text(statusText(c)).foregroundStyle(c.isProblem ? .red : c.isRunning ? .green : .secondary)
                    }
                    .help(c.healthOutput ?? "")
                    DockerLinks(container: c).frame(maxWidth: 220, alignment: .leading)
                    Text(c.stats?.cpu.map { String(format: "%.1f%%", $0) } ?? "—").monospacedDigit()
                    Text(c.stats?.mem.map(bytes) ?? "—").monospacedDigit()
                    Text(c.isRunning ? "Up " + (ISODate.parse(c.startedAt)?.elapsed ?? "") : c.stateLabel)
                        .foregroundStyle(.secondary).lineLimit(1)
                    HStack(spacing: 10) {
                        if let url = c.links.lazy.compactMap({ store.dockerURL($0) }).first {
                            Button { NSWorkspace.shared.open(url) } label: { Image(systemName: "arrow.up.right.square") }
                                .help("Open \(url.absoluteString)")
                        } else {
                            Image(systemName: "arrow.up.right.square").foregroundStyle(.quaternary)
                        }
                        if d.canReadLogs {
                            Button { showLogs(c.id) } label: { Image(systemName: "doc.text") }.help("Logs")
                        }
                        if store.dockerBusy.contains(c.id) {
                            ProgressView().controlSize(.mini)
                        } else {
                            Menu { containerMenu(c) } label: { Image(systemName: "ellipsis") }
                                .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
                        }
                    }
                    .buttonStyle(.borderless)
                }
                .padding(.vertical, 9)
                .contextMenu { containerMenu(c) }
            }
        }
        .padding(.horizontal, 24)
        .padding(.bottom, 8)
    }

    private func statusText(_ c: DockerContainer) -> String {
        if c.health == "unhealthy" { return "Unhealthy" }
        switch c.state {
        case "running": return c.health == "starting" ? "Starting" : "Running"
        case "exited": return c.isProblem ? "Exited (\(c.exitCode ?? 0))" : "Stopped"
        default: return c.state.capitalized
        }
    }

    @ViewBuilder private func containerMenu(_ c: DockerContainer) -> some View {
        if d.canAct {
            if c.isRunning {
                Button("Restart") { store.dockerAct(c, "restart") }
                Button("Pause") { store.dockerAct(c, "pause") }
                Button("Stop", role: .destructive) { store.dockerAct(c, "stop") }
            } else if c.state == "paused" {
                Button("Resume") { store.dockerAct(c, "unpause") }
            } else {
                Button("Start") { store.dockerAct(c, "start") }
            }
            Divider()
        }
        if d.canReadLogs { Button("Show Logs") { showLogs(c.id) } }
        Button("Copy Container ID") { Actions.copyPath(c.id) }
        Button("Copy Image Name") { Actions.copyPath(c.image) }
        if let dir = c.workingDir { Button("Show Project Folder") { Actions.revealInFinder(dir) } }
    }
}

private struct DockerLogsPanel: View {
    @Environment(Store.self) private var store
    let containers: [DockerContainer]
    @Binding var selected: String
    @State private var text = ""
    @State private var loading = false

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Picker("Container", selection: $selected) {
                    ForEach(containers) { Text($0.title).tag($0.id) }
                }
                .labelsHidden().fixedSize()
                Button("Reload") { Task { await load() } }
                Button("Copy") { Actions.copyPath(text) }.disabled(text.isEmpty)
                Text("Last 400 lines").font(.caption).foregroundStyle(.secondary)
                if loading { ProgressView().controlSize(.small) }
            }
            ScrollViewReader { proxy in
                ScrollView {
                    Text(text.isEmpty ? (loading ? "Loading…" : "(no output)") : text)
                        .font(.system(size: 11.5, design: .monospaced))
                        .foregroundStyle(Color(red: 0.84, green: 0.87, blue: 0.92))
                        .textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(12)
                    Color.clear.frame(height: 1).id("end")
                }
                .frame(height: 420)
                .background(Color(red: 0.04, green: 0.07, blue: 0.13), in: RoundedRectangle(cornerRadius: 10))
                .onChange(of: text) { proxy.scrollTo("end", anchor: .bottom) }
            }
        }
        .padding(20)
        .task(id: selected) { await load() }
    }

    private func load() async {
        loading = true
        do { text = try await store.client.dockerLogs(selected) } catch { text = error.localizedDescription }
        loading = false
    }
}
