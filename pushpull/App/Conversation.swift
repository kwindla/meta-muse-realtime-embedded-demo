import AVFAudio
import CryptoKit
import SwiftUI
import WatchKit

@MainActor final class Conversation: ObservableObject {
  @Published var trace = EndpointTrace()
  @Published var status = "Ready"
  @Published var number = 0
  @Published var listening = false
  @Published var active = false
  @Published var available = false
  @Published var responseMS: Int?
  var backend: String {
    if config?.streamInput == true { return "Live speech to Meta" }
    return config?.backend == "muse" ? "Meta Muse" : "Local Pipecat"
  }
  private var config: Launch?
  private var task: Task<Void, Never>?
  var playbackRMS: Float { speaker.playbackRMS }
  private let speaker = NetworkSpeaker()
  private var duplex: Duplex?
  private var cutReply = false
  private var arrivals: [[Int]] = []
  private var firstScheduleMS: Double?
  private var loaded = false

  enum StopCause: Int {
    case button = 1
    case inactive, background, interruption, mediaReset, routeLost, cancelled, captureLost
    case engineStopped, noInput, tapStalled, processingOff, bypassed, muted, inputGap,
      inputOverflow, conversion
    var label: String {
      switch self {
      case .button: return "Ended"
      case .inactive: return "Watch inactive"
      case .background: return "App in background"
      case .interruption: return "Audio interrupted"
      case .mediaReset: return "Audio service reset"
      case .routeLost: return "Audio route lost"
      case .cancelled: return "Task cancelled"
      case .captureLost: return "Mic interrupted"
      case .engineStopped: return "Audio engine stopped"
      case .noInput: return "No mic input"
      case .tapStalled: return "Mic stalled"
      case .processingOff: return "Voice processing off"
      case .bypassed: return "Voice bypassed"
      case .muted: return "Mic muted"
      case .inputGap: return "Mic timing gap"
      case .inputOverflow: return "Mic queue full"
      case .conversion: return "Mic conversion failed"
      }
    }
  }
  private var firstStop: StopCause?
  private var micStats: [String: Int]?

  func sceneChanged(_ phase: ScenePhase) {
    if phase == .background || (phase == .inactive && (duplex != nil || number > 0)) {
      stop(phase == .background ? .background : .inactive)
    }
  }

  func prepare() {
    guard !loaded else { return }
    loaded = true
    do {
      config = try Launch.load()
      available = true
      if config?.synthetic == true || config?.debate == true { start() }
    } catch { status = "Launch from Mac" }
  }

  private func closeInput() {
    if let duplex { micStats = duplex.diagnostics }
    duplex?.shutdown()
    duplex = nil
    listening = false
  }

  func stop(_ cause: StopCause) {
    guard active, firstStop == nil else { return }
    #if !targetEnvironment(simulator)
      let state = WKApplication.shared().applicationState
      if cause.rawValue >= StopCause.captureLost.rawValue && state != .active {
        firstStop = state == .background ? .background : .inactive
      } else {
        firstStop = cause
      }
    #else
      firstStop = cause
    #endif
    task?.cancel()
    closeInput()
    speaker.stop()
    status = "Ending"
  }

  private func foreground() throws {
    try Task.checkCancellation()
    #if !targetEnvironment(simulator)
      let state = WKApplication.shared().applicationState
      guard state == .active else {
        if firstStop == nil { firstStop = state == .background ? .background : .inactive }
        throw CancellationError()
      }
    #endif
  }

