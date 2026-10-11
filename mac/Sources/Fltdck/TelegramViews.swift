import SwiftUI

struct TelegramStatus: Decodable {
    let configured: Bool
    let tokenHint: String?
    let chatId: Int?
    let chatName: String?
    let enabled: Bool
    let events: [String]?
    let polling: Bool
    let error: String?
    let bot: String?
}

struct TelegramChat: Decodable {
    let chatId: Int
    let name: String?
    let username: String?
}

extension APIClient {
    private func tg<T: Decodable>(_ path: String, method: String = "GET", json: [String: Any]? = nil) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: 30)
        req.httpMethod = method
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
    func telegramStatus() async throws -> TelegramStatus { try await tg("api/telegram") }
    func telegramSetToken(_ t: String) async throws { let _: [String: String?] = try await tg("api/telegram/token", method: "POST", json: ["token": t]) }
    func telegramDetect() async throws -> TelegramChat { try await tg("api/telegram/detect", method: "POST") }
    func telegramSetChat(_ c: TelegramChat) async throws -> TelegramStatus {
        try await tg("api/telegram/chat", method: "POST", json: ["chat_id": c.chatId, "name": c.name ?? ""])
    }
    func telegramUpdate(enabled: Bool? = nil, events: [String]? = nil) async throws -> TelegramStatus {
        var body: [String: Any] = [:]
        if let enabled { body["enabled"] = enabled }
        if let events { body["events"] = events }
        return try await tg("api/telegram", method: "PUT", json: body)
    }
}

struct TelegramSettings: View {
    @Environment(Store.self) private var store
    @State private var status: TelegramStatus?
    @State private var token = ""
    @State private var found: TelegramChat?
    @State private var busy = false
    @State private var message: String?
    @State private var error: String?

    /// Same defaults the backend uses for webhooks: everything but the noisy ones.
    private static let defaultOff: Set<String> = ["repo.uncommitted", "claude.remote_restored", "remote.host_restarted", "ci.fixed"]

    var body: some View {
        Form {
            Section {
                step(1, "Create a bot", done: status?.configured == true,
                     detail: status?.configured == true ? "Connected to @\(status?.bot ?? "your bot") (token \(status?.tokenHint ?? ""))"
                                                        : "In Telegram, message @BotFather, send /newbot, and copy the token it gives you. Use a new bot just for fltdck, not Hermes's.") {
                    Button("Open BotFather") { Actions.openURL("https://t.me/BotFather") }
                }
                if status?.configured != true || !token.isEmpty {
                    HStack {
                        SecureField("Bot token", text: $token)
                        Button("Connect") { run { try await store.client.telegramSetToken(token); token = ""; message = "Bot connected." } }
                            .disabled(token.isEmpty || busy)
                    }
                }
                step(2, "Link your chat", done: status?.chatId != nil,
                     detail: status?.chatId != nil ? "Sending to \(status?.chatName ?? "your chat")."
                        : "Send any message to @\(status?.bot ?? "your bot") in Telegram, then click Find My Chat.") {
                    Button("Find My Chat") { run { found = try await store.client.telegramDetect() } }
                        .disabled(status?.configured != true || busy)
                }
                if let f = found, status?.chatId != f.chatId {
                    HStack {
                        Text("Found: \(f.name ?? "") \(f.username.map { "(@\($0))" } ?? "")").fontWeight(.medium)
                        Spacer()
                        Button("Use This Chat") { run { status = try await store.client.telegramSetChat(f); found = nil; message = "Linked. Check Telegram for a welcome message." } }
                    }
                }
            } header: { Text("Setup") } footer: {
                Text("fltdck asks Telegram for new messages every few seconds (long polling), so nothing on this Mac is exposed to the internet. Only your linked chat can press buttons or send commands.")
            }

            if status?.chatId != nil {
                Section("Delivery") {
                    Toggle("Send alerts to Telegram", isOn: Binding(
                        get: { status?.enabled ?? false },
                        set: { v in run { status = try await store.client.telegramUpdate(enabled: v) } }))
                    HStack {
                        Circle().fill(status?.error == nil && status?.polling == true ? Color.green : .orange).frame(width: 8, height: 8)
                        Text(status?.error ?? (status?.polling == true ? "Listening for button presses and commands" : "Not listening"))
                            .font(.caption).foregroundStyle(status?.error == nil ? Color.secondary : Color.orange)
                    }
                    Button("Send Test Message") {
                        run { try await store.client.sendTestEvent(); message = "Sent. It has a button to try." }
                    }
                    Text("In the chat: /status · /hosts · /rc <repo> · /fetch")
                        .font(.caption).foregroundStyle(.secondary)
                }
                Section("Alerts to send") {
                    ForEach(Notifier.types.filter { $0.type != "fltdck.test" }, id: \.type) { t in
                        Toggle(t.label, isOn: Binding(get: { selected.contains(t.type) }, set: { on in
                            var s = selected
                            if on { s.insert(t.type) } else { s.remove(t.type) }
                            run { status = try await store.client.telegramUpdate(events: Array(s)) }
                        }))
                    }
                }
            }
            if let message { Text(message).font(.caption).foregroundStyle(.green) }
            if let error { Text(error).font(.caption).foregroundStyle(.red).textSelection(.enabled) }
        }
        .formStyle(.grouped)
        .task { await reload() }
    }

    private var selected: Set<String> {
        if let e = status?.events { return Set(e) }
        return Set(Notifier.types.map(\.type)).subtracting(Self.defaultOff).subtracting(["fltdck.test"])
    }

    @ViewBuilder
    private func step(_ n: Int, _ title: String, done: Bool, detail: String, @ViewBuilder action: () -> some View) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: done ? "checkmark.circle.fill" : "\(n).circle").font(.title2).foregroundStyle(done ? .green : .secondary)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).fontWeight(.medium)
                Text(detail).font(.caption).foregroundStyle(.secondary)
            }
            Spacer()
            if !done { action() }
        }
    }

    private func run(_ work: @escaping () async throws -> Void) {
        Task {
            busy = true; error = nil; message = nil
            defer { busy = false }
            do { try await work() } catch { self.error = error.localizedDescription }
            await reload()
        }
    }

    private func reload() async {
        if let s = try? await store.client.telegramStatus() { status = s }
    }
}
