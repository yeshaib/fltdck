import AppKit
import SwiftUI

/// Headless render of each ambient page to PNG, for checking layouts without a display attached.
@MainActor
enum AmbientRenderer {
    static func run(snapshot path: String, outDir: String, size: CGSize, claude: String? = nil) {
        do {
            let raw = try JSONSerialization.jsonObject(with: Data(contentsOf: URL(fileURLWithPath: path)))
            let wrapped = try JSONSerialization.data(withJSONObject: ["snapshot": raw, "job": ["running": false]])
            let d = JSONDecoder()
            d.keyDecodingStrategy = .convertFromSnakeCase
            let resp = try d.decode(SnapshotResponse.self, from: wrapped)

            let store = Store()
            store.snapshot = resp.snapshot
            store.job = resp.job
            store.connection = .connected
            store.lastContact = .now.addingTimeInterval(-12)
            store.server = resp.server
            if let claude {
                store.claude = try d.decode(ClaudeInfo.self, from: Data(contentsOf: URL(fileURLWithPath: claude)))
            }

            try FileManager.default.createDirectory(atPath: outDir, withIntermediateDirectories: true)
            for page in AmbientPage.allCases {
                let view = AmbientView(fixedPage: page).environment(store).frame(width: size.width, height: size.height)
                let renderer = ImageRenderer(content: view)
                renderer.scale = 1
                guard let cg = renderer.cgImage else { print("failed: \(page)"); continue }
                let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])!
                let out = URL(fileURLWithPath: outDir).appending(path: "ambient-\(page.rawValue).png")
                try png.write(to: out)
                print(out.path)
            }
        } catch {
            FileHandle.standardError.write("render failed: \(error)\n".data(using: .utf8)!)
            exit(1)
        }
    }
}

/// Headless render of the Docker dashboard against a running fltdck (e.g. `fltdck demo`), for checking the layout.
///   Fltdck --render-docker <out.png> [width height] [dark] -serverURL http://127.0.0.1:8798 -dockerSelected p:api
@MainActor
enum DockerRenderer {
    static func run(out: String, size: CGSize, dark: Bool, overview: Bool = false, disk: Bool = false, storage: Bool = false) {
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        Task { @MainActor in
            let store = Store()
            store.sidebar = .docker
            await store.load()
            await store.loadDocker()
            if overview { await store.loadOverview() }
            let root = storage ? AnyView(StorageView()) : disk ? AnyView(DiskView()) : overview ? AnyView(OverviewView()) : AnyView(DockerView())
            let host = NSHostingView(rootView: root.environment(store).frame(width: size.width, height: size.height))
            host.frame = CGRect(origin: .zero, size: size)
            let win = NSWindow(contentRect: host.frame, styleMask: [.borderless], backing: .buffered, defer: false)
            win.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            win.contentView = host
            win.setFrameOrigin(NSPoint(x: -20000, y: -20000))
            win.orderFrontRegardless()
            try? await Task.sleep(for: .seconds(2.5))
            host.layoutSubtreeIfNeeded()
            guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { exit(1) }
            host.cacheDisplay(in: host.bounds, to: rep)
            try? rep.representation(using: .png, properties: [:])?.write(to: URL(fileURLWithPath: out))
            print(out)
            exit(0)
        }
        app.run()
    }
}
