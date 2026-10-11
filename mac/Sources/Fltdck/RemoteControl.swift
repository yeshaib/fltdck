import AppKit
import CoreImage.CIFilterBuiltins
import SwiftUI

// MARK: - Models (/api/claude/setup, /api/remote/hosts)

struct ClaudeSetup: Decodable {
    let installed: Bool
    let path: String?
    let version: String?
    let eligible: Bool?
    let eligibleDetail: String?
    let remoteControlAtStartup: Bool?
    let homebrewAvailable: Bool
    let remoteControlConfirmed: Bool
    let installCommands: [String: String]
}

struct RemoteHost: Decodable, Identifiable {
    let id: String
    let path: String
    let name: String
    let spawn: String
    let enabled: Bool
    let status: String
    let detail: String?
    let url: String?
    let pid: Int?
    let startedAt: String?
    let restarts: Int
    let lastExit: Int?
    let retryIn: Int?
    let output: [String]

    var color: Color {
        switch status {
        case "running": .green
        case "starting", "backoff": .orange
        case "blocked": .red
        default: .secondary
        }
    }
    var statusLabel: String {
        switch status {
        case "running": "Running"
        case "starting": "Starting…"
        case "backoff": "Reconnecting" + (retryIn.map { " in \($0)s" } ?? "")
        case "blocked": "Needs you"
        default: "Stopped"
        }
    }
}

struct HostsResponse: Decodable {
    let hosts: [RemoteHost]
    let confirmed: Bool
}

extension APIClient {
    private func send<T: Decodable>(_ path: String, method: String = "GET", body: [String: String]? = nil,
                                    timeout: TimeInterval = 40) async throws -> T {
        var req = URLRequest(url: baseURL.appending(path: path), timeoutInterval: timeout)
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

    func claudeSetup(refresh: Bool = false) async throws -> ClaudeSetup {
        try await send("api/claude/setup" + (refresh ? "?refresh=true" : ""))
    }
    func remoteHosts() async throws -> HostsResponse { try await send("api/remote/hosts", timeout: 8) }
    func addHost(path: String, name: String, spawn: String) async throws -> RemoteHost {
        try await send("api/remote/hosts", method: "POST", body: ["path": path, "name": name, "spawn": spawn])
    }
    func hostAction(_ id: String, _ action: String) async throws -> RemoteHost {
        try await send("api/remote/hosts/\(id)/\(action)", method: "POST")
    }
    func removeHost(_ id: String) async throws {
        let _: [String: Bool] = try await send("api/remote/hosts/\(id)", method: "DELETE")
    }
}

// MARK: - Terminal

/// Runs a command visibly in Terminal (for installers and Claude Code's interactive prompts).
/// Uses a .command file rather than AppleScript, so no Automation permission is needed.
enum TerminalRunner {
    static func script(_ command: String, in folder: String?, title: String, after: String) -> String {
        func q(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }
        return """
        #!/bin/zsh
        export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
        clear
        echo "fltdck · \(title)"
        echo
        \(folder.map { "cd \(q($0)) || exit 1\necho \"Folder: $PWD\"" } ?? "cd ~")
        echo "\\$ \(command.replacingOccurrences(of: "\"", with: "\\\""))"
        echo
        \(command)
        echo
        echo \(q("✓ Finished. \(after)"))
        """
    }

    static func run(_ command: String, in folder: String? = nil, title: String, after: String) {
        let script = script(command, in: folder, title: title, after: after)
        let dir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0].appending(path: "fltdck")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let file = dir.appending(path: "\(title.replacingOccurrences(of: " ", with: "-")).command")
        do {
            try script.write(to: file, atomically: true, encoding: .utf8)
            try FileManager.default.setAttributes([.posixPermissions: 0o755], ofItemAtPath: file.path)
            let terminal = NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.apple.Terminal")
            if let terminal {
                NSWorkspace.shared.open([file], withApplicationAt: terminal, configuration: NSWorkspace.OpenConfiguration())
            } else {
                NSWorkspace.shared.open(file)
            }
        } catch {
            let a = NSAlert()
            a.messageText = "Couldn't open Terminal"
            a.informativeText = error.localizedDescription
            a.runModal()
        }
    }
}

// MARK: - QR code

enum QRCode {
    static func image(for text: String, size: CGFloat = 220) -> NSImage? {
        let f = CIFilter.qrCodeGenerator()
        f.message = Data(text.utf8)
        f.correctionLevel = "M"
        guard let out = f.outputImage else { return nil }
        let scaled = out.transformed(by: CGAffineTransform(scaleX: size / out.extent.width, y: size / out.extent.height))
        let rep = NSCIImageRep(ciImage: scaled)
        let img = NSImage(size: rep.size)
        img.addRepresentation(rep)
        return img
    }
}

struct QRPopover: View {
    let host: RemoteHost
    var body: some View {
        VStack(spacing: 10) {
            Text("Scan to open \(host.name)").font(.headline)
            if let url = host.url, let img = QRCode.image(for: url) {
                Image(nsImage: img).interpolation(.none).resizable().frame(width: 220, height: 220)
                Text(url).font(.caption.monospaced()).foregroundStyle(.secondary).textSelection(.enabled)
                    .lineLimit(2).frame(width: 240)
            }
            Text("Opens in the Claude app or claude.ai/code").font(.caption).foregroundStyle(.secondary)
        }
        .padding(16)
    }
}
