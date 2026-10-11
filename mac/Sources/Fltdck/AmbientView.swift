import SwiftUI

/// Glanceable dashboard for a small secondary display (designed for a 5" 1280×720 panel).
/// Everything is laid out on a canvas 720pt tall whose width follows the screen's aspect ratio,
/// then scaled to fit, so it works on 16:9, ultra-wide strips, or a regular window.
struct AmbientView: View {
    @Environment(Store.self) private var store
    /// Fixed page for rendering snapshots (nil = rotate automatically).
    var fixedPage: AmbientPage?
    @State private var page: AmbientPage = .status
    @State private var lastFlip = Date.now
    @AppStorage(AmbientPrefs.rotateKey) private var rotateEvery: Double = AmbientPrefs.defaultRotate
    /// Comma-separated page ids the user turned off in Settings.
    @AppStorage(AmbientPrefs.disabledKey) private var disabledPages = ""

    static let canvasHeight: CGFloat = 720

    var body: some View {
        GeometryReader { geo in
            let scale = min(geo.size.height / Self.canvasHeight, geo.size.width / 1024)
            let canvas = CGSize(width: geo.size.width / scale, height: geo.size.height / scale)
            content
                .frame(width: canvas.width, height: canvas.height)
                .scaleEffect(scale, anchor: .topLeading)
                .frame(width: geo.size.width, height: geo.size.height, alignment: .topLeading)
        }
        .background(Palette.bg)
        .environment(\.colorScheme, .dark)
        .contentShape(Rectangle())
        .onTapGesture { advance() }
        .task(id: fixedPage == nil) {
            guard fixedPage == nil else { return }
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                if Date.now.timeIntervalSince(lastFlip) >= rotateEvery { advance() }
            }
        }
    }

    private var pages: [AmbientPage] {
        guard let snap = store.snapshot else { return [.status] }
        let ins = Insights(snapshot: snap)
        let off = AmbientPrefs.disabled(disabledPages)
        let ps = AmbientPage.allCases.filter { p in
            guard !off.contains(p) else { return false }
            switch p {
            case .status: return true
            case .attention: return !ins.attention.isEmpty
            case .activity: return snap.activity != nil
            case .elsewhere: return !ins.activeElsewhere.isEmpty
            case .claude: return !store.liveClaude.isEmpty
            case .github: return store.github?.activity.map { !$0.builds.isEmpty || !$0.reviews.isEmpty } ?? false
            }
        }
        return ps.isEmpty ? [.status] : ps
    }

    private var current: AmbientPage { fixedPage ?? (pages.contains(page) ? page : .status) }

    private func advance() {
        let ps = pages
        let i = ps.firstIndex(of: current) ?? 0
        withAnimation(.easeInOut(duration: 0.5)) { page = ps[(i + 1) % ps.count] }
        lastFlip = .now
    }

    @ViewBuilder private var content: some View {
        VStack(spacing: 0) {
            TopBar(title: current.title)
            Group {
                if let snap = store.snapshot {
                    let ins = Insights(snapshot: snap)
                    switch current {
                    case .status: StatusPage(snap: snap, ins: ins)
                    case .attention: AttentionPage(items: ins.attentionByRepo)
                    case .activity: ActivityPage(activity: snap.activity!, ins: ins)
                    case .elsewhere: ElsewherePage(items: ins.activeElsewhere)
                    case .claude: ClaudePage(sessions: store.liveClaude)
                    case .github: GitHubPage(activity: store.github?.activity)
                    }
                } else {
                    VStack(spacing: 20) {
                        ProgressView().controlSize(.large)
                        Text(waitingText).font(.system(size: 36, weight: .medium)).foregroundStyle(Palette.dim)
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            }
            .id(current)
            .transition(.opacity)
            .padding(.horizontal, 56)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            BottomBar(pages: pages, current: current)
        }
    }

    private var waitingText: String {
        if case .unreachable = store.connection { return "Backend not running — open fltdck" }
        return "Loading…"
    }
}

enum AmbientPage: String, CaseIterable, Identifiable {
    case status, attention, activity, elsewhere, github, claude
    var id: String { rawValue }
    var title: String {
        switch self {
        case .status: "Overview"
        case .attention: "Needs attention"
        case .activity: "Commit activity"
        case .elsewhere: "Active on GitHub, not on this Mac"
        case .claude: "Claude Code sessions"
        case .github: "Builds and pull requests"
        }
    }
    /// Label for the Settings list.
    var settingsLabel: String {
        switch self {
        case .status: "Overview"
        case .attention: "Needs attention"
        case .activity: "Commit activity"
        case .elsewhere: "Active on GitHub only"
        case .claude: "Claude Code sessions"
        case .github: "Builds and pull requests"
        }
    }
}

enum AmbientPrefs {
    static let rotateKey = "ambientRotateSeconds"
    static let disabledKey = "ambientDisabledPages"
    static let defaultRotate: Double = 12

    static func disabled(_ raw: String) -> Set<AmbientPage> {
        Set(raw.split(separator: ",").compactMap { AmbientPage(rawValue: String($0)) })
    }

    static func encode(_ pages: Set<AmbientPage>) -> String {
        pages.map(\.rawValue).sorted().joined(separator: ",")
    }
}

enum Palette {
    static let bg = Color(red: 0.035, green: 0.043, blue: 0.063)
    static let card = Color.white.opacity(0.055)
    static let text = Color.white.opacity(0.94)
    static let dim = Color.white.opacity(0.55)
    static let faint = Color.white.opacity(0.28)
    static let green = Color(red: 0.25, green: 0.84, blue: 0.47)
    static let orange = Color(red: 1.0, green: 0.62, blue: 0.2)
    static let red = Color(red: 1.0, green: 0.36, blue: 0.36)
    static let purple = Color(red: 0.72, green: 0.52, blue: 1.0)
    static let blue = Color(red: 0.36, green: 0.62, blue: 1.0)
}

// MARK: - Chrome

private struct TopBar: View {
    @Environment(Store.self) private var store
    let title: String

    var body: some View {
        HStack(alignment: .firstTextBaseline) {
            Text(title.uppercased())
                .font(.system(size: 26, weight: .semibold))
                .tracking(3)
                .foregroundStyle(Palette.dim)
            Spacer()
            TimelineView(.periodic(from: .now, by: 1)) { ctx in
                HStack(alignment: .firstTextBaseline, spacing: 16) {
                    Text(ctx.date, format: .dateTime.weekday(.abbreviated).month(.abbreviated).day())
                        .font(.system(size: 26, weight: .medium))
                        .foregroundStyle(Palette.dim)
                    Text(ctx.date, format: .dateTime.hour().minute())
                        .font(.system(size: 44, weight: .semibold, design: .rounded))
                        .monospacedDigit()
                        .foregroundStyle(Palette.text)
                }
            }
        }
        .padding(.horizontal, 56)
        .padding(.top, 30)
        .padding(.bottom, 8)
    }
}

private struct BottomBar: View {
    @Environment(Store.self) private var store
    let pages: [AmbientPage]
    let current: AmbientPage

    var body: some View {
        HStack {
            HStack(spacing: 12) {
                ForEach(pages) { p in
                    Capsule()
                        .fill(p == current ? Palette.text : Palette.faint)
                        .frame(width: p == current ? 36 : 12, height: 12)
                }
            }
            Spacer()
            StatusPill(style: .ambient)
        }
        .padding(.horizontal, 56)
        .padding(.bottom, 28)
        .padding(.top, 8)
    }
}

// MARK: - Pages

private struct StatusPage: View {
    let snap: Snapshot
    let ins: Insights

    var body: some View {
        let s = snap.summary
        let n = ins.attentionByRepo.count
        HStack(spacing: 48) {
            VStack(alignment: .leading, spacing: 10) {
                if n == 0 {
                    Image(systemName: "checkmark.circle.fill")
                        .font(.system(size: 150))
                        .foregroundStyle(Palette.green)
                    Text("All clear").font(.system(size: 64, weight: .bold)).foregroundStyle(Palette.text)
                    Text("Everything committed and pushed").font(.system(size: 30)).foregroundStyle(Palette.dim)
                } else {
                    Text("\(n)")
                        .font(.system(size: 230, weight: .bold, design: .rounded))
                        .foregroundStyle(ins.attentionByRepo.first!.severity.color)
                        .minimumScaleFactor(0.5)
                        .frame(height: 230)
                    Text(n == 1 ? "repo needs attention" : "repos need attention")
                        .font(.system(size: 44, weight: .semibold))
                        .foregroundStyle(Palette.text)
                    Text(breakdown)
                        .font(.system(size: 30))
                        .foregroundStyle(Palette.dim)
                        .lineLimit(2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Grid(horizontalSpacing: 20, verticalSpacing: 20) {
                GridRow {
                    Tile(value: "\(s.cloned)", unit: "of \(s.githubTotal)", label: "cloned", color: Palette.blue)
                    Tile(value: "\(s.dirty)", label: "uncommitted", color: s.dirty > 0 ? Palette.orange : Palette.dim)
                }
                GridRow {
                    Tile(value: "\(s.ahead)", label: "unpushed", color: s.ahead > 0 ? Palette.purple : Palette.dim)
                    Tile(value: "\(snap.activity?.week ?? 0)", label: "commits · 7 days", color: Palette.green)
                }
            }
            .frame(width: 560)
        }
    }

    private var breakdown: String {
        let groups = Dictionary(grouping: ins.attention, by: \.icon)
        var parts: [String] = []
        func add(_ icon: String, _ one: String, _ many: String) {
            if let c = groups[icon]?.count { parts.append("\(c) \(c == 1 ? one : many)") }
        }
        add("externaldrive.badge.xmark", "not backed up", "not backed up")
        add("exclamationmark.triangle.fill", "with conflicts", "with conflicts")
        add("arrow.up.circle.fill", "unpushed", "unpushed")
        add("pencil.circle.fill", "uncommitted", "uncommitted")
        add("arrow.down.circle.fill", "behind", "behind")
        let other = ins.attention.count - parts.compactMap { Int($0.split(separator: " ")[0]) }.reduce(0, +)
        if other > 0 { parts.append("\(other) other") }
        return parts.joined(separator: " · ")
    }
}

private struct Tile: View {
    let value: String
    var unit: String? = nil
    let label: String
    let color: Color

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(value)
                    .font(.system(size: 88, weight: .bold, design: .rounded))
                    .monospacedDigit()
                    .foregroundStyle(color)
                if let unit {
                    Text(unit).font(.system(size: 32, weight: .semibold)).foregroundStyle(Palette.dim)
                }
            }
            Text(label).font(.system(size: 28, weight: .medium)).foregroundStyle(Palette.dim).lineLimit(1)
        }
        .padding(.horizontal, 28)
        .padding(.vertical, 18)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Palette.card, in: RoundedRectangle(cornerRadius: 26))
    }
}

