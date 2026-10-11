import SwiftUI

struct MachineDetail: Decodable {
    struct Repo: Decodable, Identifiable {
        let key: String
        let name: String
        let bucket: String
        let clones: [RemoteClone.Plain]
        var id: String { key }
    }
    let name: String
    let lastSeen: String?
    let stale: Bool
    let repos: [Repo]
}

extension RemoteClone {
    /// Clone as stored in a machine's report (no machine/stale fields).
    struct Plain: Decodable, Identifiable {
        let path: String
        let branch: String?
        let detached: Bool?
        let dirty: Int?
        let ahead: Int?
        let behind: Int?
        let lastCommitDate: String?
        var id: String { path }
    }
}

struct AddMachineResult: Decodable {
    let name: String
    let yaml: String
    let note: String?
}

extension APIClient {
    private func fed<T: Decodable>(_ path: String, method: String = "GET", json: [String: String]? = nil) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: 20)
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
    func machineDetail(_ name: String) async throws -> MachineDetail {
        try await fed("api/federation/machines/\(name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name)")
    }
    func addMachine(_ name: String) async throws -> AddMachineResult {
        try await fed("api/federation/machines", method: "POST", json: ["name": name])
    }
    func removeMachine(_ name: String) async throws {
        let _: [String: Bool] = try await fed("api/federation/machines/\(name.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? name)", method: "DELETE")
    }
}

/// Detail pane for a machine selected in the sidebar (view only).
struct MachineView: View {
    @Environment(Store.self) private var store
    let name: String
    @State private var detail: MachineDetail?
    @State private var error: String?

    var body: some View {
        Group {
            if let d = detail {
                Table(d.repos.flatMap { r in r.clones.map { (r, $0) } }.map { Line(repo: $0.0, clone: $0.1) }) {
                    TableColumn("Repo") { l in
                        HStack(spacing: 4) {
                            Text(l.repo.name).fontWeight(.medium)
                            if l.repo.bucket == "local_only" { Badge("local only", .purple) }
                        }
                    }
                    TableColumn("Path") { l in Text(l.clone.path).font(.system(.body, design: .monospaced)).lineLimit(1).truncationMode(.middle) }
                    TableColumn("Branch") { l in Text(l.clone.branch ?? (l.clone.detached == true ? "detached" : "—")).font(.system(.body, design: .monospaced)) }
                        .width(100)
                    TableColumn("Dirty") { l in
                        Text("\(l.clone.dirty ?? 0)").monospacedDigit().foregroundStyle((l.clone.dirty ?? 0) > 0 ? .orange : .secondary)
                    }.width(50)
                    TableColumn("Ahead/Behind") { l in
                        if let a = l.clone.ahead, let b = l.clone.behind {
                            if a == 0 && b == 0 { Image(systemName: "checkmark").foregroundStyle(.secondary) }
                            else { Text([a > 0 ? "↑\(a)" : nil, b > 0 ? "↓\(b)" : nil].compactMap { $0 }.joined(separator: " ")).monospacedDigit() }
                        } else { Text("—").foregroundStyle(.tertiary) }
                    }.width(90)
                    TableColumn("Last Commit") { l in Text(ISODate.parse(l.clone.lastCommitDate)?.relative ?? "—").foregroundStyle(.secondary) }
                        .width(90)
                }
                .safeAreaInset(edge: .top) {
                    HStack {
                        Image(systemName: d.stale ? "exclamationmark.circle" : "checkmark.circle").foregroundStyle(d.stale ? .orange : .green)
                        Text("\(d.name) · \(d.repos.count) repos · reported \(ISODate.parse(d.lastSeen)?.relative ?? "never")")
                        Text("View only").foregroundStyle(.secondary)
                        Spacer()
                    }
                    .font(.callout)
                    .padding(.horizontal, 12).padding(.vertical, 6)
                    .background(.bar)
                }
            } else if let error {
                ContentUnavailableView("Unavailable", systemImage: "desktopcomputer.trianglebadge.exclamationmark", description: Text(error))
            } else {
                ProgressView()
            }
        }
        .task(id: name) {
            do { detail = try await store.client.machineDetail(name) } catch { self.error = error.localizedDescription }
        }
    }

    private struct Line: Identifiable {
        let repo: MachineDetail.Repo
        let clone: RemoteClone.Plain
        var id: String { repo.key + clone.path }
    }
}

// MARK: - Settings → Machines

struct MachinesSettings: View {
    @Environment(Store.self) private var store
    @State private var newName = ""
    @State private var added: AddMachineResult?
    @State private var error: String?

    var body: some View {
        Form {
            Section {
                LabeledContent("This machine", value: store.snapshot?.machine ?? "—")
                Text("Each machine runs its own fltdck. Machines added here report their repos to this one, which shows them view-only.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Machines reporting here") {
                if (store.snapshot?.machines ?? []).isEmpty { Text("None yet").foregroundStyle(.secondary) }
                ForEach(store.snapshot?.machines ?? []) { m in
                    HStack {
                        Circle().fill(m.stale ? Color.orange : .green).frame(width: 8, height: 8)
                        VStack(alignment: .leading) {
                            Text(m.name).fontWeight(.medium)
                            Text("\(m.platformLabel) · \(m.repos) repos · last report \(ISODate.parse(m.lastSeen)?.relative ?? "never")")
                                .font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Button("Remove", role: .destructive) { remove(m.name) }
                    }
                }
            }
            Section("Add a machine") {
                HStack {
                    TextField("Name, e.g. Windows PC", text: $newName)
                    Button("Add") { add() }.disabled(newName.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                if let a = added {
                    Text("Paste this at the end of \(a.name)'s config.yaml (Windows: %LOCALAPPDATA%\\fltdck\\config.yaml), then restart fltdck there. The key is shown only once.")
                        .font(.caption)
                    Text(a.yaml).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                        .padding(8).background(Color.secondary.opacity(0.1), in: RoundedRectangle(cornerRadius: 6))
                    if let n = a.note { Text(n).font(.caption).foregroundStyle(.orange) }
                    Button("Copy") { Actions.copyPath(a.yaml) }
                }
                if let error { Text(error).foregroundStyle(.red).font(.caption) }
            }
        }
        .formStyle(.grouped)
    }

    private func add() {
        Task {
            do { added = try await store.client.addMachine(newName.trimmingCharacters(in: .whitespaces)); newName = ""; error = nil; await store.load() }
            catch { self.error = error.localizedDescription }
        }
    }

    private func remove(_ name: String) {
        let a = NSAlert()
        a.messageText = "Remove \(name)?"
        a.informativeText = "Its key stops working and its data is deleted here."
        a.addButton(withTitle: "Remove"); a.addButton(withTitle: "Cancel")
        guard a.runModal() == .alertFirstButtonReturn else { return }
        Task { try? await store.client.removeMachine(name); await store.load() }
    }
}
