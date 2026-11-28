import AppKit
import SwiftUI

// MARK: - Model (/api/overview)

struct Overview: Decodable {
    struct Item: Decodable, Identifiable {
        let kind: String            // claude | build | review | docker | repo
        let severity: Int           // 0 = urgent
        let title: String
        let detail: String
        let since: String?
        let url: String?
        let repoKey: String?
        var id: String { "\(kind)|\(title)|\(detail)" }
    }
    struct Session: Decodable, Identifiable {
        let name: String?
        let cwd: String?
        let status: String
        let statusSince: String?
        let remoteUrl: String?
        var id: String { (name ?? "") + (cwd ?? "") }
        var title: String { name ?? cwd.map { ($0 as NSString).lastPathComponent } ?? "Session" }
        var isBusy: Bool { status == "busy" }
    }
    struct Usage: Decodable {
        struct Day: Decodable { let date: String; let tokens: Int }
        let today: Int?
        let week: Int?
        let month: Int?
        let daily: [Day]?
    }
    struct ClaudePart: Decodable {
        let available: Bool
        let usage: Usage?
        let sessions: [Session]
    }
    struct DockerApp: Decodable, Identifiable {
        let name: String
        let running: Int
        let total: Int
        let problem: Bool
        let status: String
        let links: [DockerContainer.Link]
        var id: String { name }
    }
    struct DockerPart: Decodable {
        let available: Bool
        let message: String?
        let summary: DockerSummary
        let totals: DockerTotals?
        let history: [DockerSample]?
        let apps: [DockerApp]
    }
    struct Build: Decodable, Identifiable {
        let repo: String
        let state: String?
        let url: String?
        let commitTitle: String?
        var id: String { repo }
        var failing: Bool { state == "FAILURE" || state == "ERROR" }
    }
    struct PR: Decodable, Identifiable {
        let repo: String
        let number: Int
        let title: String
        let url: String
        var id: String { url }
    }
    struct GitHubPart: Decodable {
        let fetchedAt: String?
        let watched: Int
        let builds: [Build]
        let reviews: [PR]
        let mine: [PR]
    }
    struct ActivityPart: Decodable {
        struct Repo: Decodable { let key: String; let d7: Int; let d30: Int }
        let today: Int?
        let week: Int?
        let prevWeek: Int?
        let streak: Int?
        let activeDays30: Int?
        let days: [Activity.Day]
        let repos: [Repo]
    }

    let machine: String?
    let summary: [String: Int]
    let attention: [Item]
    let claude: ClaudePart
    let docker: DockerPart?
    let github: GitHubPart
    let activity: ActivityPart
    let machines: [MachineInfo]

    var urgent: Int { attention.filter { $0.severity == 0 }.count }
}

extension APIClient {
    func overview() async throws -> Overview {
        var req = URLRequest(url: baseURL.appending(path: "api/overview"), timeoutInterval: 20)
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError(message: "overview unavailable") }
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(Overview.self, from: data)
    }
}

extension Store {
    func loadOverview() async {
        do { overview = try await client.overview() } catch { overviewError = error.localizedDescription }
    }
}

private func compact(_ n: Int?) -> String {
    guard let n else { return "—" }
    switch n {
    case 1_000_000...: return String(format: "%.1fM", Double(n) / 1e6)
    case 10_000...: return "\(n / 1000)K"
    default: return n.formatted()
    }
}

// MARK: - View

/// The home screen: what needs you, Claude sessions, Docker, GitHub, activity and machines.
struct OverviewView: View {
    @Environment(Store.self) private var store

