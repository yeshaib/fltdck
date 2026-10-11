import Charts
import SwiftUI

// MARK: - Models

struct ClaudeUsage: Decodable {
    struct Day: Decodable, Identifiable { let date: String; let tokens: Int; let output: Int; let cacheRead: Int; var id: String { date } }
    struct RepoUse: Decodable, Identifiable { let key: String; let label: String; let week: Int; let month: Int; let sessions: Int; var id: String { key } }
    struct SessionUse: Decodable, Identifiable {
        let session: String; let name: String?; let repo: String; let last: String?; let messages: Int
        let tokensMonth: Int; let tokensWeek: Int
        var id: String { session }
    }
    struct ModelUse: Decodable, Identifiable { let model: String; let output: Int; var id: String { model } }
    let updatedAt: String?
    let today: Int
    let week: Int
    let month: Int
    let daily: [Day]
    let repos: [RepoUse]
    let sessions: [SessionUse]
    let models: [ModelUse]
    let note: String
}

struct CleanupRepo: Decodable, Identifiable {
    struct Worktree: Decodable, Identifiable {
        let path: String; let branch: String?; let exists: Bool; let prunable: Bool; let locked: Bool
        let inUse: Bool; let dirty: Int; let lastCommit: String?; let size: Int; let reasons: [String]; let removable: Bool
        var id: String { path }
    }
    struct Branch: Decodable, Identifiable {
        let name: String; let merged: Bool; let upstreamGone: Bool; let lastCommit: String?; let deletable: Bool
        var id: String { name }
    }
    let repo: String
    let defaultBranch: String?
    let worktrees: [Worktree]
    let branches: [Branch]
    let prunable: Int
    var id: String { repo }
}

extension APIClient {
    private func fetch<T: Decodable>(_ path: String, method: String = "GET", json: [String: String]? = nil) async throws -> T {
        var req = URLRequest(url: URL(string: path, relativeTo: baseURL)!, timeoutInterval: 60)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        if let json {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: json)
        }
        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw APIError(message: detail ?? "HTTP \(code)")
        }
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(T.self, from: data)
    }
    func claudeUsage(refresh: Bool = false) async throws -> ClaudeUsage { try await fetch("api/claude/usage" + (refresh ? "?refresh=true" : "")) }
    func cleanupScan() async throws -> [CleanupRepo] {
        struct R: Decodable { let repos: [CleanupRepo] }
        return try await (fetch("api/cleanup") as R).repos
    }
    func cleanupAction(_ action: String, repo: String, path: String? = nil, branch: String? = nil) async throws {
        var body = ["repo": repo]
        body["path"] = path
        body["branch"] = branch
        let _: [String: AnyDecodable] = try await fetch("api/cleanup/\(action)", method: "POST", json: body)
    }
}

enum Tokens {
    static func short(_ n: Int) -> String {
        switch n {
        case 1_000_000_000...: String(format: "%.1fB", Double(n) / 1e9)
        case 1_000_000...: String(format: "%.1fM", Double(n) / 1e6)
        case 1_000...: String(format: "%.0fK", Double(n) / 1e3)
        default: "\(n)"
        }
    }
}

// MARK: - Usage

struct UsageView: View {
    @Environment(Store.self) private var store
    @State private var usage: ClaudeUsage?
    @State private var error: String?

    var body: some View {
        Group {
            if let u = usage {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        HStack(spacing: 12) {
                            stat("Today", u.today)
                            stat("Last 7 days", u.week)
                            stat("Last 30 days", u.month)
                        }
                        GroupBox("Tokens per day (30 days)") {
                            Chart(u.daily) { d in
                                BarMark(x: .value("Day", ISODate.day(d.date) ?? .now, unit: .day),
                                        y: .value("Tokens", d.tokens))
                                    .foregroundStyle(.purple.gradient)
                            }
                            .chartYAxis { AxisMarks { v in AxisGridLine(); AxisValueLabel { Text(Tokens.short(v.as(Int.self) ?? 0)) } } }
                            .frame(height: 180)
                        }
                        HStack(alignment: .top, spacing: 12) {
                            GroupBox("By repo (30 days)") {
                                VStack(alignment: .leading, spacing: 6) {
                                    let maxN = max(u.repos.first?.month ?? 1, 1)
                                    ForEach(u.repos.prefix(8)) { r in
                                        VStack(alignment: .leading, spacing: 2) {
                                            HStack {
                                                Text(r.label).fontWeight(.medium)
                                                Spacer()
                                                Text(Tokens.short(r.month)).monospacedDigit()
                                                Text("· \(r.sessions) session\(r.sessions == 1 ? "" : "s")").font(.caption).foregroundStyle(.secondary)
                                            }
                                            GeometryReader { g in
                                                Capsule().fill(.purple.opacity(0.7))
                                                    .frame(width: max(4, g.size.width * CGFloat(r.month) / CGFloat(maxN)), height: 6)
                                            }.frame(height: 6)
                                        }
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            GroupBox("By model (output tokens)") {
                                VStack(alignment: .leading, spacing: 6) {
                                    ForEach(u.models.prefix(6)) { m in
                                        HStack { Text(m.model).font(.caption.monospaced()); Spacer(); Text(Tokens.short(m.output)).monospacedDigit() }
                                    }
                                }
                                .frame(width: 240, alignment: .leading)
                            }
                        }
                        GroupBox("Recent sessions") {
                            VStack(alignment: .leading, spacing: 6) {
                                ForEach(u.sessions.prefix(15)) { s in
                                    HStack {
                                        Text(s.name ?? s.repo).fontWeight(s.name == nil ? .regular : .medium).lineLimit(1)
                                        if s.name != nil { Text(s.repo).font(.caption).foregroundStyle(.secondary) }
                                        Spacer()
                                        Text("7d \(Tokens.short(s.tokensWeek))").font(.caption).foregroundStyle(.secondary).monospacedDigit()
                                        Text(Tokens.short(s.tokensMonth)).monospacedDigit().frame(width: 60, alignment: .trailing)
                                        Text(ISODate.parse(s.last)?.relative ?? "").font(.caption).foregroundStyle(.secondary)
                                            .frame(width: 70, alignment: .trailing)
                                    }
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                        }
                        Text(u.note + " Read from ~/.claude/projects (token counts only, never message text). Updated \(ISODate.parse(u.updatedAt)?.relative ?? "?").")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    .padding(16)
                }
            } else if let error {
                ContentUnavailableView("Usage Unavailable", systemImage: "chart.bar", description: Text(error))
            } else {
                ProgressView("Reading Claude history…")
            }
        }
        .task {
            do { usage = try await store.client.claudeUsage(refresh: true) } catch { self.error = error.localizedDescription }
        }
    }

    private func stat(_ label: String, _ n: Int) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(Tokens.short(n)).font(.system(size: 28, weight: .bold, design: .rounded)).monospacedDigit()
            Text(label + " · tokens").font(.caption).foregroundStyle(.secondary)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 10))
    }
}

extension ISODate {
    static func day(_ s: String) -> Date? {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd"
        return f.date(from: s)
    }
}

// MARK: - Cleanup

struct CleanupView: View {
    @Environment(Store.self) private var store
    @State private var repos: [CleanupRepo]?
    @State private var error: String?
    @State private var busy: String?

