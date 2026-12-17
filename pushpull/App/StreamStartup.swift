/// Milliseconds from the same monotonic clock. No restart is permitted
/// once live audio is admitted to the encoder.
struct StreamStartup {
  enum Decision { case wait, restart, arm, abort }
  let began: Int
  private var lastStart: Int
  private var lastChange: Int
  private var restarted = false

  init(at time: Int) {
    began = time
    lastStart = time
    lastChange = time
  }
  mutating func changed(at time: Int) { lastChange = time }
  mutating func next(at now: Int, running: Bool, lastTap: Int?) -> Decision {
    if now - began >= 2400 { return .abort }
    guard now - lastChange >= 320 else { return .wait }
    if !running {
      guard !restarted else { return .abort }
      restarted = true
      lastStart = now
      lastChange = now
      return .restart
    }
    guard now - lastStart >= 600, let lastTap, lastTap > lastChange,
      now - lastTap < 250
    else { return .wait }
    return .arm
  }
}
