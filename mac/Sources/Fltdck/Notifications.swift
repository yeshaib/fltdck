import AppKit
import SwiftUI
import UserNotifications

// MARK: - Models (/api/events, /api/integrations)

struct FltdckEvent: Decodable, Identifiable {
    let seq: Int
    let id: String
    let type: String
    let ts: String
    let title: String
    let text: String
}

struct EventsResponse: Decodable {
    let events: [FltdckEvent]
    let lastSeq: Int
}

struct IntegrationsInfo: Decodable {
    struct Hook: Decodable, Identifiable {
        let name: String
        let url: String
        let enabled: Bool
        let events: [String]
        let signed: Bool
        var id: String { name }
    }
    struct Delivery: Decodable, Identifiable {
        let webhook: String
        let event: String
        let eventId: String
        let at: String
        let status: Int?
        let ok: Bool
        let error: String?
        var id: String { eventId + webhook }
    }
    let webhooks: [Hook]
    let deliveries: [Delivery]
    let digestTime: String?
}

extension APIClient {
    private func get<T: Decodable>(_ path: String, method: String = "GET") async throws -> T {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        var req = URLRequest(url: URL(string: path, relativeTo: baseURL)!, timeoutInterval: 8)
        req.httpMethod = method
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else { throw APIError(message: "HTTP error for \(path)") }
        return try d.decode(T.self, from: data)
    }

    func events(after: Int) async throws -> EventsResponse { try await get("api/events?after=\(after)") }
    func integrations() async throws -> IntegrationsInfo { try await get("api/integrations") }
    func sendTestEvent() async throws { let _: [String: AnyDecodable] = try await get("api/integrations/test", method: "POST") }
}

/// Accepts any JSON value (for responses we only need to succeed).
struct AnyDecodable: Decodable {
    init(from decoder: Decoder) throws {}
}

// MARK: - Notifier

/// Turns backend events into macOS notifications, per the user's choices in Settings → Notifications.
@MainActor
final class Notifier: NSObject, UNUserNotificationCenterDelegate {
    static let shared = Notifier()
    static let enabledKey = "notificationsEnabled"
    static let offTypesKey = "notificationsOffTypes"

    /// Event types the app offers, with labels and defaults (uncommitted is noisy, digest goes to Telegram).
    static let types: [(type: String, label: String, defaultOn: Bool)] = [
        ("claude.waiting", "Claude finished and is waiting for you", true),
        ("claude.remote_lost", "A session lost Remote Control", true),
        ("remote.host_failed", "A Remote Control host needs you", true),
        ("remote.host_restarted", "A Remote Control host reconnected", false),
        ("claude.remote_restored", "A session's Remote Control came back", false),
        ("ci.failed", "A watched build fails", true),
        ("pr.review_requested", "Someone requests your review", true),
        ("pr.reviewed", "Your PR is approved or needs changes", true),
        ("ci.fixed", "A broken build passes again", false),
        ("docker.crashed", "A Docker container crashes or keeps restarting", true),
        ("docker.unhealthy", "A Docker container fails its health check", true),
        ("docker.recovered", "A Docker container is healthy again", false),
        ("disk.reclaimable", "Lots of disk space can be freed", true),
        ("disk.low", "The disk is almost full", true),
        ("repo.not_backed_up", "A repo isn't backed up", true),
        ("repo.conflict", "Merge conflicts", true),
        ("repo.unpushed", "Unpushed commits", true),
        ("repo.behind", "Behind its remote", true),
        ("github.pushed_elsewhere", "New pushes to a repo not on this Mac", true),
        ("repo.uncommitted", "Uncommitted changes (noisy)", false),
        ("digest.daily", "Daily summary", false),
        ("fltdck.test", "Test events", true),
    ]

    /// Only bundled builds can post notifications (a bare `swift run` binary has no bundle id).
    var isAvailable: Bool { Bundle.main.bundleIdentifier != nil && Bundle.main.bundlePath.hasSuffix(".app") }

    private var center: UNUserNotificationCenter? { isAvailable ? .current() : nil }

    func setUp() {
        center?.delegate = self
    }

    func requestPermission() async -> Bool {
        guard let center else { return false }
        return (try? await center.requestAuthorization(options: [.alert, .sound])) ?? false
    }

    func isOn(_ type: String) -> Bool {
        let d = UserDefaults.standard
        guard d.object(forKey: Self.enabledKey) as? Bool ?? true else { return false }
        if let off = d.string(forKey: Self.offTypesKey) {
            return !off.split(separator: ",").contains(Substring(type))
        }
        return Self.types.first { $0.type == type }?.defaultOn ?? true
    }

