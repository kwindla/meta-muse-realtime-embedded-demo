# Meta Muse Realtime on Apple Watch and ESP32

<p align="center">
  <a href="https://www.youtube.com/shorts/aURjX_uNFNU">
    <img src="https://i.ytimg.com/vi/aURjX_uNFNU/oardefault.jpg" width="270" alt="The EchoEar angel and Apple Watch devil debate whether a hot dog is a sandwich"><br>
    <strong>▶ Watch the debate on YouTube Shorts</strong>
  </a>
</p>

**Is a hot dog a sandwich?** Put an Apple Watch and an EchoEar ESP32-S3 a handspan apart and let them argue it out. Jade, the angel on the EchoEar, hosts and argues no. Cedar, the devil on the Watch, argues yes.

An Apple silicon Mac runs two Pipecat bots. Each keeps its own Meta Muse Realtime session open. [The debate launcher](debate.py) sends one byte (`J`) through a pipe when Jade starts speaking, then closes the pipe. From there each device hears the other through its microphone. Either can interrupt. The Watch runs Silero VAD and Smart Turn locally. Jade uses Muse’s native turn detection. Both bots answer directly during the debate.

You can also talk to either bot yourself. Live sessions require a Meta API key with Muse access. You can build the Watch app, run its local voice pipeline and test the ESP32 transport without a key.

See [SETUP.md](SETUP.md) for full setup, [LATENCY.md](LATENCY.md) for per-turn tables, and [THIRD_PARTY.md](THIRD_PARTY.md) for pinned components and licenses.

## Hardware and Watch HTTPS protocol

The arm64 Watch app (watchOS 11+, Xcode-paired, Developer Mode on) shows an animated devil face that blinks, glances during listening, moves its mouth with loudness, and pauses under Reduce Motion or a dimmed display. Turn the Digital Crown for volume and tap **X** to stop.

Silero VAD monitors 16 kHz mono capture, and Smart Turn v3.2 checks completion after 200 ms of quiet. The Watch streams encrypted fixed-rate Opus via HTTPS POST through ngrok on hardware or loopback TLS in the simulator. Default completed-turn mode releases the turn key in the final record. Live input (`--stream-input`) includes it in the opening record so the Mac forwards speech with pre-roll to Meta as you speak, keeping Watch endpointing. Replies stream in one HTTPS POST per turn (authenticated 24 kHz audio, delegation, waiting, completion, error records) with a 120 ms buffer and post-drain digest receipt.

- **Local cascade (default)** faster-whisper base, Ollama (`qwen3:latest` or `MUSE_WATCH_LLM`) and macOS speech, keeping six confirmed exchanges (excluding interrupted turns).
- **Meta Muse Realtime (`--muse`)** [pushpull/muse.py](pushpull/muse.py) opens one Pipecat worker and Meta WebSocket per session with server history and hosted Responses delegation (low reasoning, web search).
- **Limits and privacy** Foreground-only, 30-second listening and reply caps, no auto-replay on uncertain playback, no client delegation tools or local fallback in Muse mode. Device-only Keychain pairing, fresh session keys, independent payload encryption over `ngrok`.

## Server-side Opus bandwidth for edge devices

Muse sends 24 kHz mono PCM16 to the Mac. With `--opus-output`, Pipecat encodes 20 ms Opus frames at 32 kbps for the Watch link, and [PlaybackDecoder.swift](pushpull/App/PlaybackDecoder.swift) decodes locally. One second takes 48 KB as PCM16 and about 4 KB as 32 kbps Opus before framing, encryption and base64. That gives a bandwidth-limited client a better chance of keeping its player fed. The synthetic check reduced the payload by a factor of 11.98 and returned all 184,448 samples after trimming lookahead and padding. Opus is lossy. In reverse, the Watch encodes Opus during capture. Pipecat decodes the upload and streams speech to Muse as soon as it has the turn key.

## Measured latency

These [December 16 measurements](LATENCY.md) are small samples from one Mac. Watch times start at estimated speech end and stop at the first audio packet. Speaker playback starts later.

| Watch input and playback | Turns | Time to first audio | Playback |
|---|---:|---|---|
| Completed turn, PCM | 4 | 2,532–3,813 ms | No queue underruns |
| Live input, PCM | 5 | 1,768 ms mean | Two stalls of 597 and 734 ms |
| Live input, Opus | 3 | 1,817, 1,563 and 1,611 ms | Two direct answers played without gaps. A delegated reply paused for 8.5 s after its acknowledgment, then had gaps of 4 and 92 ms. |

