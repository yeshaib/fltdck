import AppKit
import SwiftUI

// MARK: - Models (/api/storage)

struct StorageReport: Decodable {
    struct Space: Decodable { let total: Int; let used: Int; let free: Int }
    struct Top: Decodable, Identifiable { let name: String; let path: String; let size: Int; var id: String { path } }
    struct Item: Decodable, Identifiable {
        let key: String
        let path: String
        let label: String
        let size: Int
        let detail: String
        let bulk: Bool
        let blocked: String?
        let actions: [String]
        var id: String { key }
    }
    struct Finder: Decodable, Identifiable {
        let id: String
        let title: String
        let items: [Item]
        let message: String?
        let ask: String?
        let total: Int?
        let bulk: Int?
    }
    struct Private: Decodable, Identifiable { let name: String; let key: String; var id: String { key } }
    struct Result: Decodable, Identifiable {
        let key: String
        let label: String
        let action: String
        let ok: Bool
        let message: String?
        let error: String?
        let freed: Int
        let at: String
        var id: String { key + at }
    }

    struct Progress: Decodable {
        let phase: String
        let done: Int
        let expected: Int?
        let fraction: Double?
        let current: String?
        let elapsed: Int
        let eta: Int?
        let step: Int?
        let of: Int?
    }
    struct LastScan: Decodable { let kind: String; let changed: Int; let seconds: Double }

    let scannedAt: String?
    let scanning: Bool
    let progress: Progress?
    let lastScan: LastScan?
    let delta: Bool?
    let disk: Space
    let home: Int?
    let top: [Top]
    let finders: [Finder]
    let running: [String: String]
    let results: [Result]
    let `private`: [Private]
    let slow: [String]?
}

struct StorageListing: Decodable {
    struct Crumb: Decodable, Identifiable { let name: String; let path: String; var id: String { path } }
    struct Entry: Decodable, Identifiable {
        let name: String
        let path: String
        let kind: String
        let size: Int
        let measured: Bool
        let package: Bool
        let `private`: String?
        let blocked: String?
        var id: String { path }
        var isFolder: Bool { kind == "dir" && `private` == nil }
    }
    struct Small: Decodable { let count: Int; let size: Int }
    let path: String
    let size: Int
    let crumbs: [Crumb]
    let entries: [Entry]
    let small: Small
}

extension APIClient {
    private func storageRequest<T: Decodable>(_ path: String, query: [URLQueryItem] = [], method: String = "GET",
                                              body: [String: String]? = nil) async throws -> T {
        var comps = URLComponents(url: baseURL.appending(path: path), resolvingAgainstBaseURL: false)!
        if !query.isEmpty { comps.queryItems = query }
        var req = URLRequest(url: comps.url!, timeoutInterval: 60)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try JSONSerialization.data(withJSONObject: body)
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

    func storage() async throws -> StorageReport { try await storageRequest("api/storage") }
    func storageBrowse(_ path: String?) async throws -> StorageListing {
        try await storageRequest("api/storage/browse", query: path.map { [URLQueryItem(name: "path", value: $0)] } ?? [])
    }
    /// mode: "auto" (only what changed), "full", or "folder" with a path.
    func storageRescan(_ mode: String = "auto", path: String? = nil) async throws {
        var body = ["mode": mode]
        if let path { body["path"] = path }
        let _: [String: Bool] = try await storageRequest("api/storage/scan", method: "POST", body: body)
    }
    func storageAct(_ key: String, _ action: String) async throws {
        let _: [String: AnyDecodable] = try await storageRequest("api/storage/act", method: "POST", body: ["key": key, "action": action])
    }
}

private func bytes(_ n: Int) -> String {
    n <= 0 ? "—" : ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .file)
}

// MARK: - View

/// Sidebar → This Mac → Storage: what fills the home folder, and finders for things you can move to the Trash.
struct StorageView: View {
    @Environment(Store.self) private var store
    @State private var report: StorageReport?
    @State private var listing: StorageListing?
    @State private var path: String?
    @State private var error: String?
    @State private var showAll = false

