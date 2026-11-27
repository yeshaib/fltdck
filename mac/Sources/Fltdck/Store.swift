import AppKit
import Foundation
import Observation
import SwiftUI

enum SidebarItem: Hashable {
    case overview
    case all, cloned, notCloned, localOnly, dirty, behind
    case claude
    case usage
    case cleanup
    case pulls
    case docker
    case disk
    case storage
    case machine(String)
    case owner(String)
}

enum Connection: Equatable {
    case connecting
    case connected
    case unreachable(String)
}

@MainActor
@Observable
final class Store {
    var snapshot: Snapshot?
    var job: Job?
    var connection: Connection = .connecting
    var lastError: String?
    /// Last successful round trip to the backend (drives the heartbeat indicator).
    var lastContact: Date?
    var server: ServerInfo?
    /// Live Claude Code sessions; polled more often than the snapshot since busy/idle changes quickly.
    var claude: ClaudeInfo?
    var remoteHosts: [RemoteHost] = []
    /// Whether this Mac can start Remote Control sessions (CLI installed, signed in, accepted once).
    var claudeSetup: ClaudeSetup?
    var github: GitHubActivityResponse?
    var docker: DockerOverview?
    var overview: Overview?
    var overviewError: String?
    /// Containers with an action in flight.
    var dockerBusy: Set<String> = []
    /// Folder for which the "New Remote Control host" sheet is open.
    var hostDraft: HostDraft?
    var backupDraft: BackupDraft?

    // Filters
    var sidebar: SidebarItem? = .overview
    var search = ""
    var hideArchived = false
    var hideForks = false
    var sortOrder: [KeyPathComparator<Row>] = [KeyPathComparator(\Row.sortStatus), KeyPathComparator(\Row.sortName)]

    var selection: Row.ID?
    var cloneTarget: Row?
    /// Clones in progress: row key -> destination folder (drives the "Cloning…" state in the UI).
    var cloning: [String: String] = [:]

    @ObservationIgnored private var pollTask: Task<Void, Never>?
    @ObservationIgnored private var heartbeat: Task<Void, Never>?
    @ObservationIgnored private var claudePoll: Task<Void, Never>?
    /// Last event seq seen; nil until the first poll, which only records the position (no backlog replay).
    @ObservationIgnored private var lastEventSeq: Int?

    var client: APIClient {
        let defaults = UserDefaults.standard
        let urlString = defaults.string(forKey: Prefs.serverURLKey) ?? Prefs.defaultServerURL
        return APIClient(baseURL: URL(string: urlString) ?? URL(string: Prefs.defaultServerURL)!,
                         token: defaults.string(forKey: Prefs.tokenKey))
    }

    var isBusy: Bool { job?.running ?? false }

    // MARK: Derived data

    var rows: [Row] { snapshot?.rows ?? [] }

    var owners: [(name: String, count: Int)] {
        Dictionary(grouping: rows, by: { $0.owner ?? "(none)" })
            .map { ($0.key, $0.value.count) }
            .sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }

    var filteredRows: [Row] {
        let q = search.trimmingCharacters(in: .whitespaces).lowercased()
        return rows.filter { r in
            switch sidebar ?? .all {
            case .all, .overview, .claude, .pulls, .usage, .cleanup, .machine, .docker, .disk, .storage: break
            case .cloned: if r.bucket != .cloned { return false }
            case .notCloned: if r.bucket != .notCloned { return false }
            case .localOnly: if r.bucket != .localOnly { return false }
            case .dirty: if r.maxDirty == 0 { return false }
            case .behind: if r.maxBehind == 0 { return false }
            case .owner(let o): if (r.owner ?? "(none)") != o { return false }
            }
            if hideArchived && r.isArchived { return false }
            if hideForks && r.isFork { return false }
            if !q.isEmpty {
                let hay = ([r.name, r.owner ?? "", r.github?.description ?? "", r.note ?? ""]
                           + r.clones.flatMap { [$0.path, $0.branch ?? ""] }).joined(separator: " ").lowercased()
                if !hay.contains(q) { return false }
            }
            return true
        }
        .sorted(using: sortOrder)
    }

