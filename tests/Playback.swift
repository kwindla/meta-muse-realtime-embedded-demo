import AVFAudio
import Foundation

enum RecorderError: Error { case format, timeout }

/// Exercise the Watch player and mixer without a microphone or speaker.
@main struct Playback {
  static func checkAnimation() {
    var face = DevilAnimation(blink: .seconds(3), glance: .seconds(2))
    face.update(at: .seconds(2), rms: 0, attentive: true)
    precondition(face.pose.eyes == .left || face.pose.eyes == .right)
    face.update(at: .milliseconds(2500), rms: 0, attentive: false)
    precondition(face.pose == .init())
    // A late first wakeup must still show all three blink phases.
    for (index, eyes) in [DevilAnimation.Eyes.half, .closed, .half, .open].enumerated() {
      face.update(at: .milliseconds(3400 + index * 60), rms: 0, attentive: false)
      precondition(face.pose.eyes == eyes)
    }

    for (mouth, rms) in [Float(0), 500, 1500, 3000, 5000].enumerated() {
      var speaking = DevilAnimation(blink: .zero, glance: .seconds(3))
      speaking.update(at: .zero, rms: rms, attentive: false)
      precondition(speaking.pose.mouth == mouth)
      if mouth > 0 {
        precondition(speaking.pose.eyes == .open)
        speaking.update(at: .milliseconds(40), rms: 0, attentive: false)
        precondition(speaking.pose.mouth == mouth)
        speaking.update(at: .milliseconds(60), rms: 0, attentive: false)
        precondition(speaking.pose == .init())
      }
    }
  }

  @MainActor static func main() async throws {
    checkAnimation()
    let speaker = NetworkSpeaker()
    let engine = AVAudioEngine()
    let output = AVAudioFormat(standardFormatWithSampleRate: 48000, channels: 2)!
    try engine.enableManualRenderingMode(.offline, format: output, maximumFrameCount: 1024)
    try speaker.attachDuplexOutput(to: engine)
    try engine.start()
    defer {
      engine.stop()
      speaker.detachDuplexOutput()
    }
    let buffer = AVAudioPCMBuffer(pcmFormat: output, frameCapacity: 1024)!
    let samples = (0..<12000).map { Int16(9000 * sin(Double($0) * 0.08)) }
    let tone = samples.withUnsafeBytes { Data($0) }
    // Queue silence and loud audio together, then refill after an underrun.
    try await speaker.enqueue(Data(count: 4800))
    try await speaker.enqueue(tone)
    for index in 0..<35 {
      let result = try engine.renderOffline(1024, to: buffer)
      precondition(result == .success)
      if index < 4 || index >= 30 { precondition(speaker.playbackRMS == 0) }
      if (6...25).contains(index) { precondition(speaker.playbackRMS > 5000) }
      await Task.yield()
    }
    for _ in 0..<2 {
      try await speaker.enqueue(tone)
      var sound = 0
      for block in 0..<27 {
        let status = try engine.renderOffline(1024, to: buffer)
        precondition(status == .success)
        if (1...20).contains(block) { precondition(speaker.playbackRMS > 5000) }
        let data = buffer.floatChannelData![0]
        sound += (0..<Int(buffer.frameLength)).filter { abs(data[$0]) > 0.01 }.count
        await Task.yield()
      }
      precondition(sound > 20000 && sound < 24500)
      try await speaker.drain()
      precondition(speaker.playbackRMS == 0)
      try await speaker.enqueue(tone)
      speaker.stop()
      precondition(speaker.playbackRMS == 0)
      for index in 0..<3 {
        _ = try engine.renderOffline(1024, to: buffer)
        if index > 0 {
          let data = buffer.floatChannelData![0]
          precondition((0..<Int(buffer.frameLength)).allSatisfy { abs(data[$0]) < 0.0001 })
        }
      }
    }
    print("Offline mixer passed at 48 kHz including drain, interruption and restart")
  }
}