    var body: some View {
        Group {
            if let r = report {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        header(r)
                        EqualColumns(minWidth: 420, spacing: 16) {
                            ForEach(r.finders) { FinderCard(finder: $0, report: r, act: act) }
                        }
                        browser(r)
                        if !r.results.isEmpty { results(r) }
                    }
                    .padding(20)
                }
                .background(Color(nsColor: .windowBackgroundColor))
            } else if let error {
                ContentUnavailableView("Storage Unavailable", systemImage: "externaldrive", description: Text(error))
            } else {
                ProgressView("Loading…")
            }
        }
        .task {
            while !Task.isCancelled {
                let wasScanning = report?.scanning ?? true
                await load()
                if wasScanning && report?.scanning == false { await browse(path) }
                let busy = report.map { $0.scanning || !$0.running.isEmpty } ?? true
                try? await Task.sleep(for: .seconds(report?.scanning == true ? 1.5 : busy ? 3 : 30))
            }
        }
    }

    private func rescan(_ mode: String, path: String? = nil) {
        Task {
            do { try await store.client.storageRescan(mode, path: path) } catch { store.lastError = error.localizedDescription }
            try? await Task.sleep(for: .seconds(0.3))
            await load()
        }
    }

    private func load() async {
        do { report = try await store.client.storage(); error = nil } catch { self.error = error.localizedDescription }
    }

    private func browse(_ to: String?) async {
        do {
            let l = try await store.client.storageBrowse(to)
            if to != path { showAll = false }
            listing = l
            path = to
        } catch {
            // The view went away (or reloaded) mid-request: not something to tell the user about.
            if Task.isCancelled || (error as? URLError)?.code == .cancelled || error is CancellationError { return }
            store.lastError = error.localizedDescription
            if to != nil { await browse(nil) }
        }
    }

    private func header(_ r: StorageReport) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .bottom) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(r.home.map(bytes) ?? "…").font(.system(size: 28, weight: .bold)).monospacedDigit()
                        Text("in your home folder").foregroundStyle(.secondary)
                    }
                    Text(r.top.isEmpty ? "Measuring folder sizes…"
                         : r.top.prefix(5).map { "\($0.name) \(bytes($0.size))" }.joined(separator: " · "))
                        .font(.callout).foregroundStyle(.secondary).lineLimit(2)
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 2) {
                    Text("\(bytes(r.disk.free)) free of \(bytes(r.disk.total))").fontWeight(.semibold)
                    if r.scanning {
                        HStack(spacing: 4) { ProgressView().controlSize(.mini); Text("Scanning…") }.font(.caption).foregroundStyle(.secondary)
                    } else if let d = ISODate.parse(r.scannedAt) {
                        Text("Scanned \(d.relative)" + (r.lastScan.map { " · \(lastScanText($0))" } ?? ""))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Button("Rescan") { rescan("auto") }
                    .disabled(r.scanning)
                    .help(r.delta == true ? "Re-measures only the folders macOS says changed since the last scan" : "Measures everything again")
                if r.delta == true {
                    Button("Full Rescan") { rescan("full") }.disabled(r.scanning).help("Measures every folder again (about 2–3 minutes)")
                }
            }
            if let p = r.progress { ScanProgressView(p: p) }
            if !r.private.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Not measured yet: \(r.private.map(\.name).joined(separator: ", ")). macOS asks before fltdck reads them.")
                        .font(.callout).foregroundStyle(.secondary)
                    FlowRow(spacing: 6) {
                        ForEach(r.private) { p in
                            if r.running[p.key] != nil {
                                HStack(spacing: 4) { ProgressView().controlSize(.mini); Text(p.name) }.font(.caption)
                            } else {
                                Button("Measure \(p.name)") { measure(p.key) }.controlSize(.small)
                            }
                        }
                    }
                }
            }
            if let slow = r.slow, !slow.isEmpty {
                Text("Not measured (macOS may be asking for access): \(slow.joined(separator: ", "))")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Text("Things go to the Trash, so you can put them back. Space is freed when you empty the Trash.")
                .font(.caption).foregroundStyle(.secondary)
        }
        .padding(16)
        .card()
    }

    private func browser(_ r: StorageReport) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack {
                Text("Browse").font(.headline)
                Spacer()
                if let p = path {
                    Button("Rescan Folder") { rescan("folder", path: p) }.controlSize(.small).disabled(r.scanning)
                        .help("Measure this folder again")
                }
                if let l = listing { Text(bytes(l.size)).foregroundStyle(.secondary) }
            }
            if let l = listing {
                HStack(spacing: 4) {
                    ForEach(Array(l.crumbs.enumerated()), id: \.element.id) { i, c in
                        if i == l.crumbs.count - 1 {
                            Text(c.name).fontWeight(.semibold)
                        } else {
                            Button(c.name) { Task { await browse(c.path) } }.buttonStyle(.link)
                            Image(systemName: "chevron.right").font(.caption2).foregroundStyle(.secondary)
                        }
                    }
                }
                let maxSize = max(1, l.entries.map(\.size).max() ?? 1)
                VStack(spacing: 0) {
                    ForEach(Array(l.entries.prefix(showAll ? l.entries.count : 25).enumerated()), id: \.element.id) { i, e in
                        if i > 0 { Divider() }
                        EntryRow(entry: e, maxSize: maxSize, open: { Task { await browse(e.path) } },
                                 measure: { measure("private:\(e.name)") }, trash: { trash(key: "path:\(e.path)", label: e.name, size: e.size) })
                    }
                }
                if l.entries.count > 25 && !showAll {
                    Button("Show all \(l.entries.count) items") { showAll = true }.buttonStyle(.link)
                }
                if l.small.count > 0 {
                    Text("\(l.small.count) small file\(l.small.count == 1 ? "" : "s") (\(bytes(l.small.size))) not shown")
                        .font(.caption).foregroundStyle(.secondary)
                }
            } else {
                // A rescan keeps the last results, so they can be browsed meanwhile; only the first scan has nothing yet.
                Text(r.scanning && r.home == nil ? "Measuring…" : "Loading…").foregroundStyle(.secondary)
                    .task { if !r.scanning || r.home != nil { await browse(path) } }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .card()
    }

    private func results(_ r: StorageReport) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Recent").font(.headline)
            ForEach(r.results) { x in
                HStack(spacing: 10) {
                    Image(systemName: x.ok ? "checkmark.circle.fill" : "xmark.octagon.fill").foregroundStyle(x.ok ? .green : .red)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(x.label).fontWeight(.medium)
                        Text(x.ok ? (x.message ?? "Done") : (x.error ?? "Failed")).font(.caption)
                            .foregroundStyle(x.ok ? Color.secondary : Color.red).textSelection(.enabled)
                    }
                    Spacer()
                    Text((x.ok && x.freed > 0 ? "\(bytes(x.freed)) freed · " : "") + (ISODate.parse(x.at)?.relative ?? ""))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .card()
    }

    // MARK: actions

    private func act(_ item: StorageReport.Item, _ action: String) {
        switch action {
        case "reveal": NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: item.path)])
        case "measure": measure(item.key)
        case "empty":
            let a = NSAlert()
            a.messageText = "Empty the Trash?"
            a.informativeText = "\(item.label) (\(bytes(item.size))) will be deleted for good. This can't be undone."
            a.alertStyle = .critical
            a.addButton(withTitle: "Empty Trash")
            a.addButton(withTitle: "Cancel")
            a.buttons.first?.hasDestructiveAction = true
            guard a.runModal() == .alertFirstButtonReturn else { return }
            run(item.key, "empty")
        default: trash(key: item.key, label: item.label, size: item.size)
        }
    }

    private func trash(key: String, label: String, size: Int) {
        let a = NSAlert()
        a.messageText = "Move \(label) to the Trash?"
        a.informativeText = "\(bytes(size)). You can put it back from the Trash until you empty it."
        a.addButton(withTitle: "Move to Trash")
        a.addButton(withTitle: "Cancel")
        guard a.runModal() == .alertFirstButtonReturn else { return }
        run(key, "trash")
    }

    private func measure(_ key: String) { run(key, "measure") }

    private func run(_ key: String, _ action: String) {
        Task {
            do { try await store.client.storageAct(key, action) } catch { store.lastError = error.localizedDescription }
            await load()
            await browse(path)
        }
    }

    fileprivate struct EntryRow: View {
        let entry: StorageListing.Entry
        let maxSize: Int
        let open: () -> Void
        let measure: () -> Void
        let trash: () -> Void

        var body: some View {
            HStack(spacing: 10) {
                Image(systemName: entry.private != nil ? "lock.fill" : entry.package ? "shippingbox"
                      : entry.kind == "dir" ? "folder.fill" : entry.kind == "link" ? "arrow.turn.up.right" : "doc")
                    .foregroundStyle(entry.kind == "dir" && entry.private == nil ? Color.accentColor : .secondary)
                    .frame(width: 18)
                if entry.isFolder {
                    Button(action: open) { Text(entry.name).fontWeight(.semibold).lineLimit(1).truncationMode(.middle) }
                        .buttonStyle(.plain)
                } else {
                    Text(entry.name).lineLimit(1).truncationMode(.middle)
                    if entry.private == "app-data" {
                        Text("other apps' data, not scanned").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 8)
                if entry.private == "ask" {
                    Button("Measure", action: measure).controlSize(.small)
                } else {
                    ProgressView(value: Double(entry.size), total: Double(maxSize)).frame(width: 120)
                    Text(entry.private != nil ? "—" : entry.kind == "dir" && !entry.measured ? "…" : bytes(entry.size))
                        .monospacedDigit().fontWeight(.semibold).frame(width: 80, alignment: .trailing)
                }
                HStack(spacing: 6) {
                    Button("Show") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: entry.path)]) }
                    if entry.blocked == nil { Button("Trash", action: trash) }
                }
                .controlSize(.small)
                .frame(width: 120, alignment: .trailing)
            }
            .padding(.vertical, 5)
            .contentShape(Rectangle())
            .help(entry.blocked ?? entry.path)
        }
    }
}

