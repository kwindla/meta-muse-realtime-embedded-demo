import Foundation
import WatchOpus

/// One 24 kHz decoder per reply. Each authenticated record contains whole 20 ms frames.
final class PlaybackDecoder {
  private let handle: OpaquePointer
  private var delay = 156
  private(set) var finished = false

  init() throws {
    var status: Int32 = 0
    guard let handle = opus_decoder_create(24000, 1, &status), status == 0 else {
      throw URLError(.cannotDecodeContentData)
    }
    self.handle = handle
  }

  deinit { opus_decoder_destroy(handle) }

  func decode(_ wire: Data, samples: Int, final: Bool) throws -> Data {
    let available = wire.count / 80 * 480 - delay
    guard !finished, (80...1600).contains(wire.count), wire.count.isMultiple(of: 80),
      samples > 0, samples <= available,
      final ? (available - samples < 480 && wire.count <= 160) : samples == available
    else { throw URLError(.cannotDecodeContentData) }
    var pcm = [Int16](repeating: 0, count: wire.count / 80 * 480)
    try wire.withUnsafeBytes { source in
      try pcm.withUnsafeMutableBufferPointer { output in
        for i in 0..<(wire.count / 80) {
          let frame = source.bindMemory(to: UInt8.self).baseAddress!.advanced(by: i * 80)
          guard opus_packet_get_nb_channels(frame) == 1,
            opus_packet_get_nb_samples(frame, 80, 24000) == 480,
            opus_decode(handle, frame, 80, output.baseAddress!.advanced(by: i * 480), 480, 0) == 480
          else { throw URLError(.cannotDecodeContentData) }
        }
      }
    }
    let data = pcm.withUnsafeBytes { Data($0[(delay * 2)..<((delay + samples) * 2)]) }
    delay = 0
    finished = final
    return data
  }
}
