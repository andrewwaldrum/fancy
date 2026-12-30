import SwiftUI

/// Pick the Mac to play on: type its address, or tap one used before.
struct ConnectView: View {
    let connect: (GameHost) -> Void

    @State private var typed = ""
    @State private var recent = RecentHosts.load()
    @FocusState private var typing: Bool

    private var host: GameHost? { parseGameHost(typed) }

    var body: some View {
        ZStack {
            Neon.night.ignoresSafeArea()
            HStack(alignment: .top, spacing: 40) {
                VStack(alignment: .leading, spacing: 18) {
                    Text("STAR SEED")
                        .font(.system(size: 40, weight: .bold, design: .monospaced))
                        .kerning(8)
                        .foregroundStyle(Neon.sun)
                        .shadow(color: Neon.pink, radius: 10)
                    Text("On your Mac, in star_seed:")
                        .font(Neon.font).foregroundStyle(Neon.cyan.opacity(0.8))
                    Text("scripts/star_seed play --lan")
                        .font(Neon.font.bold()).foregroundStyle(.white)
                        .textSelection(.enabled)
                    Text("Then type an address it prints.")
                        .font(Neon.font).foregroundStyle(Neon.cyan.opacity(0.8))
                    HStack {
                        TextField("192.168.1.20:8090", text: $typed)
                            .font(Neon.font)
                            .textInputAutocapitalization(.never)
                            .autocorrectionDisabled()
                            .keyboardType(.URL)
                            .submitLabel(.go)
                            .focused($typing)
                            .onSubmit(play)
                            .padding(10)
                            .overlay(RoundedRectangle(cornerRadius: 4).stroke(Neon.cyan, lineWidth: 1.5))
                        Button("PLAY", action: play)
                            .font(Neon.font.bold())
                            .padding(.horizontal, 18).padding(.vertical, 10)
                            .foregroundStyle(Neon.night)
                            .background(host == nil ? Neon.cyan.opacity(0.3) : Neon.cyan)
                            .clipShape(RoundedRectangle(cornerRadius: 4))
                            .disabled(host == nil)
                    }
                }
                .frame(maxWidth: 460)
                if !recent.isEmpty {
                    recentList
                }
            }
            .padding(32)
        }
    }

    private var recentList: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("RECENT").font(Neon.font.bold()).kerning(3).foregroundStyle(Neon.pink)
            ScrollView {
                VStack(alignment: .leading, spacing: 8) {
                    ForEach(recent) { host in
                        HStack {
                            Button(host.label) { start(host) }
                                .font(Neon.font).foregroundStyle(Neon.cyan)
                            Spacer()
                            Button {
                                forget(host)
                            } label: {
                                Image(systemName: "xmark").foregroundStyle(Neon.cyan.opacity(0.5))
                            }
                            .accessibilityLabel("Forget \(host.label)")
                        }
                        .padding(10)
                        .overlay(RoundedRectangle(cornerRadius: 4).stroke(Neon.cyan.opacity(0.4)))
                    }
                }
            }
        }
        .frame(maxWidth: 280)
    }

    private func play() {
        if let host { start(host) }
    }

    private func start(_ host: GameHost) {
        typing = false
        recent = RecentHosts.adding(host, to: recent)
        RecentHosts.save(recent)
        connect(host)
    }

    private func forget(_ host: GameHost) {
        recent.removeAll { $0 == host }
        RecentHosts.save(recent)
    }
}