private struct FinderCard: View {
    let finder: StorageReport.Finder
    let report: StorageReport
    let act: (StorageReport.Item, String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text(finder.title).font(.headline)
                Spacer()
                if let t = finder.total, t > 0 { Text(bytes(t)).foregroundStyle(.secondary) }
                let bulk = finder.items.filter { $0.bulk && $0.blocked == nil }
                if report.running["finder:\(finder.id)"] != nil {
                    ProgressView().controlSize(.small)
                } else if bulk.count > 1 {
                    Button("Move All to Trash") {
                        act(StorageReport.Item(key: "finder:\(finder.id)", path: "", label: "all \(bulk.count) items",
                                               size: finder.bulk ?? 0, detail: "", bulk: true, blocked: nil, actions: ["trash"]), "trash")
                    }
                }
            }
            if let m = finder.message {
                Text(m).foregroundStyle(.secondary)
                if let ask = finder.ask, report.running["private:\(ask)"] == nil {
                    Button("Measure \(ask)") { act(StorageReport.Item(key: "private:\(ask)", path: "", label: ask, size: 0, detail: "",
                                                                     bulk: false, blocked: nil, actions: ["measure"]), "measure") }
                }
            } else if finder.items.isEmpty {
                Text(report.scannedAt == nil ? "Scanning…" : "Nothing here.").foregroundStyle(.secondary)
            } else {
                VStack(spacing: 0) {
                    ForEach(Array(finder.items.prefix(12).enumerated()), id: \.element.id) { i, item in
                        if i > 0 { Divider() }
                        row(item)
                    }
                }
                if finder.items.count > 12 {
                    Text("and \(finder.items.count - 12) more").font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .card()
    }

    private func row(_ item: StorageReport.Item) -> some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(item.label).fontWeight(.semibold).lineLimit(1).truncationMode(.middle)
                Text(item.detail).font(.caption).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer(minLength: 8)
            Text(bytes(item.size)).fontWeight(.semibold).monospacedDigit()
            if report.running[item.key] != nil {
                ProgressView().controlSize(.small)
            } else {
                if item.actions.contains("reveal") { Button("Show") { act(item, "reveal") } }
                if let why = item.blocked {
                    Text(why).font(.caption).foregroundStyle(.secondary).frame(maxWidth: 170, alignment: .trailing)
                } else if item.actions.contains("empty") {
                    Button("Empty Trash") { act(item, "empty") }.foregroundStyle(.red)
                } else if item.actions.contains("trash") {
                    Button("Move to Trash") { act(item, "trash") }
                }
            }
        }
        .padding(.vertical, 7)
    }
}

