import SwiftUI

/// Star Seed on iOS: the game runs on a Mac (`scripts/star_seed play --lan`);
/// the phone shows its page, full screen, with touch controls.
@main
struct StarSeedApp: App {
    var body: some Scene {
        WindowGroup {
            RootView()
                .preferredColorScheme(.dark)
        }
    }
}

/// The connect screen, or the game once a host is picked.
struct RootView: View {
    @State private var playing: GameHost?

    var body: some View {
        if let host = playing {
            GameScreen(host: host) { playing = nil }
        } else {
            ConnectView { playing = $0 }
        }
    }
}

// MARK: - The look: the page's synthwave neon

enum Neon {
    static let night = Color(red: 7 / 255, green: 3 / 255, blue: 26 / 255)
    static let cyan = Color(red: 0, green: 240 / 255, blue: 1)
    static let pink = Color(red: 1, green: 43 / 255, blue: 214 / 255)
    static let sun = LinearGradient(
        colors: [Color(red: 1, green: 0.9, blue: 0.43), Color(red: 1, green: 0.54, blue: 0.24),
                 Color(red: 1, green: 0.18, blue: 0.63)],
        startPoint: .top, endPoint: .bottom)
    static let font = Font.system(.body, design: .monospaced)
}
