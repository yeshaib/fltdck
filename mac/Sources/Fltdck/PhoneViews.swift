import AppKit
import SwiftUI

// MARK: - Models (/api/phone, /api/tailscale/serve)

struct TailscaleInfo: Decodable {
    let installed: Bool
    let running: Bool
    let dnsName: String?
    let httpsAvailable: Bool
    let serveUrl: String?
    let directUrl: String?
}

struct PhoneInfo: Decodable {
    struct Links: Decodable {
        let tailscaleHttps: String?
        let tailscale: String?
        let lan: String?
    }
    let tokenSet: Bool
    let listeningOnNetwork: Bool
    let tailscale: TailscaleInfo
    let links: Links
}

struct ServeError: LocalizedError {
    let message: String
    let approveURL: String?
    var errorDescription: String? { message }
}

extension APIClient {
    func phone(refresh: Bool = false) async throws -> PhoneInfo {
        var req = URLRequest(url: baseURL.appending(path: "api/phone").appending(queryItems: refresh ? [.init(name: "refresh", value: "1")] : []),
                             timeoutInterval: 20)
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
            let detail = (try? JSONSerialization.jsonObject(with: data) as? [String: Any])?["detail"] as? String
            throw APIError(message: detail ?? "Phone links are only available on the computer running fltdck.")
        }
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return try d.decode(PhoneInfo.self, from: data)
    }

    func setTailscaleServe(_ on: Bool) async throws {
        var req = URLRequest(url: baseURL.appending(path: "api/tailscale/serve"), timeoutInterval: 40)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        if let token, !token.isEmpty { req.setValue(token, forHTTPHeaderField: "X-Token") }
        req.httpBody = try JSONSerialization.data(withJSONObject: ["on": on])
        let (data, resp) = try await URLSession.shared.data(for: req)
        guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            throw ServeError(message: obj["detail"] as? String ?? "tailscale serve failed", approveURL: obj["approve_url"] as? String)
        }
    }
}

// MARK: - Settings → Phone

struct PhoneSettings: View {
    @Environment(Store.self) private var store
    @State private var info: PhoneInfo?
    @State private var error: String?
    @State private var busy = false
    @State private var qr: (title: String, url: String)?

    var body: some View {
        Form {
            if let info {
                Section {
                    tailscaleLine(info.tailscale)
                    if !info.tokenSet {
                        Label("Set server.token in the config to open fltdck on other devices.", systemImage: "exclamationmark.triangle")
                            .foregroundStyle(.orange)
                    } else if !info.listeningOnNetwork && info.tailscale.serveUrl == nil {
                        Text("fltdck only listens on this Mac (server.host 127.0.0.1). Set up HTTPS below, or set server.host to 0.0.0.0.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Section("Open on your phone") {
                    link("Tailscale (HTTPS)", info.links.tailscaleHttps, "Private to your tailnet; works from anywhere.")
                    link("Tailscale", info.links.tailscale, "Works from anywhere your phone is on Tailscale.")
                    link("Home network", info.links.lan, "Only on the same Wi-Fi.")
                    if info.links.tailscaleHttps == nil && info.links.tailscale == nil && info.links.lan == nil {
                        Text("No link yet: see above.").foregroundStyle(.secondary)
                    }
                    Text("Opens a simple phone page: Claude sessions with Remote Control links, Docker apps, failing builds and repos that need you. Scan once; the phone remembers the sign-in. The QR code contains your access token.")
                        .font(.caption).foregroundStyle(.secondary)
                }
                if info.tailscale.running {
                    Section("HTTPS with tailscale serve") {
                        if info.tailscale.serveUrl != nil {
                            HStack {
                                Label("On", systemImage: "lock.fill").foregroundStyle(.green)
                                Spacer()
                                Button("Turn Off") { serve(false) }.disabled(busy)
                            }
                        } else {
                            HStack {
                                Text(info.tailscale.httpsAvailable ? "Gives fltdck a private https:// address on your tailnet."
                                     : "Needs HTTPS Certificates on in the Tailscale admin console (DNS page). You'll be guided.")
                                    .font(.caption).foregroundStyle(.secondary)
                                Spacer()
                                Button("Set Up") { serve(true) }.disabled(busy || !info.tokenSet)
                            }
                        }
                        if busy { ProgressView().controlSize(.small) }
                    }
                }
            } else if let error {
                Text(error).foregroundStyle(.secondary)
            } else {
                ProgressView()
            }
            if let error, info != nil {
                Text(error).foregroundStyle(.red).font(.caption).textSelection(.enabled)
            }
        }
        .formStyle(.grouped)
        .task { await load() }
        .sheet(isPresented: Binding(get: { qr != nil }, set: { if !$0 { qr = nil } })) {
            if let qr { QRSheet(title: qr.title, url: qr.url, note: "Scan with your phone's camera.") }
        }
    }

    @ViewBuilder private func tailscaleLine(_ ts: TailscaleInfo) -> some View {
        if !ts.installed {
            HStack {
                Text("Tailscale isn't installed. Install it on this Mac and your phone to open fltdck from anywhere.")
                Spacer()
                Button("Get Tailscale") { Actions.openURL("https://tailscale.com/download") }
            }
        } else if !ts.running {
            Text("Tailscale is installed but not connected. Open the Tailscale app and connect.")
        } else {
            LabeledContent("Tailscale", value: ts.dnsName ?? "connected")
        }
    }

    @ViewBuilder private func link(_ title: String, _ url: String?, _ note: String) -> some View {
        if let url {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).fontWeight(.medium)
                    Text(url.replacingOccurrences(of: #"token=[^&]+"#, with: "token=…", options: .regularExpression))
                        .font(.caption.monospaced()).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                    Text(note).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                Button("QR Code") { qr = (title, url) }
                Button("Copy") { Actions.copyPath(url) }
            }
        }
    }

    private func load(refresh: Bool = false) async {
        do { info = try await store.client.phone(refresh: refresh); error = nil } catch { self.error = error.localizedDescription }
    }

    private func serve(_ on: Bool) {
        busy = true
        Task {
            do {
                try await store.client.setTailscaleServe(on)
                error = nil
            } catch let e as ServeError {
                error = e.message
                if let u = e.approveURL { Actions.openURL(u) }
            } catch {
                self.error = error.localizedDescription
            }
            await load(refresh: true)
            busy = false
        }
    }
}

struct QRSheet: View {
    @Environment(\.dismiss) private var dismiss
    let title: String
    let url: String
    var note: String? = nil

    var body: some View {
        VStack(spacing: 12) {
            Text(title).font(.headline)
            if let img = QRCode.image(for: url, size: 240) {
                Image(nsImage: img).interpolation(.none).resizable().frame(width: 240, height: 240)
                    .padding(10).background(.white, in: RoundedRectangle(cornerRadius: 10))
            }
            if let note { Text(note).font(.caption).foregroundStyle(.secondary) }
            HStack {
                Button("Copy Link") { Actions.copyPath(url) }
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
    }
}