private struct AttentionPage: View {
    let items: [RepoAttention]
    static let maxRows = 4

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(items.prefix(Self.maxRows)) { item in
                HStack(spacing: 26) {
                    Image(systemName: item.icon)
                        .font(.system(size: 50))
                        .foregroundStyle(item.severity.color)
                        .frame(width: 70)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.repo)
                            .font(.system(size: 42, weight: .bold))
                            .foregroundStyle(Palette.text)
                            .lineLimit(1)
                        Text(item.detail)
                            .font(.system(size: 30))
                            .foregroundStyle(Palette.dim)
                            .lineLimit(1)
                            .minimumScaleFactor(0.7)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 26)
                .padding(.vertical, 12)
                .background(Palette.card, in: RoundedRectangle(cornerRadius: 22))
            }
            if items.count > Self.maxRows {
                Text("+ \(items.count - Self.maxRows) more in fltdck")
                    .font(.system(size: 28, weight: .medium))
                    .foregroundStyle(Palette.faint)
                    .padding(.leading, 26)
            }
        }
        .frame(maxHeight: .infinity)
    }
}

private struct ActivityPage: View {
    let activity: Activity
    let ins: Insights

    var body: some View {
        HStack(alignment: .top, spacing: 48) {
            VStack(alignment: .leading, spacing: 22) {
                Heatmap(days: activity.days)
                HStack(alignment: .top, spacing: 20) {
                    Stat(value: "\(activity.week)", label: "this week", trend: trend)
                    Stat(value: "\(activity.month)", label: "last 30 days")
                    Stat(value: "\(activity.activeDays30)/30", label: "active days")
                }
            }
            VStack(alignment: .leading, spacing: 14) {
                Text("MOST ACTIVE · 30 DAYS")
                    .font(.system(size: 22, weight: .semibold)).tracking(2)
                    .foregroundStyle(Palette.faint)
                let top = ins.topRepos.prefix(4)
                let maxN = max(top.map(\.d30).max() ?? 1, 1)
                ForEach(Array(top.enumerated()), id: \.offset) { _, r in
                    VStack(alignment: .leading, spacing: 6) {
                        HStack(alignment: .firstTextBaseline) {
                            Text(r.name).font(.system(size: 32, weight: .semibold)).foregroundStyle(Palette.text).lineLimit(1)
                            Spacer()
                            Text("\(r.d30)").font(.system(size: 32, weight: .bold, design: .rounded))
                                .monospacedDigit().foregroundStyle(Palette.green)
                        }
                        GeometryReader { g in
                            Capsule().fill(Palette.green.opacity(0.85))
                                .frame(width: max(10, g.size.width * CGFloat(r.d30) / CGFloat(maxN)), height: 10)
                        }
                        .frame(height: 10)
                    }
                }
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity)
        }
        .padding(.top, 20)
    }

