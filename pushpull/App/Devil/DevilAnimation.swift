/// EchoEar's sprite timing and mouth thresholds use elapsed time and PCM16 RMS.
struct DevilAnimation {
  enum Eyes { case open, half, closed, left, right }
  struct Pose: Equatable {
    var eyes = Eyes.open
    var mouth = 0
  }

  private(set) var pose = Pose()
  private var blink: Duration
  private var blinkStart: Duration?
  private var glance: Duration
  private var glanceEnd = Duration.zero
  private(set) var nextEyeChange = Duration.zero
  private var audibleUntil = Duration.zero
  private var mouthDue = Duration.zero
  private var envelope: Float = 0

  init(
    blink: Duration = .milliseconds(Int.random(in: 3000...6000)),
    glance: Duration = .milliseconds(Int.random(in: 2000...5000))
  ) {
    self.blink = blink
    self.glance = glance
  }

  mutating func update(at now: Duration, rms: Float, attentive: Bool) {
    if rms > 40 { audibleUntil = now + .milliseconds(60) }
    if now < audibleUntil {
      pose.eyes = .open
      blinkStart = nil
      glanceEnd = .zero
      guard now >= mouthDue else { return }
      mouthDue = now + .milliseconds(100)
      envelope += (rms - envelope) * (rms > envelope ? 0.6 : 0.35)
      let limits: [Float] = [120, 650, 1400, 2200]
      let target = limits.firstIndex(where: { envelope < $0 }) ?? limits.count
      // Hold the previous sprite near a boundary to avoid flicker.
      if pose.mouth == 0
        || (target > pose.mouth && envelope > limits[target - 1] + 60)
        || (target < pose.mouth && envelope < limits[target] - 60)
      {
        pose.mouth = target
      }
    } else {
      if audibleUntil > .zero {
        blink = now + .milliseconds(Int.random(in: 3000...6000))
        glance = now + .milliseconds(Int.random(in: 2000...5000))
        audibleUntil = .zero
      }
      envelope = 0
      pose.mouth = 0
      mouthDue = now
      if now >= blink {
        glanceEnd = .zero
        let start = blinkStart ?? now
        blinkStart = start
        let age = now - start
        if age < .milliseconds(180) {
          let closing = age < .milliseconds(60)
          let closed = !closing && age < .milliseconds(120)
          pose.eyes = closed ? .closed : .half
          nextEyeChange = start + .milliseconds(closing ? 60 : closed ? 120 : 180)
          return
        }
        blinkStart = nil
        blink = start + .milliseconds(Int.random(in: 3000...6000))
      }
      if now >= glance {
        pose.eyes = Bool.random() ? .left : .right
        glanceEnd = now + .milliseconds(Int.random(in: 300...500))
        glance = now + .milliseconds(Int.random(in: 2000...(attentive ? 3000 : 5000)))
      } else if now >= glanceEnd {
        pose.eyes = .open
        glanceEnd = .zero
      }
      nextEyeChange = min(blink, glanceEnd > now ? glanceEnd : glance)
    }
  }
}
