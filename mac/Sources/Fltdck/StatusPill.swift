import SwiftUI

/// Version/build of this app, read from its Info.plist.
enum AppInfo {
    static var version: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"
    }

    /// Git commit the app was built from (e.g. "d4a0feb" or "d4a0feb.dirty"); nil for builds outside a checkout.
    static var commit: String? {
        (Bundle.main.object(forInfoDictionaryKey: "FltdckCommit") as? String).flatMap { $0.isEmpty ? nil : $0 }
    }

    /// Plain version number, e.g. "0.1.14" (major.minor + commit count), matching what the service reports.
    static var label: String { version }

    /// CFBundleVersion is the build timestamp (yyyyMMddHHmm).
    static var buildDate: Date? {
        guard let b = Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String else { return nil }
        let f = DateFormatter()
        f.dateFormat = "yyyyMMddHHmm"
        f.locale = Locale(identifier: "en_US_POSIX")
        return f.date(from: b)
    }

    static var buildLabel: String {
        guard let d = buildDate else { return "dev build" }
        return "build " + d.formatted(.dateTime.month(.abbreviated).day().hour().minute())
    }
}

/// Health of the data feed, for the heartbeat dot.
enum FeedHealth {
    case live, busy, stale, offline

    static let staleAfter: TimeInterval = 30 * 60

    var color: Color {
        switch self {
        case .live: Palette.green
        case .busy: Palette.blue
        case .stale: Palette.orange
        case .offline: Palette.red
        }
    }
}

extension Store {
    var feedHealth: FeedHealth {
        if case .unreachable = connection { return .offline }
        if isBusy { return .busy }
        if let d = snapshot.flatMap({ ISODate.parse($0.generatedAt) }), Date.now.timeIntervalSince(d) > FeedHealth.staleAfter {
            return .stale
        }
        return .live
    }

    /// The service's build when it differs from this app's (e.g. the app was rebuilt but the service wasn't).
    var versionMismatch: String? {
        guard let s = server, AppInfo.version != "dev" else { return nil }
        let base = { (c: String?) in c?.replacingOccurrences(of: ".dirty", with: "") }
        if s.version != AppInfo.version { return s.version }
        if let c = base(s.commit), let mine = base(AppInfo.commit), c != mine { return s.version }
        return nil
    }

    /// "2 commits behind" / "v0.2.0 available" when GitHub has something newer than the running service.
    var updateNote: String? {
        guard let u = server?.update, u.status == "behind" else { return nil }
        if let n = u.behind, n > 0 { return "\(n) commit\(n == 1 ? "" : "s") behind" }
        return u.latestRelease.map { "v\($0) available" }
    }
}

/// Floating "is this alive and which build is it" indicator.
struct StatusPill: View {
    enum Style { case ambient, compact }

    @Environment(Store.self) private var store
    var style: Style = .ambient

    private var font: CGFloat { style == .ambient ? 22 : 11 }
    // Ambient is always dark; the compact pill sits in the system-themed sidebar.
    private var dim: Color { style == .ambient ? Palette.dim : .secondary }
    private var faint: Color { style == .ambient ? Palette.faint : .secondary }
    private func tint(_ h: FeedHealth) -> Color {
        guard style == .compact else { return h.color }
        switch h {
        case .live: return .green
        case .busy: return .blue
        case .stale: return .orange
        case .offline: return .red
        }
    }

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { ctx in
            let health = store.feedHealth
            let layout = style == .ambient ? AnyLayout(HStackLayout(spacing: 14)) : AnyLayout(VStackLayout(alignment: .leading, spacing: 3))
            layout {
                HStack(spacing: style == .ambient ? 10 : 6) {
                    HeartbeatDot(color: tint(health), beat: store.lastContact, size: style == .ambient ? 14 : 8)
                    Text(statusText(health, now: ctx.date))
                        .foregroundStyle(health == .live ? dim : tint(health))
                }
                HStack(spacing: 6) {
                    if style == .ambient { Text("·").foregroundStyle(faint) }
                    Text("v\(AppInfo.label)")
                        .foregroundStyle(faint)
                        .help(updateHelp)
                    if let note = store.updateNote {
                        Text(note).foregroundStyle(tint(.stale)).help(updateHelp)
                    } else if store.server?.update?.status == "latest" {
                        Text("latest").foregroundStyle(faint).help(updateHelp)
                    }
                    if let v = store.versionMismatch {
                        Text("server v\(v)").foregroundStyle(tint(.stale))
                            .help("The background service runs a different version. Update it: fltdck → Update fltdck…")
                    }
                }
            }
            .font(.system(size: font, weight: .medium))
            .monospacedDigit()
            .lineLimit(1)
        }
        .padding(.horizontal, style == .ambient ? 18 : 0)
        .padding(.vertical, style == .ambient ? 9 : 0)
        .background {
            if style == .ambient { Capsule().fill(Color.white.opacity(0.06)) }
        }
    }

    private var updateHelp: String {
        var lines = ["App: fltdck \(AppInfo.label) (\(AppInfo.buildLabel)\(AppInfo.commit.map { ", commit \($0)" } ?? ""))"]
        if let s = store.server { lines.append("Service: fltdck \(s.version)" + (s.commit.map { " (commit \($0))" } ?? "")) }
        switch store.server?.update?.status {
        case "behind": lines.append("GitHub has a newer build. Update: fltdck → Update fltdck…")
        case "latest": lines.append("Up to date with GitHub.")
        case "unpushed": lines.append("This commit isn't on GitHub yet.")
        default: break
        }
        if let c = store.server?.update?.checkedAt.flatMap(ISODate.parse) { lines.append("Checked \(c.relative)") }
        return lines.joined(separator: "\n")
    }

    private func statusText(_ h: FeedHealth, now: Date) -> String {
        let checked = store.lastContact.map { ago($0, now) } ?? "never"
        let data = store.snapshot.flatMap { ISODate.parse($0.generatedAt) }.map { ago($0, now) } ?? "—"
        switch h {
        case .offline: return "Offline · last contact \(checked)"
        case .busy: return store.job?.kind == "fetch" ? "Fetching remotes…" : "Scanning…"
        case .stale: return "Data from \(data) · checked \(checked)"
        case .live: return style == .ambient ? "Live · checked \(checked) · data \(data)" : "Live · checked \(checked)"
        }
    }

    /// Second-level precision for the first minute so the counter visibly ticks.
    private func ago(_ d: Date, _ now: Date) -> String {
        let s = max(0, Int(now.timeIntervalSince(d)))
        if s < 60 { return "\(s)s ago" }
        if s < 3600 { return "\(s / 60)m ago" }
        return d.relative
    }
}

/// A dot that emits an expanding ring every time `beat` changes.
struct HeartbeatDot: View {
    let color: Color
    let beat: Date?
    let size: CGFloat
    @State private var ring = false

    var body: some View {
        ZStack {
            Circle().stroke(color, lineWidth: size / 5)
                .scaleEffect(ring ? 2.4 : 1)
                .opacity(ring ? 0 : 0.9)
            Circle().fill(color)
        }
        .frame(width: size, height: size)
        .onChange(of: beat) {
            ring = false
            withAnimation(.easeOut(duration: 1.2)) { ring = true }
        }
    }
}
