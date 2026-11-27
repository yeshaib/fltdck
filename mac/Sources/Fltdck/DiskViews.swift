import AppKit
import SwiftUI

// MARK: - Models (/api/disk)

struct DiskReport: Decodable {
    struct Space: Decodable { let total: Int; let used: Int; let free: Int }
    struct Item: Decodable, Identifiable {
        let key: String
        let label: String
        let size: Int
        let reclaimable: Int
        let actions: [String]
        let detail: String
        let bulk: Bool
        let blocked: String?
        struct Meta: Decodable { let wipeFrees: Int? }
        let meta: Meta?
        var id: String { key }
        var wipeFrees: Int? { meta?.wipeFrees }
    }
    struct Area: Decodable, Identifiable {
        let id: String
        let title: String
        let available: Bool
        let message: String?
        let footprint: Int?
        let items: [Item]
        let reclaimable: Int?
        let listed: Int?
    }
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
    struct Thresholds: Decodable { let alertReclaimable: Double; let lowDisk: Double }
    struct Progress: Decodable {
        struct Scan: Decodable { let area: String; let title: String; let index: Int; let of: Int; let fraction: Double; let elapsed: Int }
        struct Step: Decodable { let step: String; let label: String; let elapsed: Int; let freed: Int; let expected: Int?; let fraction: Double? }
        let scan: Scan?
        let items: [String: Step]
    }

    let scannedAt: String?
    let scanning: Bool
    let disk: Space
    let areas: [Area]
    let reclaimable: Int
    let running: [String: String]
    let progress: Progress?
    let results: [Result]
    let thresholds: Thresholds

    var listed: Int { areas.compactMap(\.listed).reduce(0, +) }
}

extension APIClient {
    private func diskRequest<T: Decodable>(_ path: String, method: String = "GET", body: [String: String]? = nil) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: 30)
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

    func disk() async throws -> DiskReport { try await diskRequest("api/disk") }
    func diskRescan() async throws { let _: [String: Bool] = try await diskRequest("api/disk/scan", method: "POST") }
    func diskClean(_ key: String, _ action: String) async throws {
        let _: [String: AnyDecodable] = try await diskRequest("api/disk/clean", method: "POST", body: ["key": key, "action": action])
    }
}

private func bytes(_ n: Int) -> String {
    n <= 0 ? "—" : ByteCountFormatter.string(fromByteCount: Int64(n), countStyle: .file)
}

private let areaColor: [String: Color] = ["docker": .blue, "xcode": .purple, "android": .green, "caches": .orange]

// MARK: - View

/// Sidebar → This Mac → Disk & Cleanup.
struct DiskView: View {
    @Environment(Store.self) private var store
    @State private var report: DiskReport?
    @State private var error: String?

    var body: some View {
        Group {
            if let r = report {
                ScrollView {
                    VStack(alignment: .leading, spacing: 16) {
                        header(r)
                        EqualColumns(minWidth: 380, spacing: 16) {
                            ForEach(r.areas) { AreaCard(area: $0, report: r, act: act) }
                        }
                        if !r.results.isEmpty { results(r) }
                    }
                    .padding(20)
                }
                .background(Color(nsColor: .windowBackgroundColor))
            } else if let error {
                ContentUnavailableView("Disk Info Unavailable", systemImage: "internaldrive", description: Text(error))
            } else {
                ProgressView("Measuring disk usage…")
            }
        }
        .task {
            while !Task.isCancelled {
                await load()
                let busy = report.map { $0.scanning || !$0.running.isEmpty } ?? true
                try? await Task.sleep(for: .seconds(busy ? 1.5 : 30))
            }
        }
    }

    private func load() async {
        do { report = try await store.client.disk(); error = nil } catch { self.error = error.localizedDescription }
    }

