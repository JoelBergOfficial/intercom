import Foundation
import os

/// Holds the 5 ms blocks that arrive from the Mac and hands out audio to the output, a few ms behind.
///
/// - Blocks are stored by sequence number, so late or out-of-order packets land in the right place and a block the
///   Mac re-sent inside the next packet fills its hole.
/// - Playback is steered toward `target` seconds of queued audio by playing up to 0.5% faster or slower (inaudible,
///   linear interpolation). That also soaks up the drift between the Mac's clock and this device's.
/// - Auto: every 2 s we measure how far the queue dipped below its average as packets arrived (the network's
///   jitter; a stall counts by how long it lasted). The target heads toward the worst dip of the last minute plus
///   a small margin: up straight away, down halfway per step. Running dry bumps the target up and holds it for a
///   while (5 s, 10 s ... 80 s if it keeps happening); that caution fades after a minute without trouble.
///
/// The network thread calls `insert`, the audio thread calls `render`. Both are short and share one unfair lock.
final class JitterBuffer: @unchecked Sendable {
    struct Stats {
        var target = 0.0, queued = 0.0, auto = true, channels = 1
        var gaps = 0, skips = 0, lost = 0, recovered = 0
        var peak: Float = 0
        var playing = false
    }

    let rate = 48000.0
    let blockFrames = 240
    private let slots = 512                         // 2.5 s of history

    private var samples: [Float]
    private var slotSeq: [Int64]
    private var channels = 1

    private var latest: Int64 = -1                  // newest block we have
    private var readPos = 0.0                       // next frame to play (absolute: seq * 240 + offset)
    private var priming = true                      // waiting for enough audio to (re)start
    private var primeFrom: Int64 = -1
    private var underrunAt = 0.0
    private var lastLostBlock: Int64 = -1

    // buffer control
    private var target = 0.03
    private var auto = true
    private var avgErr = 0.0
    private var winMin = Double.infinity, winSum = 0.0, winN = 0, winGap = false, winStart = 0.0
    private var spreads: [Double] = []
    private var holdUntil = 0.0, strikes = 0, lastStrike = 0.0

    private var stats = Stats()

    static let autoFloor = 0.005, autoCeil = 0.3, safety = 0.003
    static let trim = 0.005, trimGain = 0.25, windowSeconds = 2.0, history = 30

    private let lockPtr: UnsafeMutablePointer<os_unfair_lock> = {
        let p = UnsafeMutablePointer<os_unfair_lock>.allocate(capacity: 1)
        p.initialize(to: os_unfair_lock())
        return p
    }()

    init() {
        samples = [Float](repeating: 0, count: slots * blockFrames * 2)
        slotSeq = [Int64](repeating: -1, count: slots)
    }

    @inline(__always) private func locked<T>(_ body: () -> T) -> T {
        os_unfair_lock_lock(lockPtr)
        defer { os_unfair_lock_unlock(lockPtr) }
        return body()
    }

    private var now: Double { ProcessInfo.processInfo.systemUptime }

    // MARK: settings

    /// `ms == nil` means auto.
    func setBuffer(ms: Double?) {
        locked {
            if let ms {
                auto = false
                target = ms / 1000
            } else if !auto {
                auto = true
                target = min(max(target, Self.autoFloor), Self.autoCeil)
                strikes = 0; holdUntil = 0; spreads = []
            }
        }
    }

    func reset() {
        locked { resetLocked(channels: channels) }
    }

    private func resetLocked(channels: Int) {
        self.channels = channels
        for i in slotSeq.indices { slotSeq[i] = -1 }
        latest = -1
        priming = true
        primeFrom = -1
        underrunAt = 0
        avgErr = 0
    }

    // MARK: network side

    /// `pcm` is one block of interleaved 16-bit samples. `redundant` = the copy of the previous block that rides
    /// along in each packet; it only ever fills a hole.
    func insert(seq: Int64, channels: Int, pcm: UnsafeBufferPointer<Int16>, redundant: Bool) {
        locked {
            if channels != self.channels { resetLocked(channels: channels) }
            if latest >= 0 && (seq < latest - 2000 || seq > latest + Int64(slots)) {
                resetLocked(channels: channels)        // the Mac restarted, or we were away a long time
            }
            if latest >= 0 && seq <= latest - Int64(slots) + 2 { return }   // far too old
            let slot = Int(seq % Int64(slots))
            if slotSeq[slot] == seq { return }                              // already have it
            if redundant && latest >= 0 { stats.recovered += 1 }     // a lost packet, filled from the next one

            let base = slot * blockFrames * 2
            let n = min(pcm.count, blockFrames * channels)
            var peak: Float = 0
            for i in 0..<n {
                let x = Float(pcm[i]) / 32768
                samples[base + i] = x
                peak = max(peak, abs(x))
            }
            slotSeq[slot] = seq
            if !redundant { stats.peak = max(stats.peak, peak) }

            if seq > latest {
                let before = latest
                latest = seq
                if !redundant { arrived(before: before) }
            }
        }
    }

