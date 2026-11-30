import SwiftUI

struct ContentView: View {
    @EnvironmentObject var bot: BotController
    @State private var tab = 0          // 0 = terminal, 1 = dashboard

    var body: some View {
        HStack(spacing: 0) {
            SideRail(tab: $tab)
                .frame(width: 248)
            Rectangle().fill(Theme.line).frame(width: 1)
            ZStack {
                if tab == 0 { TerminalPanel(bot: bot) }
                else        { DashboardPanel(bot: bot) }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        .background(Theme.bg.ignoresSafeArea())
    }
}

// MARK: - Left control rail

struct SideRail: View {
    @EnvironmentObject var bot: BotController
    @Binding var tab: Int

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Wordmark()
                .padding(.top, 26).padding(.horizontal, 22)

            StatusPill(running: bot.isRunning, ready: bot.dashboardReady)
                .padding(.horizontal, 22).padding(.top, 20)

            PowerButton(running: bot.isRunning) { bot.toggle() }
                .padding(.horizontal, 22).padding(.top, 22)

            UptimeRow(startedAt: bot.startedAt, port: bot.port, ready: bot.dashboardReady)
                .padding(.horizontal, 22).padding(.top, 18)

            Rectangle().fill(Theme.line).frame(height: 1)
                .padding(.horizontal, 22).padding(.vertical, 20)

            VStack(spacing: 6) {
                RailTab(icon: "terminal", title: "Terminal", index: 0, tab: $tab)
                RailTab(icon: "gauge.with.dots.needle.bottom.50percent", title: "Dashboard", index: 1, tab: $tab)
            }
            .padding(.horizontal, 14)

            Spacer()

            Text("SAAD · LAST Z")
                .font(.system(size: 10, weight: .semibold)).tracking(2)
                .foregroundColor(Theme.textDim.opacity(0.6))
                .padding(.horizontal, 22).padding(.bottom, 18)
        }
        .frame(maxHeight: .infinity, alignment: .top)
        .background(Theme.panel.opacity(0.5))
    }
}

struct Wordmark: View {
    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                RoundedRectangle(cornerRadius: 11, style: .continuous)
                    .fill(Theme.brandGradient)
                    .frame(width: 44, height: 44)
                Image(systemName: "shield.lefthalf.filled")
                    .font(.system(size: 21, weight: .bold)).foregroundColor(.black.opacity(0.85))
            }
            VStack(alignment: .leading, spacing: 1) {
                Text("Saad").font(.system(size: 19, weight: .heavy)).foregroundColor(Theme.text)
                Text("LAST Z").font(.system(size: 11, weight: .bold)).tracking(3)
                    .foregroundColor(Theme.accent)
            }
        }
    }
}

struct StatusPill: View {
    let running: Bool
    let ready: Bool
    @State private var pulse = false

    private var label: String {
        if !running { return "OFFLINE" }
        return ready ? "ONLINE" : "STARTING"
    }
    private var tint: Color {
        if !running { return Theme.textDim }
        return ready ? Theme.accent : Theme.amber
    }

    var body: some View {
        HStack(spacing: 9) {
            ZStack {
                Circle().fill(tint.opacity(0.25)).frame(width: 18, height: 18)
                    .scaleEffect(running && pulse ? 1.5 : 1).opacity(running && pulse ? 0 : 1)
                Circle().fill(tint).frame(width: 9, height: 9)
            }
            Text(label).font(.system(size: 12, weight: .bold)).tracking(1.5).foregroundColor(tint)
            Spacer()
        }
        .padding(.vertical, 10).padding(.horizontal, 14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 10).fill(Theme.panelHi))
        .onAppear {
            withAnimation(.easeOut(duration: 1.1).repeatForever(autoreverses: false)) { pulse = true }
        }
    }
}

struct PowerButton: View {
    let running: Bool
    let action: () -> Void
    @State private var hover = false

    var body: some View {
        Button(action: action) {
            HStack(spacing: 10) {
                Image(systemName: running ? "stop.fill" : "play.fill")
                    .font(.system(size: 14, weight: .bold))
                Text(running ? "STOP" : "START")
                    .font(.system(size: 15, weight: .heavy)).tracking(1)
            }
            .frame(maxWidth: .infinity).padding(.vertical, 14)
            .foregroundColor(running ? Theme.danger : .black.opacity(0.9))
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(running ? Theme.danger.opacity(0.14) : Color.clear)
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .fill(running ? AnyShapeStyle(Color.clear) : AnyShapeStyle(Theme.brandGradient)))
                    .overlay(
                        RoundedRectangle(cornerRadius: 12, style: .continuous)
                            .stroke(running ? Theme.danger.opacity(0.6) : Color.clear, lineWidth: 1.5))
            )
            .shadow(color: running ? .clear : Theme.accent.opacity(hover ? 0.45 : 0.25),
                    radius: hover ? 16 : 10, y: 4)
        }
        .buttonStyle(.plain)
        .scaleEffect(hover ? 1.015 : 1)
        .onHover { hover = $0 }
        .animation(.easeOut(duration: 0.15), value: hover)
        .animation(.easeOut(duration: 0.2), value: running)
    }
}

struct UptimeRow: View {
    let startedAt: Date?
    let port: Int
    let ready: Bool

    var body: some View {
        TimelineView(.periodic(from: .now, by: 1)) { _ in
            HStack(spacing: 0) {
                meta(title: "UPTIME", value: uptimeText)
                Rectangle().fill(Theme.line).frame(width: 1, height: 26)
                meta(title: "PORT", value: ready ? "\(port)" : "—")
            }
            .padding(.vertical, 10)
            .background(RoundedRectangle(cornerRadius: 10).fill(Theme.panelHi.opacity(0.5)))
        }
    }

    private func meta(title: String, value: String) -> some View {
        VStack(spacing: 3) {
            Text(title).font(.system(size: 9, weight: .bold)).tracking(1.2).foregroundColor(Theme.textDim)
            Text(value).font(.system(size: 13, weight: .semibold, design: .monospaced)).foregroundColor(Theme.text)
        }
        .frame(maxWidth: .infinity)
    }

    private var uptimeText: String {
        guard let startedAt else { return "—" }
        let s = Int(Date().timeIntervalSince(startedAt))
        return String(format: "%02d:%02d", s / 60, s % 60)
    }
}

struct RailTab: View {
    let icon: String
    let title: String
    let index: Int
    @Binding var tab: Int

    var body: some View {
        Button { tab = index } label: {
            HStack(spacing: 11) {
                Image(systemName: icon).font(.system(size: 13, weight: .semibold)).frame(width: 18)
                Text(title).font(.system(size: 13, weight: .medium))
                Spacer()
            }
            .foregroundColor(tab == index ? Theme.text : Theme.textDim)
            .padding(.vertical, 10).padding(.horizontal, 12)
            .background(
                RoundedRectangle(cornerRadius: 9)
                    .fill(tab == index ? Theme.panelHi : Color.clear))
        }
        .buttonStyle(.plain)
    }
}