    private func header(_ r: DiskReport) -> some View {
        let used = Double(r.disk.total - r.disk.free), total = Double(max(r.disk.total, 1))
        return VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .bottom) {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(bytes(r.reclaimable)).font(.system(size: 28, weight: .bold)).monospacedDigit()
                        Text("can be freed safely").foregroundStyle(.secondary)
                    }
                    Text("plus \(bytes(r.listed)) in simulators, emulators, volumes and stopped containers you can pick below")
                        .font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
                VStack(alignment: .trailing, spacing: 2) {
                    Text("\(bytes(r.disk.free)) free of \(bytes(r.disk.total))").fontWeight(.semibold)
                    if r.scanning {
                        HStack(spacing: 4) { ProgressView().controlSize(.mini); Text("Scanning…") }.font(.caption).foregroundStyle(.secondary)
                    } else if let d = ISODate.parse(r.scannedAt) {
                        Text("Scanned \(d.relative)").font(.caption).foregroundStyle(.secondary)
                    }
                }
                Button("Rescan") { Task { try? await store.client.diskRescan(); try? await Task.sleep(for: .seconds(0.5)); await load() } }
                    .disabled(r.scanning)
            }
            GeometryReader { g in
                HStack(spacing: 0) {
                    Rectangle().fill(Color.secondary.opacity(0.35))
                        .frame(width: g.size.width * max(0, used - Double(r.reclaimable)) / total)
                    ForEach(r.areas.filter { ($0.reclaimable ?? 0) > 0 }) { a in
                        Rectangle().fill(areaColor[a.id] ?? .gray).frame(width: g.size.width * Double(a.reclaimable ?? 0) / total)
                            .help("\(a.title): \(bytes(a.reclaimable ?? 0)) safe to clean")
                    }
                    Spacer(minLength: 0)
                }
                .background(Color.secondary.opacity(0.12))
                .clipShape(Capsule())
            }
            .frame(height: 10)
            HStack(spacing: 14) {
                ForEach(r.areas.filter { ($0.reclaimable ?? 0) > 0 }) { a in
                    HStack(spacing: 5) {
                        Circle().fill(areaColor[a.id] ?? .gray).frame(width: 8, height: 8)
                        Text("\(a.title) \(bytes(a.reclaimable ?? 0))")
                    }
                }
            }
            .font(.caption).foregroundStyle(.secondary)
            if let s = r.progress?.scan {
                VStack(alignment: .leading, spacing: 4) {
                    ProgressView(value: s.fraction).animation(.easeOut(duration: 0.6), value: s.fraction)
                    (Text("Checking ") + Text(s.title).fontWeight(.semibold) + Text(" (\(s.index + 1) of \(s.of)) · \(duration(s.elapsed))"))
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(16)
        .card()
    }

    private func results(_ r: DiskReport) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Recent cleanups").font(.headline)
            ForEach(r.results) { x in
                HStack(spacing: 10) {
                    Image(systemName: x.ok ? "checkmark.circle.fill" : "xmark.octagon.fill").foregroundStyle(x.ok ? .green : .red)
                    VStack(alignment: .leading, spacing: 1) {
                        Text("\(x.label) · \(actionLabel(x.action))").fontWeight(.medium)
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

    /// Confirm, then start the cleanup on the service; the screen polls until it finishes.
    private func act(_ item: DiskReport.Item, _ action: String) {
        let a = NSAlert()
        switch action {
        case "clean":
            a.messageText = "Clean \(item.label)?"
            a.informativeText = "Frees about \(bytes(item.reclaimable)). It's rebuilt or downloaded again when needed."
        case "erase":
            a.messageText = "Erase \(item.label)?"
            a.informativeText = "It goes back to a fresh simulator: its apps and data are deleted."
        case "wipe":
            a.messageText = "Wipe the data of \(item.label)?"
            a.informativeText = "Its apps and data are deleted (frees about \(bytes(item.wipeFrees ?? 0))). The emulator stays."
        default:
            a.messageText = "Delete \(item.label)?"
            a.informativeText = "This removes it permanently and frees about \(bytes(item.reclaimable)). It can't be undone."
            a.alertStyle = .critical
        }
        a.addButton(withTitle: actionLabel(action))
        a.addButton(withTitle: "Cancel")
        if action == "delete" { a.buttons.first?.hasDestructiveAction = true }
        guard a.runModal() == .alertFirstButtonReturn else { return }
        Task {
            do { try await store.client.diskClean(item.key, action) } catch { store.lastError = error.localizedDescription }
            await load()
        }
    }
}

private func duration(_ s: Int) -> String { s < 60 ? "\(s)s" : "\(s / 60)m \(String(format: "%02d", s % 60))s" }

/// One running cleanup: its step, space freed so far and time; the bar fills as space comes back.
private struct StepProgress: View {
    let p: DiskReport.Progress.Step

    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            if let f = p.fraction {
                ProgressView(value: f).animation(.easeOut(duration: 0.6), value: f)
            } else {
                ProgressView().progressViewStyle(.linear)
            }
            Text("\(p.label)… " + (p.freed > 0 ? "\(bytes(p.freed))" + (p.expected.map { " of about \(bytes($0))" } ?? "") + " freed · " : "")
                 + duration(p.elapsed))
                .font(.caption).foregroundStyle(.secondary).monospacedDigit()
        }
        .padding(.top, 2)
    }
}

private func actionLabel(_ a: String) -> String {
    ["clean": "Clean", "erase": "Erase", "wipe": "Wipe Data", "delete": "Delete"][a] ?? a.capitalized
}

private struct AreaCard: View {
    let area: DiskReport.Area
    let report: DiskReport
    let act: (DiskReport.Item, String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Circle().fill(areaColor[area.id] ?? .gray).frame(width: 9, height: 9)
                Text(area.title).font(.headline)
                Spacer()
                if let f = area.footprint { Text("\(bytes(f)) on disk").font(.callout).foregroundStyle(.secondary) }
            }
            if !area.available {
                Text(area.message ?? "Not available.").foregroundStyle(.secondary)
            } else if area.items.isEmpty {
                Text("Nothing to clean.").foregroundStyle(.secondary)
            } else {
                let bulk = area.items.filter(\.bulk), pick = area.items.filter { !$0.bulk }
                rows(bulk)
                if !pick.isEmpty {
                    Text("PICK INDIVIDUALLY (\(bytes(area.listed ?? 0)))").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                        .padding(.top, 4)
                    rows(pick)
                }
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, alignment: .topLeading)
        .card()
    }

    private func rows(_ items: [DiskReport.Item]) -> some View {
        VStack(spacing: 0) {
            ForEach(Array(items.enumerated()), id: \.element.id) { i, item in
                if i > 0 { Divider() }
                HStack(spacing: 10) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(item.label).fontWeight(.semibold).lineLimit(2)
                        Text(item.detail).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                        if report.running[item.key] != nil, let p = report.progress?.items[item.key] { StepProgress(p: p) }
                    }
                    Spacer(minLength: 8)
                    Text(bytes(item.reclaimable)).fontWeight(.semibold).monospacedDigit()
                    if let running = report.running[item.key] {
                        HStack(spacing: 4) { ProgressView().controlSize(.small); Text("\(actionLabel(running))…") }
                            .font(.caption).foregroundStyle(.secondary)
                    } else if let why = item.blocked {
                        Text(why).font(.caption).foregroundStyle(.secondary).frame(maxWidth: 150, alignment: .trailing)
                    } else {
                        ForEach(item.actions, id: \.self) { a in
                            Button(actionLabel(a)) { act(item, a) }
                                .tint(a == "delete" ? .red : nil)
                                .foregroundStyle(a == "delete" ? Color.red : Color.primary)
                        }
                    }
                }
                .padding(.vertical, 7)
            }
        }
    }
}