    private func arrived(before: Int64) {
        let bf = Double(blockFrames)
        let t = now
        if priming {
            if primeFrom < 0 || primeFrom > latest { primeFrom = latest }
            if underrunAt > 0 {
                // how long we went without audio: that stall belongs in the jitter estimate
                winMin = min(winMin, -(t - underrunAt))
                winSum += target; winN += 1
                underrunAt = 0
            }
            let queued = Double(latest + 1 - primeFrom) * bf / rate
            if queued >= target {
                readPos = max(Double(primeFrom) * bf, Double(latest + 1) * bf - target * rate)
                priming = false
                avgErr = 0
            }
            autoStep(t)
            return
        }
        let ahead = (Double(before + 1) * bf - readPos) / rate      // audio still queued as this block landed
        winMin = min(winMin, ahead)
        winSum += ahead; winN += 1
        if ahead - target > max(0.06, target) {
            readPos = Double(latest + 1) * bf - target * rate          // far behind: jump to catch up
            stats.skips += 1
            avgErr = 0
        } else {
            avgErr += 0.02 * ((ahead - target) - avgErr)
        }
        autoStep(t)
    }

    private func autoStep(_ t: Double) {
        if winStart == 0 { winStart = t }
        guard t - winStart >= Self.windowSeconds else { return }
        if winN > 10 { spreads.append(winSum / Double(winN) - winMin) }
        if spreads.count > Self.history { spreads.removeFirst() }
        if strikes > 0 && t - lastStrike > 60 { strikes -= 1; lastStrike = t }
        if auto && !winGap, let worst = spreads.max() {
            let want = min(Self.autoCeil, max(Self.autoFloor, worst * 1.2 + Self.safety))
            if want > target { target = want }                              // close call: back off now
            else if t > holdUntil { target -= (target - want) * 0.5 }       // clean: creep down
        }
        winMin = .infinity; winSum = 0; winN = 0; winGap = false; winStart = t
    }

    private func ranDry() {
        stats.gaps += 1
        winGap = true
        let t = now
        if auto {
            strikes = min(5, strikes + 1)
            lastStrike = t
            target = min(Self.autoCeil, target + max(0.01, target * 0.5))
            holdUntil = t + 5 * pow(2, Double(strikes - 1))
        }
        priming = true
        primeFrom = latest + 1
        underrunAt = t
    }

    // MARK: audio side

    func render(frames: Int, left: UnsafeMutablePointer<Float>, right: UnsafeMutablePointer<Float>?) {
        locked {
            var i = 0
            if !priming && latest >= 0 {
                let speed = 1 + max(-Self.trim, min(Self.trim, avgErr * Self.trimGain))
                let bf = Int64(blockFrames)
                while i < frames {
                    let f0 = Int64(readPos)
                    if f0 / bf > latest { ranDry(); break }
                    let frac = Float(readPos - Double(f0))
                    let a = frame(f0)
                    let b = (f0 + 1) / bf > latest ? a : frame(f0 + 1)
                    left[i] = a.0 + (b.0 - a.0) * frac
                    right?[i] = a.1 + (b.1 - a.1) * frac
                    readPos += speed
                    i += 1
                }
            }
            while i < frames { left[i] = 0; right?[i] = 0; i += 1 }
        }
    }

    @inline(__always) private func frame(_ f: Int64) -> (Float, Float) {
        let blk = f / Int64(blockFrames)
        let slot = Int(blk % Int64(slots))
        guard slotSeq[slot] == blk else {
            if blk != lastLostBlock { lastLostBlock = blk; stats.lost += 1 }   // never arrived: silence
            return (0, 0)
        }
        let off = Int(f % Int64(blockFrames))
        let base = slot * blockFrames * 2
        if channels == 2 { return (samples[base + off * 2], samples[base + off * 2 + 1]) }
        let x = samples[base + off]
        return (x, x)
    }

    // MARK: display

    /// A copy of the numbers for the screen; resets the level peak.
    func snapshot() -> Stats {
        locked {
            var s = stats
            s.target = target
            s.auto = auto
            s.channels = channels
            s.playing = !priming && latest >= 0
            s.queued = s.playing ? (Double(latest + 1) * Double(blockFrames) - readPos) / rate : 0
            stats.peak = 0
            return s
        }
    }
}