private func duration(_ s: Int) -> String { s < 60 ? "\(s)s" : "\(s / 60)m \(String(format: "%02d", s % 60))s" }

/// The scan's progress bar: bytes measured against the last scan's total (indeterminate on the first scan).
private struct ScanProgressView: View {
    let p: StorageReport.Progress

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if let f = p.fraction {
                ProgressView(value: f).animation(.easeOut(duration: 0.8), value: f)
            } else {
                ProgressView().progressViewStyle(.linear)
            }
            HStack(spacing: 10) {
                Group {
                    if p.phase == "finding" {
                        Text("Looking for things to clean up…")
                    } else if p.phase == "changes" {
                        Text("Asking macOS which folders changed since the last scan…")
                    } else if p.phase == "delta" {
                        Text("Re-measuring changed folders (\(min((p.step ?? 0) + 1, p.of ?? 0)) of \(p.of ?? 0)) ")
                            + Text(p.current ?? "").fontWeight(.semibold)
                    } else {
                        Text("Measuring ") + Text(p.current ?? "").fontWeight(.semibold)
                            + Text(" · \(bytes(p.done))" + (p.expected.map { " of about \(bytes($0))" } ?? " so far"))
                    }
                }
                .lineLimit(1).truncationMode(.middle)
                Spacer(minLength: 8)
                Text((p.fraction.map { "\(Int(($0 * 100).rounded()))% · " } ?? "") + "\(duration(p.elapsed)) elapsed"
                     + (p.eta.map { " · about \(duration($0)) left" } ?? ""))
                    .monospacedDigit()
            }
            .font(.caption).foregroundStyle(.secondary)
        }
        .padding(.top, 2)
    }
}

private func lastScanText(_ l: StorageReport.LastScan) -> String {
    let t = duration(Int(l.seconds.rounded()))
    switch l.kind {
    case "delta": return l.changed == 0 ? "nothing had changed" : "\(l.changed) changed folder\(l.changed == 1 ? "" : "s") re-measured in \(t)"
    case "folder": return "one folder re-measured in \(t)"
    default: return "full scan in \(t)"
    }
}