  func start() {
    guard available, !active, task == nil, var pairing = config else { return }
    number = 0
    responseMS = nil
    micStats = nil
    trace = EndpointTrace()
    cutReply = false
    let repeated = pairing.sessions != nil
    let serial = (pairing.serial ?? 0) + 1
    pairing.serial = serial

    firstStop = nil
    available = false
    let debate = pairing.debate == true
    config = repeated && !debate ? pairing : nil
    active = true
    status = "Preparing"
    task = Task {
      // The one-shot stage launch must also stop if the Mac disappears.
      let limit = Task {
        guard debate else { return }
        do {
          try await Task.sleep(for: .seconds(150))
          stop(.button)
        } catch {}
      }
      defer { limit.cancel() }
      var result = 0
      var link: Link?
      defer {
        closeInput()
        task = nil
        active = false
        available = repeated && !debate && (!pairing.synthetic || serial < (pairing.sessions ?? 0))
        if serial < (pairing.sessions ?? 0), result == 0 || (result == 1 && firstStop == .button) {
          start()
        }
      }
      do {
        let launch: Launch
        if repeated {
          #if !targetEnvironment(simulator)
            if !pairing.synthetic && !debate {
              try WatchPairing.replace(pairing)
            } else {
              for _ in 0..<60 {
                if WKApplication.shared().applicationState == .active { break }
                try await Task.sleep(for: .milliseconds(50))
              }
            }
          #endif
          status = "Connecting"
          try foreground()
          let control = try Link(pairing)
          launch = try await control.startConversation(pairing, serial: serial)
          status = "Preparing"
        } else {
          launch = pairing
        }
        let client = try Link(launch)
        link = client
        try Task.checkCancellation()
        #if !targetEnvironment(simulator)
          if !launch.synthetic {
            guard await AVAudioApplication.requestRecordPermission() else {
              throw RecorderError.denied
            }
            // Allow a dismissed permission sheet to return the scene to active.
            for _ in 0..<20 {
              if WKApplication.shared().applicationState != .inactive { break }
              try await Task.sleep(for: .milliseconds(50))
            }
          }
        #endif
        try foreground()
        try await SmartTurn().warmUp()
        try foreground()
        do {
          let input = try Duplex()
          duplex = input
          try await input.start(speaker, synthetic: launch.synthetic) { [weak owner = self] cause in
            owner?.stop(cause)
          }
        }
        while launch.turns == 0 || number < launch.turns {
          try foreground()
          number += 1
          try await exchange(client, launch)
        }
        status = "Complete"
      } catch {
        if firstStop == nil && duplex?.stoppedGraph == true && number > 0 {
          firstStop = .engineStopped
        }
        if firstStop != nil || Task.isCancelled || error is CancellationError {
          result = 1
          if firstStop == nil { firstStop = .cancelled }
          status = firstStop?.label ?? "Ended"
        } else if error is PlaybackError {
          result = 7
          status = "Playback timed out"
        } else if let e = error as? RecorderError {
          result = e == .timeout ? 2 : 3
          switch e {
          case .denied: status = "Mic permission needed"
          case .timeout: status = "Listening timed out"
          default: status = "Audio interrupted"
          }
        } else {
          result = status == "Thinking" ? 4 : status == "Speaking" ? 5 : 6
          if let detail = await link?.failure {
            if let code = detail["http"], code >= 300 {
              status = "HTTP \(code) · Turn \(number)"
            } else if let code = detail["urlError"], detail["stage"] == 2 {
              status = "Network \(code)"
            } else {
              status = "Link error · Turn \(number)"
            }
          } else {
            status = status == "Connecting" ? "Check Mac connection" : "Stopped · " + status
          }
        }
      }
      closeInput()
      active = false
      if let link {
        let n = number
        let cause = result == 1 ? firstStop?.rawValue : nil
        let mic = result == 1 ? micStats : nil
        await Task.detached { [result] in
          await link.end(n, result: result, stopCause: cause, mic: mic)
        }
        .value
      }

    }
  }

