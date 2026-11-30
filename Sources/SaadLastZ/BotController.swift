import Foundation
import SwiftUI

/// Owns the bundled Python engine subprocess: starts/stops it, streams its output into the
/// terminal, and tracks when the in-app dashboard becomes reachable.
@MainActor
final class BotController: ObservableObject {
    @Published var isRunning = false
    @Published var dashboardReady = false
    @Published var logs: [LogLine] = []
    @Published var startedAt: Date?

    let port = 8765
    var dashboardURL: URL { URL(string: "http://127.0.0.1:\(port)")! }

    private var process: Process?
    private let maxLines = 3000

    /// Writable data folder on macOS: ~/Library/Application Support/Saad Last z
    private var homeDir: URL {
        FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Saad Last z", isDirectory: true)
    }

    // MARK: - control

    func toggle() { isRunning ? stop() : start() }

    func start() {
        guard !isRunning else { return }
        logs.removeAll()
        append("• Saad Last z — booting engine…")
        try? FileManager.default.createDirectory(at: homeDir, withIntermediateDirectories: true)

        guard let (exe, args) = resolveEngine() else {
            append("ERROR: engine not found inside the app bundle.")
            return
        }

        let p = Process()
        p.executableURL = exe
        p.arguments = args
        var env = ProcessInfo.processInfo.environment
        env["LASTZ_NO_BROWSER"] = "1"           // the dashboard shows inside the app, no external browser
        env["LASTZ_HOME"] = homeDir.path        // write db/login/crash log here
        env["PYTHONUNBUFFERED"] = "1"           // stream output line by line
        p.environment = env
        if let res = Bundle.main.resourceURL {
            p.currentDirectoryURL = res.appendingPathComponent("tool", isDirectory: true)
        }

        let pipe = Pipe()
        p.standardOutput = pipe
        p.standardError = pipe
        pipe.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            guard !data.isEmpty, let s = String(data: data, encoding: .utf8) else { return }
            Task { @MainActor in self?.ingest(s) }
        }
        p.terminationHandler = { [weak self] _ in
            Task { @MainActor in self?.onExit() }
        }

        do {
            try p.run()
            process = p
            isRunning = true
            startedAt = Date()
            append("• engine launched — waiting for the dashboard…")
            pollDashboard()
        } catch {
            append("ERROR: \(error.localizedDescription)")
        }
    }

    func stop() {
        guard isRunning else { return }
        append("• stopping engine…")
        process?.terminate()
        process = nil
        isRunning = false
        dashboardReady = false
        startedAt = nil
    }

    func clearLogs() { logs.removeAll() }

    // MARK: - internals

    private func onExit() {
        if isRunning { append("• engine stopped.") }
        isRunning = false
        dashboardReady = false
        process = nil
        startedAt = nil
    }

    private func ingest(_ chunk: String) {
        for raw in chunk.split(whereSeparator: { $0 == "\n" || $0 == "\r" }) {
            let line = String(raw)
            guard !line.isEmpty else { continue }
            append(line)
            if line.lowercased().contains("dashboard:") { dashboardReady = true }
        }
    }

    private func append(_ text: String) {
        logs.append(LogLine(text: text))
        if logs.count > maxLines { logs.removeFirst(logs.count - maxLines) }
    }

    /// Ping the dashboard until it answers, then flip `dashboardReady`.
    private func pollDashboard(attempt: Int = 0) {
        guard isRunning, attempt < 90 else { return }
        var req = URLRequest(url: dashboardURL)
        req.timeoutInterval = 2
        URLSession.shared.dataTask(with: req) { [weak self] _, resp, _ in
            Task { @MainActor in
                guard let self, self.isRunning else { return }
                if let http = resp as? HTTPURLResponse, (200..<500).contains(http.statusCode) {
                    self.dashboardReady = true
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 1) {
                        self.pollDashboard(attempt: attempt + 1)
                    }
                }
            }
        }.resume()
    }

    /// Prefer the frozen PyInstaller engine bundled by the cloud build; fall back to system python3.
    private func resolveEngine() -> (URL, [String])? {
        guard let res = Bundle.main.resourceURL else { return nil }

        let frozen = res.appendingPathComponent("engine/SaadLastZEngine")
        if FileManager.default.isExecutableFile(atPath: frozen.path) {
            return (frozen, [])
        }

        let run = res.appendingPathComponent("tool/run.py")
        if FileManager.default.fileExists(atPath: run.path) {
            for candidate in ["/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"] {
                if FileManager.default.isExecutableFile(atPath: candidate) {
                    return (URL(fileURLWithPath: candidate), [run.path])
                }
            }
            append("ERROR: python3 not found — install it or use the full (frozen) build.")
        }
        return nil
    }
}
