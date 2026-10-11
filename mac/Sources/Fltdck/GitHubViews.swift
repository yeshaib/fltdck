import SwiftUI

// MARK: - Models (/api/github/activity)

struct GitHubActivity: Decodable {
    struct PR: Decodable, Identifiable {
        let number: Int
        let title: String
        let url: String
        let draft: Bool
        let repo: String
        let author: String?
        let updatedAt: String?
        let reviewDecision: String?
        let checks: String?
        var id: String { url }
        var repoName: String { repo.split(separator: "/").last.map(String.init) ?? repo }
    }
    struct Check: Decodable, Identifiable {
        let name: String?
        let state: String?
        let url: String?
        var id: String { (name ?? "") + (url ?? "") }
        var failing: Bool { state == "FAILURE" || state == "ERROR" }
    }
    struct Build: Decodable, Identifiable {
        let repo: String
        let url: String?
        let branch: String?
        let sha: String?
        let commitUrl: String?
        let commitTitle: String?
        let committedAt: String?
        let state: String
        let checks: [Check]
        var id: String { repo }
        var repoName: String { repo.split(separator: "/").last.map(String.init) ?? repo }
        var failing: Bool { state == "FAILURE" || state == "ERROR" }
        var color: Color {
            switch state {
            case "SUCCESS": .green
            case "FAILURE", "ERROR": .red
            case "PENDING", "EXPECTED": .orange
            default: .secondary
            }
        }
        var label: String {
            switch state {
            case "SUCCESS": "Passing"
            case "FAILURE", "ERROR": "Failing"
            case "PENDING", "EXPECTED": "Running"
            case "NONE": "No CI"
            default: "Unavailable"
            }
        }
    }
    let reviews: [PR]
    let mine: [PR]
    let builds: [Build]
    let failing: Int
    let fetchedAt: String
}

struct GitHubActivityResponse: Decodable {
    let activity: GitHubActivity?
    let error: GitHubErrorInfo?
    let watched: [String]
}

extension APIClient {
    private func call<T: Decodable>(_ path: String, method: String = "GET", json: Any? = nil) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: 20)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        if let json {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: json)
        }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError(message: "HTTP error for \(path)") }
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(T.self, from: data)
    }

    func githubActivity() async throws -> GitHubActivityResponse { try await call("api/github/activity") }
    func setWatched(_ repos: [String]) async throws { let _: [String: [String]] = try await call("api/github/watch", method: "PUT", json: ["repos": repos]) }
    func refreshGitHub() async throws { let _: [String: Bool] = try await call("api/github/activity/refresh", method: "POST") }
}

extension Store {
    func build(for row: Row) -> GitHubActivity.Build? {
        guard let nwo = row.github?.nameWithOwner.lowercased() else { return nil }
        return github?.activity?.builds.first { $0.repo.lowercased() == nwo }
    }
    var reviewsWaiting: Int { github?.activity?.reviews.count ?? 0 }
    var failingBuilds: [GitHubActivity.Build] { github?.activity?.builds.filter(\.failing) ?? [] }
}

// MARK: - Detail view (sidebar → GitHub → PRs & Builds)