    var body: some View {
        Group {
            if let o = store.overview {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        stats(o)
                        columns { AttentionCard(o: o) } right: { ClaudeOverviewCard(o: o) }
                        columns { DockerOverviewCard(o: o) } right: { GitHubOverviewCard(o: o) }
                        columns { ActivityOverviewCard(o: o) } right: { MachinesOverviewCard(o: o) }
                    }
                    .padding(20)
                }
                .background(Color(nsColor: .windowBackgroundColor))
            } else if let e = store.overviewError {
                ContentUnavailableView("Overview Unavailable", systemImage: "square.grid.2x2", description: Text(e))
            } else {
                ProgressView("Loading overview…")
            }
        }
        .task {
            while !Task.isCancelled {
                await store.loadOverview()
                try? await Task.sleep(for: .seconds(15))
            }
        }
    }

    private func columns(@ViewBuilder _ left: () -> some View, @ViewBuilder right: () -> some View) -> some View {
        HStack(alignment: .top, spacing: 16) {
            left().frame(minWidth: 300, maxWidth: .infinity, alignment: .topLeading)
            right().frame(minWidth: 300, maxWidth: .infinity, alignment: .topLeading)
        }
    }

    private func stats(_ o: Overview) -> some View {
        let s = o.summary
        let busy = o.claude.sessions.filter(\.isBusy).count
        let failing = o.github.builds.filter(\.failing).count
        let d = o.docker
        return EqualColumns(minWidth: 170, spacing: 12) {
            StatCard(icon: "square.grid.2x2", tint: o.urgent > 0 ? .red : o.attention.isEmpty ? .green : .orange,
                     value: "\(o.attention.count)", label: "Need attention",
                     sub: o.attention.isEmpty ? "all clear" : (o.urgent > 0 ? nil : "nothing urgent"),
                     alert: o.urgent > 0 ? "\(o.urgent) urgent" : nil)
            StatCard(icon: "sparkles", tint: .purple, value: "\(o.claude.sessions.count)", label: "Claude sessions",
                     sub: "\(busy) working · \(o.claude.sessions.count - busy) waiting")
                .onTapGesture { store.sidebar = .claude }
            StatCard(icon: "book.closed", tint: .blue, value: "\(s["cloned"] ?? 0)/\(s["github_total"] ?? 0)", label: "Repos cloned",
                     sub: "\(s["dirty"] ?? 0) with changes · \(s["ahead"] ?? 0) unpushed")
                .onTapGesture { store.sidebar = .all }
            StatCard(icon: failing > 0 ? "xmark.octagon" : "checkmark.seal", tint: failing > 0 ? .red : .green,
                     value: o.github.watched > 0 ? "\(o.github.builds.count - failing)/\(o.github.builds.count)" : "—",
                     label: "Builds passing", sub: o.github.watched > 0 ? nil : "no repos watched",
                     alert: failing > 0 ? "\(failing) failing" : nil)
                .onTapGesture { store.sidebar = .pulls }
            StatCard(icon: "shippingbox", tint: .blue,
                     value: d?.available == true ? "\(d!.summary.running)/\(d!.summary.total)" : "—", label: "Containers running",
                     sub: d?.available == true ? "\(d!.apps.filter { $0.running > 0 }.count) apps up" : (d?.message ?? "off"))
                .onTapGesture { store.sidebar = .docker }
            StatCard(icon: "clock.arrow.circlepath", tint: .green, value: "\(o.activity.week ?? 0)", label: "Commits this week",
                     sub: "\(o.activity.today ?? 0) today · \(o.activity.streak ?? 0)-day streak",
                     spark: o.activity.days.suffix(30).map { Double($0.n) }, sparkColor: .green)
        }
    }
}

/// Lays children out in equal-width columns, as many per row as fit at `minWidth`, wrapping onto more rows.
struct EqualColumns: Layout {
    var minWidth: CGFloat
    var spacing: CGFloat = 12

    /// Natural width: everything on one row at the minimum size. Used for the ideal size (no width proposed).
    private func natural(_ count: Int) -> CGFloat { minWidth * CGFloat(max(count, 1)) + spacing * CGFloat(max(count - 1, 0)) }

