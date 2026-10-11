// swift-tools-version:5.10
import PackageDescription

let package = Package(
    name: "Fltdck",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(name: "Fltdck", path: "Sources/Fltdck"),
        .testTarget(name: "FltdckTests", dependencies: ["Fltdck"], path: "Tests/FltdckTests",
                    resources: [.copy("Fixtures")]),
    ]
)
