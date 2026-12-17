import SwiftUI

struct DevilFace: View {
  let chat: Conversation
  let playing: Bool
  @Environment(\.scenePhase) private var phase
  @Environment(\.isLuminanceReduced) private var dimmed
  @Environment(\.accessibilityReduceMotion) private var reduceMotion
  @State private var pose = DevilAnimation.Pose()

  private enum Mode { case still, listening, playback }
  private var mode: Mode {
    guard chat.active, phase == .active, !dimmed, !reduceMotion else { return .still }
    return playing ? .playback : .listening
  }

  private var eyes: ImageResource {
    switch pose.eyes {
    case .open: .eyesOpen
    case .half: .eyesHalf
    case .closed: .eyesClosed
    case .left: .eyesLookLeft
    case .right: .eyesLookRight
    }
  }

  private static let mouths: [ImageResource] = [
    .mouthRestSmile, .mouthSmall, .mouthMedium, .mouthWide, .mouthRound,
  ]

  var body: some View {
    // The EchoEar sprite bounds use a 412 × 412 faceplate.
    GeometryReader { box in
      let scale = box.size.width / 412
      Image(.devilFaceplate412).resizable().interpolation(.high)
      Image(eyes).resizable().interpolation(.high)
        .frame(width: 222 * scale, height: 78 * scale)
        .offset(x: 95 * scale, y: 193 * scale)
      Image(Self.mouths[pose.mouth]).resizable().interpolation(.high)
        .frame(width: 85 * scale, height: 52 * scale)
        .offset(x: 166 * scale, y: 259 * scale)
    }
    .clipShape(Circle())
    .allowsHitTesting(false)
    .accessibilityHidden(true)
    .task(id: mode) {
      let mode = self.mode
      pose = .init()
      guard mode != .still else { return }
      var animation = DevilAnimation()
      let start = ContinuousClock.now
      while !Task.isCancelled {
        let now = start.duration(to: .now)
        animation.update(
          at: now, rms: mode == .playback ? chat.playbackRMS : 0,
          attentive: chat.listening && chat.trace.states.last == .speaking)
        if pose != animation.pose { pose = animation.pose }
        let next = mode == .playback ? now + .milliseconds(20) : animation.nextEyeChange
        do {
          try await ContinuousClock().sleep(until: start + next)
        } catch { return }
      }
    }
  }
}
