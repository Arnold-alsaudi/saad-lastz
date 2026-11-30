// swift-tools-version:5.7
import PackageDescription

let package = Package(
    name: "SaadLastZ",
    platforms: [.macOS(.v13)],
    targets: [
        .executableTarget(
            name: "SaadLastZ",
            path: "Sources/SaadLastZ"
        )
    ]
)
