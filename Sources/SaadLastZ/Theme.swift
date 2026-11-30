import SwiftUI

/// Visual language for Saad Last z — a dark survival-ops console.
enum Theme {
    static let bg       = Color(red: 0.047, green: 0.059, blue: 0.078)   // near-black navy
    static let panel    = Color(red: 0.078, green: 0.094, blue: 0.122)
    static let panelHi  = Color(red: 0.11,  green: 0.133, blue: 0.17)
    static let accent   = Color(red: 0.16,  green: 0.86,  blue: 0.56)    // signal green
    static let accentDim = Color(red: 0.10, green: 0.50,  blue: 0.37)
    static let amber    = Color(red: 0.98,  green: 0.76,  blue: 0.36)
    static let danger   = Color(red: 0.96,  green: 0.36,  blue: 0.36)
    static let text     = Color(red: 0.90,  green: 0.93,  blue: 0.96)
    static let textDim  = Color(red: 0.52,  green: 0.58,  blue: 0.66)
    static let line     = Color.white.opacity(0.07)

    static let brandGradient = LinearGradient(
        colors: [accent, Color(red: 0.20, green: 0.70, blue: 0.90)],
        startPoint: .topLeading, endPoint: .bottomTrailing)
}

/// One line of engine output, classified so the terminal can colour it.
struct LogLine: Identifiable {
    let id = UUID()
    let text: String

    enum Kind { case normal, good, warn, error }

    var kind: Kind {
        let t = text.lowercased()
        if t.contains("error") || t.contains("fail") || t.contains("crash")
            || t.contains("traceback") || t.contains("couldn't") { return .error }
        if t.contains("logged in") || t.contains("ready") || t.contains("sent:")
            || t.contains("indexed") || t.contains("dashboard:") || t.contains("done") { return .good }
        if t.contains("scanning") || t.contains("search") || t.contains("throttl")
            || t.contains("paus") || t.contains("waiting") || t.contains("warn") { return .warn }
        return .normal
    }

    var color: Color {
        switch kind {
        case .good:   return Theme.accent
        case .warn:   return Theme.amber
        case .error:  return Theme.danger
        case .normal: return Theme.text.opacity(0.82)
        }
    }
}
