import Foundation
import XCTest
import SwiftUI
@testable import Fltdck

/// Decodes fixtures generated from fictional demo data by scripts/make_fixtures.py, so the app's
/// models stay in sync with the backend's JSON (snake_case conversion has bitten before).
private func fixture<T: Decodable>(_ name: String, as: T.Type = T.self) throws -> T {
    let url = try XCTUnwrap(Bundle.module.url(forResource: name, withExtension: "json", subdirectory: "Fixtures"),
                            "missing fixture \(name).json; run scripts/make_fixtures.py")
    let d = JSONDecoder()
    d.keyDecodingStrategy = .convertFromSnakeCase
    return try d.decode(T.self, from: Data(contentsOf: url))
}

final class DecodingTests: XCTestCase {
    func testSnapshot() throws {
        let s = try XCTUnwrap(try fixture("snapshot", as: SnapshotResponse.self).snapshot)
        XCTAssertEqual(s.rows.filter { $0.github != nil }.count, s.summary.githubTotal)
        XCTAssertEqual(s.rows.filter { $0.bucket == .cloned }.count, s.summary.cloned)
        XCTAssertNotNil(ISODate.parse(s.generatedAt))
        for r in s.rows where r.github != nil {
            XCTAssertNotEqual(r.lastPushed, .distantPast, "\(r.key) pushedAt didn't parse")
        }
        for c in s.rows.flatMap(\.clones) where c.lastCommitDate != nil {
            XCTAssertNotNil(ISODate.parse(c.lastCommitDate))
        }
        XCTAssertEqual(s.activity?.days.count, 91)
    }

    func testDocker() throws {
        let d = try fixture("docker", as: DockerOverview.self)
        XCTAssertTrue(d.available)
        XCTAssertEqual(d.containers.count, d.summary.total)
        XCTAssertEqual(d.problems.count, d.summary.unhealthy + d.summary.crashed)
        let app = try XCTUnwrap(d.containers.first { $0.name == "api-app-1" })
        XCTAssertEqual(app.links.first?.url, "http://localhost:8000")
        XCTAssertEqual(app.repoName, "api")
        XCTAssertEqual(app.ports.first?.hostPort, 8000)
        let db = try XCTUnwrap(d.containers.first { $0.name == "api-postgres-1" })
        XCTAssertTrue(db.links.isEmpty)
        XCTAssertEqual(db.plainPorts.map(\.scope), ["local"])
        XCTAssertNotNil(ISODate.parse(app.startedAt))
        XCTAssertEqual(Set(d.projects.compactMap(\.name)), ["api", "web", "monitoring"])
    }

    func testOverview() throws {
        let o = try fixture("overview", as: Overview.self)
        XCTAssertEqual(o.machine, "Studio Mac")
        XCTAssertFalse(o.attention.isEmpty)
        XCTAssertEqual(o.attention.map(\.severity), o.attention.map(\.severity).sorted())
        XCTAssertEqual(o.docker?.apps.count, 6)
        XCTAssertEqual(o.activity.days.count, 91)
    }

    func testDisk() throws {
        let d = try fixture("disk", as: DiskReport.self)
        XCTAssertEqual(d.areas.map(\.id), ["docker", "xcode", "android", "caches"])
        XCTAssertGreaterThan(d.reclaimable, 30_000_000_000)
        let avd = try XCTUnwrap(d.areas.flatMap(\.items).first { $0.key == "android:avd:pixel_9_api36" })
        XCTAssertEqual(avd.actions, ["wipe", "delete"])
        XCTAssertNotNil(avd.wipeFrees)
        XCTAssertNotNil(d.areas.flatMap(\.items).first { $0.blocked != nil })
    }

    func testStorage() throws {
        let r = try fixture("storage", as: StorageReport.self)
        XCTAssertEqual(r.finders.map(\.id), ["junk", "big", "downloads", "trash", "backups"])
        XCTAssertEqual(r.private.map(\.name), ["Desktop", "Documents", "Downloads"])
        XCTAssertEqual(r.finders.first { $0.id == "downloads" }?.ask, "Downloads")
        XCTAssertEqual(r.finders.first { $0.id == "trash" }?.items.first?.actions, ["empty"])
        let l = try fixture("storage_browse", as: StorageListing.self)
        XCTAssertEqual(l.crumbs.map(\.name), ["Home"])
        XCTAssertEqual(l.entries.first { $0.name == "Desktop" }?.private, "ask")
        XCTAssertTrue(l.entries.first { $0.name == "Development" }?.isFolder == true)
    }