    var body: some View {
        Group {
            if let repos {
                if repos.isEmpty {
                    ContentUnavailableView("Nothing to Clean Up", systemImage: "sparkles",
                                           description: Text("No leftover worktrees or merged branches in your clones."))
                } else {
                    List {
                        ForEach(repos) { r in
                            Section(store.tilde(r.repo)) {
                                ForEach(r.worktrees) { w in worktreeRow(r, w) }
                                if r.prunable > 0 {
                                    HStack {
                                        Label("\(r.prunable) worktree record(s) whose folder is gone", systemImage: "trash.slash")
                                        Spacer()
                                        Button("Prune") { run("prune", repo: r.repo, confirm: "Remove git's records of deleted worktree folders?") }
                                    }
                                }
                                ForEach(r.branches) { b in branchRow(r, b) }
                            }
                        }
                        if let error { Label(error, systemImage: "xmark.octagon").foregroundStyle(.red).textSelection(.enabled) }
                        Text("Only safe git commands are used: worktree remove refuses changed worktrees, branch -d refuses unmerged branches. Worktrees used by a live Claude session or Remote Control host can't be removed.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    .listStyle(.inset)
                }
            } else {
                ProgressView("Scanning worktrees and branches…")
            }
        }
        .task { await load() }
    }

    private func worktreeRow(_ r: CleanupRepo, _ w: CleanupRepo.Worktree) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "folder.badge.gearshape").foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 1) {
                Text(store.tilde(w.path)).font(.callout.monospaced()).lineLimit(1).truncationMode(.middle)
                Text(([w.branch.map { "branch \($0)" }] + w.reasons.map(Optional.some)
                      + [w.dirty > 0 ? "\(w.dirty) uncommitted" : nil, w.inUse ? "in use" : nil,
                         w.size > 0 ? Tokens.short(w.size) + "B" : nil]).compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(w.inUse || w.dirty > 0 ? .orange : .secondary)
            }
            Spacer()
            if busy == w.path { ProgressView().controlSize(.small) }
            Button("Remove") {
                run("remove-worktree", repo: r.repo, path: w.path,
                    confirm: "Remove the worktree at \(store.tilde(w.path))? Its folder is deleted; the branch \(w.branch ?? "") is kept.")
            }
            .disabled(!w.removable)
            .help(w.removable ? "git worktree remove" : w.inUse ? "In use by a Claude session or host" : w.dirty > 0 ? "Has uncommitted changes" : "Not stale")
        }
    }

    private func branchRow(_ r: CleanupRepo, _ b: CleanupRepo.Branch) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "arrow.triangle.branch").foregroundStyle(.secondary)
            VStack(alignment: .leading, spacing: 1) {
                Text(b.name).font(.callout.monospaced())
                Text([b.merged ? "merged into \(r.defaultBranch ?? "default")" : nil,
                      b.upstreamGone ? "remote branch deleted" : nil,
                      ISODate.parse(b.lastCommit).map { "last commit \($0.relative)" }].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if busy == b.name { ProgressView().controlSize(.small) }
            Button("Delete") { run("delete-branch", repo: r.repo, branch: b.name, confirm: "Delete branch \(b.name)? (git branch -d)") }
                .disabled(!b.deletable)
                .help(b.deletable ? "git branch -d" : "Not merged into \(r.defaultBranch ?? "the default branch"). Check it, then delete it yourself with git branch -D.")
        }
    }

    private func run(_ action: String, repo: String, path: String? = nil, branch: String? = nil, confirm: String) {
        let a = NSAlert()
        a.messageText = confirm
        a.addButton(withTitle: "Remove")
        a.addButton(withTitle: "Cancel")
        guard a.runModal() == .alertFirstButtonReturn else { return }
        Task {
            busy = path ?? branch ?? repo
            defer { busy = nil }
            do {
                try await store.client.cleanupAction(action, repo: repo, path: path, branch: branch)
                error = nil
            } catch { self.error = error.localizedDescription }
            await load()
        }
    }

    private func load() async {
        do { repos = try await store.client.cleanupScan() } catch { self.error = error.localizedDescription; repos = [] }
    }
}
