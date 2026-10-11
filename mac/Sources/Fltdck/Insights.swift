import SwiftUI

/// Derived, glanceable facts for the ambient display.
struct AttentionItem: Identifiable {
    enum Severity: Int, Comparable {
        case critical = 0, high, medium, low
        static func < (a: Self, b: Self) -> Bool { a.rawValue < b.rawValue }
        var color: Color {
            switch self {
            case .critical: .red
            case .high: .purple
            case .medium: .orange
            case .low: .yellow
            }
        }
    }

    let rowKey: String
    let id: String
    let severity: Severity
    let icon: String
    let repo: String
    let detail: String
}

/// All attention items for one repo, collapsed into a single line.
struct RepoAttention: Identifiable {
    let rowKey: String
    let id: String
    let repo: String
    let severity: AttentionItem.Severity
    let icon: String
    let detail: String
}

struct Insights {
    let attention: [AttentionItem]
    let attentionByRepo: [RepoAttention]
    let activeElsewhere: [(row: Row, pushed: Date, d7: Int)]
    let staleClones: [Row]
    let topRepos: [(name: String, d30: Int, d7: Int)]

    init(snapshot s: Snapshot) {
        let act = Dictionary((s.activity?.repos ?? []).map { ($0.key, $0) }, uniquingKeysWith: { a, _ in a })
        let notClonedByName = Dictionary(s.rows.filter { $0.bucket == .notCloned }.map { ($0.name.lowercased(), $0) },
                                         uniquingKeysWith: { a, _ in a })
        var items: [AttentionItem] = []

        for r in s.rows {
            for c in r.clones {
                let id = c.path
                let name = r.clones.count > 1 ? "\(r.name) (\(c.name))" : r.name
                if r.bucket == .localOnly && c.remotes.isEmpty {
                    var detail = c.lastCommitDate == nil ? "No commits and no remote" : "Not backed up (no remote)"
                    if let gh = notClonedByName[r.name.lowercased()] {
                        detail = "No remote, but \(gh.github!.nameWithOwner) exists"
                    }
                    items.append(.init(rowKey: r.key, id: id + "#remote", severity: .critical, icon: "externaldrive.badge.xmark",
                                       repo: name, detail: detail))
                }
                if c.conflicts > 0 {
                    items.append(.init(rowKey: r.key, id: id + "#conflict", severity: .critical, icon: "exclamationmark.triangle.fill",
                                       repo: name, detail: "\(c.conflicts) merge conflict\(c.conflicts == 1 ? "" : "s")"))
                }
                if let a = c.ahead, a > 0 {
                    items.append(.init(rowKey: r.key, id: id + "#ahead", severity: .high, icon: "arrow.up.circle.fill",
                                       repo: name, detail: "\(a) unpushed commit\(a == 1 ? "" : "s")"))
                }
                if c.dirty > 0 {
                    let age = ISODate.parse(c.lastCommitDate).map { " · last commit \($0.relative)" } ?? ""
                    items.append(.init(rowKey: r.key, id: id + "#dirty", severity: .medium, icon: "pencil.circle.fill",
                                       repo: name, detail: "\(c.dirty) uncommitted file\(c.dirty == 1 ? "" : "s")\(age)"))
                }
                if let b = c.behind, b > 0 {
                    items.append(.init(rowKey: r.key, id: id + "#behind", severity: .medium, icon: "arrow.down.circle.fill",
                                       repo: name, detail: "\(b) commit\(b == 1 ? "" : "s") behind \(c.upstream ?? "upstream")"))
                }
                if c.upstreamGone == true {
                    items.append(.init(rowKey: r.key, id: id + "#gone", severity: .low, icon: "link.badge.plus",
                                       repo: name, detail: "Upstream branch was deleted"))
                } else if c.detached {
                    items.append(.init(rowKey: r.key, id: id + "#detached", severity: .low, icon: "point.topleft.down.to.point.bottomright.curvepath",
                                       repo: name, detail: "Detached HEAD at \(c.head ?? "?")"))
                } else if r.bucket == .cloned && c.upstream == nil && c.branch != nil {
                    items.append(.init(rowKey: r.key, id: id + "#noupstream", severity: .low, icon: "link",
                                       repo: name, detail: "Branch \(c.branch!) isn't tracking a remote"))
                }
            }
        }
        attention = items.sorted { ($0.severity, $0.repo.lowercased()) < ($1.severity, $1.repo.lowercased()) }
        // attention is severity-sorted, so each repo's first item is its worst.
        var order: [String] = []
        var grouped: [String: [AttentionItem]] = [:]
        for item in attention {
            if grouped[item.repo] == nil { order.append(item.repo) }
            grouped[item.repo, default: []].append(item)
        }
        attentionByRepo = order.map { repo in
            let g = grouped[repo]!
            return RepoAttention(rowKey: g[0].rowKey, id: repo, repo: repo, severity: g[0].severity, icon: g[0].icon,
                                 detail: g.map(\.detail).joined(separator: " · "))
        }

        let twoWeeksAgo = Date.now.addingTimeInterval(-14 * 86400)
        activeElsewhere = s.rows
            .filter { $0.bucket == .notCloned && $0.lastPushed > twoWeeksAgo }
            .map { ($0, $0.lastPushed, act[$0.key]?.d7 ?? 0) }
            .sorted { $0.pushed > $1.pushed }

        let staleCutoff = Date.now.addingTimeInterval(-120 * 86400)
        staleClones = s.rows.filter { r in
            r.bucket == .cloned && r.maxDirty == 0 && r.maxAhead == 0 && r.lastCommit < staleCutoff
        }

        let names = Dictionary(s.rows.map { ($0.key, $0.name) }, uniquingKeysWith: { a, _ in a })
        topRepos = (s.activity?.repos ?? []).prefix(5).map { (names[$0.key] ?? $0.key, $0.d30, $0.d7) }
    }
}