    private var trend: (String, Color)? {
        let (w, p) = (activity.week, activity.prevWeek)
        guard p > 0 || w > 0 else { return nil }
        if w == p { return ("same as last week", Palette.dim) }
        return w > p ? ("↑ from \(p)", Palette.green) : ("↓ from \(p)", Palette.orange)
    }
}

private struct Stat: View {
    let value: String
    let label: String
    var trend: (String, Color)? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text(value).font(.system(size: 72, weight: .bold, design: .rounded)).monospacedDigit()
                .foregroundStyle(Palette.text)
                .lineLimit(1).minimumScaleFactor(0.5)  // e.g. "28/30" must never wrap mid-number
            Text(label).font(.system(size: 26, weight: .medium)).foregroundStyle(Palette.dim).lineLimit(1)
            if let trend {
                Text(trend.0).font(.system(size: 24, weight: .semibold)).foregroundStyle(trend.1)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// GitHub-style calendar: one column per week, Monday at top.
private struct Heatmap: View {
    let days: [Activity.Day]
    let cell: CGFloat = 34
    let gap: CGFloat = 7

    var body: some View {
        let weeks = columns
        let maxN = max(days.map(\.n).max() ?? 1, 1)
        HStack(alignment: .top, spacing: gap) {
            ForEach(Array(weeks.enumerated()), id: \.offset) { _, week in
                VStack(spacing: gap) {
                    ForEach(0..<7, id: \.self) { i in
                        RoundedRectangle(cornerRadius: 7)
                            .fill(color(week[i], maxN))
                            .frame(width: cell, height: cell)
                    }
                }
            }
        }
    }

    /// Pads the start so the first column begins on a Monday; nil = outside the range.
    private var columns: [[Int?]] {
        var cal = Calendar(identifier: .gregorian)
        cal.firstWeekday = 2
        let fmt = DateFormatter()
        fmt.dateFormat = "yyyy-MM-dd"
        var values: [Int?] = days.map(\.n)
        if let first = days.first.flatMap({ fmt.date(from: $0.date) }) {
            let weekday = (cal.component(.weekday, from: first) + 5) % 7  // Monday = 0
            values = Array(repeating: nil, count: weekday) + values
        }
        while values.count % 7 != 0 { values.append(nil) }
        return stride(from: 0, to: values.count, by: 7).map { Array(values[$0..<$0 + 7]) }
    }

    private func color(_ n: Int?, _ maxN: Int) -> Color {
        guard let n else { return .clear }
        if n == 0 { return Color.white.opacity(0.07) }
        let t = min(1, 0.3 + 0.7 * sqrt(Double(n) / Double(maxN)))
        return Palette.green.opacity(t)
    }
}

private struct ElsewherePage: View {
    let items: [(row: Row, pushed: Date, d7: Int)]

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            ForEach(items.prefix(4), id: \.row.id) { item in
                HStack(spacing: 26) {
                    Image(systemName: "icloud.and.arrow.down")
                        .font(.system(size: 46))
                        .foregroundStyle(Palette.blue)
                        .frame(width: 70)
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.row.name).font(.system(size: 42, weight: .bold)).foregroundStyle(Palette.text).lineLimit(1)
                        Text("pushed \(item.pushed.relative)" + (item.d7 > 0 ? " · \(item.d7) commit\(item.d7 == 1 ? "" : "s") this week" : ""))
                            .font(.system(size: 30)).foregroundStyle(Palette.dim)
                    }
                    Spacer(minLength: 0)
                }
                .padding(.horizontal, 26)
                .padding(.vertical, 12)
                .background(Palette.card, in: RoundedRectangle(cornerRadius: 22))
            }
            if items.count > 4 {
                Text("+ \(items.count - 4) more").font(.system(size: 28, weight: .medium)).foregroundStyle(Palette.faint)
                    .padding(.leading, 26)
            }
        }
        .frame(maxHeight: .infinity)  // few items: centered rather than stuck to the top
    }
}