    private func usable(_ width: CGFloat?, _ count: Int) -> CGFloat {
        guard let w = width, w.isFinite else { return natural(count) }
        // Asked how narrow it can get: one column. Answering with the full row made the window's content
        // wider than the window, cut off on both sides.
        return max(w, minWidth)
    }

    private func grid(_ width: CGFloat, _ count: Int) -> (cols: Int, cell: CGFloat) {
        let fit = ((width + spacing) / (minWidth + spacing)).rounded(.down)
        let cols = max(1, min(count, fit.isFinite ? Int(fit) : count))
        return (cols, (width - spacing * CGFloat(cols - 1)) / CGFloat(cols))
    }

    private func rowHeights(_ subviews: Subviews, _ cols: Int, _ cell: CGFloat) -> [CGFloat] {
        stride(from: 0, to: subviews.count, by: cols).map { start in
            subviews[start..<min(start + cols, subviews.count)]
                .map { $0.sizeThatFits(ProposedViewSize(width: cell, height: nil)).height }.max() ?? 0
        }
    }

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = usable(proposal.width, subviews.count)
        let (cols, cell) = grid(width, subviews.count)
        let heights = rowHeights(subviews, cols, cell)
        return CGSize(width: width, height: heights.reduce(0, +) + spacing * CGFloat(max(0, heights.count - 1)))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        let (cols, cell) = grid(usable(bounds.width, subviews.count), subviews.count)
        let heights = rowHeights(subviews, cols, cell)
        var y = bounds.minY
        for (r, h) in heights.enumerated() {
            for c in 0..<cols {
                let i = r * cols + c
                guard i < subviews.count else { break }
                subviews[i].place(at: CGPoint(x: bounds.minX + CGFloat(c) * (cell + spacing), y: y),
                                  proposal: ProposedViewSize(width: cell, height: h))
            }
            y += h + spacing
        }
    }
}

/// Card with a title row and an optional "→" link to the full section.
private struct OverviewCard<Content: View>: View {
    @Environment(Store.self) private var store
    let title: String
    var link: (String, SidebarItem)? = nil
    @ViewBuilder let content: Content

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                if let (label, target) = link {
                    Button("\(label) →") { store.sidebar = target }.buttonStyle(.link).font(.callout.weight(.semibold))
                }
            }
            content
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .card()
    }
}

private struct Kpis: View {
    let items: [(String, String, Color?)]
    var body: some View {
        HStack(alignment: .top) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, it in
                VStack(alignment: .leading, spacing: 1) {
                    Text(it.0).font(.system(size: 19, weight: .bold)).monospacedDigit().foregroundStyle(it.2 ?? .primary)
                    Text(it.1).font(.caption).foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

private struct AttentionCard: View {
    @Environment(Store.self) private var store
    let o: Overview
    @State private var all = false

    var body: some View {
        OverviewCard(title: "Needs attention") {
            if o.attention.isEmpty {
                Label("All clear: nothing needs you right now.", systemImage: "checkmark.circle.fill")
                    .foregroundStyle(.green).fontWeight(.semibold)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array((all ? o.attention : Array(o.attention.prefix(9))).enumerated()), id: \.element.id) { i, item in
                        if i > 0 { Divider() }
                        row(item).padding(.vertical, 8)
                    }
                }
                if o.attention.count > 9 {
                    Button(all ? "Show fewer" : "Show all \(o.attention.count)") { all.toggle() }.buttonStyle(.link)
                }
            }
        }
    }

    private func row(_ i: Overview.Item) -> some View {
        let (icon, tint): (String, Color) = switch i.kind {
        case "claude": ("sparkles", .purple)
        case "build": ("xmark.octagon", .red)
        case "review": ("arrow.triangle.pull", .blue)
        case "docker": ("shippingbox", .red)
        case "disk": ("internaldrive", i.severity == 0 ? .red : .blue)
        default: ("book.closed", i.severity == 0 ? .red : .orange)
        }
        return HStack(spacing: 12) {
            RoundedRectangle(cornerRadius: 8).fill(tint.opacity(0.14)).frame(width: 30, height: 30)
                .overlay(Image(systemName: icon).foregroundStyle(tint))
            VStack(alignment: .leading, spacing: 1) {
                Text(i.title).fontWeight(.semibold).lineLimit(1)
                Text(i.detail + (ISODate.parse(i.since).map { " · \($0.relative)" } ?? ""))
                    .font(.caption).foregroundStyle(.secondary).lineLimit(1)
            }
            Spacer(minLength: 8)
            action(i)
        }
    }

    @ViewBuilder private func action(_ i: Overview.Item) -> some View {
        if let url = i.url {
            Button(i.kind == "claude" ? "Open" : "Open ↗") { Actions.openURL(url) }
                .buttonStyle(.borderedProminent).tint(i.kind == "claude" ? .purple : .accentColor).controlSize(.small)
        } else if i.kind == "docker" {
            Button("Docker") { store.sidebar = .docker }.controlSize(.small)
        } else if i.kind == "disk" {
            Button("Clean Up") { store.sidebar = .disk }.controlSize(.small)
        } else if i.kind == "repo", let key = i.repoKey {
            Button("Show") { store.sidebar = .all; store.selection = key }.controlSize(.small)
        }
    }
}

private struct ClaudeOverviewCard: View {
    let o: Overview

