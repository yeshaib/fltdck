import SwiftUI

/// Version/build of this app, read from its Info.plist.
enum AppInfo {
    static var version: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "dev"
    }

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

    var versionMismatch: String? {
        guard let v = server?.version, AppInfo.version != "dev", v != AppInfo.version else { return nil }
        return v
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
                    Text("v\(AppInfo.version) · \(AppInfo.buildLabel)")
                        .foregroundStyle(faint)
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