private struct ClaudePage: View {
    let sessions: [ClaudeSession]
    @Environment(Store.self) private var store

    var body: some View {
        let busy = sessions.filter(\.isBusy).count
        let remote = sessions.filter(\.remoteControl).count
        HStack(alignment: .center, spacing: 44) {
            VStack(alignment: .leading, spacing: 4) {
                Text("\(busy)")
                    .font(.system(size: 170, weight: .bold, design: .rounded))
                    .foregroundStyle(busy > 0 ? Palette.orange : Palette.green)
                    .frame(height: 175)
                Text("working now")
                    .font(.system(size: 40, weight: .semibold)).foregroundStyle(Palette.text)
                Text("\(sessions.count) open · \(remote) with Remote Control")
                    .font(.system(size: 28)).foregroundStyle(Palette.dim)
            }
            .frame(width: 380, alignment: .leading)

            VStack(alignment: .leading, spacing: 12) {
                ForEach(sessions.prefix(4)) { s in
                    HStack(spacing: 20) {
                        Circle().fill(s.isBusy ? Palette.orange : Palette.green).frame(width: 22, height: 22)
                        VStack(alignment: .leading, spacing: 0) {
                            Text(s.title).font(.system(size: 34, weight: .bold)).foregroundStyle(Palette.text)
                                .lineLimit(1).minimumScaleFactor(0.7)
                            Text(detail(s)).font(.system(size: 24)).foregroundStyle(Palette.dim).lineLimit(1)
                        }
                        Spacer(minLength: 0)
                        if s.remoteControl {
                            Image(systemName: "antenna.radiowaves.left.and.right")
                                .font(.system(size: 30, weight: .semibold)).foregroundStyle(Palette.blue)
                        }
                    }
                    .padding(.horizontal, 22).padding(.vertical, 10)
                    .background(Palette.card, in: RoundedRectangle(cornerRadius: 20))
                }
                if sessions.count > 4 {
                    Text("+ \(sessions.count - 4) more").font(.system(size: 24, weight: .medium))
                        .foregroundStyle(Palette.faint).padding(.leading, 22)
                }
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity)
    }

    private func detail(_ s: ClaudeSession) -> String {
        let repo = store.row(forKey: s.repoKey)?.name ?? s.folder
        let state = s.isBusy ? "working" : "idle"
        return [repo, s.since.map { "\(state) for \($0.elapsed)" } ?? state].joined(separator: " · ")
    }
}

private struct GitHubPage: View {
    let activity: GitHubActivity?

