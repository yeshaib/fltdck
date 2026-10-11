import AppKit
import SwiftUI

// MARK: - Models (/api/docker)

struct DockerOverview: Decodable {
    let available: Bool
    let status: String          // ok | not_installed | not_running | disabled | error
    let message: String?
    let containers: [DockerContainer]
    let projects: [DockerProject]
    let summary: DockerSummary
    let engine: String?
    let lanHost: String?
    let canAct: Bool
    let canReadLogs: Bool
    let totals: DockerTotals?
    let history: [DockerSample]?
    let disk: DockerDisk?

    var problems: [DockerContainer] { containers.filter(\.isProblem) }
}

struct DockerTotals: Decodable {
    let cpu: Double
    let mem: Int
    let memLimit: Int?
}

struct DockerSample: Decodable {
    let t: Int
    let cpu: Double
    let mem: Int
}

struct DockerDisk: Decodable {
    struct Part: Decodable { let size: Int; let count: Int; let reclaimable: Int }
    let images: Part?
    let containers: Part?
    let volumes: Part?
    let buildCache: Part?
    let total: Int?
}

struct DockerSummary: Decodable {
    let total: Int
    let running: Int
    let stopped: Int
    let unhealthy: Int
    let crashed: Int
    let projects: Int
}

struct DockerProject: Decodable, Identifiable {
    let name: String?
    let workingDir: String?
    let repoKey: String?
    let repoName: String?
    let containers: [String]
    let running: Int
    let total: Int
    var id: String { name ?? "" }
}

struct DockerContainer: Decodable, Identifiable {
    struct Port: Decodable, Hashable {
        let containerPort: Int
        let hostPort: Int
        let proto: String
        let scope: String       // all | local | ip
        enum CodingKeys: String, CodingKey {
            case containerPort = "private", hostPort = "public", proto, scope
        }
    }
    struct Link: Decodable, Hashable {
        let url: String
        let port: Int?
        let scope: String       // all | local | ip | custom
        let label: String?
    }
    struct Stats: Decodable {
        let cpu: Double?
        let mem: Int?
        let memLimit: Int?
        let memPct: Double?
    }

    let id: String
    let name: String
    let image: String
    let state: String
    let health: String?
    let healthOutput: String?
    let startedAt: String?
    let finishedAt: String?
    let exitCode: Int?
    let oomKilled: Bool
    let restartCount: Int
    let command: String
    let ports: [Port]
    let links: [Link]
    let project: String?
    let service: String?
    let workingDir: String?
    let repoKey: String?
    let repoName: String?
    let stats: Stats?

    var title: String { service ?? name }
    var isRunning: Bool { state == "running" }

    /// Crashed (non-zero exit that isn't a normal stop), restarting in a loop, or failing its health check.
    var isProblem: Bool {
        health == "unhealthy" || state == "restarting" || oomKilled
            || (["exited", "dead"].contains(state) && ![0, 130, 137, 143].contains(exitCode ?? 0))
    }

    var color: Color {
        if isProblem { return .red }
        switch state {
        case "running": return health == "starting" ? .orange : .green
        case "paused": return .orange
        default: return .secondary
        }
    }

    var stateLabel: String {
        switch state {
        case "running": return "Up " + (ISODate.parse(startedAt)?.elapsed ?? "")
        case "exited":
            var s = "Exited"
            if let c = exitCode, c != 0 { s += " (\(c)\(oomKilled ? ", out of memory" : ""))" }
            if let f = ISODate.parse(finishedAt) { s += " \(f.relative)" }
            return s
        default: return state.capitalized
        }
    }

    /// Published ports that aren't shown as links (databases, caches, …).
    var plainPorts: [Port] {
        let linked = Set(links.compactMap(\.port))
        return ports.filter { !linked.contains($0.hostPort) }
    }
}

struct DockerLogs: Decodable { let logs: String }
private struct ContainerResult: Decodable { let container: DockerContainer }
private struct ProjectResult: Decodable { let containers: [DockerContainer] }

extension APIClient {
    private func dockerRequest<T: Decodable>(_ path: String, method: String = "GET", timeout: TimeInterval = 20) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: timeout)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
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

    func docker() async throws -> DockerOverview { try await dockerRequest("api/docker", timeout: 10) }

    func dockerAction(_ id: String, _ action: String) async throws -> DockerContainer {
        let r: ContainerResult = try await dockerRequest("api/docker/containers/\(id)/\(action)", method: "POST", timeout: 90)
        return r.container
    }

    func dockerProjectAction(_ project: String, _ action: String) async throws {
        let name = project.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? project
        let _: ProjectResult = try await dockerRequest("api/docker/projects/\(name)/\(action)", method: "POST", timeout: 150)
    }

    func dockerLogs(_ id: String, tail: Int = 400) async throws -> String {
        let r: DockerLogs = try await dockerRequest("api/docker/containers/\(id)/logs?tail=\(tail)")
        return r.logs
    }
}

// MARK: - Store

extension Store {
    func loadDocker() async {
        if let d = try? await client.docker() { docker = d }
    }

    var dockerVisible: Bool {
        guard let d = docker else { return false }
        return !["disabled", "not_installed"].contains(d.status)
    }

    func containers(for row: Row) -> [DockerContainer] {
        docker?.containers.filter { $0.repoKey == row.key } ?? []
    }

