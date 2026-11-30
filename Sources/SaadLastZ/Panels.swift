import SwiftUI
import WebKit

// MARK: - Terminal

struct TerminalPanel: View {
    @ObservedObject var bot: BotController
    @State private var autoscroll = true

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "terminal.fill").foregroundColor(Theme.accent).font(.system(size: 12))
                Text("ENGINE TERMINAL")
                    .font(.system(size: 11, weight: .bold)).tracking(1.5)
                    .foregroundColor(Theme.textDim)
                Spacer()
                Toggle(isOn: $autoscroll) { Text("auto-scroll").font(.system(size: 11)) }
                    .toggleStyle(.switch).tint(Theme.accent).controlSize(.mini)
                    .foregroundColor(Theme.textDim)
                Button(action: bot.clearLogs) {
                    Image(systemName: "trash").font(.system(size: 12))
                }
                .buttonStyle(.plain).foregroundColor(Theme.textDim).help("Clear")
            }
            .padding(.horizontal, 16).padding(.vertical, 11)

            Rectangle().fill(Theme.line).frame(height: 1)

            ScrollViewReader { proxy in
                ScrollView {
                    if bot.logs.isEmpty {
                        VStack(spacing: 8) {
                            Image(systemName: "bolt.horizontal.circle")
                                .font(.system(size: 30)).foregroundColor(Theme.textDim.opacity(0.5))
                            Text(bot.isRunning ? "waiting for output…" : "press START to launch the engine")
                                .font(.system(size: 12)).foregroundColor(Theme.textDim)
                        }
                        .frame(maxWidth: .infinity).padding(.top, 80)
                    } else {
                        LazyVStack(alignment: .leading, spacing: 2) {
                            ForEach(bot.logs) { line in
                                Text(line.text)
                                    .font(.system(size: 11.5, design: .monospaced))
                                    .foregroundColor(line.color)
                                    .textSelection(.enabled)
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                    .id(line.id)
                            }
                            Color.clear.frame(height: 1).id("BOTTOM")
                        }
                        .padding(16)
                    }
                }
                .onChange(of: bot.logs.count) { _ in
                    guard autoscroll else { return }
                    withAnimation(.easeOut(duration: 0.12)) { proxy.scrollTo("BOTTOM", anchor: .bottom) }
                }
            }
        }
        .background(Theme.panel)
    }
}

// MARK: - Dashboard

struct DashboardPanel: View {
    @ObservedObject var bot: BotController
    @State private var reloadToken = 0

    var body: some View {
        ZStack {
            Theme.panel
            if bot.dashboardReady {
                WebView(url: bot.dashboardURL, reloadToken: $reloadToken)
            } else {
                VStack(spacing: 14) {
                    if bot.isRunning {
                        ProgressView().controlSize(.large).tint(Theme.accent)
                        Text("Bringing the dashboard up…")
                            .font(.system(size: 13)).foregroundColor(Theme.textDim)
                    } else {
                        Image(systemName: "gauge.with.dots.needle.bottom.50percent")
                            .font(.system(size: 34)).foregroundColor(Theme.textDim.opacity(0.5))
                        Text("Engine is off").font(.system(size: 13)).foregroundColor(Theme.textDim)
                    }
                }
            }
            if bot.dashboardReady {
                VStack {
                    HStack {
                        Spacer()
                        Button { reloadToken += 1 } label: {
                            Image(systemName: "arrow.clockwise").font(.system(size: 12))
                        }
                        .buttonStyle(.plain).foregroundColor(Theme.textDim)
                        .padding(8).background(Theme.panelHi).clipShape(Circle())
                        .padding(12).help("Reload dashboard")
                    }
                    Spacer()
                }
            }
        }
    }
}

/// Thin WKWebView wrapper that reloads when `reloadToken` changes.
struct WebView: NSViewRepresentable {
    let url: URL
    @Binding var reloadToken: Int

    func makeNSView(context: Context) -> WKWebView {
        let view = WKWebView()
        view.load(URLRequest(url: url))
        return view
    }

    func updateNSView(_ view: WKWebView, context: Context) {
        if context.coordinator.last != reloadToken {
            context.coordinator.last = reloadToken
            view.load(URLRequest(url: url))
        }
    }

    func makeCoordinator() -> Coordinator { Coordinator() }
    final class Coordinator { var last = 0 }
}
