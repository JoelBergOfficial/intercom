import Foundation
import Network
import SwiftUI

struct Mix: Decodable, Identifiable, Hashable {
    let id: String
    let name: String
    let channels: Int
}

/// What the Mac sends in reply to every hello (and whenever something changes).
struct ServerConfig: Decodable {
    let mixes: [Mix]
    let mix: String?
    let channels: Int
    let buffer: Buffer

    /// "auto" or a number of ms
    enum Buffer: Decodable {
        case auto, ms(Double)
        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            self = (try? c.decode(Double.self)).map { .ms($0) } ?? .auto
        }
    }
}

struct Server: Identifiable, Hashable {
    let id: String          // Bonjour name, or "host:port" typed in
    let name: String
    let endpoint: NWEndpoint
}

/// Finds the Mac, keeps a UDP conversation going with it, and feeds the jitter buffer.
///
/// Every second we send a hello (which mix, our name, whether we're listening). The Mac answers each one with its
/// config and, while we're listening, streams audio. No answer for a few seconds = we've lost it.
final class Receiver: ObservableObject {
    @Published var servers: [Server] = []
    @Published var server: Server?
    @Published var connected = false
    @Published var mixes: [Mix] = []
    @Published var mixId: String = UserDefaults.standard.string(forKey: "mix") ?? ""
    @Published var listening = false
    @Published var name: String = UserDefaults.standard.string(forKey: "name") ?? "" {
        didSet { UserDefaults.standard.set(name, forKey: "name"); sendHello() }
    }
    @Published var volume: Float = UserDefaults.standard.object(forKey: "volume") != nil
        ? UserDefaults.standard.float(forKey: "volume") : 1 {
        didSet { audio.volume = volume; UserDefaults.standard.set(volume, forKey: "volume") }
    }
    @Published var level: Float = 0
    @Published var status = "Looking for the Mac…"
    @Published var detail = ""

    let jitter = JitterBuffer()
    private lazy var audio = AudioOutput(buffer: jitter)
    private var browser: NWBrowser?
    private var conn: NWConnection?
    private let net = DispatchQueue(label: "intercom.net", qos: .userInteractive)
    private var helloTimer: DispatchSourceTimer?
    private var uiTimer: Timer?
    private var lastConfig = Date.distantPast
    private var scratch = [Int16](repeating: 0, count: 240 * 2)

    static let port: UInt16 = 8080

    // MARK: start up

    func begin() {
        guard browser == nil else { return }
        audio.volume = volume
        browse()
        // for testing: Intercom -host 127.0.0.1 [-port 8080] [-listen YES]
        if let host = UserDefaults.standard.string(forKey: "host") {
            let port = UserDefaults.standard.integer(forKey: "port")
            connect(manual: host, port: port > 0 ? UInt16(port) : Self.port)
            if UserDefaults.standard.bool(forKey: "listen") {
                DispatchQueue.main.asyncAfter(deadline: .now() + 1) { if !self.listening { self.toggleListen() } }
            }
        }
        uiTimer = Timer.scheduledTimer(withTimeInterval: 0.2, repeats: true) { [weak self] _ in self?.refreshStatus() }
    }

    private func browse() {
        let b = NWBrowser(for: .bonjour(type: "_intercom._udp", domain: nil), using: .udp)
        b.browseResultsChangedHandler = { [weak self] results, _ in
            guard let self else { return }
            self.servers = results.compactMap { r in
                if case let .service(name, _, _, _) = r.endpoint { return Server(id: name, name: name, endpoint: r.endpoint) }
                return nil
            }.sorted { $0.name < $1.name }
            // reconnect to the Mac we used last time, or the only one there is
            if self.server == nil {
                let last = UserDefaults.standard.string(forKey: "server")
                if let s = self.servers.first(where: { $0.id == last }) ?? (self.servers.count == 1 ? self.servers.first : nil) {
                    self.connect(s)
                }
            }
        }
        b.start(queue: .main)
        browser = b
    }

    // MARK: connection

    func connect(manual text: String, port: UInt16 = Receiver.port) {
        var host = text.trimmingCharacters(in: .whitespaces)
        var p = port
        if let colon = host.lastIndex(of: ":"), let n = UInt16(host[host.index(after: colon)...]) {
            p = n
            host = String(host[..<colon])
        }
        guard !host.isEmpty, let nwPort = NWEndpoint.Port(rawValue: p) else { return }
        connect(Server(id: "\(host):\(p)", name: host, endpoint: .hostPort(host: NWEndpoint.Host(host), port: nwPort)))
    }

    func connect(_ s: Server) {
        disconnect()
        server = s
        UserDefaults.standard.set(s.id, forKey: "server")
        status = "Connecting to \(s.name)…"
        jitter.reset()

        let params = NWParameters.udp
        params.serviceClass = .interactiveVoice      // Wi-Fi voice queue, same as the Mac marks its packets
        let c = NWConnection(to: s.endpoint, using: params)
        c.stateUpdateHandler = { [weak self] state in
            if case .ready = state { self?.sendHello() }
        }
        c.start(queue: net)
        conn = c
        receive(on: c)

        let t = DispatchSource.makeTimerSource(queue: net)
        t.schedule(deadline: .now(), repeating: 1.0)
        t.setEventHandler { [weak self] in self?.sendHello() }
        t.resume()
        helloTimer = t
    }

