import SwiftUI

@main
struct SaadLastZApp: App {
    @StateObject private var bot = BotController()

    var body: some Scene {
        WindowGroup {
            ContentView()
                .environmentObject(bot)
                .frame(minWidth: 940, minHeight: 600)
                .preferredColorScheme(.dark)
        }
        .windowStyle(.hiddenTitleBar)
        .defaultSize(width: 1060, height: 720)
        .commands { CommandGroup(replacing: .newItem) {} }
    }
}
