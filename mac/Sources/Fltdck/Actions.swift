import AppKit
import Foundation

/// Local actions on a clone folder. The app runs on the same Mac as the repos, so these go
/// straight to AppKit instead of through the backend.
enum Actions {
    static func revealInFinder(_ path: String) {
        NSWorkspace.shared.open(URL(fileURLWithPath: path, isDirectory: true))
    }

    static func openInVSCode(_ path: String) {
        open(path, bundleIDs: ["com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "com.vscodium"],
             appName: "Visual Studio Code")
    }

    static func openInTerminal(_ path: String) {
        open(path, bundleIDs: ["com.mitchellh.ghostty", "com.googlecode.iterm2", "com.apple.Terminal"],
             appName: "Terminal")
    }

    static func copyPath(_ path: String) {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
    }

    static func openURL(_ s: String?) {
        if let s, let url = URL(string: s) { NSWorkspace.shared.open(url) }
    }

    private static func open(_ path: String, bundleIDs: [String], appName: String) {
        let ws = NSWorkspace.shared
        guard let app = bundleIDs.lazy.compactMap({ ws.urlForApplication(withBundleIdentifier: $0) }).first else {
            let alert = NSAlert()
            alert.messageText = "\(appName) isn't installed"
            alert.runModal()
            return
        }
        ws.open([URL(fileURLWithPath: path, isDirectory: true)], withApplicationAt: app,
                configuration: NSWorkspace.OpenConfiguration())
    }
}

/// The fltdck background service, managed through the installed `fltdck` command
/// (`uv tool install fltdck`), which works the same on every OS.
enum Service {
    static let label = "dev.fltdck.agent"
    static let installCommand = "curl -LsSf https://astral.sh/uv/install.sh | sh && ~/.local/bin/uv tool install fltdck && ~/.local/bin/fltdck service install"
    /// The checkout fltdck was installed from (`uv tool install <dir>`), read from uv's receipt.
    static var sourceCheckout: String? {
        let receipt = NSHomeDirectory() + "/.local/share/uv/tools/fltdck/uv-receipt.toml"
        guard let text = try? String(contentsOfFile: receipt, encoding: .utf8),
              let m = text.firstMatch(of: #/directory = "([^"]+)"/#) else { return nil }
        let dir = String(m.1)
        return FileManager.default.fileExists(atPath: dir + "/.git") ? dir : nil
    }

    /// Installed from a checkout: pull, reinstall the service, rebuild this app. Otherwise upgrade from PyPI.
    static var upgradeCommand: String {
        if let dir = sourceCheckout {
            let q = "'" + dir.replacingOccurrences(of: "'", with: "'\\''") + "'"
            return "cd \(q) && git pull --ff-only && uv tool install --force --reinstall . && fltdck service restart"
                + " && ./scripts/build-mac-app.sh --install"
        }
        return "uv tool upgrade fltdck && fltdck service restart"
    }

    /// The `fltdck` command, wherever uv/pipx/Homebrew put it.
    static var cli: String? {
        let home = NSHomeDirectory()
        let candidates = ["\(home)/.local/bin/fltdck", "/opt/homebrew/bin/fltdck", "/usr/local/bin/fltdck"]
        return candidates.first { FileManager.default.isExecutableFile(atPath: $0) }
    }

    static var isInstalled: Bool {
        FileManager.default.fileExists(atPath: NSHomeDirectory() + "/Library/LaunchAgents/\(label).plist")
    }

    /// Install (or restart) the service. Throws with instructions when the fltdck command isn't installed.
    static func start() async throws -> String {
        guard let cli else {
            throw APIError(message: "The fltdck command isn't installed yet. Use “Install fltdck in Terminal…”, or run:\n\(installCommand)")
        }
        return try await run([cli, "service", isInstalled ? "restart" : "install"])
    }

    /// Upgrade the backend visibly in Terminal (the app itself updates from GitHub Releases).
    @MainActor
    static func upgradeInTerminal() {
        TerminalRunner.run(upgradeCommand, title: "Update fltdck",
                           after: sourceCheckout != nil ? "Updated from your checkout; the app relaunched on the new build."
                               : "The service restarted on the new version. Get new app versions from GitHub Releases.")
    }

    @MainActor
    static func installInTerminal() {
        TerminalRunner.run(installCommand, title: "Install fltdck",
                           after: "Return to fltdck and press Retry.")
    }

    private static func run(_ args: [String]) async throws -> String {
        try await withCheckedThrowingContinuation { cont in
            let p = Process()
            p.executableURL = URL(fileURLWithPath: args[0])
            p.arguments = Array(args.dropFirst())
            let pipe = Pipe()
            p.standardOutput = pipe
            p.standardError = pipe
            p.terminationHandler = { proc in
                let out = String(decoding: pipe.fileHandleForReading.readDataToEndOfFile(), as: UTF8.self)
                if proc.terminationStatus == 0 { cont.resume(returning: out) }
                else { cont.resume(throwing: APIError(message: out.isEmpty ? "exit \(proc.terminationStatus)" : out)) }
            }
            do { try p.run() } catch { cont.resume(throwing: error) }
        }
    }
}

extension Date {
    /// Compact time elapsed since this date: "45s", "4m", "3h", "2d".
    var elapsed: String {
        let s = max(0, Int(Date.now.timeIntervalSince(self)))
        switch s {
        case ..<60: return "\(s)s"
        case ..<3600: return "\(s / 60)m"
        case ..<86400: return "\(s / 3600)h"
        default: return "\(s / 86400)d"
        }
    }

    var relative: String {
        guard self > .distantPast else { return "—" }
        let f = RelativeDateTimeFormatter()
        f.unitsStyle = .abbreviated
        return f.localizedString(for: self, relativeTo: .now)
    }
}

enum UpdateFlow {
    @MainActor
    static func run() {
        let alert = NSAlert()
        alert.messageText = "Update fltdck?"
        alert.informativeText = Service.sourceCheckout.map {
            "Pulls the latest commits into \(($0 as NSString).abbreviatingWithTildeInPath), reinstalls the service and rebuilds this app, in Terminal."
        } ?? "Upgrades the fltdck service (uv tool upgrade fltdck) in Terminal and restarts it. New versions of this app are on the GitHub Releases page."
        alert.addButton(withTitle: "Update Service")
        alert.addButton(withTitle: "Open Releases")
        alert.addButton(withTitle: "Cancel")
        switch alert.runModal() {
        case .alertFirstButtonReturn: Service.upgradeInTerminal()
        case .alertSecondButtonReturn: Actions.openURL("https://github.com/yeshaib/fltdck/releases")
        default: break
        }
    }
}
