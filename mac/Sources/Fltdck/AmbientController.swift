import AppKit
import Observation
import SwiftUI

/// Shows AmbientView full-screen on a chosen display (e.g. a small USB panel), remembers the choice,
/// follows the display when it's unplugged/replugged, and keeps data fresh while visible.
@MainActor
@Observable
final class AmbientController {
    static let shared = AmbientController()
    static let screenKey = "ambientScreen"
    static let refreshEvery: TimeInterval = 10 * 60

    private(set) var screenName: String? = UserDefaults.standard.string(forKey: screenKey)
    private(set) var isPreviewing = false

    @ObservationIgnored private var window: NSWindow?
    @ObservationIgnored private var previewWindow: NSWindow?
    @ObservationIgnored private var store: Store?
    @ObservationIgnored private var refreshTask: Task<Void, Never>?
    @ObservationIgnored private var screenObserver: NSObjectProtocol?

    var isShowing: Bool { window != nil }

    func attach(_ store: Store) {
        guard self.store == nil else { return }
        self.store = store
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.placeWindow() }
        }
        placeWindow()
    }

    /// Screens other than the one showing the menu bar come first; they're the likely targets.
    var screens: [NSScreen] {
        NSScreen.screens.sorted { a, _ in a != NSScreen.screens.first }
    }

    func show(on screen: NSScreen) {
        screenName = screen.localizedName
        UserDefaults.standard.set(screenName, forKey: Self.screenKey)
        placeWindow()
    }

    func turnOff() {
        screenName = nil
        UserDefaults.standard.removeObject(forKey: Self.screenKey)
        closeWindow()
    }

    func togglePreview() {
        if let w = previewWindow {
            w.close()
            previewWindow = nil
            isPreviewing = false
            updateRefreshLoop()
            return
        }
        guard let store else { return }
        let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 960, height: 540),
                         styleMask: [.titled, .closable, .resizable, .miniaturizable], backing: .buffered, defer: false)
        w.title = "Ambient Display Preview"
        w.isReleasedWhenClosed = false
        w.contentView = NSHostingView(rootView: AmbientView().environment(store))
        w.contentAspectRatio = NSSize(width: 16, height: 9)
        w.center()
        w.makeKeyAndOrderFront(nil)
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: w, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.previewWindow = nil
                self?.isPreviewing = false
                self?.updateRefreshLoop()
            }
        }
        previewWindow = w
        isPreviewing = true
        updateRefreshLoop()
    }

    // MARK: Private

    private func placeWindow() {
        guard let name = screenName, let screen = NSScreen.screens.first(where: { $0.localizedName == name }),
              let store else {
            closeWindow()  // target display not connected (yet); reappears when it is
            return
        }
        let w = window ?? makeWindow(store)
        w.setFrame(screen.frame, display: true)
        w.orderFrontRegardless()
        window = w
        updateRefreshLoop()
    }

    private func makeWindow(_ store: Store) -> NSWindow {
        let w = NSWindow(contentRect: .zero, styleMask: [.borderless], backing: .buffered, defer: false)
        w.isReleasedWhenClosed = false
        w.backgroundColor = .black
        w.isOpaque = true
        w.hasShadow = false
        w.level = .normal
        // Stay put on its display across Spaces and never join Mission Control / Cmd-Tab cycling.
        w.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenNone]
        w.contentView = NSHostingView(rootView: AmbientView().environment(store))
        return w
    }

    private func closeWindow() {
        window?.orderOut(nil)
        window?.close()
        window = nil
        updateRefreshLoop()
    }

    /// While the dashboard is visible, rescan periodically so it stays current without anyone clicking.
    private func updateRefreshLoop() {
        let active = window != nil || previewWindow != nil
        if !active { refreshTask?.cancel(); refreshTask = nil; return }
        guard refreshTask == nil else { return }
        refreshTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(Self.refreshEvery))
                guard let store = self?.store, !store.isBusy else { continue }
                store.refresh()
            }
        }
    }
}

/// Menu for choosing the ambient display.
struct AmbientCommands: Commands {
    let controller = AmbientController.shared

    var body: some Commands {
        CommandMenu("Display") {
            Menu("Ambient Dashboard On") {
                ForEach(controller.screens, id: \.localizedName) { screen in
                    let size = screen.frame.size
                    Toggle("\(screen.localizedName) (\(Int(size.width))×\(Int(size.height)))", isOn: .init(
                        get: { controller.screenName == screen.localizedName },
                        set: { $0 ? controller.show(on: screen) : controller.turnOff() }
                    ))
                }
                Divider()
                Button("Off") { controller.turnOff() }
                    .disabled(controller.screenName == nil)
            }
            Toggle("Preview Ambient Dashboard in a Window", isOn: .init(
                get: { controller.isPreviewing }, set: { _ in controller.togglePreview() }
            ))
            .keyboardShortcut("d", modifiers: [.command, .option])
        }
    }
}