    /// A one-off notification from the app itself (e.g. "Cloned x"), shown when notifications are on.
    func notify(title: String, body: String) {
        guard let center, UserDefaults.standard.object(forKey: Self.enabledKey) as? Bool ?? true else { return }
        let content = UNMutableNotificationContent()
        content.title = title
        content.body = body
        center.add(UNNotificationRequest(identifier: UUID().uuidString, content: content, trigger: nil))
    }

    func post(_ e: FltdckEvent) {
        guard let center, isOn(e.type) else { return }
        let content = UNMutableNotificationContent()
        content.title = e.title
        content.body = e.text
        content.threadIdentifier = e.type
        content.sound = e.type == "claude.waiting" ? .default : nil
        center.add(UNNotificationRequest(identifier: e.id, content: content, trigger: nil))
    }

    // Show banners even while fltdck is the frontmost app.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .sound])
    }

    // Clicking a notification opens the main window.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping () -> Void) {
        Task { @MainActor in
            NSApp.activate()
            NSApp.windows.first { $0.identifier?.rawValue == "main" || $0.title == "fltdck" }?.makeKeyAndOrderFront(nil)
        }
        completionHandler()
    }
}

// MARK: - Settings tab

struct NotificationSettings: View {
    @Environment(Store.self) private var store
    @AppStorage(Notifier.enabledKey) private var enabled = true
    @AppStorage(Notifier.offTypesKey) private var offTypes: String = Notifier.types.filter { !$0.defaultOn }
        .map(\.type).joined(separator: ",")
    @State private var integrations: IntegrationsInfo?
    @State private var testState: String?

    var body: some View {
        Form {
            Section {
                Toggle("Show macOS notifications", isOn: $enabled)
                    .onChange(of: enabled) { if enabled { Task { _ = await Notifier.shared.requestPermission() } } }
                if !Notifier.shared.isAvailable {
                    Text("Notifications need the app to be in your Applications folder.")
                        .font(.caption).foregroundStyle(.orange)
                }
            }
            Section("Notify me when") {
                ForEach(Notifier.types, id: \.type) { t in
                    Toggle(t.label, isOn: Binding(
                        get: { !offTypes.split(separator: ",").contains(Substring(t.type)) },
                        set: { on in
                            var off = Set(offTypes.split(separator: ",").map(String.init))
                            if on { off.remove(t.type) } else { off.insert(t.type) }
                            offTypes = off.sorted().joined(separator: ",")
                        }
                    ))
                    .disabled(!enabled)
                }
            }
            Section("Webhooks (n8n)") {
                if let info = integrations {
                    if info.webhooks.isEmpty { Text("None configured in config.yaml").foregroundStyle(.secondary) }
                    ForEach(info.webhooks) { h in
                        HStack {
                            Circle().fill(h.enabled ? Color.green : Color.secondary).frame(width: 8, height: 8)
                            VStack(alignment: .leading) {
                                Text(h.name).fontWeight(.medium)
                                Text(h.url).font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1)
                            }
                            Spacer()
                            if let last = info.deliveries.first(where: { $0.webhook == h.name }) {
                                Text(last.ok ? "last: OK" : "last: \(last.error ?? "failed")")
                                    .font(.caption).foregroundStyle(last.ok ? .green : .red)
                            } else {
                                Text(h.enabled ? "no deliveries yet" : "disabled").font(.caption).foregroundStyle(.secondary)
                            }
                        }
                    }
                    if let t = info.digestTime { Text("Daily summary at \(t)").font(.caption).foregroundStyle(.secondary) }
                } else {
                    Text("Loading…").foregroundStyle(.secondary)
                }
                HStack {
                    Button("Send Test Event") {
                        Task {
                            testState = "Sending…"
                            do {
                                try await store.client.sendTestEvent()
                                testState = "Sent. It should arrive here and at enabled webhooks within ~10s."
                                try? await Task.sleep(for: .seconds(4))
                                integrations = try? await store.client.integrations()
                            } catch {
                                testState = "Failed: \(error.localizedDescription)"
                            }
                        }
                    }
                    if let testState { Text(testState).font(.caption).foregroundStyle(.secondary) }
                }
                Text("Webhooks are set in config.yaml under integrations.webhooks. Restart the service after editing.")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .formStyle(.grouped)
        .task { integrations = try? await store.client.integrations() }
    }
}
