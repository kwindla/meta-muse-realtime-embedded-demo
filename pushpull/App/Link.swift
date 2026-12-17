import AVFAudio
import CryptoKit
import Foundation

private final class NoRedirect: NSObject, URLSessionTaskDelegate {
  func urlSession(
    _ session: URLSession, task: URLSessionTask,
    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
    completionHandler: @escaping (URLRequest?) -> Void
  ) { completionHandler(nil) }
}

struct Launch: Codable {
  var run: String
  var key: Data
  let sessions: Int?
  var serial: Int?
  let url: URL
  let pin: Data?
  let ngrok: Bool
  let turns: Int
  let backend: String
  let fixtures: [Data]
  let interruptAt: Int?
  let timings: Bool?
  let debate: Bool?
  let streamInput: Bool?
  let opusOutput: Bool?
  var synthetic: Bool { !fixtures.isEmpty }

  static func load() throws -> Launch {
    let env = ProcessInfo.processInfo.environment
    #if !targetEnvironment(simulator)
      if env["MUSE_HTTPS_TEST"] == nil {
        return try WatchPairing.restore()
      }
    #endif
    guard let id = env["MUSE_HTTPS_TEST"], UUID(uuidString: id)?.uuidString == id,
      env["MUSE_SILENT_TEST"] == id
    else { throw URLError(.badURL) }
    let file = FileManager.default.temporaryDirectory.appendingPathComponent(
      "https-" + id + ".json")
    let raw = try Data(contentsOf: file)
    try FileManager.default.removeItem(at: file)
    let config = try JSONDecoder().decode(Launch.self, from: raw)
    guard config.run == id, config.key.count == 32, config.turns >= 0,
      config.sessions != nil, config.synthetic == (config.turns > 0)
    else {
      throw URLError(.cannotParseResponse)
    }
    #if targetEnvironment(simulator)
      guard config.turns > 0, !config.fixtures.isEmpty else { throw URLError(.badURL) }
    #else
      guard config.ngrok, config.synthetic || config.sessions == 0 else {
        throw URLError(.badURL)
      }
      if config.debate == true {
        guard config.backend == "muse", !config.synthetic, config.streamInput == true else {
          throw URLError(.badURL)
        }
      } else if !config.synthetic {
        try WatchPairing.replace(config)
      }
    #endif
    return config
  }
}

struct Message: Encodable, Sendable {
  let op: String, turn: Int
  var sent = Date().timeIntervalSince1970
  var result: Int?
  var stopCause: Int?
  var mic: [String: Int]?
  var failure: [String: Int]?
  var index: Int?
  var samples: Int?
  var unlock: Data?
  var chunks: Int?
  var digest: Data?
  var metrics: [String: Double]?
  var timings: [[Int]]?
}

struct Answer: Decodable, Sendable {
  let op: String, turn: Int, last: Bool
  let event: String?
  let index: Int?
  let audio: Data?
  let codec: String?
  let samples: Int?
  let flushed: Bool?
  let run: String?
  let key: Data?
}

