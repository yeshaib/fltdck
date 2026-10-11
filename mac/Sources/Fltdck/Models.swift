import Foundation

// Mirrors the JSON from the Python backend (/api/snapshot). Decoded with .convertFromSnakeCase.

struct SnapshotResponse: Decodable {
    let snapshot: Snapshot?
    let job: Job
    let server: ServerInfo?
}

struct StatusResponse: Decodable {
    let job: Job
    let generatedAt: String?
    let server: ServerInfo?
}

struct ServerInfo: Decodable, Equatable {
    struct Update: Decodable, Equatable {
        let status: String          // latest | behind | unpushed | unknown
        let behind: Int?
        let latestRelease: String?
        let checkedAt: String?
    }
    let version: String
    let startedAt: String
    let commit: String?
    let dirty: Bool?
    let label: String?
    let update: Update?
}

struct JobResponse: Decodable {
    let started: Bool
    let job: Job
}

struct CloneResponse: Decodable {
    let path: String
    let row: Row?
    let summary: Summary
}

struct Job: Decodable, Equatable {
    let kind: String?
    let running: Bool
    let startedAt: String?
    let finishedAt: String?
    let error: String?
}

struct Snapshot: Decodable {
    let generatedAt: String
    let fetchedAt: String?
    var summary: Summary
    var rows: [Row]
    let githubMeta: GitHubMeta?
    let githubError: GitHubErrorInfo?
    let scanRoots: [ScanRoot]?
    let cloneRoot: String?
    let home: String?
    let activity: Activity?
    /// This machine's name, and other machines reporting here (multi-machine setups only).
    let machine: String?
    let machines: [MachineInfo]?
}

struct MachineInfo: Decodable, Identifiable {
    let name: String
    let lastSeen: String?
    let stale: Bool
    let platform: String?
    let version: String?
    let repos: Int
    let dirty: Int
    let unpushed: Int
    var id: String { name }
    var platformLabel: String {
        switch platform {
        case "win32": "Windows"
        case "darwin": "macOS"
        case let p?: p
        default: ""
        }
    }
}

/// A clone of this repo on another machine (view only).
struct RemoteClone: Decodable, Identifiable {
    let machine: String
    let path: String
    let branch: String?
    let detached: Bool?
    let dirty: Int?
    let ahead: Int?
    let behind: Int?
    let lastCommitDate: String?
    let stale: Bool
    let seenAt: String?
    var id: String { machine + path }
}

struct Activity: Decodable {
    struct Day: Decodable { let date: String; let n: Int }
    struct RepoActivity: Decodable { let key: String; let d7: Int; let d30: Int; let lastDay: String }

    let days: [Day]
    let repos: [RepoActivity]
    let today: Int
    let week: Int
    let prevWeek: Int
    let month: Int
    let activeDays30: Int
    let streak: Int
    let error: String?
}

struct Summary: Decodable, Equatable {
    let githubTotal: Int
    let cloned: Int
    let notCloned: Int
    let localOnly: Int
    let localTotal: Int
    let dirty: Int
    let behind: Int
    let ahead: Int
}

struct GitHubMeta: Decodable {
    let login: String?
    let orgs: [String]?
    let warnings: [String]?
}

struct GitHubErrorInfo: Decodable {
    let kind: String
    let message: String
}

struct ScanRoot: Decodable {
    let path: String
    let exists: Bool
    let status: String?   // ok | missing | blocked (waiting for a macOS permission prompt)
}

enum Bucket: String, Decodable {
    case cloned, notCloned = "not_cloned", localOnly = "local_only"

    var label: String {
        switch self {
        case .cloned: "Cloned"
        case .notCloned: "Not cloned"
        case .localOnly: "Local only"
        }
    }
}

struct Row: Decodable, Identifiable, Hashable {
    let key: String
    let bucket: Bucket
    let name: String
    let owner: String?
    let github: GitHubRepo?
    let clones: [Clone]
    let note: String?
    let elsewhere: [RemoteClone]?

    var id: String { key }
    static func == (a: Row, b: Row) -> Bool { a.key == b.key }
    func hash(into h: inout Hasher) { h.combine(key) }