    private func disconnect() {
        helloTimer?.cancel()
        helloTimer = nil
        if let c = conn {
            c.send(content: Data("ICB1".utf8), completion: .contentProcessed { _ in c.cancel() })
        }
        conn = nil
        connected = false
    }

    func sendHello() {
        let msg: [String: Any] = ["mix": mixId, "name": name, "listen": listening]
        guard let c = conn, let json = try? JSONSerialization.data(withJSONObject: msg) else { return }
        c.send(content: Data("ICH1".utf8) + json, completion: .idempotent)
    }

    private func receive(on c: NWConnection) {
        c.receiveMessage { [weak self] data, _, _, error in
            guard let self, c === self.conn else { return }
            if let data { self.handle(data) }
            if error == nil { self.receive(on: c) }
        }
    }

    /// Runs on the network queue.
    private func handle(_ data: Data) {
        guard data.count >= 4 else { return }
        let kind = data.prefix(4)
        if kind == Data("ICA1".utf8) {
            guard data.count >= 12 else { return }
            data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
                let seq = Int64(raw.loadUnaligned(fromByteOffset: 4, as: UInt32.self).littleEndian)
                let channels = Int(raw[8])
                let hasPrev = raw[9] != 0
                let frames = Int(raw.loadUnaligned(fromByteOffset: 10, as: UInt16.self).littleEndian)
                let count = frames * channels
                guard channels == 1 || channels == 2, count <= scratch.count, raw.count >= 12 + count * 2 else { return }
                func put(_ offset: Int, _ s: Int64, redundant: Bool) {
                    scratch.withUnsafeMutableBytes { dst in
                        dst.copyMemory(from: UnsafeRawBufferPointer(rebasing: raw[offset ..< offset + count * 2]))
                    }
                    scratch.withUnsafeBufferPointer { buf in
                        jitter.insert(seq: s, channels: channels,
                                      pcm: UnsafeBufferPointer(rebasing: buf[0..<count]), redundant: redundant)
                    }
                }
                if hasPrev && raw.count >= 12 + count * 4 && seq > 0 {
                    put(12 + count * 2, seq - 1, redundant: true)
                }
                put(12, seq, redundant: false)
            }
        } else if kind == Data("ICJ1".utf8) {
            guard let cfg = try? JSONDecoder().decode(ServerConfig.self, from: data.dropFirst(4)) else { return }
            switch cfg.buffer {
            case .auto: jitter.setBuffer(ms: nil)
            case .ms(let v): jitter.setBuffer(ms: v)
            }
            DispatchQueue.main.async {
                self.lastConfig = Date()
                self.connected = true
                self.mixes = cfg.mixes
                if let m = cfg.mix, m != self.mixId {
                    self.mixId = m
                    UserDefaults.standard.set(m, forKey: "mix")
                }
            }
        }
    }

    // MARK: actions

    func pick(_ mix: Mix) {
        mixId = mix.id
        UserDefaults.standard.set(mix.id, forKey: "mix")
        sendHello()                                  // the Mac switches us straight away
    }

    func toggleListen() {
        if listening {
            listening = false
            audio.stop()
        } else {
            jitter.reset()
            do {
                try audio.start()
                listening = true
            } catch {
                status = "Couldn't start audio: \(error.localizedDescription)"
            }
        }
        sendHello()
    }

    // MARK: status

    private func refreshStatus() {
        if connected && Date().timeIntervalSince(lastConfig) > 4 { connected = false }
        let s = jitter.snapshot()
        level = s.peak
        guard let server else {
            status = servers.isEmpty ? "Looking for the Mac…" : "Pick the Mac to connect to"
            detail = ""
            return
        }
        if !connected {
            status = "Can't reach \(server.name)"
            detail = "Same Wi-Fi as the Mac? Is Intercom running there?"
            return
        }
        guard listening else {
            status = "Connected to \(server.name)"
            detail = ""
            return
        }
        if !s.playing {
            status = "Waiting for audio…"
            detail = "Has Start been pressed on the Mac?"
            return
        }
        // queue + output + the Mac's 5 ms capture block
        let delay = s.queued + audio.outputLatency + 0.005
        status = "Delay ≈ \(Int((delay * 1000).rounded())) ms"
        detail = "Buffer \(Int((s.target * 1000).rounded())) ms\(s.auto ? " (auto)" : "") · \(s.channels == 2 ? "Stereo" : "Mono")\n"
            + "Gaps \(s.gaps) · Skips \(s.skips) · Lost \(s.lost) · Saved \(s.recovered)"
        if UserDefaults.standard.bool(forKey: "logStats") {
            print("stats delay=\(Int(delay * 1000))ms target=\(Int(s.target * 1000))ms queued=\(Int(s.queued * 1000))ms "
                  + "out=\(Int(audio.outputLatency * 1000))ms peak=\(String(format: "%.3f", s.peak)) "
                  + "gaps=\(s.gaps) skips=\(s.skips) lost=\(s.lost) saved=\(s.recovered)")
            fflush(stdout)
        }
    }
}
