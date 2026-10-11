import AppKit
import SwiftUI

struct BackupDraft: Identifiable {
    let path: String
    var id: String { path }
}

struct BackupPreview: Decodable {
    struct Entry: Decodable, Identifiable {
        let path: String
        let status: String
        let isDir: Bool
        let size: Int
        let flags: [String]
        var id: String { path }
    }
    struct Blob: Decodable { let path: String; let size: Int }
    struct History: Decodable { let tooLarge: [Blob]; let large: [Blob]; let secrets: [String] }

    let path: String
    let owner: String
    let suggestedName: String
    let nameTaken: String?
    let remoteName: String
    let branch: String?
    let commits: Int
    let history: History
    let uncommitted: [Entry]
    let backupBranch: String
}

struct BackupResult: Decodable {
    let repo: String
    let branches: [String]
}

extension APIClient {
    private func request<T: Decodable>(_ req: URLRequest) async throws -> T {
        var req = req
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

    func backupPreview(path: String) async throws -> BackupPreview {
        var c = URLComponents(url: baseURL.appending(path: "api/backup/preview"), resolvingAgainstBaseURL: false)!
        c.queryItems = [URLQueryItem(name: "path", value: path)]
        return try await request(URLRequest(url: c.url!, timeoutInterval: 120))
    }

    func runBackup(path: String, name: String, isPrivate: Bool, include: [String]) async throws -> BackupResult {
        var req = URLRequest(url: baseURL.appending(path: "api/backup"), timeoutInterval: 1800)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: [
            "path": path, "name": name, "private": isPrivate, "include": include,
        ] as [String: Any])
        return try await request(req)
    }
}

struct BackupSheet: View {
    @Environment(Store.self) private var store
    @Environment(\.dismiss) private var dismiss
    let draft: BackupDraft

    @State private var preview: BackupPreview?
    @State private var loadError: String?
    @State private var name = ""
    @State private var isPrivate = true
    @State private var selected: Set<String> = []
    @State private var busy = false
    @State private var error: String?
    @State private var result: BackupResult?

    private var nameValid: Bool { name.range(of: #"^[A-Za-z0-9._-]{1,100}$"#, options: .regularExpression) != nil }
    private var selectedSize: Int { preview?.uncommitted.filter { selected.contains($0.path) }.map(\.size).reduce(0, +) ?? 0 }
    private var blocked: String? {
        guard let p = preview else { return nil }
        if !p.history.tooLarge.isEmpty { return "History has files over GitHub's 100 MB limit, so the push would fail." }
        if p.commits == 0 && selected.isEmpty { return "This repo has no commits yet. Select files to back up." }
        if preview?.uncommitted.contains(where: { selected.contains($0.path) && $0.flags.contains("too_large") }) == true {
            return "A selected file is over GitHub's 100 MB limit."
        }
        return nil
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Back Up \((draft.path as NSString).lastPathComponent) to GitHub").font(.headline)
            if let result {
                done(result)
            } else if let p = preview {
                form(p)
            } else if let loadError {
                Label(loadError, systemImage: "xmark.octagon").foregroundStyle(.red)
                HStack { Spacer(); Button("Close") { dismiss() } }
            } else {
                HStack { ProgressView().controlSize(.small); Text("Checking the repo…").foregroundStyle(.secondary) }
                    .frame(maxWidth: .infinity, minHeight: 120)
            }
        }
        .padding(20)
        .frame(width: 620)
        .task {
            do {
                let p = try await store.client.backupPreview(path: draft.path)
                preview = p
                name = p.suggestedName
            } catch { loadError = error.localizedDescription }
        }
    }

    @ViewBuilder private func form(_ p: BackupPreview) -> some View {
        Form {
            HStack(spacing: 4) {
                Text("github.com/\(p.owner)/").foregroundStyle(.secondary).font(.system(.body, design: .monospaced))
                TextField("Repository name", text: $name).font(.system(.body, design: .monospaced))
            }
            if let taken = p.nameTaken {
                Text("\(taken) already exists on GitHub, so a different name is suggested.")
                    .font(.caption).foregroundStyle(.orange)
            }
            if !nameValid && !name.isEmpty {
                Text("Use letters, numbers, '.', '-' and '_' only.").font(.caption).foregroundStyle(.red)
            }
            Picker("Visibility", selection: $isPrivate) {
                Text("Private").tag(true)
                Text("Public").tag(false)
            }
            .pickerStyle(.segmented)
        }
        .formStyle(.columns)

        GroupBox("Committed history") {
            VStack(alignment: .leading, spacing: 4) {
                if p.commits > 0 {
                    Text("\(p.commits) commit\(p.commits == 1 ? "" : "s") on \(p.branch ?? "HEAD") will be pushed, and \(p.branch ?? "it") will track the new repo.")
                } else {
                    Text("No commits yet. Only the files you select below will be backed up.")
                }
                ForEach(p.history.tooLarge, id: \.path) { b in
                    Label("\(b.path): \(mb(b.size)) (over GitHub's limit)", systemImage: "xmark.octagon").foregroundStyle(.red)
                }
                ForEach(p.history.large, id: \.path) { b in
                    Label("\(b.path): \(mb(b.size))", systemImage: "exclamationmark.triangle").foregroundStyle(.orange)
                }
                if !p.history.secrets.isEmpty {
                    Label("Already committed and will be uploaded: \(p.history.secrets.prefix(4).joined(separator: ", "))",
                          systemImage: "key").foregroundStyle(.orange)
                }
            }
            .font(.callout)
            .frame(maxWidth: .infinity, alignment: .leading)
        }

        GroupBox {
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Uncommitted files").fontWeight(.medium)
                    Text("\(selected.count) of \(p.uncommitted.count) selected · \(mb(selectedSize))").foregroundStyle(.secondary)
                    Spacer()
                    Button("Select Unflagged") {
                        selected = Set(p.uncommitted.filter { $0.flags.isEmpty && $0.status != "deleted" }.map(\.path))
                    }
                    Button("None") { selected = [] }
                }
                .controlSize(.small)
                Text("Selected files are committed to a separate branch, \(p.backupBranch). Your files, staging area and branches don't change.")
                    .font(.caption).foregroundStyle(.secondary)
                if p.uncommitted.isEmpty {
                    Text("Nothing uncommitted.").foregroundStyle(.secondary).font(.callout)
                } else {
                    List(p.uncommitted) { e in
                        Toggle(isOn: Binding(get: { selected.contains(e.path) },
                                             set: { on in if on { selected.insert(e.path) } else { selected.remove(e.path) } })) {
                            HStack(spacing: 6) {
                                Text(e.path).font(.system(.callout, design: .monospaced)).lineLimit(1).truncationMode(.middle)
                                Text(e.status).font(.caption2).foregroundStyle(.secondary)
                                ForEach(e.flags, id: \.self) { flagBadge($0) }
                                Spacer()
                                Text(mb(e.size)).font(.caption).foregroundStyle(.secondary).monospacedDigit()
                            }
                        }
                        .toggleStyle(.checkbox)
                    }
                    .listStyle(.bordered)
                    .frame(height: 220)
                }
            }
        }