    // Derived values used for sorting and badges.
    var maxDirty: Int { clones.map(\.dirty).max() ?? 0 }
    var maxBehind: Int { clones.compactMap(\.behind).max() ?? 0 }
    var maxAhead: Int { clones.compactMap(\.ahead).max() ?? 0 }
    var lastCommit: Date { clones.compactMap { ISODate.parse($0.lastCommitDate) }.max() ?? .distantPast }
    var lastPushed: Date { ISODate.parse(github?.pushedAt) ?? .distantPast }

    var sortName: String { name.lowercased() }
    var sortOwner: String { (owner ?? "~").lowercased() }
    var sortVisibility: Int { github == nil ? 2 : (github!.isPrivate ? 1 : 0) }
    var sortStatus: Int { [.cloned: 0, .localOnly: 1, .notCloned: 2][bucket]! }
    var sortPath: String { clones.first?.path.lowercased() ?? "~" }
    var sortBranch: String { clones.first?.branch?.lowercased() ?? "~" }
    var sortAheadBehind: Int { maxBehind * 1000 + maxAhead }

    var isArchived: Bool { github?.isArchived ?? false }
    var isFork: Bool { github?.isFork ?? false }
    var displayName: String { owner.map { "\($0)/\(name)" } ?? name }
}

struct GitHubRepo: Decodable {
    let nameWithOwner: String
    let url: String
    let sshUrl: String?
    let description: String?
    let isPrivate: Bool
    let isArchived: Bool
    let isFork: Bool
    let updatedAt: String?
    let pushedAt: String?
    let defaultBranch: String?
}

struct Clone: Decodable, Identifiable {
    let path: String
    let name: String
    let worktree: Bool?
    let error: String?
    let branch: String?
    let detached: Bool
    let head: String?
    let upstream: String?
    let ahead: Int?
    let behind: Int?
    let upstreamGone: Bool?
    let modified: Int
    let untracked: Int
    let conflicts: Int
    let dirty: Int
    let remotes: [String: String]
    let originUrl: String?
    let lastCommitDate: String?
    let lastCommitMsg: String?
    let fetchError: String?

    var id: String { path }
    var branchLabel: String { detached ? "detached @ \(head ?? "?")" : (branch ?? "—") }
}

enum ISODate {
    private static let plain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime]
        return f
    }()
    private static let fractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        return f
    }()

    static func parse(_ s: String?) -> Date? {
        guard let s, !s.isEmpty else { return nil }
        return plain.date(from: s) ?? fractional.date(from: s)
    }
}

// MARK: - Claude Code sessions (/api/claude)

struct ClaudeInfo: Decodable {
    let available: Bool
    let disabled: Bool?
    let sessions: [ClaudeSession]
    let history: [ClaudeHistory]
    let byRepo: [ClaudeRepo]
    let readAt: String?
}

struct ClaudeSession: Decodable, Identifiable {
    let pid: Int
    let sessionId: String?
    let name: String?
    let cwd: String?
    let status: String
    let kind: String?
    let entrypoint: String?
    let version: String?
    let startedAt: String?
    let statusSince: String?
    let remoteControl: Bool
    let remoteUrl: String?
    let repoKey: String?

    var id: Int { pid }
    var isBusy: Bool { status == "busy" }
    var title: String { name ?? cwd.map { ($0 as NSString).lastPathComponent } ?? "Session \(pid)" }
    var folder: String { cwd.map { ($0 as NSString).lastPathComponent } ?? "—" }
    var started: Date? { ISODate.parse(startedAt) }
    var since: Date? { ISODate.parse(statusSince) }
}

struct ClaudeHistory: Decodable, Identifiable {
    let sessionId: String
    let cwd: String
    let branch: String?
    let startedAt: String?
    let lastActive: String
    let repoKey: String?
    let live: Bool

    var id: String { sessionId }
    var folder: String { (cwd as NSString).lastPathComponent }
}

struct ClaudeRepo: Decodable {
    let key: String
    let recentSessions: Int
    let lastActive: String?
    let live: Int
    let busy: Int
    let remote: Int
}
