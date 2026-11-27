import SwiftUI

@main
enum Main {
    static func main() {
        let args = CommandLine.arguments
        if let i = args.firstIndex(of: "--render-ambient"), i + 2 < args.count {
            // fltdck --render-ambient <snapshot.json> <out-dir> [width height] [claude.json]
            let size = i + 4 < args.count ? CGSize(width: Double(args[i + 3]) ?? 1280, height: Double(args[i + 4]) ?? 720)
                                          : CGSize(width: 1280, height: 720)
            let claude = i + 5 < args.count ? args[i + 5] : nil
            MainActor.assumeIsolated {
                AmbientRenderer.run(snapshot: args[i + 1], outDir: args[i + 2], size: size, claude: claude)
            }
            return
        }
        if let i = args.firstIndex(of: "--render-docker"), i + 1 < args.count {
            let size = i + 3 < args.count ? CGSize(width: Double(args[i + 2]) ?? 1400, height: Double(args[i + 3]) ?? 1200)
                                          : CGSize(width: 1400, height: 1200)
            MainActor.assumeIsolated {
                DockerRenderer.run(out: args[i + 1], size: size, dark: args.contains("dark"), overview: args.contains("overview"), disk: args.contains("disk"), storage: args.contains("storage"))
            }
            return
        }
        FltdckApp.main()
    }
}

struct FltdckApp: App {
    @State private var store: Store

    init() {
        let store = Store()
        _store = State(initialValue: store)
        // Start the data feed at launch, not when the window appears: the app keeps running in the
        // menu bar (and on the ambient display) with no main window open.
        store.start()
        Task { @MainActor in
            DockPrefs.apply()
            Notifier.shared.setUp()
            if UserDefaults.standard.object(forKey: Notifier.enabledKey) as? Bool ?? true {
                _ = await Notifier.shared.requestPermission()
            }
            AmbientController.shared.attach(store)
        }
    }

    var body: some Scene {
        Window("fltdck", id: "main") {
            ContentView()
                .environment(store)
                .frame(minWidth: 900, minHeight: 500)
        }
        .defaultSize(width: 1280, height: 780)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Update fltdck…") { UpdateFlow.run() }
            }
            CommandGroup(after: .toolbar) {
                Button("Refresh") { store.refresh() }
                    .keyboardShortcut("r")
                    .disabled(store.isBusy)
                Button("Fetch All Remotes") { store.fetchAll() }
                    .keyboardShortcut("r", modifiers: [.command, .shift])
                    .disabled(store.isBusy || store.snapshot == nil)
                Divider()
            }
            AmbientCommands()
        }

        MenuBarExtra {
            MenuBarPanel().environment(store)
        } label: {
            MenuBarLabel().environment(store)
        }
        .menuBarExtraStyle(.window)

        Settings {
            SettingsView()
                .environment(store)
        }
    }
}

struct SettingsView: View {
    var body: some View {
        TabView {
            GeneralSettings().tabItem { Label("General", systemImage: "gearshape") }
            AmbientSettings().tabItem { Label("Ambient Display", systemImage: "display.2") }
            NotificationSettings().tabItem { Label("Notifications", systemImage: "bell.badge") }
            GitHubSettings().tabItem { Label("GitHub", systemImage: "arrow.triangle.pull") }
            TelegramSettings().tabItem { Label("Telegram", systemImage: "paperplane") }
            ClaudeCodeSettings().tabItem { Label("Claude Code", systemImage: "sparkles") }
            MachinesSettings().tabItem { Label("Machines", systemImage: "pc") }
            PhoneSettings().tabItem { Label("Phone", systemImage: "iphone") }
        }
        .frame(width: 560)
    }
}

private struct GeneralSettings: View {
    @Environment(Store.self) private var store
    @AppStorage(Prefs.serverURLKey) private var serverURL = Prefs.defaultServerURL
    @AppStorage(Prefs.tokenKey) private var token = ""
    @AppStorage(DockPrefs.key) private var showInDock = true

    var body: some View {
        Form {
            Section {
                Toggle("Show in Dock", isOn: $showInDock)
                    .onChange(of: showInDock) { DockPrefs.apply() }
                Text("fltdck always stays in the menu bar. Turn this off to hide the Dock icon.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Backend") {
                TextField("Server URL", text: $serverURL)
                SecureField("Access token", text: $token)
                Text("Leave the token empty for the backend on this Mac. It's only needed for a fltdck server on another machine.")
                    .font(.caption).foregroundStyle(.secondary)
                HStack {
                    Button("Reset to Default") { serverURL = Prefs.defaultServerURL; token = "" }
                    Spacer()
                    Button("Reconnect") { Task { await store.load(); await store.loadClaude() } }
                        .keyboardShortcut(.defaultAction)
                }
            }
        }
        .formStyle(.grouped)
    }
}

private struct AmbientSettings: View {
    let ambient = AmbientController.shared
    @AppStorage(AmbientPrefs.rotateKey) private var rotateEvery: Double = AmbientPrefs.defaultRotate
    @AppStorage(AmbientPrefs.disabledKey) private var disabledPages = ""

    var body: some View {
        Form {
            Section {
                Picker("Show on", selection: Binding(
                    get: { ambient.screenName ?? "" },
                    set: { name in
                        if let screen = ambient.screens.first(where: { $0.localizedName == name }) {
                            ambient.show(on: screen)
                        } else {
                            ambient.turnOff()
                        }
                    }
                )) {
                    Text("Off").tag("")
                    ForEach(ambient.screens, id: \.localizedName) { s in
                        Text("\(s.localizedName) (\(Int(s.frame.width))×\(Int(s.frame.height)))").tag(s.localizedName)
                    }
                }
                Button(ambient.isPreviewing ? "Close Preview Window" : "Preview in a Window") { ambient.togglePreview() }
            }
            Section("Rotation") {
                HStack {
                    Slider(value: $rotateEvery, in: 5...60, step: 1)
                    Text("\(Int(rotateEvery))s").monospacedDigit().frame(width: 36, alignment: .trailing)
                }
                Text("Click the display to skip to the next page. Pages with nothing to show are skipped automatically.")
                    .font(.caption).foregroundStyle(.secondary)
            }
            Section("Pages") {
                ForEach(AmbientPage.allCases) { page in
                    Toggle(page.settingsLabel, isOn: Binding(
                        get: { !AmbientPrefs.disabled(disabledPages).contains(page) },
                        set: { on in
                            var off = AmbientPrefs.disabled(disabledPages)
                            if on { off.remove(page) } else { off.insert(page) }
                            disabledPages = AmbientPrefs.encode(off)
                        }
                    ))
                }
            }
        }
        .formStyle(.grouped)
    }
}
