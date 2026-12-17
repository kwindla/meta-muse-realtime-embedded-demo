import AVFAudio
import Foundation

enum PlaybackError: Error { case timeout }

/// Feed the existing voice-processing graph. The main mixer converts mono 24 kHz to
/// the hardware rate. The simulator uses the same conversion and a silent sample clock.
@MainActor final class NetworkSpeaker {
  private var player: AVAudioPlayerNode?
  private let format = AVAudioFormat(standardFormatWithSampleRate: 24000, channels: 1)!
  private var simulatedEnd: UInt64 = 0
  private var began: UInt64?
  private var queued = 0
  private var epoch = 0
  private(set) var gaps = 0
  private var emptiedAt: UInt64?
  private(set) var emptyMS = 0.0

  // Keep only the RMS of each 20 ms window. The player clock can advance
  // through an underrun, so a refill may start later than the previous end.
  private struct Levels {
    let start: AVAudioFramePosition
    let end: AVAudioFramePosition
    let rms: [Float]
  }
  private var levels: [Levels] = []

  private var renderSample: AVAudioFramePosition? {
    if let player {
      guard player.isPlaying, let now = player.lastRenderTime,
        now.isSampleTimeValid || now.isHostTimeValid,
        let time = player.playerTime(forNodeTime: now), time.isSampleTimeValid
      else { return nil }
      return time.sampleTime
    }
    return AVAudioFramePosition(AVAudioTime.seconds(forHostTime: mach_absolute_time()) * 24000)
  }

  private var presentationDelay: AVAudioFramePosition {
    AVAudioFramePosition((player?.outputPresentationLatency ?? 0) * format.sampleRate)
  }

  var playbackRMS: Float {
    guard !levels.isEmpty, let rendered = renderSample else { return 0 }
    let sample = rendered - presentationDelay
    guard let block = levels.first(where: { $0.start <= sample && sample < $0.end }) else {
      return 0
    }
    return block.rms[Int(sample - block.start) / 480]
  }

  var hasScheduledAudio: Bool { queued > 0 || simulatedEnd > 0 }

  var firstPlayoutHost: UInt64? {
    if began == nil, let player, let now = player.lastRenderTime, now.isHostTimeValid,
      let time = player.playerTime(forNodeTime: now), time.sampleTime > 0
    {
      let elapsed = AVAudioTime.hostTime(forSeconds: Double(time.sampleTime) / time.sampleRate)
      if now.hostTime > elapsed { began = now.hostTime - elapsed }
    }
    return began
  }

  func attachDuplexOutput(to graph: AVAudioEngine) throws {
    let node = AVAudioPlayerNode()
    graph.attach(node)
    graph.connect(node, to: graph.mainMixerNode, format: format)
    player = node
  }

  func detachDuplexOutput() {
    stop()
    player = nil
  }

  func stop() {
    epoch += 1
    player?.stop()
    queued = 0
    levels.removeAll()
    simulatedEnd = 0
    began = nil
    gaps = 0
    emptiedAt = nil
    emptyMS = 0
  }

  func enqueue(_ data: Data) async throws {
    guard !data.isEmpty, data.count <= 24000, data.count.isMultiple(of: 2),
      let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: UInt32(data.count / 2)),
      let out = buffer.floatChannelData?[0]
    else { throw RecorderError.format }
    buffer.frameLength = buffer.frameCapacity
    var rms: [Float] = []
    data.withUnsafeBytes { bytes in
      var power: Float = 0
      for i in 0..<Int(buffer.frameLength) {
        let sample = Float(
          Int16(littleEndian: bytes.loadUnaligned(fromByteOffset: i * 2, as: Int16.self)))
        out[i] = sample / 32768
        power += sample * sample
        if i % 480 == 479 || i + 1 == Int(buffer.frameLength) {
          rms.append((power / Float(i % 480 + 1)).squareRoot())
          power = 0
        }
      }
    }
    let current = epoch
    let deadline = ContinuousClock.now.advanced(by: .seconds(5))
    while queued >= 4 || simulatedEnd > mach_absolute_time() + AVAudioTime.hostTime(forSeconds: 1.5)
    {
      if ContinuousClock.now > deadline { throw PlaybackError.timeout }
      try await Task.sleep(for: .milliseconds(10))
    }
    try Task.checkCancellation()
    guard current == epoch else { throw CancellationError() }
    emptyMS = 0
    let sample = renderSample ?? 0
    let heard = sample - presentationDelay
    levels.removeAll { $0.end <= heard }
    let start = max(levels.last?.end ?? 0, sample)
    levels.append(Levels(start: start, end: start + Int64(buffer.frameLength), rms: rms))
    guard let player else {
      let now = mach_absolute_time()
      if began == nil { began = now }
      if simulatedEnd > 0 && simulatedEnd < now {
        gaps += 1
        emptyMS = 1000 * AVAudioTime.seconds(forHostTime: now - simulatedEnd)
      }
      simulatedEnd =
        max(simulatedEnd, now)
        + AVAudioTime.hostTime(forSeconds: Double(buffer.frameLength) / 24000)
      return
    }
    if queued == 0 && player.isPlaying {
      gaps += 1
      if let emptiedAt {
        emptyMS = 1000 * AVAudioTime.seconds(forHostTime: mach_absolute_time() - emptiedAt)
      }
    }
    queued += 1
    player.scheduleBuffer(
      buffer,
      completionCallbackType: player.engine?.isInManualRenderingMode == true
        ? .dataRendered : .dataPlayedBack
    ) { [weak self] _ in
      let completed = mach_absolute_time()
      Task { @MainActor in
        guard let self, self.epoch == current else { return }
        self.queued -= 1
        if self.queued == 0 { self.emptiedAt = completed }
      }
    }
    if !player.isPlaying { player.play() }
  }

  func drain() async throws {
    let deadline = ContinuousClock.now.advanced(by: .seconds(6))
    while queued > 0 || simulatedEnd > mach_absolute_time() {
      if ContinuousClock.now > deadline { throw PlaybackError.timeout }
      try await Task.sleep(for: .milliseconds(10))
    }
    try Task.checkCancellation()
    levels.removeAll()
  }
}
