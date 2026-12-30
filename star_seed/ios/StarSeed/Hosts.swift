import Foundation

// MARK: - A host: where `star_seed play --lan` runs

/// Where the game is served: a Mac on the same network running
/// `scripts/star_seed play --lan`, which prints its addresses.
struct GameHost: Hashable, Codable, Identifiable {
    static let defaultPort = 8090

    /// An IP address (192.168.1.20) or a name (mac.local).
    var address: String
    var port: Int

    var id: String { label }

    /// As it's typed: `address:port`, or `[address]:port` for IPv6.
    var label: String { "\(bracketedAddress):\(port)" }

    /// The page of the host's own peer, with the touch controls on.
    var pageURL: URL? { URL(string: "http://\(bracketedAddress):\(port)/?touch=1") }

    private var bracketedAddress: String { address.contains(":") ? "[\(address)]" : address }
}

/// The host in what was typed: `address`, `address:port`, `[ipv6]:port`,
/// with or without `http://` and a path. Nil if there's no address or the
/// port isn't one.
func parseGameHost(_ text: String) -> GameHost? {
    var rest = text.trimmingCharacters(in: .whitespacesAndNewlines)
    for scheme in ["http://", "https://"] where rest.lowercased().hasPrefix(scheme) {
        rest = String(rest.dropFirst(scheme.count))
    }
    rest = String(rest.prefix { $0 != "/" && $0 != "?" })
    let (address, portText) = splitHostPort(rest)
    guard !address.isEmpty, !address.contains(" ") else { return nil }
    guard let portText else { return GameHost(address: address, port: GameHost.defaultPort) }
    guard let port = Int(portText), (1...65535).contains(port) else { return nil }
    return GameHost(address: address, port: port)
}

/// `host:port` into its parts; a bare IPv6 address (more than one colon,
/// no brackets) has no port.
private func splitHostPort(_ text: String) -> (String, String?) {
    if text.hasPrefix("["), let close = text.firstIndex(of: "]") {
        let address = String(text[text.index(after: text.startIndex)..<close])
        let after = text[text.index(after: close)...]
        return (address, after.hasPrefix(":") ? String(after.dropFirst()) : nil)
    }
    let colons = text.filter { $0 == ":" }.count
    guard colons == 1, let colon = text.firstIndex(of: ":") else { return (text, nil) }
    return (String(text[..<colon]), String(text[text.index(after: colon)...]))
}

// MARK: - The hosts used before, newest first

enum RecentHosts {
    static let key = "recentHosts"
    static let limit = 8

    static func load(from defaults: UserDefaults = .standard) -> [GameHost] {
        guard let data = defaults.data(forKey: key) else { return [] }
        return (try? JSONDecoder().decode([GameHost].self, from: data)) ?? []
    }

    static func save(_ hosts: [GameHost], to defaults: UserDefaults = .standard) {
        defaults.set(try? JSONEncoder().encode(hosts), forKey: key)
    }

    /// The list with `host` first, once, and at most `limit` long.
    static func adding(_ host: GameHost, to hosts: [GameHost]) -> [GameHost] {
        Array(([host] + hosts.filter { $0 != host }).prefix(limit))
    }
}