struct PullsAndBuildsView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if store.github?.watched.isEmpty ?? true {
            ContentUnavailableView {
                Label("No Watched Repos", systemImage: "eye.slash")
            } description: {
                Text("Pick the repos to watch for PRs, reviews and builds in Settings → GitHub.")
            } actions: {
                SettingsLink { Text("Open Settings") }
            }
        } else if let act = store.github?.activity {
            List {
                Section("Waiting for your review (\(act.reviews.count))") {
                    if act.reviews.isEmpty { Text("Nothing waiting").foregroundStyle(.secondary) }
                    ForEach(act.reviews) { pr in prRow(pr, trailing: pr.author.map { "by \($0)" }) }
                }
                Section("Your open PRs (\(act.mine.count))") {
                    if act.mine.isEmpty { Text("None open").foregroundStyle(.secondary) }
                    ForEach(act.mine) { pr in prRow(pr, trailing: nil) }
                }
                Section("Builds on the default branch") {
                    ForEach(act.builds) { BuildRow(build: $0) }
                }
                if let err = store.github?.error {
                    Label(err.message, systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                }
                HStack {
                    Text("Checked \(ISODate.parse(act.fetchedAt)?.relative ?? "?") · every 5 minutes")
                        .font(.caption).foregroundStyle(.secondary)
                    Spacer()
                    Button("Check Now") { Task { try? await store.client.refreshGitHub(); try? await Task.sleep(for: .seconds(4)); await store.loadGitHub() } }
                        .controlSize(.small)
                }
            }
            .listStyle(.inset)
        } else {
            ProgressView("Fetching from GitHub…")
        }
    }

    private func prRow(_ pr: GitHubActivity.PR, trailing: String?) -> some View {
        Button { Actions.openURL(pr.url) } label: {
            HStack(spacing: 8) {
                Image(systemName: "arrow.triangle.pull").foregroundStyle(pr.draft ? Color.secondary : Color.purple)
                VStack(alignment: .leading, spacing: 1) {
                    Text(pr.title).fontWeight(.medium).lineLimit(1)
                    Text("\(pr.repoName) #\(pr.number)" + (pr.draft ? " · draft" : "")).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                if let d = pr.reviewDecision {
                    switch d {
                    case "APPROVED": Badge("approved", .green)
                    case "CHANGES_REQUESTED": Badge("changes requested", .orange)
                    default: Badge("review required", .gray)
                    }
                }
                if let c = pr.checks {
                    Badge(c == "SUCCESS" ? "checks ✓" : c == "FAILURE" || c == "ERROR" ? "checks ✗" : "checks …",
                          c == "SUCCESS" ? .green : c == "FAILURE" || c == "ERROR" ? .red : .orange)
                }
                if let trailing { Text(trailing).font(.caption).foregroundStyle(.secondary) }
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

struct BuildRow: View {
    let build: GitHubActivity.Build
    @State private var expanded = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 8) {
                Circle().fill(build.color).frame(width: 9, height: 9)
                Text(build.repoName).fontWeight(.medium)
                Text(build.commitTitle ?? "").font(.caption).foregroundStyle(.secondary).lineLimit(1)
                Spacer()
                Text(build.label).foregroundStyle(build.color)
                if !build.checks.isEmpty {
                    Button { expanded.toggle() } label: { Image(systemName: expanded ? "chevron.up" : "chevron.down") }
                        .buttonStyle(.plain)
                }
            }
            if expanded || build.failing {
                ForEach(build.checks.filter { expanded || $0.failing }) { c in
                    HStack(spacing: 6) {
                        Image(systemName: c.failing ? "xmark.circle.fill" : c.state == "SUCCESS" ? "checkmark.circle" : "clock")
                            .foregroundStyle(c.failing ? .red : c.state == "SUCCESS" ? .green : .orange)
                        Text(c.name ?? "check").font(.caption)
                        Spacer()
                        if let u = c.url { Button("Details") { Actions.openURL(u) }.controlSize(.mini) }
                    }
                    .padding(.leading, 17)
                }
            }
        }
    }
}

// MARK: - Settings → GitHub

struct GitHubSettings: View {
    @Environment(Store.self) private var store
    @State private var watched: Set<String> = []
    @State private var loaded = false
    @State private var filter = ""

    private var repos: [Row] {
        store.rows.filter { $0.github != nil && !$0.isArchived }
            .filter { filter.isEmpty || $0.displayName.localizedCaseInsensitiveContains(filter) }
            .sorted { $0.lastPushed > $1.lastPushed }
    }

    var body: some View {
        Form {
            Section {
                HStack {
                    TextField("Filter", text: $filter)
                    Button("Active in last 30 days") {
                        let cutoff = Date.now.addingTimeInterval(-30 * 86400)
                        watched.formUnion(store.rows.filter { $0.github != nil && $0.lastPushed > cutoff }
                            .compactMap { $0.github?.nameWithOwner })
                        save()
                    }
                    Button("None") { watched = []; save() }
                }
                ForEach(repos) { r in
                    let nwo = r.github!.nameWithOwner
                    Toggle(isOn: Binding(get: { watched.contains(nwo) },
                                         set: { on in if on { watched.insert(nwo) } else { watched.remove(nwo) }; save() })) {
                        HStack {
                            Text(nwo)
                            Spacer()
                            Text("pushed \(r.lastPushed.relative)").font(.caption).foregroundStyle(.secondary)
                        }
                    }
                }
            } header: {
                Text("Watched repos (\(watched.count))")
            } footer: {
                Text("Watched repos get PRs, review requests and build status (GitHub Actions, Xcode Cloud, and anything else that reports checks), checked every 5 minutes, with notifications when a build breaks.")
            }
        }
        .formStyle(.grouped)
        .task {
            if !loaded, let r = try? await store.client.githubActivity() {
                watched = Set(r.watched)
                loaded = true
            }
        }
    }

    private func save() {
        let list = Array(watched)
        Task {
            try? await store.client.setWatched(list)
            try? await Task.sleep(for: .seconds(5))
            await store.loadGitHub()
        }
    }
}