    func testDateFormats() {
        XCTAssertNotNil(ISODate.parse("2026-09-23T03:39:59Z"))
        XCTAssertNotNil(ISODate.parse("2026-08-29T10:00:00-07:00"))
        XCTAssertNotNil(ISODate.parse("2026-09-25T17:15:39+00:00"))
        XCTAssertNil(ISODate.parse(""))
    }

    func testEventsAndIntegrations() throws {
        let ev = try fixture("events", as: EventsResponse.self)
        XCTAssertFalse(ev.events.isEmpty)
        XCTAssertEqual(ev.lastSeq, ev.events.last?.seq)
        let info = try fixture("integrations", as: IntegrationsInfo.self)
        XCTAssertEqual(info.webhooks.first?.name, "n8n")
    }

    func testBackupPreview() throws {
        let p = try fixture("backup_preview", as: BackupPreview.self)
        XCTAssertEqual(p.commits, 0)
        XCTAssertTrue(p.uncommitted.contains { $0.flags.contains("secret") })
        XCTAssertTrue(p.backupBranch.hasPrefix("backup/"))
    }

    func testGitHubActivity() throws {
        let act = try XCTUnwrap(try fixture("github_activity", as: GitHubActivityResponse.self).activity)
        XCTAssertEqual(act.builds.count, 3)
        XCTAssertTrue(act.builds.contains { $0.failing && !$0.checks.isEmpty })
        XCTAssertEqual(act.mine.first?.reviewDecision, "APPROVED")
    }

    func testUsageAndCleanup() throws {
        let u = try fixture("usage", as: ClaudeUsage.self)
        XCTAssertEqual(u.daily.count, 30)
        XCTAssertGreaterThan(u.month, 0)
        struct R: Decodable { let repos: [CleanupRepo] }
        let c = try fixture("cleanup", as: R.self)
        XCTAssertTrue(c.repos.first?.branches.contains { $0.deletable } == true)
    }

    func testTelegramUnconfigured() throws {
        let s = try fixture("telegram_unconfigured", as: TelegramStatus.self)
        XCTAssertFalse(s.configured)
        XCTAssertNil(s.chatId)
    }

    func testMachines() throws {
        let s = try XCTUnwrap(try fixture("snapshot_with_machines", as: SnapshotResponse.self).snapshot)
        XCTAssertEqual(s.machines?.first?.platformLabel, "Windows")
        XCTAssertTrue(s.rows.contains { $0.elsewhere?.first?.path.hasPrefix("C:\\") == true })
        let m = try fixture("machine_detail", as: MachineDetail.self)
        XCTAssertEqual(m.name, "Windows PC")
        XCTAssertFalse(m.repos.isEmpty)
    }
}

final class TerminalScriptTests: XCTestCase {
    func testGeneratedScriptsAreValidZsh() throws {
        let cases = [
            ("curl -fsSL https://claude.ai/install.sh | bash", nil as String?),
            ("claude remote-control", "/Users/me/Development/Beltborn V2"),
            ("claude", "/Users/me/it's \"quoted\" $HOME"),
        ]
        for (cmd, folder) in cases {
            let s = TerminalRunner.script(cmd, in: folder, title: "Test", after: "Return to fltdck's window.")
            let url = FileManager.default.temporaryDirectory.appending(path: "t-\(UUID().uuidString).command")
            try s.write(to: url, atomically: true, encoding: .utf8)
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/bin/zsh")
            p.arguments = ["-n", url.path]
            try p.run()
            p.waitUntilExit()
            XCTAssertEqual(p.terminationStatus, 0, "zsh -n failed for:\n\(s)")
            if let folder { XCTAssertTrue(s.contains("cd '"), "folder must be quoted: \(folder)") }
        }
    }
}

/// EqualColumns used to crash when SwiftUI measured it with an infinite width (window min/ideal size).
@MainActor
final class LayoutTests: XCTestCase {
    func testEqualColumnsSurvivesUnboundedProposals() {
        let view = EqualColumns(minWidth: 170) {
            ForEach(0..<6, id: \.self) { _ in Color.red.frame(height: 40) }
        }
        for width in [CGFloat.infinity, 0, 300, 1400] {
            let host = NSHostingController(rootView: view.frame(width: width.isFinite && width > 0 ? width : nil))
            let size = host.sizeThatFits(in: CGSize(width: width, height: .infinity))
            XCTAssertTrue(size.width.isFinite && size.height.isFinite, "width \(width) gave \(size)")
        }
        let unbounded = NSHostingController(rootView: view).sizeThatFits(in: CGSize(width: CGFloat.infinity, height: .infinity))
        XCTAssertEqual(unbounded.height, 40, accuracy: 1)   // natural size: one row
    }
}
