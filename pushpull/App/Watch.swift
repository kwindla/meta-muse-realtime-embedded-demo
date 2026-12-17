import AVFAudio
import Combine
import SwiftUI
import WatchKit

private struct WatchVolume: WKInterfaceObjectRepresentable {
  let wantsFocus: Bool
  final class Coordinator { var focused = false }
  func makeCoordinator() -> Coordinator { Coordinator() }
  func makeWKInterfaceObject(context: Context) -> WKInterfaceVolumeControl {
    let control = WKInterfaceVolumeControl(origin: .local)
    control.setTintColor(UIColor(red: 0.32, green: 0.94, blue: 0.77, alpha: 1))
    return control
  }
  func updateWKInterfaceObject(_ control: WKInterfaceVolumeControl, context: Context) {
    guard context.coordinator.focused != wantsFocus else { return }
    context.coordinator.focused = wantsFocus
    if wantsFocus { control.focus() } else { control.resignFocus() }
  }
  static func dismantleWKInterfaceObject(
    _ control: WKInterfaceVolumeControl, coordinator: Coordinator
  ) {
    control.resignFocus()
  }
}

private struct EndControl: View {
  @Environment(\.scenePhase) private var phase
  private static let volumeChanges = AVAudioSession.sharedInstance().publisher(for: \.outputVolume)
    .removeDuplicates().dropFirst().receive(on: DispatchQueue.main)
  @State private var mounted = false
  @State private var volumeChange: Date?
  let end: () -> Void

  var body: some View {
    ZStack {
      // Keep Crown focus on the native control even when the button covers it.
      WatchVolume(wantsFocus: mounted && phase == .active)
        .frame(width: 40, height: 40)
        .accessibilityLabel("Watch volume")
        .accessibilityHidden(volumeChange == nil)
      if volumeChange == nil {
        Button(action: end) {
          Image(systemName: "xmark")
            .font(.system(size: 18, weight: .semibold))
            .frame(width: 44, height: 44)
            .background(Color(white: 0.18), in: Circle())
            .contentShape(Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("End conversation")
      }
    }
    .frame(width: 44, height: 44)
    .onAppear { mounted = true }
    .onReceive(Self.volumeChanges) { _ in volumeChange = Date() }
    .task(id: volumeChange) {
      guard volumeChange != nil else { return }
      do {
        try await Task.sleep(for: .seconds(1))
        volumeChange = nil
      } catch {}
    }
  }
}

@main struct MuseWatch: App {
  @StateObject private var chat = Conversation()
  @Environment(\.scenePhase) private var phase
  var body: some Scene {
    WindowGroup {
      VStack(spacing: 3) {
        if chat.number > 0 {
          let speaking = chat.active && chat.status == "Speaking"
          HStack(spacing: 4) {
            Image(
              systemName: chat.active
                ? "mic.fill" : "waveform"
            )
            .foregroundStyle(
              chat.active ? Color.orange : .mint)
            Text(chat.status).fontWeight(.semibold)
            Spacer(minLength: 1)
            if speaking, let ms = chat.responseMS {
              Text("\(ms) ms").monospacedDigit().foregroundStyle(.mint)
                .accessibilityLabel("Time to first audio, \(ms) milliseconds")
            }
          }.font(.system(size: 15)).lineLimit(1).minimumScaleFactor(0.6).padding(.horizontal, 6)
          GeometryReader { box in
            // Reserve the three trace lanes before sizing the square face.
            let traceHeight: CGFloat = 62
            let diameter = max(0, min(box.size.height - traceHeight - 3, box.size.width - 52, 120))
            VStack(spacing: 3) {
              TraceView(trace: chat.trace, frozen: !chat.active).frame(minHeight: traceHeight)
              HStack(spacing: 0) {
                if chat.active {
                  EndControl { chat.stop(.button) }
                } else if chat.available {
                  Button(action: chat.start) {
                    Image(systemName: "play.fill").frame(width: 44, height: 44)
                      .background(Color.mint.opacity(0.26), in: Circle())
                  }.buttonStyle(.plain).accessibilityLabel("Start conversation")
                } else {
                  Text("Ended").font(.caption2).foregroundStyle(.secondary)
                    .lineLimit(1).minimumScaleFactor(0.7).frame(width: 44)
                }
                DevilFace(chat: chat, playing: speaking)
                  .frame(width: diameter, height: diameter)
                  .frame(maxWidth: .infinity)
              }.padding(.leading, 8)
            }
          }
        } else {
          Text("Muse Watch").font(.headline)
          if chat.available && chat.status == "Ready" {
            Text("Speak to interrupt").font(.footnote)
            Text(chat.backend).font(.caption).foregroundStyle(.secondary)
          } else {
            Text(chat.status).font(.footnote)
          }
          if chat.active {
            Button("Cancel") { chat.stop(.button) }
          } else if chat.available {
            Button("Start conversation", action: chat.start)
              .font(.system(size: 14, weight: .medium))
              .lineLimit(1).minimumScaleFactor(0.8)
              .tint(.mint)
          }
        }
      }
      // Leave room for the clock while using the lower safe area for the round face.
      .padding(.top, chat.number > 0 ? WKInterfaceDevice.current().screenBounds.height * 0.15 : 0)
      .padding(.bottom, chat.number > 0 ? 7 : 0)
      .ignoresSafeArea(.container, edges: chat.number > 0 ? .vertical : [])
      .task { chat.prepare() }
      .onChange(of: phase) { _, value in
        chat.sceneChanged(value)
      }
      .onReceive(
        NotificationCenter.default.publisher(for: AVAudioSession.interruptionNotification).receive(
          on: DispatchQueue.main)
      ) { note in
        if (note.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt)
          != AVAudioSession.InterruptionType.ended.rawValue
        {
          chat.stop(.interruption)
        }
      }
      .onReceive(
        NotificationCenter.default.publisher(for: AVAudioSession.mediaServicesWereResetNotification)
          .receive(on: DispatchQueue.main)
      ) { _ in chat.stop(.mediaReset) }
      .onReceive(
        NotificationCenter.default.publisher(for: AVAudioSession.routeChangeNotification).receive(
          on: DispatchQueue.main)
      ) { note in
        if (note.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt)
          == AVAudioSession.RouteChangeReason.oldDeviceUnavailable.rawValue
        {
          chat.stop(.routeLost)
        }
      }
    }
  }
}
