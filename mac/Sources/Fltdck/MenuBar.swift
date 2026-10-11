import AppKit
import SwiftUI

/// Menu bar item: attention count at a glance, and a panel with what needs you and live Claude sessions.
struct MenuBarLabel: View {
    @Environment(Store.self) private var store

    var body: some View {
        let n = store.snapshot.map { Insights(snapshot: $0).attentionByRepo.count } ?? 0
        let busy = store.liveClaude.filter(\.isBusy).count
        HStack(spacing: 3) {
            if store.feedHealth == .offline {
                Image(systemName: "exclamationmark.triangle")
            } else {
                Image(nsImage: BrandMark.menuBar)
            }
            if n > 0 { Text("\(n)") }
            if busy > 0 {
                Image(systemName: "sparkles")
                Text("\(busy)")
            }
        }
    }
}

struct MenuBarPanel: View {
    @Environment(Store.self) private var store
    @Environment(\.openWindow) private var openWindow
    let ambient = AmbientController.shared

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .firstTextBaseline) {
                Text("fltdck").font(.headline)
                Spacer()
                StatusPill(style: .compact)
            }

            if let snap = store.snapshot {
                let items = Insights(snapshot: snap).attentionByRepo
                section(items.isEmpty ? "All clear" : "Needs attention (\(items.count))")
                ForEach(items.prefix(5)) { item in
                    Button {
                        open(rowKey: item.rowKey)
                        if item.icon == "externaldrive.badge.xmark",
                           let c = store.rows.first(where: { $0.key == item.rowKey })?.clones.first {
                            store.backupDraft = BackupDraft(path: c.path)
                        }
                    } label: {
                        HStack(alignment: .top, spacing: 8) {
                            Image(systemName: item.icon).foregroundStyle(item.severity.color).frame(width: 16)
                            VStack(alignment: .leading, spacing: 1) {
                                Text(item.repo).fontWeight(.medium)
                                Text(item.detail).font(.caption).foregroundStyle(.secondary).lineLimit(2)
                            }
                            Spacer(minLength: 0)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            } else {
                Text("Waiting for the backend…").foregroundStyle(.secondary)
            }

            if !store.failingBuilds.isEmpty || store.reviewsWaiting > 0 {
                Divider()
                section("GitHub")
                ForEach(store.failingBuilds) { b in
                    Button { Actions.openURL(b.checks.first(where: \.failing)?.url ?? b.commitUrl ?? b.url ?? "") } label: {
                        Label("\(b.repoName): build failing", systemImage: "xmark.octagon.fill").foregroundStyle(.red)
                    }.buttonStyle(.plain)
                }
                ForEach(store.github?.activity?.reviews ?? []) { pr in
                    Button { Actions.openURL(pr.url) } label: {
                        Label("Review: \(pr.repoName) #\(pr.number) \(pr.title)", systemImage: "arrow.triangle.pull")
                            .lineLimit(1)
                    }.buttonStyle(.plain)
                }
            }
            if let problems = store.docker?.problems, !problems.isEmpty {
                Divider()
                section("Docker")
                ForEach(problems.prefix(5)) { c in
                    Button {
                        store.sidebar = .docker
                        openMain()
                    } label: {
                        HStack(spacing: 8) {
                            Circle().fill(Color.red).frame(width: 8, height: 8)
                            Text(c.name).lineLimit(1)
                            Spacer(minLength: 4)
                            Text(c.health == "unhealthy" ? "unhealthy" : c.stateLabel).font(.caption).foregroundStyle(.red)
                        }
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }

            if store.claude?.available == true {
                Divider()
                section("Claude Code (\(store.liveClaude.count) open)")
                if store.liveClaude.isEmpty {
                    Text("No sessions running").font(.callout).foregroundStyle(.secondary)
                }
                ForEach(store.liveClaude.prefix(6)) { s in
                    HStack(spacing: 8) {
                        ClaudeStatusDot(busy: s.isBusy, size: 8)
                        Text(s.title).lineLimit(1)
                        Spacer(minLength: 4)
                        if let url = s.remoteUrl {
                            Button { Actions.openURL(url) } label: {
                                Image(systemName: "antenna.radiowaves.left.and.right").foregroundStyle(.blue)
                            }
                            .buttonStyle(.plain).help("Remote Control on: open this session")
                        } else if s.remoteControl {
                            Image(systemName: "antenna.radiowaves.left.and.right").foregroundStyle(.blue)
                                .help("Remote Control on")
                        }
                        Text(s.isBusy ? "working" : "idle").font(.caption)
                            .foregroundStyle(s.isBusy ? .orange : .secondary)
                    }
                }
            }

            if !store.remoteHosts.isEmpty {
                Divider()
                section("Remote Control hosts")
                ForEach(store.remoteHosts) { h in
                    HStack(spacing: 8) {
                        Circle().fill(h.color).frame(width: 8, height: 8)
                        Text(h.name).lineLimit(1)
                        Spacer()
                        Text(h.statusLabel).font(.caption).foregroundStyle(h.color)
                        if let url = h.url {
                            Button { Actions.copyPath(url) } label: { Image(systemName: "link") }
                                .buttonStyle(.plain).help("Copy session link")
                        }
                    }
                }
            }

            Divider()
            HStack {
                Button("Open fltdck") { openMain() }.keyboardShortcut("o")
                Spacer()
                Button { store.refresh() } label: { Image(systemName: "arrow.clockwise") }
                    .help("Rescan").disabled(store.isBusy)
                Button { store.fetchAll() } label: { Image(systemName: "arrow.down.circle") }
                    .help("Fetch all remotes").disabled(store.isBusy || store.snapshot == nil)
            }
            HStack {
                Menu(ambient.screenName.map { "Ambient: \($0)" } ?? "Ambient: Off") {
                    ForEach(ambient.screens, id: \.localizedName) { screen in
                        Button(screen.localizedName) { ambient.show(on: screen) }
                    }
                    Divider()
                    Button("Off") { ambient.turnOff() }
                }
                .fixedSize()
                Spacer()
                SettingsLink { Image(systemName: "gearshape") }.help("Settings")
                Button { NSApp.terminate(nil) } label: { Image(systemName: "power") }.help("Quit fltdck")
            }
        }
        .padding(14)
        .frame(width: 340)
    }

    private func section(_ title: String) -> some View {
        Text(title.uppercased()).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
    }

    private func openMain() {
        openWindow(id: "main")
        NSApp.activate()
    }

    private func open(rowKey: String) {
        store.sidebar = .all
        store.search = ""
        store.selection = rowKey
        openMain()
    }
}

enum DockPrefs {
    static let key = "showInDock"

    static func apply() {
        let show = UserDefaults.standard.object(forKey: key) as? Bool ?? true
        NSApp.setActivationPolicy(show ? .regular : .accessory)
    }
}