In a [direct Meta test](tests/measure_muse.py), pacing audio into a persistent connection saved 1,121 ms between sample medians compared with uploading the full turn at once. The Watch simulator averaged 2,036 ms with completed turns and 1,493 ms with live input using PCM.

On the EchoEar, four synthetic turns took 381–463 ms **from Muse’s speech-stop event to the first PCM frame on the Mac**. This excludes endpoint detection, the return trip and playback, so it measures a shorter interval than the Watch figures.

## EchoEar ESP32-S3 WebRTC and firmware

[esp32/run.sh](esp32/run.sh) takes temporary USB control, sets and verifies −4 dB speaker volume each launch, and preserves Duo settings. Signaling uses a random HTTP path on one private LAN interface, verifying the Wi-Fi station against USB identity via macOS ARP on a trusted IPv4 LAN. Pipecat bridges 16 kHz mono audio and RTVI over [SmallWebRTC](vendor/smallwebrtc/) to [the ESP32 bot](esp32/muse.py). Onboard AEC and a short echo guard run on the board, and Muse handles turns via `native_vad` with hosted Responses delegation.

Skip firmware builds on provisioned EchoEar AEC boards. Duo uses a separate display asset store with ready assets, and restarting restores saved settings. When reprovisioning, build manual ESP32-S3 AEC firmware from [esp32/firmware](esp32/firmware) under ESP-IDF 6.1 via [esp32/build.sh](esp32/build.sh) with private Wi-Fi in `esp32/sdkconfig.local` (from [esp32/sdkconfig.example](esp32/sdkconfig.example)). It never flashes automatically and waits for the USB launcher.

## Quick start and offline checks

For the Watch, install Xcode with the watchOS SDK, XcodeGen, CMake, `uv` and `rustup` on an Apple silicon Mac. Run the commands from the repository root. The first build downloads dependencies.

```sh
rustup toolchain install nightly --component rust-src
./bootstrap.sh
./check.sh
```

[check.sh](check.sh) tests the native models, Opus codec, transport and offline Mac mixer, then builds the simulator and unsigned Watch apps. Run `./check.sh "$SIM"` with a booted Watch simulator’s UDID for synthetic conversations. For the local cascade, install Ollama, run `ollama pull qwen3:latest` and use `./check.sh "$SIM" --cascade`.

For the ESP32 host, [esp32/bootstrap.sh](esp32/bootstrap.sh) sets up a separate Python environment and runs offline tests. With a provisioned EchoEar attached by USB and on the same LAN, `./esp32/run.sh` tests WebRTC with a tone and silence. USB carries control commands.

```sh
./esp32/bootstrap.sh
```

### Run with Muse

The demo includes the public [Pipecat Muse Realtime integration](https://github.com/pipecat-ai/pipecat/pull/7491). After `./bootstrap.sh`, run the [local WebSocket tests](check-muse.sh) without an API key.

```sh
./check-muse.sh
```

For a physical Watch, configure ngrok, export `DEVELOPMENT_TEAM` and `MUSE_WATCH_BUNDLE_ID`, and [install the signed app](SETUP.md#physical-watch). For a live Muse session, export `META_API_KEY` on the Mac. Choose one launch mode below.

| Mode | Command |
|---|---|
| Watch, local cascade | `"./Muse Watch.command"` |
| Watch, live Muse | `"./Muse Watch.command" --muse --stream-input --opus-output --timings` |
| EchoEar, live Muse | `./esp32/run.sh --muse --seconds 300` |
| Two-device debate | `"./Muse Watch.command" --muse --debate` |

**The live EchoEar command starts its microphone immediately. Debate mode starts both microphones and sends audio to Meta.** Keep the Watch awake. Tap **X** to stop early or let the debate end after 150 seconds. Solo Watch sessions wait for a tap. Live input sends detected speech, including abandoned turns.

## Troubleshooting

- **Launcher already running** Stop the other Mac launcher with Control-C before starting a new session.
- **Dropped Watch sessions** Link errors, broken live uploads, lost streams, closed Meta sockets, sleep, or backgrounding end the session. Start fresh.
- **Timing logs** Run `--timings` under `umask 077` with `tee .build/timings.log` for `route`, `upload`, `accepted`, `firstAudioMS` and `emptyMS` in solo mode. Debate logs also include the bots’ spoken lines.
- **EchoEar LAN and USB** Pass `--port` or `--host` on a trusted IPv4 LAN. Restart or power cycle to restore Duo autostart.
