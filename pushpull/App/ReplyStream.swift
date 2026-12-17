import CryptoKit
import Foundation

/// URLSession can split or coalesce arbitrary records. All mutable parser state
/// belongs to its serial delegate queue. Playback consumes authenticated events.
final class ReplyStream: NSObject, URLSessionDataDelegate, @unchecked Sendable {
  typealias Packets = AsyncThrowingStream<(Answer, Double), Error>
  private let channel = Packets.makeStream(bufferingPolicy: .bufferingOldest(2048))
  var packets: Packets { channel.stream }
  private let url: URL
  private let key: SymmetricKey
  private let prefix: Data
  private let turn: Int
  private var pending = Data()
  private var count = 0
  private var total = 0
  private var terminal = false

  init(url: URL, key: SymmetricKey, prefix: Data, turn: Int) {
    self.url = url
    self.key = key
    self.prefix = prefix
    self.turn = turn
  }

  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
    completionHandler: @escaping (URLRequest?) -> Void
  ) { completionHandler(nil) }

  func urlSession(
    _ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void
  ) {
    guard let http = response as? HTTPURLResponse, http.statusCode == 200, http.url == url,
      http.mimeType == "application/octet-stream"
    else {
      channel.continuation.finish(throwing: URLError(.badServerResponse))
      completionHandler(.cancel)
      return
    }
    completionHandler(.allow)
  }

  func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
    do {
      total += data.count
      guard total <= 2_500_000 else { throw URLError(.dataLengthExceedsMaximum) }
      pending.append(data)
      while pending.count >= 2 {
        let size = Int(pending[pending.startIndex]) * 256 + Int(pending[pending.startIndex + 1])
        guard !terminal, count < 2048, (28...32768).contains(size) else {
          throw URLError(.cannotDecodeContentData)
        }
        guard pending.count >= size + 2 else { return }
        let packet = Data(pending.dropFirst(2).prefix(size))
        pending.removeFirst(2 + size)
        let index = withUnsafeBytes(of: UInt32(count).bigEndian) { Data($0) }
        let raw = try AES.GCM.open(
          AES.GCM.SealedBox(combined: packet), using: key, authenticating: prefix + index)
        let part = try JSONDecoder().decode(Answer.self, from: raw)
        guard part.turn == turn, part.op == "stream", part.index == count,
          part.last == (part.event == "done" || part.event == "error")
        else { throw URLError(.badServerResponse) }
        terminal = part.last
        count += 1
        guard case .enqueued = channel.continuation.yield((part, stamp())) else {
          throw URLError(.dataLengthExceedsMaximum)
        }
      }
    } catch {
      channel.continuation.finish(throwing: error)
      dataTask.cancel()
    }
  }

  func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
    if let error {
      channel.continuation.finish(throwing: error)
    } else if !terminal || !pending.isEmpty {
      channel.continuation.finish(throwing: URLError(.networkConnectionLost))
    } else {
      channel.continuation.finish()
    }
  }
}
