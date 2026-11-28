import AVFoundation
#if os(macOS)
import CoreAudio
#endif

/// Plays whatever the jitter buffer hands out, with the smallest output buffer the hardware will take.
final class AudioOutput {
    private let engine = AVAudioEngine()
    private let source: AVAudioSourceNode
    private var observers: [NSObjectProtocol] = []
    private(set) var running = false
    private let ioFrames: UInt32 = 128               // ~2.7 ms at 48 kHz

    var volume: Float = 1 {
        didSet { engine.mainMixerNode.outputVolume = volume }
    }

    init(buffer: JitterBuffer) {
        let format = AVAudioFormat(standardFormatWithSampleRate: buffer.rate, channels: 2)!
        source = AVAudioSourceNode(format: format) { _, _, frameCount, abl -> OSStatus in
            let list = UnsafeMutableAudioBufferListPointer(abl)
            guard let l = list[0].mData?.assumingMemoryBound(to: Float.self) else { return noErr }
            let r = list.count > 1 ? list[1].mData?.assumingMemoryBound(to: Float.self) : nil
            buffer.render(frames: Int(frameCount), left: l, right: r)
            return noErr
        }
        engine.attach(source)
        engine.connect(source, to: engine.mainMixerNode, format: format)

        // headphones plugged/unplugged, sample rate changed...: the engine stops itself; start it again
        observers.append(NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange, object: engine, queue: .main) { [weak self] _ in
                self?.resume()
            })
        #if os(iOS)
        // a phone call or Siri interrupts us; carry on when it's over
        observers.append(NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] note in
                let type = (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt)
                    .flatMap(AVAudioSession.InterruptionType.init(rawValue:))
                if type == .ended { self?.resume() }
            })
        #endif
    }

    func start() throws {
        #if os(iOS)
        let session = AVAudioSession.sharedInstance()
        try session.setCategory(.playback, mode: .default, options: [])
        try? session.setPreferredSampleRate(48000)
        try? session.setPreferredIOBufferDuration(Double(ioFrames) / 48000)
        try session.setActive(true)
        #else
        setMacBufferSize()
        #endif
        engine.mainMixerNode.outputVolume = volume
        try engine.start()
        running = true
    }

    func stop() {
        running = false
        engine.stop()
        #if os(iOS)
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        #endif
    }

    private func resume() {
        guard running, !engine.isRunning else { return }
        #if os(iOS)
        try? AVAudioSession.sharedInstance().setActive(true)
        #else
        setMacBufferSize()
        #endif
        try? engine.start()
    }

    /// Seconds from handing audio to the output until it leaves the headphone socket.
    var outputLatency: Double {
        #if os(iOS)
        let s = AVAudioSession.sharedInstance()
        return s.outputLatency + s.ioBufferDuration
        #else
        return engine.outputNode.presentationLatency + Double(ioFrames) / 48000
        #endif
    }

    #if os(macOS)
    private func setMacBufferSize() {
        guard let unit = engine.outputNode.audioUnit else { return }
        var frames = ioFrames
        AudioUnitSetProperty(unit, kAudioDevicePropertyBufferFrameSize, kAudioUnitScope_Global, 0,
                             &frames, UInt32(MemoryLayout<UInt32>.size))
    }
    #endif
}