  private func record(
    _ launch: Launch, upload: URLSessionUploadTask?, worker: Task<Void, Error>,
    encoder: AsyncStream<[Int16]>.Continuation, _ stats: inout [String: Double]
  ) async throws -> (
    EndpointDetector.Turn, Double
  ) {
    trace = EndpointTrace()
    responseMS = nil
    let (events, sink) = EndpointDetector.Events.makeStream(
      bufferingPolicy: .bufferingOldest(380))
    let detector = try EndpointDetector(events: sink)
    let timer = Task {
      do {
        try await Task.sleep(for: .seconds(30))
        duplex?.detachInput()
        sink.finish(throwing: RecorderError.timeout)
      } catch {}
    }
    defer {
      timer.cancel()
      sink.finish()
      if let duplex {
        duplex.accepted(allowNext: launch.turns == 0 || number < launch.turns)
        listening = false
      } else {
        closeInput()
      }
    }
    try foreground()
    guard let duplex else { throw RecorderError.format }
    try duplex.listen(sink)
    if launch.synthetic { duplex.simulate(launch.fixtures[0]) }
    var submitted = 0
    listening = true
    status = "Listening"
    var origin: UInt64?
    for try await event in events {
      try Task.checkCancellation()
      if let upload, upload.state == .completed || upload.response != nil {
        // No final response is valid before the local decision and commit.
        throw upload.error ?? URLError(.badServerResponse)
      }
      if case .audio(_, let anchor) = event { origin = anchor }
      let update = try await detector.consume(event)
      try Task.checkCancellation()
      let now = mach_absolute_time()
      let seconds = origin.flatMap { now > $0 ? AVAudioTime.seconds(forHostTime: now - $0) : nil }
      trace.observe(event, update, elapsed: seconds, now: DispatchTime.now().uptimeNanoseconds)
      if let turn = update.turn {
        let decision = AVAudioTime.seconds(forHostTime: now) * 1000
        if let seconds {
          let ms = (seconds - Double(turn.stopSample - 3200) / 16000) * 1000
          if ms >= 0 && ms < 31000 {
            stats["endpointMS"] = ms
          }
        }
        stats["held"] = Double(update.stats.held)
        stats["resumed"] = Double(update.stats.resumed)
        stats["fallback"] = turn.reason == .silence ? 1 : 0
        stats["modelMS"] = update.stats.modelMS.last
        stats["detectorDeliveryMS"] = update.stats.deliveryMS
        return (turn, decision)
      }
      if update.phase == .speaking {
        let stable = await detector.stableAudio(from: submitted)
        if !stable.isEmpty {
          switch encoder.yield(stable) {
          case .enqueued: break
          case .terminated:
            try await worker.value
            throw CancellationError()
          default: throw RecorderError.overflow
          }
          submitted += stable.count
        }
      }
      let next: String
      switch update.phase {
      case .evaluating: next = "Checking pause"
      case .incomplete: next = "Still listening"
      case .speaking: next = "Speech detected"
      default: next = "Listening"
      }
      if status != next { status = next }
    }
    throw CancellationError()
  }