    var body: some View {
        let builds = activity?.builds ?? []
        let failing = builds.filter(\.failing)
        let reviews = activity?.reviews ?? []
        HStack(alignment: .center, spacing: 44) {
            VStack(alignment: .leading, spacing: 4) {
                if failing.isEmpty {
                    Image(systemName: "checkmark.seal.fill").font(.system(size: 130)).foregroundStyle(Palette.green)
                    Text("All builds passing").font(.system(size: 40, weight: .semibold)).foregroundStyle(Palette.text)
                } else {
                    Text("\(failing.count)").font(.system(size: 170, weight: .bold, design: .rounded))
                        .foregroundStyle(Palette.red).frame(height: 175)
                    Text(failing.count == 1 ? "build failing" : "builds failing")
                        .font(.system(size: 40, weight: .semibold)).foregroundStyle(Palette.text)
                }
                Text("\(reviews.count) review\(reviews.count == 1 ? "" : "s") waiting · \(activity?.mine.count ?? 0) open PRs")
                    .font(.system(size: 28)).foregroundStyle(Palette.dim)
            }
            .frame(width: 400, alignment: .leading)

            VStack(alignment: .leading, spacing: 12) {
                ForEach(Array((failing + builds.filter { !$0.failing }).prefix(4))) { b in
                    HStack(spacing: 20) {
                        Circle().fill(b.failing ? Palette.red : b.state == "SUCCESS" ? Palette.green
                                      : b.state == "NONE" ? Palette.faint : Palette.orange)
                            .frame(width: 22, height: 22)
                        VStack(alignment: .leading, spacing: 0) {
                            Text(b.repoName).font(.system(size: 34, weight: .bold)).foregroundStyle(Palette.text).lineLimit(1)
                            Text(b.failing ? b.checks.filter(\.failing).compactMap(\.name).prefix(2).joined(separator: ", ")
                                           : (b.commitTitle ?? b.label))
                                .font(.system(size: 24)).foregroundStyle(Palette.dim).lineLimit(1)
                        }
                        Spacer(minLength: 0)
                        Text(b.label).font(.system(size: 26, weight: .semibold))
                            .foregroundStyle(b.failing ? Palette.red : Palette.dim)
                    }
                    .padding(.horizontal, 22).padding(.vertical, 10)
                    .background(Palette.card, in: RoundedRectangle(cornerRadius: 20))
                }
            }
            .frame(maxWidth: .infinity)
        }
        .frame(maxHeight: .infinity)
    }
}