actor Link {
  private(set) var failure: [String: Int]?
  private let session: URLSession

  private let key: SymmetricKey
  private let outbound: SymmetricKey
  private let url: URL
  private let aad: Data
  private let streamInput: Bool
  init(_ config: Launch) throws {

    let delegate: URLSessionTaskDelegate
    if config.ngrok {
      guard config.pin == nil,
        config.url.absoluteString.range(
          of: #"\Ahttps://[a-z0-9-]{1,63}\.ngrok\.app/[a-f0-9]{32}/turn\z"#,
          options: .regularExpression) != nil
      else { throw URLError(.badURL) }
      delegate = NoRedirect()
    } else {
      guard let pin = config.pin else { throw URLError(.badURL) }
      delegate = try DirectTrust(url: config.url, pin: pin)
    }
    streamInput = config.streamInput == true
    guard !streamInput || config.backend == "muse" else { throw URLError(.badURL) }
    url = config.url
    let master = SymmetricKey(data: config.key)
    let context = Data(("muse-watch-1/" + config.run).utf8)
    aad = context
    key = SymmetricKey(
      data: HMAC<SHA256>.authenticationCode(for: context + Data("/push".utf8), using: master))
    outbound = SymmetricKey(
      data: HMAC<SHA256>.authenticationCode(for: context + Data("/pull".utf8), using: master))
    let policy = URLSessionConfiguration.ephemeral
    policy.urlCache = nil
    policy.httpCookieStorage = nil
    policy.urlCredentialStorage = nil
    policy.timeoutIntervalForResource = 82
    session = URLSession(configuration: policy, delegate: delegate, delegateQueue: nil)
  }

  private var upload: Upload?
  private var currentTurn = 0
  private var encoder: VoiceEncoder?
  private var prepared = Data()
  #if targetEnvironment(simulator)
    private var reference: Data?
    func verifyOpus(_ pcm: [Int16]) async throws {
      defer { reference = nil }
      guard let encoded = reference, try await compress(pcm) == encoded else {
        throw URLError(.cannotDecodeContentData)
      }
    }
  #endif
  func begin(turn: Int) throws -> URLSessionUploadTask? {
    try Task.checkCancellation()
    guard upload == nil, encoder == nil else { throw URLError(.badServerResponse) }
    currentTurn = turn
    failure = nil
    encoder = try VoiceEncoder()
    prepared = Data()
    let secret = SymmetricKey(size: .bits256)
    let earlyKey = streamInput ? secret.withUnsafeBytes { Data($0) } : nil
    let header = try seal(Message(op: "open", turn: turn, unlock: earlyKey), Data("/open".utf8))
    upload = try Upload(session: session, url: url, header: header, secret: secret, timeout: 42)
    return upload?.task
  }

  func uploadFailed(_ error: Error) {
    guard let upload, !Task.isCancelled else { return }
    var detail = ["operation": 1, "turn": currentTurn, "stage": 2, "sentBytes": upload.bytes]
    if let http = upload.task.response as? HTTPURLResponse {
      detail["stage"] = 3
      detail["http"] = http.statusCode
    } else if let urlError = (upload.task.error ?? error) as? URLError {
      detail["urlError"] = urlError.errorCode
    }
    failure = detail
  }

  private func seal(_ msg: Message, _ suffix: Data) throws -> Data {
    guard
      let body = try AES.GCM.seal(
        JSONEncoder().encode(msg), using: key,
        authenticating: aad + suffix
      ).combined
    else { throw URLError(.cannotDecodeContentData) }
    return body
  }

  func encode(_ pcm: [Int16]) throws {
    try Task.checkCancellation()
    guard let encoder else { throw URLError(.cannotDecodeContentData) }
    let encoded = try encoder.encode(pcm)
    try append(encoded)
  }

  private func append(_ encoded: Data) throws {
    prepared.append(encoded)
    guard let upload else { return }
    do {
      for start in stride(from: encoded.startIndex, to: encoded.endIndex, by: 2000) {
        try upload.append(encoded[start..<min(start + 2000, encoded.endIndex)], context: aad)
      }
    } catch {
      uploadFailed(error)
      throw error
    }
  }

  func finalize(_ pcm: [Int16]) throws {
    try Task.checkCancellation()
    guard let encoder else { throw URLError(.cannotDecodeContentData) }
    defer {
      self.encoder = nil
      prepared = Data()
    }
    // Fixed-rate Opus uses 40 bytes for 320 samples.
    let offset = prepared.count * 8
    guard offset <= pcm.count else { throw URLError(.cannotDecodeContentData) }
    let padding = ((pcm.count + 423) / 320) * 320 - pcm.count
    try append(encoder.encode(Array(pcm.dropFirst(offset)) + [Int16](repeating: 0, count: padding)))
    #if targetEnvironment(simulator)
      // Compare after playback so the reference work does not inflate time to first PCM.
      reference = prepared
    #endif

  }

  func startConversation(_ pairing: Launch, serial: Int) async throws -> Launch {
    defer { session.invalidateAndCancel() }
    let answer = try await exchange(Message(op: "start", turn: serial))
    guard answer.last, answer.audio == nil, let run = answer.run,
      UUID(uuidString: run)?.uuidString == run, run != pairing.run,
      let key = answer.key, key.count == 32, key != pairing.key
    else {
      throw URLError(.badServerResponse)
    }
    var child = pairing
    child.run = run
    child.key = key
    return child
  }

  func stream(turn: Int) throws -> (URLSessionDataTask, ReplyStream.Packets) {
    try Task.checkCancellation()
    let body = try seal(Message(op: "stream", turn: turn), Data("/request".utf8))
    var request = URLRequest(url: url)
    request.httpMethod = "POST"
    request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
    request.timeoutInterval = 12
    request.httpBody = body
    let transfer = ReplyStream(
      url: url, key: outbound, prefix: aad + Data("/stream/".utf8) + body.prefix(12), turn: turn)
    let task = session.dataTask(with: request)
    task.delegate = transfer
    task.resume()
    return (task, transfer.packets)
  }

  func exchange(_ msg: Message) async throws -> Answer {
    do { return try await transferMessage(msg) } catch let error as URLError
      where [.networkConnectionLost, .timedOut].contains(error.code)
      && ["pull", "played", "interrupt", "failed"].contains(msg.op)
    {
      // A fresh nonce authenticates the same turn, cursor or terminal receipt.
      try Task.checkCancellation()
      failure = nil
      return try await transferMessage(msg)
    }
  }

  private func transferMessage(_ msg: Message) async throws -> Answer {
    try Task.checkCancellation()
    let endpoint =
      msg.op == "start" ? url.deletingLastPathComponent().appendingPathComponent("start") : url
    let started = stamp()
    // Only fixed numeric fields cross the link. NSError.userInfo can contain a URL.
    let operation = ["push": 1, "pull": 2, "played": 3, "interrupt": 4][msg.op] ?? 0
    var info = ["operation": operation, "stage": 1, "turn": msg.turn]
    do {
      let transfer: Transfer
      let body: Data
      let packet: Data
      let response: URLResponse
      if msg.op == "push", let stream = upload {
        defer {
          stream.cancel()
          upload = nil
        }
        var commit = msg
        commit.unlock = stream.secret.withUnsafeBytes { Data($0) }
        commit.chunks = stream.chunks
        body = try seal(commit, Data("/commit/".utf8) + stream.token)
        transfer = stream.delegate
        info["sentBytes"] = stream.bytes + body.count + 2
        info["stage"] = 2
        try stream.commit(body)
        (packet, response) = try await transfer.response(for: stream.task)
      } else {
        body = try seal(msg, Data("/request".utf8))
        info["sentBytes"] = body.count
        var request = URLRequest(url: endpoint)
        request.httpMethod = "POST"
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        request.httpBody = body
        request.timeoutInterval =
          ["push", "listen"].contains(msg.op) ? 42 : msg.op == "end" ? 3 : 7

        transfer = Transfer()
        info["stage"] = 2
        let task = session.dataTask(with: request)
        task.delegate = transfer
        task.resume()
        (packet, response) = try await transfer.response(for: task)
      }
      try Task.checkCancellation()
      info["stage"] = 3
      info["http"] = (response as? HTTPURLResponse)?.statusCode ?? 0
      info["receivedBytes"] = packet.count
      guard let http = response as? HTTPURLResponse, http.statusCode == 200,
        http.url == endpoint, http.mimeType == "application/octet-stream",
        http.expectedContentLength == -1 || (28...32768).contains(http.expectedContentLength)
      else {
        throw URLError(.badServerResponse)
      }
      guard (28...32768).contains(packet.count) else { throw URLError(.dataLengthExceedsMaximum) }
      try Task.checkCancellation()
      info["stage"] = 4
      let raw = try AES.GCM.open(
        AES.GCM.SealedBox(combined: packet), using: outbound,
        authenticating: aad + Data("/reply/".utf8) + body.prefix(12))
      info["stage"] = 5
      let result = try JSONDecoder().decode(Answer.self, from: raw)
      guard result.turn == msg.turn, result.op == msg.op else { throw URLError(.badServerResponse) }
      return result
    } catch {
      try Task.checkCancellation()
      if operation != 0 && !(error is CancellationError) {
        info["elapsedMS"] = Int(max(0, stamp() - started))
        if let urlError = error as? URLError { info["urlError"] = urlError.errorCode }
        failure = info
      }
      throw error
    }
  }

  func end(_ turn: Int, result: Int, stopCause: Int?, mic: [String: Int]?) async {
    upload?.cancel()
    upload = nil
    encoder = nil
    prepared = Data()
    _ = try? await exchange(
      Message(
        op: "end", turn: turn, result: result, stopCause: stopCause, mic: mic,
        failure: result >= 4 && failure?["turn"] == turn ? failure : nil))
    session.invalidateAndCancel()
  }
}

func stamp() -> Double { AVAudioTime.seconds(forHostTime: mach_absolute_time()) * 1000 }

func compress(_ samples: [Int16]) async throws -> Data {
  try Task.checkCancellation()
  let count = ((samples.count + 104 + 319) / 320) * 320
  return try VoiceEncoder().encode(samples + [Int16](repeating: 0, count: count - samples.count))
}