  private func exchange(_ link: Link, _ launch: Launch) async throws {
    var stats = [String: Double]()
    speaker.stop()
    guard let input = duplex else { throw RecorderError.format }
    if launch.debate == true && number == 1 {
      status = "Waiting for Jade"
      trace = EndpointTrace()
      let cue = try await link.exchange(Message(op: "listen", turn: number))
      guard cue.last else { throw URLError(.badServerResponse) }
      try foreground()
    }
    let upload = try await link.begin(turn: number)
    let (samples, sink) = AsyncStream<[Int16]>.makeStream(
      bufferingPolicy: .bufferingOldest(380))
    let worker = Task.detached(priority: .userInitiated) {
      defer { sink.finish() }
      for await batch in samples { try await link.encode(batch) }
    }
    defer {
      sink.finish()
      worker.cancel()
    }
    let turn: EndpointDetector.Turn
    let decision: Double
    do {
      (turn, decision) = try await record(
        launch, upload: upload, worker: worker, encoder: sink, &stats)
    } catch {
      if upload != nil, error is URLError { await link.uploadFailed(error) }
      throw error
    }
    sink.finish()
    try await worker.value
    try await link.finalize(turn.pcm)
    try foreground()
    status = "Thinking"
    let first = try await link.exchange(
      Message(op: "push", turn: number, samples: turn.pcm.count))
    guard first.event == "start", !first.last else { throw URLError(.badServerResponse) }
    stats["ackMS"] = stamp() - decision
    arrivals = []
    firstScheduleMS = nil
    cutReply = false
    let current = number
    let playback = Task {
      try await receive(
        link, turn: current, decision: decision, endpoint: stats["endpointMS"],
        timings: launch.timings == true, opusOutput: launch.opusOutput == true)
    }
    input.monitor { [weak self] in
      guard let self, self.active, self.firstStop == nil else { return }
      self.cutReply = true
      playback.cancel()
      self.speaker.stop()
      self.status = "Speech detected"
      self.listening = true
    }
    if launch.synthetic && launch.interruptAt == number {
      input.simulate(launch.fixtures[0], duringPlayback: true)
    }
    var digest: Data?
    do {
      digest = try await withTaskCancellationHandler {
        try await playback.value
      } onCancel: {
        playback.cancel()
      }
    } catch {
      if !cutReply || firstStop != nil || Task.isCancelled { throw error }
    }
    try foreground()
    input.replyFinished(interrupted: cutReply)
    stats["guardedBatches"] = Double(input.guardedBatches)
    stats["firstAudioMS"] = responseMS.map(Double.init)
    stats["gaps"] = Double(speaker.gaps)
    stats["firstScheduleMS"] = firstScheduleMS
    #if targetEnvironment(simulator)
      try await link.verifyOpus(turn.pcm)
    #endif
    if !cutReply { status = "Finishing" }
    let receipt = try await link.exchange(
      Message(
        op: cutReply ? "interrupt" : "played", turn: number,
        digest: cutReply ? nil : digest, metrics: stats,
        timings: launch.timings == true ? arrivals : nil))
    guard receipt.last else { throw URLError(.badServerResponse) }
  }

  private func receive(
    _ link: Link, turn: Int, decision: Double, endpoint: Double?, timings: Bool,
    opusOutput: Bool
  ) async throws
    -> Data
  {
    var hash = SHA256()
    let decoder = opusOutput ? try PlaybackDecoder() : nil
    var total = 0
    let (task, packets) = try await link.stream(turn: turn)
    defer { task.cancel() }
    var done = false
    for try await (part, received) in packets {
      try Task.checkCancellation()
      switch part.event {
      case "waiting": continue
      case "delegation":
        status = "Looking up"
      case "audio":
        guard let wire = part.audio, !part.last else { throw URLError(.cannotDecodeContentData) }
        let data: Data
        if let decoder {
          guard part.codec == "opus24", let samples = part.samples, let flushed = part.flushed
          else {
            throw URLError(.cannotDecodeContentData)
          }
          data = try decoder.decode(wire, samples: samples, final: flushed)
          hash.update(data: withUnsafeBytes(of: UInt32(samples).bigEndian) { Data($0) })
        } else {
          guard part.codec == nil else { throw URLError(.cannotDecodeContentData) }
          data = wire
        }
        guard total + data.count <= 1_440_000 else { throw URLError(.dataLengthExceedsMaximum) }
        if total == 0 {
          responseMS = Int((received - decision + (endpoint ?? 0)).rounded())
          // Collect the next delta while the first one is waiting to play.
          // The URLSession delegate continues parsing during this delay.
          try await Task.sleep(for: .milliseconds(120))
        }
        total += data.count
        hash.update(data: wire)
        try await speaker.enqueue(data)
        if firstScheduleMS == nil { firstScheduleMS = stamp() - decision + (endpoint ?? 0) }
        if timings, arrivals.count < 120, let index = part.index {
          arrivals.append([index, Int(received - decision), Int(speaker.emptyMS)])
        }
        status = "Speaking"
      case "done":
        guard part.last, total > 0, decoder?.finished != false else {
          throw URLError(.zeroByteResource)
        }
        done = true
      case "error":
        speaker.stop()
        _ = try await link.exchange(Message(op: "failed", turn: turn))
        throw URLError(.cannotLoadFromNetwork)
      default: throw URLError(.badServerResponse)
      }
    }
    try Task.checkCancellation()
    guard done else { throw URLError(.networkConnectionLost) }
    try await speaker.drain()
    return Data(hash.finalize())
  }
}