    var body: some View {
        OverviewCard(title: "Claude Code", link: ("Sessions", .claude)) {
            if !o.claude.available {
                Text("No Claude Code data on this Mac.").foregroundStyle(.secondary)
            } else {
                if let u = o.claude.usage {
                    Kpis(items: [(compact(u.today), "tokens today", nil), (compact(u.week), "last 7 days", nil),
                                 (compact(u.month), "last 30 days", nil)])
                    if let daily = u.daily, daily.count >= 4 {
                        Sparkline(values: daily.map { Double($0.tokens) }, color: .purple).frame(height: 30)
                    }
                }
                RemoteReadinessBanner()
                if o.claude.sessions.isEmpty {
                    Text("No sessions running.").foregroundStyle(.secondary)
                }
                VStack(spacing: 0) {
                    ForEach(Array(o.claude.sessions.enumerated()), id: \.element.id) { i, s in
                        if i > 0 { Divider() }
                        HStack(spacing: 10) {
                            ClaudeStatusDot(busy: s.isBusy)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(s.title).fontWeight(.semibold).lineLimit(1)
                                Text((s.isBusy ? "working" : "waiting for you") + (ISODate.parse(s.statusSince).map { " · \($0.relative)" } ?? ""))
                                    .font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            if let url = s.remoteUrl {
                                Button("Open") { Actions.openURL(url) }.buttonStyle(.borderedProminent).tint(.purple).controlSize(.small)
                                    .help("Open this session in the Claude app or claude.ai (Remote Control)")
                            }
                        }
                        .padding(.vertical, 7)
                    }
                }
            }
        }
    }
}

private struct DockerOverviewCard: View {
    @Environment(Store.self) private var store
    let o: Overview