    /// A link as it opens from this Mac: ports bound to 127.0.0.1 only work when the backend is this Mac.
    func dockerURL(_ link: DockerContainer.Link) -> URL? {
        let host = client.baseURL.host() ?? "127.0.0.1"
        let backendIsLocal = ["127.0.0.1", "localhost", "::1"].contains(host)
        if backendIsLocal || link.scope == "ip" || link.scope == "custom" { return URL(string: link.url) }
        if link.scope == "local" { return nil }
        return URL(string: link.url.replacingOccurrences(of: "://localhost", with: "://\(host)"))
    }

    func dockerAct(_ c: DockerContainer, _ action: String) {
        dockerBusy.insert(c.id)
        Task {
            do { _ = try await client.dockerAction(c.id, action) } catch { lastError = "\(c.name): \(error.localizedDescription)" }
            await loadDocker()
            dockerBusy.remove(c.id)
        }
    }

    func dockerActProject(_ p: DockerProject, _ action: String) {
        guard let name = p.name else { return }
        p.containers.forEach { dockerBusy.insert($0) }
        Task {
            do { try await client.dockerProjectAction(name, action) } catch { lastError = "\(name): \(error.localizedDescription)" }
            await loadDocker()
            p.containers.forEach { dockerBusy.remove($0) }
        }
    }
}

// MARK: - Views

/// Published ports: web ports as clickable links, the rest (databases etc.) as plain text.
struct DockerLinks: View {
    @Environment(Store.self) private var store
    let container: DockerContainer

    var body: some View {
        let c = container
        if c.links.isEmpty && c.ports.isEmpty {
            Text("no published ports").font(.caption).foregroundStyle(.tertiary)
        } else {
            FlowRow {
                ForEach(c.links, id: \.self) { l in
                    let p = c.ports.first { $0.hostPort == l.port }
                    let text = l.label ?? p.map { "\($0.hostPort) → \($0.containerPort)" } ?? l.port.map { ":\($0)" } ?? l.url
                    if let url = store.dockerURL(l) {
                        Button { NSWorkspace.shared.open(url) } label: {
                            Label(text, systemImage: "arrow.up.right.square").font(.caption.monospaced())
                        }
                        .buttonStyle(.link)
                        .help(url.absoluteString)
                    } else {
                        Text(text).font(.caption.monospaced()).foregroundStyle(.secondary)
                            .help("Bound to 127.0.0.1: only reachable on the Mac running Docker")
                    }
                }
                ForEach(c.plainPorts, id: \.self) { p in
                    Text(verbatim: "\(p.hostPort) → \(p.containerPort)\(p.proto == "udp" ? "/udp" : "")")
                        .font(.caption.monospaced()).foregroundStyle(.secondary)
                        .help(p.scope == "local" ? "This Mac only" : "All network interfaces")
                }
            }
        }
    }
}

/// Wraps its children onto more lines when they don't fit.
struct FlowRow: Layout {
    var spacing: CGFloat = 8

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let rows = arrange(subviews, width: proposal.width ?? .infinity)
        return CGSize(width: rows.map(\.width).max() ?? 0, height: rows.map(\.height).reduce(0, +) + spacing * CGFloat(max(0, rows.count - 1)) / 2)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in arrange(subviews, width: bounds.width) {
            var x = bounds.minX
            for i in row.items {
                let s = subviews[i].sizeThatFits(.unspecified)
                subviews[i].place(at: CGPoint(x: x, y: y), proposal: ProposedViewSize(s))
                x += s.width + spacing
            }
            y += row.height + spacing / 2
        }
    }

    private func arrange(_ subviews: Subviews, width: CGFloat) -> [(items: [Int], width: CGFloat, height: CGFloat)] {
        var rows: [(items: [Int], width: CGFloat, height: CGFloat)] = []
        var cur: (items: [Int], width: CGFloat, height: CGFloat) = ([], 0, 0)
        for i in subviews.indices {
            let s = subviews[i].sizeThatFits(.unspecified)
            if !cur.items.isEmpty && cur.width + spacing + s.width > width {
                rows.append(cur)
                cur = ([], 0, 0)
            }
            cur.width += (cur.items.isEmpty ? 0 : spacing) + s.width
            cur.height = max(cur.height, s.height)
            cur.items.append(i)
        }
        if !cur.items.isEmpty { rows.append(cur) }
        return rows
    }
}

/// Repo inspector section: the containers started from this repo's folder.
struct RepoDockerBox: View {
    @Environment(Store.self) private var store
    let containers: [DockerContainer]

    var body: some View {
        GroupBox {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    Label("Docker", systemImage: "shippingbox").font(.headline)
                    Spacer()
                    Button("Show All") { store.sidebar = .docker }.controlSize(.small)
                }
                ForEach(containers) { c in
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 6) {
                            Circle().fill(c.color).frame(width: 8, height: 8)
                            Text(c.title).fontWeight(.medium)
                            if let h = c.health, h != "healthy" { Badge(h, h == "unhealthy" ? .red : .orange) }
                            Spacer()
                            Text(c.stateLabel).font(.caption).foregroundStyle(c.isProblem ? .red : .secondary)
                        }
                        if !c.links.isEmpty || !c.ports.isEmpty { DockerLinks(container: c).padding(.leading, 14) }
                    }
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }
}