        if let error { Label(error, systemImage: "xmark.octagon").foregroundStyle(.red).font(.callout).textSelection(.enabled) }
        if let blocked { Label(blocked, systemImage: "hand.raised").foregroundStyle(.orange).font(.callout) }
        HStack {
            if busy { ProgressView().controlSize(.small); Text("Creating repo and pushing…").foregroundStyle(.secondary) }
            Spacer()
            Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction).disabled(busy)
            Button(isPrivate ? "Create Private Repo and Push" : "Create Public Repo and Push") { Task { await run(p) } }
                .keyboardShortcut(.defaultAction)
                .disabled(busy || !nameValid || blocked != nil)
        }
    }

    @ViewBuilder private func done(_ r: BackupResult) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Backed up to \(r.repo)", systemImage: "checkmark.circle.fill").foregroundStyle(.green).font(.title3)
            Text("Pushed: " + r.branches.joined(separator: ", ")).foregroundStyle(.secondary)
            Text("fltdck is rescanning, so this repo will move from Local only to Cloned in a few seconds.")
                .font(.caption).foregroundStyle(.secondary)
            HStack {
                Button("Open on GitHub") { Actions.openURL("https://github.com/\(r.repo)") }
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
    }

    private func flagBadge(_ f: String) -> some View {
        let (label, color): (String, Color) = switch f {
        case "secret": ("secret?", .red)
        case "too_large": ("over 100 MB", .red)
        case "large": ("large", .orange)
        case "junk": ("build/deps", .gray)
        case "local": ("local config", .purple)
        default: (f, .gray)
        }
        return Badge(label, color)
    }

    private func mb(_ bytes: Int) -> String {
        bytes < 1_000_000 ? "\(max(1, bytes / 1000)) KB" : String(format: "%.1f MB", Double(bytes) / 1_000_000)
    }

    private func run(_ p: BackupPreview) async {
        let hasSecret = p.uncommitted.contains { selected.contains($0.path) && $0.flags.contains("secret") }
        let a = NSAlert()
        a.messageText = "Create \(isPrivate ? "private" : "PUBLIC") repo \(p.owner)/\(name) and push?"
        a.informativeText = [
            p.commits > 0 ? "\(p.commits) commit(s) on \(p.branch ?? "HEAD")" : nil,
            selected.isEmpty ? nil : "\(selected.count) uncommitted item(s) → \(p.backupBranch)",
            hasSecret ? "⚠️ You selected secret-looking files." : nil,
            isPrivate ? nil : "⚠️ Public: anyone on the internet can see this code.",
        ].compactMap { $0 }.joined(separator: "\n")
        a.addButton(withTitle: "Create and Push")
        a.addButton(withTitle: "Cancel")
        guard a.runModal() == .alertFirstButtonReturn else { return }
        busy = true; error = nil
        defer { busy = false }
        do {
            result = try await store.client.runBackup(path: p.path, name: name, isPrivate: isPrivate, include: Array(selected))
            Task { try? await Task.sleep(for: .seconds(8)); await store.load() }
        } catch {
            self.error = error.localizedDescription
        }
    }
}