    var selectedRow: Row? { rows.first { $0.id == selection } }

    /// Whether the detail area shows the repo table (and so the repo inspector makes sense).
    var showsRepoList: Bool {
        switch sidebar ?? .all {
        case .all, .cloned, .notCloned, .localOnly, .dirty, .behind, .owner: true
        default: false
        }
    }

    func tilde(_ path: String) -> String {
        guard let home = snapshot?.home ?? Optional(NSHomeDirectory()), path.hasPrefix(home + "/") else { return path }
        return "~" + path.dropFirst(home.count)
    }

    // MARK: Loading

    func start() {
        guard heartbeat == nil else { return }
        heartbeat = Task { [weak self] in
            while !Task.isCancelled {
                await self?.load()
                await self?.loadGitHub()
                await self?.loadOverview()
                try? await Task.sleep(for: .seconds(60))
            }
        }
        claudePoll = Task { [weak self] in
            while !Task.isCancelled {
                await self?.loadClaude()
                await self?.loadHosts()
                await self?.loadDocker()
                await self?.pollEvents()
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    func pollEvents() async {
        guard let resp = try? await client.events(after: lastEventSeq ?? 0) else { return }
        if let last = lastEventSeq, resp.lastSeq < last {
            lastEventSeq = resp.lastSeq  // service restarted; its seq counter reset
            return
        }
        if lastEventSeq != nil {
            resp.events.forEach { Notifier.shared.post($0) }
        }
        lastEventSeq = resp.lastSeq
    }

    func loadGitHub() async {
        if let r = try? await client.githubActivity() { github = r }
    }

    func loadHosts() async {
        if let r = try? await client.remoteHosts() { remoteHosts = r.hosts }
        if let s = try? await client.claudeSetup() { claudeSetup = s }   // cached for a minute by the service
    }

    /// Installed and signed in. (Accepting Remote Control once is a reminder, not a gate: Claude may already have it.)
    var remoteReady: Bool {
        claudeSetup.map { $0.installed && $0.eligible == true } ?? false
    }

    func host(forPath path: String) -> RemoteHost? {
        let real = (path as NSString).resolvingSymlinksInPath
        return remoteHosts.first { $0.path == real || $0.path == path }
    }

    func loadClaude() async {
        if let info = try? await client.claude() { claude = info }
    }

    var liveClaude: [ClaudeSession] { claude?.sessions ?? [] }

    func claudeSessions(for row: Row) -> [ClaudeSession] {
        liveClaude.filter { $0.repoKey == row.key }
    }

    func claudeRepo(for row: Row) -> ClaudeRepo? {
        claude?.byRepo.first { $0.key == row.key }
    }

    func row(forKey key: String?) -> Row? {
        key.flatMap { k in rows.first { $0.key == k } }
    }

    func load() async {
        do {
            let resp = try await client.snapshot()
            apply(snapshot: resp.snapshot)
            job = resp.job
            server = resp.server
            lastContact = .now
            connection = .connected
            if resp.job.running { pollUntilDone() }
        } catch let e as URLError where [.networkConnectionLost, .badServerResponse, .cannotParseResponse].contains(e.code) {
            connection = .unreachable("Something answered on \(client.baseURL.port.map(String.init) ?? "the port"), but it isn't fltdck. "
                                      + "Another program may be using the port; run `fltdck doctor`.")
        } catch {
            connection = .unreachable(error.localizedDescription)
        }
    }

    private func apply(snapshot new: Snapshot?) {
        snapshot = new
        if let sel = selection, !rows.contains(where: { $0.id == sel }) { selection = nil }
    }

    func refresh() { Task { await startJob { try await $0.refresh() } } }
    /// Fetching touches every clone and the network, so it says what it does and asks first.
    func fetchAll() {
        let n = snapshot?.summary.localTotal ?? 0
        let a = NSAlert()
        a.messageText = "Fetch all remotes?"
        a.informativeText = """
            This runs “git fetch --all --prune” in \(n > 0 ? "each of your \(n) local clones" : "every local clone"). \
            It downloads new commits, branches and tags from GitHub (and any other remotes), so the ahead/behind \
            counts are up to date.

            It doesn't change your files, your checked-out branches or anything you're working on: nothing is merged \
            or pulled. Branches deleted on GitHub are dropped from the remote-branch list (--prune).

            It uses the network and can take a minute or two.
            """
        a.addButton(withTitle: "Fetch")
        a.addButton(withTitle: "Cancel")
        NSApp.activate()
        guard a.runModal() == .alertFirstButtonReturn else { return }
        Task { await startJob { try await $0.fetchAll() } }
    }

    private func startJob(_ call: (APIClient) async throws -> JobResponse) async {
        do {
            let r = try await call(client)
            job = r.job
            pollUntilDone()
        } catch {
            lastError = error.localizedDescription
        }
    }

    private func pollUntilDone() {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard let self else { return }
                do {
                    let s = try await self.client.status()
                    self.job = s.job
                    self.lastContact = .now
                    if !s.job.running {
                        await self.load()
                        if let err = s.job.error { self.lastError = "\(s.job.kind ?? "Job") failed: \(err)" }
                        return
                    }
                } catch {
                    self.connection = .unreachable(error.localizedDescription)
                    return
                }
            }
        }
    }

    // MARK: Clone

    func defaultCloneDest(for row: Row) -> String {
        let root = tilde(snapshot?.cloneRoot ?? "~/Development").trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        let prefix = root.hasPrefix("~") ? root : "/" + root
        return "\(prefix)/\(row.name)"
    }

    /// Start a clone in the background; the row shows progress, and a notification or alert reports the result.
    func startClone(_ row: Row, to dest: String) {
        guard cloning[row.key] == nil else { return }
        cloning[row.key] = dest
        Task {
            let err = await clone(row, to: dest)
            cloning[row.key] = nil
            if let err {
                lastError = "Couldn't clone \(row.name): \(err)"
            } else {
                selection = row.id
                Notifier.shared.notify(title: "Cloned \(row.name)", body: tilde(dest))
            }
        }
    }

    /// Returns nil on success, or an error message.
    func clone(_ row: Row, to dest: String) async -> String? {
        guard let nwo = row.github?.nameWithOwner else { return "Not a GitHub repo" }
        do {
            let r = try await client.clone(nameWithOwner: nwo, dest: dest)
            if var snap = snapshot, let new = r.row, let i = snap.rows.firstIndex(where: { $0.key == new.key }) {
                snap.rows[i] = new
                snap.summary = r.summary
                snapshot = snap
            }
            return nil
        } catch {
            return error.localizedDescription
        }
    }

    func count(_ item: SidebarItem) -> Int? {
        guard let s = snapshot?.summary else { return nil }
        switch item {
        case .all: return rows.count
        case .cloned: return s.cloned
        case .notCloned: return s.notCloned
        case .localOnly: return s.localOnly
        case .dirty: return rows.filter { $0.maxDirty > 0 }.count
        case .behind: return rows.filter { $0.maxBehind > 0 }.count
        case .owner(let o): return rows.filter { ($0.owner ?? "(none)") == o }.count
        case .claude: return claude?.available == true ? liveClaude.count : nil
        case .pulls: return github.map { _ in reviewsWaiting + failingBuilds.count }
        case .usage, .cleanup: return nil
        case .overview: return overview?.attention.count
        case .disk, .storage: return nil
        case .docker: return docker?.available == true ? docker!.summary.running : nil
        case .machine(let n): return snapshot?.machines?.first { $0.name == n }?.repos
        }
    }
}

enum Prefs {
    static let serverURLKey = "serverURL"
    static let tokenKey = "token"
    static let defaultServerURL = "http://127.0.0.1:3583"
}
