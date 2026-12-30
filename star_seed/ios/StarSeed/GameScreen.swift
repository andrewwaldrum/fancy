import SwiftUI
import WebKit

/// The game: the host's page, full screen. A small button leaves it; if
/// the page can't be reached, it says why and offers to try again.
struct GameScreen: View {
    let host: GameHost
    let leave: () -> Void

    @State private var failure: String?
    @State private var attempt = 0

    var body: some View {
        ZStack(alignment: .leading) {  // the leave button: mid-left, clear of the page's controls
            Neon.night.ignoresSafeArea()
            if let url = host.pageURL {
                GamePage(url: url, attempt: attempt) { failure = $0 }
                    .ignoresSafeArea()
            }
            Button(action: leave) {
                Image(systemName: "xmark")
                    .font(.system(size: 12, weight: .bold))
                    .foregroundStyle(Neon.cyan)
                    .frame(width: 28, height: 28)
                    .background(Neon.night.opacity(0.6), in: Circle())
                    .overlay(Circle().stroke(Neon.cyan.opacity(0.6)))
            }
            .accessibilityLabel("Leave the game")
            .padding(.leading, 6)
            if let failure {
                unreachable(failure)
            }
        }
        .statusBarHidden()
        .persistentSystemOverlays(.hidden)
        .onAppear { UIApplication.shared.isIdleTimerDisabled = true }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
    }

    private func unreachable(_ reason: String) -> some View {
        VStack(spacing: 14) {
            Text("NO LINK TO \(host.label)")
                .font(Neon.font.bold()).kerning(3).foregroundStyle(Neon.pink)
            Text(reason).font(Neon.font).foregroundStyle(Neon.cyan).multilineTextAlignment(.center)
            Text("Is `star_seed play --lan` running, on this network?")
                .font(Neon.font).foregroundStyle(Neon.cyan.opacity(0.7))
            HStack(spacing: 16) {
                Button("TRY AGAIN") { failure = nil; attempt += 1 }
                Button("BACK", action: leave)
            }
            .font(Neon.font.bold()).foregroundStyle(.white)
        }
        .padding(28)
        .background(Neon.night.opacity(0.92))
        .overlay(Rectangle().stroke(Neon.pink, lineWidth: 2))
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// A WKWebView showing `url`, loaded again whenever `attempt` changes.
/// `failed` hears why a load failed.
struct GamePage: UIViewRepresentable {
    let url: URL
    let attempt: Int
    let failed: (String) -> Void

    func makeCoordinator() -> Coordinator { Coordinator(failed: failed) }

    func makeUIView(context: Context) -> WKWebView {
        let configuration = WKWebViewConfiguration()
        configuration.allowsInlineMediaPlayback = true
        let page = WKWebView(frame: .zero, configuration: configuration)
        page.navigationDelegate = context.coordinator
        page.isOpaque = false
        page.backgroundColor = UIColor(Neon.night)
        page.scrollView.isScrollEnabled = false
        page.scrollView.bounces = false
        page.scrollView.contentInsetAdjustmentBehavior = .never
        #if DEBUG
        page.isInspectable = true  // Safari > Develop shows the page's console
        #endif
        return page
    }

    func updateUIView(_ page: WKWebView, context: Context) {
        guard context.coordinator.loadedAttempt != attempt else { return }
        context.coordinator.loadedAttempt = attempt
        page.load(URLRequest(url: url, timeoutInterval: 10))
    }

    final class Coordinator: NSObject, WKNavigationDelegate {
        let failed: (String) -> Void
        var loadedAttempt: Int?

        init(failed: @escaping (String) -> Void) { self.failed = failed }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            failed(error.localizedDescription)
        }

        func webView(
            _ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!,
            withError error: Error
        ) {
            failed(error.localizedDescription)
        }
    }
}