    var body: some View {
        OverviewCard(title: "Docker", link: ("All apps", .docker)) {
            if let d = o.docker, d.available {
                let h = d.history ?? []
                HStack(alignment: .top) {
                    Kpis(items: [("\(d.summary.running)/\(d.summary.total)", "containers running", nil)])
                    VStack(alignment: .leading, spacing: 1) {
                        Text(String(format: "%.1f%%", d.totals?.cpu ?? 0)).font(.system(size: 19, weight: .bold)).monospacedDigit()
                        Text("CPU").font(.caption).foregroundStyle(.secondary)
                        if h.count >= 4 { Sparkline(values: h.map(\.cpu), color: .green).frame(height: 24) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(d.totals.map { ByteCountFormatter.string(fromByteCount: Int64($0.mem), countStyle: .memory) } ?? "—")
                            .font(.system(size: 19, weight: .bold)).monospacedDigit()
                        Text("memory").font(.caption).foregroundStyle(.secondary)
                        if h.count >= 4 { Sparkline(values: h.map { Double($0.mem) }, color: .blue).frame(height: 24) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                VStack(spacing: 0) {
                    ForEach(Array(d.apps.prefix(6).enumerated()), id: \.element.id) { i, a in
                        if i > 0 { Divider() }
                        HStack(spacing: 10) {
                            AppAvatar(name: a.name, size: 30)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(a.name).fontWeight(.semibold)
                                Text("\(a.running)/\(a.total) running").font(.caption).foregroundStyle(.secondary)
                            }
                            Spacer()
                            AppStatusPill(text: a.status == "partial" ? "\(a.running)/\(a.total)" : a.status,
                                          color: a.problem ? .red : a.status == "running" ? .green : a.status == "partial" ? .orange : .secondary)
                            if let url = a.links.lazy.compactMap({ store.dockerURL($0) }).first {
                                Button { NSWorkspace.shared.open(url) } label: { Image(systemName: "arrow.up.right.square") }
                                    .buttonStyle(.borderless).help(url.absoluteString)
                            } else {
                                Image(systemName: "arrow.up.right.square").foregroundStyle(.quaternary)
                            }
                        }
                        .padding(.vertical, 6)
                    }
                }
            } else {
                Text(o.docker?.message ?? "Turned off in the config.").foregroundStyle(.secondary)
            }
        }
    }
}

private struct GitHubOverviewCard: View {
    let o: Overview

    var body: some View {
        let g = o.github
        OverviewCard(title: "GitHub", link: ("PRs & builds", .pulls)) {
            if g.watched == 0 {
                Text("Watch some repos under PRs & Builds to see their builds here.").foregroundStyle(.secondary)
            } else {
                let failing = g.builds.filter(\.failing).count
                Kpis(items: [("\(failing)", "builds failing", failing > 0 ? .red : nil), ("\(g.reviews.count)", "reviews for you", nil),
                             ("\(g.mine.count)", "your open PRs", nil)])
                VStack(spacing: 0) {
                    ForEach(Array(g.builds.prefix(6).enumerated()), id: \.element.id) { i, b in
                        if i > 0 { Divider() }
                        HStack(spacing: 10) {
                            Circle().fill(color(b.state)).frame(width: 9, height: 9)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(b.repo.split(separator: "/").last.map(String.init) ?? b.repo).fontWeight(.semibold)
                                if let t = b.commitTitle { Text(t).font(.caption).foregroundStyle(.secondary).lineLimit(1) }
                            }
                            Spacer()
                            Text(label(b.state)).foregroundStyle(.secondary)
                        }
                        .padding(.vertical, 6)
                        .contentShape(Rectangle())
                        .onTapGesture { if let u = b.url { Actions.openURL(u) } }
                    }
                }
            }
        }
    }

    private func color(_ s: String?) -> Color {
        switch s {
        case "SUCCESS": .green
        case "FAILURE", "ERROR": .red
        case "PENDING", "EXPECTED": .orange
        default: .secondary
        }
    }

    private func label(_ s: String?) -> String {
        switch s {
        case "SUCCESS": "passing"
        case "FAILURE", "ERROR": "failing"
        case "PENDING", "EXPECTED": "running"
        case "NONE": "no CI"
        default: "—"
        }
    }
}

private struct ActivityOverviewCard: View {
    let o: Overview

    var body: some View {
        let a = o.activity
        OverviewCard(title: "Activity · last 13 weeks") {
            if a.days.isEmpty {
                Text("No commit activity yet.").foregroundStyle(.secondary)
            } else {
                let delta: Int? = (a.prevWeek ?? 0) > 0 ? Int(((Double(a.week ?? 0) - Double(a.prevWeek!)) / Double(a.prevWeek!) * 100).rounded()) : nil
                Kpis(items: [("\(a.week ?? 0)", "commits this week" + (delta.map { " (\($0 >= 0 ? "+" : "")\($0)%)" } ?? ""), nil),
                             ("\(a.streak ?? 0)", "day streak", nil), ("\(a.activeDays30 ?? 0)", "active days (30)", nil)])
                MiniHeatmap(days: a.days)
                VStack(spacing: 0) {
                    ForEach(Array(a.repos.enumerated()), id: \.offset) { i, r in
                        if i > 0 { Divider() }
                        HStack {
                            Text(r.key.split(separator: "/").last.map(String.init) ?? r.key).fontWeight(.semibold)
                            Spacer()
                            Text("\(r.d7) this week · \(r.d30) in 30 days").font(.caption).foregroundStyle(.secondary)
                        }
                        .padding(.vertical, 6)
                    }
                }
            }
        }
    }
}

/// Compact GitHub-style calendar (weeks as columns, Monday on top).
private struct MiniHeatmap: View {
    let days: [Activity.Day]
    let cell: CGFloat = 13
    let gap: CGFloat = 3

    var body: some View {
        let maxN = max(days.map(\.n).max() ?? 1, 1)
        HStack(alignment: .top, spacing: gap) {
            ForEach(Array(columns.enumerated()), id: \.offset) { _, week in
                VStack(spacing: gap) {
                    ForEach(0..<7, id: \.self) { i in
                        RoundedRectangle(cornerRadius: 3).fill(color(week[i], maxN)).frame(width: cell, height: cell)
                    }
                }
            }
        }
    }

    private var columns: [[Int?]] {
        var cal = Calendar(identifier: .gregorian)
        cal.firstWeekday = 2
        let fmt = DateFormatter()
        fmt.dateFormat = "yyyy-MM-dd"
        var values: [Int?] = days.map(\.n)
        if let first = days.first.flatMap({ fmt.date(from: $0.date) }) {
            values = Array(repeating: nil, count: (cal.component(.weekday, from: first) + 5) % 7) + values
        }
        while values.count % 7 != 0 { values.append(nil) }
        return stride(from: 0, to: values.count, by: 7).map { Array(values[$0..<$0 + 7]) }
    }

    private func color(_ n: Int?, _ maxN: Int) -> Color {
        guard let n else { return .clear }
        if n == 0 { return Color.secondary.opacity(0.12) }
        return Color.green.opacity(0.3 + 0.7 * sqrt(Double(n) / Double(maxN)))
    }
}

private struct MachinesOverviewCard: View {
    let o: Overview

    var body: some View {
        let s = o.summary
        OverviewCard(title: "Machines") {
            Kpis(items: [("\(s["github_total"] ?? 0)", "GitHub repos", nil), ("\(s["cloned"] ?? 0)", "cloned here", nil),
                         ("\(s["local_only"] ?? 0)", "local only", nil)])
            VStack(alignment: .leading, spacing: 8) {
                machine(o.machine ?? "This Mac", "(this one)", "\(s["local_total"] ?? 0) clones · \(s["dirty"] ?? 0) with changes · \(s["ahead"] ?? 0) unpushed", .green)
                ForEach(o.machines) { m in
                    machine(m.name, m.platformLabel, "\(m.repos) repos · \(m.dirty) with changes · \(m.unpushed) unpushed · "
                            + (ISODate.parse(m.lastSeen).map { "reported \($0.relative)" } ?? "never reported"), m.stale ? .secondary : .green)
                }
            }
            if o.machines.isEmpty {
                Text("Add other computers in Settings → Machines to see them here.").font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    private func machine(_ name: String, _ tag: String, _ detail: String, _ color: Color) -> some View {
        HStack(spacing: 10) {
            Circle().fill(color).frame(width: 9, height: 9)
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 4) { Text(name).fontWeight(.semibold); Text(tag).foregroundStyle(.secondary) }
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}
