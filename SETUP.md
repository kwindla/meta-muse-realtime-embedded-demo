# Muse Watch setup

A standalone, foreground watchOS voice demo. The Watch decides when a turn ends. The Mac runs Pipecat and returns audio and events over HTTPS. The default backend uses faster-whisper base, local Ollama with Qwen 3, and the macOS system voice. The optional Muse backend uses Meta's hosted Responses delegation.

## Start on a provisioned Mac

With the signed app installed, double-click **Muse Watch.command** or run the following in this directory.

```sh
"./Muse Watch.command"
```

Keep the terminal open and the Watch awake. Tap **Start conversation**, grant microphone permission and wait for **Listening**. Ask a short question. Interrupt a reply after the initial half-second echo guard, then ask a follow-up. The Digital Crown controls volume. Tap the **X** to stop recording. Start again or reopen the app from its icon while the Mac launcher is running. Press Control-C on the Mac to close the tunnel and revoke the pairing.

The microphone stays active during replies. Going inactive or into the background ends a live conversation. Each listening window and each spoken answer are limited to 30 seconds. If the Watch reports a link error, start a new conversation. An uncertain playback result is never automatically replayed.

## Build from source

Use an Apple silicon Mac with Xcode and the watchOS SDK, XcodeGen with its presets, CMake, uv, rustup and an English system voice. Install the ngrok CLI and configure its authentication token for physical Watch launches. The app targets arm64 and watchOS 11 or later. The physical Watch must be paired with Xcode and have Developer Mode enabled. Set up ngrok with an HTTPS endpoint under `*.ngrok.app` for device use.

```sh
rustup toolchain install nightly --component rust-src
./bootstrap.sh
./check.sh
```

Bootstrap creates a Python 3.12 environment, converts and verifies the Silero and Smart Turn models from Pipecat, then builds Opus and the native detector libraries. Run it again after changing the native sources. The tested toolchain uses Rust nightly 2026-12-13 with rust-src and XcodeGen 2.49.1. Set `XCODEGEN` to the executable if it is outside PATH.

Install Ollama and run `ollama pull qwen3:latest` with the local server running. Set `MUSE_WATCH_LLM` to use a different locally installed chat model. The first cascade run downloads Whisper base. The launcher starts Ollama on loopback if needed.

### Simulator

Choose a booted Watch simulator from `xcrun simctl list devices booted` and set `SIM` to its UDID. The checks install and replace only the Muse Watch simulator process. Run one test client at a time.

```sh
./check.sh "$SIM"               # native checks, interruption, restarts
./check.sh "$SIM" --cascade     # also exercises STT, LLM and TTS with Ollama running
.build/direct/venv/bin/python -m pushpull.runner sim "$SIM" --tunnel --turns 2
```

The default simulator path uses pinned loopback TLS. The last command exercises the device tunnel. Synthetic runs use prerecorded system speech and silent, timed consumption of decoded samples. An offline Mac audio-engine test separately renders the Watch player into a 48 kHz stereo mixer and checks drain, interruption and restart. Only a live hardware test checks real microphone capture, acoustic echo, audible playback and Keychain restore.

### Physical Watch

Use your Apple development team and a dedicated bundle identifier. Export `DEVELOPMENT_TEAM` and `MUSE_WATCH_BUNDLE_ID` in your shell. For Finder launches, the launcher also accepts those exports in the private, ignored file `.build/signing`. Use a unique identifier to preserve other installed demos. Confirm the Watch is unlocked and has a free development app slot.

```sh
./build.sh device
watch=$(.build/direct/venv/bin/python -c 'from pushpull.runner import watch; print(watch())')
xcrun devicectl device install app --device "$watch" \
  .build/watchos/Build/Products/Release-watchos/MuseWatch.app
"./Muse Watch.command" --synthetic --turns 2
"./Muse Watch.command"
```

The launcher expects one paired arm64 developer Watch. The synthetic test bypasses the microphone and physical speaker. Expect two confirmed turns. On a live run, check two spoken turns, a mid-reply interruption, End followed by Start, and a fresh conversation after reopening from the Watch icon.

## Switch to Muse

Live Muse requires both access to the Pipecat early-access integration and a Meta API key. The local cascade, firmware build and ESP32 transport checks work without either. With the GitHub CLI signed in to an authorized account, install the service and test peer once per checkout.

```sh
python3 install-muse.py
```

The [installer](install-muse.py) verifies the pinned file digests before writing to ignored paths under `vendor/` and `tests/`. An HTTP 404 from GitHub can mean your account lacks access. After installation the following tests run without Meta credentials.

```sh
./check-muse.sh          # test with a local simulated peer
./check-muse.sh "$SIM"   # also test two turns per input mode on a simulator after ./check.sh
```

Export `META_API_KEY` on the Mac and run `"./Muse Watch.command" --muse`. This sends completed turns to Meta, which holds the conversation context. Responses delegation uses low reasoning effort and hosted web search. There are no client delegation tools or local fallback.

For lower latency, launch the same app with live input enabled.

```sh
"./Muse Watch.command" --muse --stream-input --opus-output --timings
```

With `--opus-output` the Mac encodes 24 kHz mono audio as 32 kbps Opus. The Watch decodes it for the same player. Omit this switch for PCM16 playback. Both output modes work independently of the input mode.

Check for **Live speech to Meta** before tapping Start. Once Silero detects speech, the Mac forwards stable audio including a brief pre-roll to Meta as you speak. Partial utterances and false starts can reach Meta even if you stop the conversation before the Watch accepts a turn. The Watch retains control of the endpoint. A broken upload after forwarding starts ends the session to prevent partial audio from entering a later turn. Omit `--stream-input` to switch back to completed turns.

The adapter in `pushpull/muse.py` opens one Pipecat worker and one Meta WebSocket when a conversation starts. The service requires Meta's speech-start event before a manual commit and waits for transcription completion before requesting a response. On barge-in, the adapter cancels the response and waits for its completion before binding the next turn. Ending the conversation or replacing the pairing closes the worker. If the service closes the socket, start a new conversation.

## Transport and privacy

- Silero VAD runs on 16 kHz mono speech. After 200 ms of captured quiet, Smart Turn checks whether the utterance is complete. The Watch streams encrypted, fixed-rate Opus in an HTTPS POST. By default the final authenticated record releases the turn key to the Mac. Live mode also includes the key in the encrypted opening record. The Mac checks each record against its ordinal, holds one decoded frame for padding removal and waits for the authenticated final sample and chunk counts before committing.
- One HTTPS POST per reply streams ordered, individually authenticated records for 24 kHz audio, delegation, waiting, completion and errors. The Mac forwards PCM deltas immediately. In Opus mode it sends complete 20 ms frames from each delta, trims the encoder delay on the Watch and flushes the remaining samples at completion. The playback receipt covers the transferred audio bytes and, for Opus, the valid sample count of each record. The Watch waits 120 ms before scheduling initial playback and sends a digest receipt after audio drains. A dropped receipt can retry once with a fresh nonce. A lost response stream ends the session.
- The local cascade keeps up to six confirmed exchanges in memory. Interrupted turns are excluded from that history. Muse holds its own session history. The Mac deletes temporary synthesized WAV files. Session diagnostics contain timings and counts.
- Pairing data stays in the Watch's device-only Keychain. Each conversation gets new keys and empty history. The ngrok tunnel exposes timing and sizes to the relay. Payloads have independent application encryption. Keep signing files, tunnel addresses, credentials, device identifiers and build logs private.

See [timing measurements](LATENCY.md) and [component provenance](THIRD_PARTY.md).

## Direct Muse baseline

Run `.build/direct/venv/bin/python tests/measure_muse.py` with `META_API_KEY` exported to send six synthetic questions over one direct Meta WebSocket. This bypasses the Watch, tunnel and Pipecat. It uses the same manual endpointing, delegation options, voice instructions and 24 kHz PCM format. Each trial uses the same system voice recording. Paced trials deliver 100 ms blocks at real time. Batch trials submit all the blocks at the end of the same 200 ms silence interval. The script estimates speech end at the final sample above −45 dBFS and reports time to first returned audio. Connection setup is measured separately. No microphone input is used.

## Diagnose a conversation

Use `"./Muse Watch.command" --muse --timings` to emit JSON timing events alongside the standard receipts. For a local trace, use `umask 077` and pipe through `tee .build/timings.log`. Keep the log private. Timing events use an allowlist of stage names, counts and durations. They exclude audio, transcripts, tokens and URLs.

- The receipt's `route` is `direct` after a completed Muse response without delegation, `delegated` if the server announced a handoff, or `pending` before either. A delegated answer can have separate responses for a spoken acknowledgment and the result. The local backend leaves the route empty.
- An `upload` event records ciphertext arrival times relative to the request headers. Compare the first and last record with the maximum inter-record gap and the number received less than 10 ms apart. These timestamps precede decryption at the Mac.
- The Mac reports `context` and `session.created` relative to session startup. Turn event times start after decoding the first authenticated record in live mode or the whole utterance in completed-turn mode. Use the `accepted` stage as the common reference. Compare `first.append`, speech start, commit, transcription completion, `response.create` and the first audio delta. The `pcm` and `packet` stages describe incoming and outgoing audio with duration `audioMS`.
- Watch `endpointMS` spans estimated speech end to the local decision. `ackMS` and `receivedMS` start at that decision. Match `write` and `received` by turn and index. The Watch reports up to 120 audio arrival times on a terminal receipt. The clocks have different origins. Subtract the Mac duration from `accepted` to the first audio write from the Watch duration from decision to first receipt to estimate combined final upload, decode and downstream delay.
- `firstAudioMS` and `firstScheduleMS` run from estimated speech end to the first authenticated audio packet and to the first player enqueue respectively. Hardware output latency comes after enqueue.
- `emptyMS` estimates time from the player's last completion callback to scheduling more audio after the queue emptied. In synthetic mode the sample clock substitutes for the callback. Neither measures silence acoustically. A final drain is excluded. A gap that straddles an acknowledgment and a later delegated answer can be a normal pause.

## EchoEar ESP32-S3

Use a provisioned EchoEar running the EchoEar AEC firmware with USB console and speaker diagnostics. The installed Duo variant needs its display assets to be ready. The Mac and board must be on the same trusted IPv4 LAN. The launcher temporarily takes control of the board over USB. Signaling uses a random HTTP path on one private interface and checks the Wi-Fi station against the USB identity via the macOS ARP cache. This check assumes a directly attached LAN and does not authenticate an untrusted network. WebRTC carries the audio and RTVI messages. The Watch and ESP32 launchers can run independently.

Set up the separate Python 3.12 environment and run its offline checks from the repository root. The next command after bootstrap connects to the USB board.

```sh
./esp32/bootstrap.sh
./esp32/run.sh
```

The launcher sets and verifies −4 dB speaker volume on every connection, including the first launch after a reboot. This leaves the saved Duo settings intact. The default check substitutes a tone for the microphone, returns silence and checks WebRTC packet counts and RTVI pongs. Select a USB serial port with `--port` or a specific Mac LAN IPv4 address with `--host` if needed.

With `META_API_KEY` exported on the Mac, choose one of these commands.

```sh
./esp32/run.sh --muse --synthetic
./esp32/run.sh --muse --seconds 300
```

The synthetic test loads a system voice into board RAM, verifies its checksum and plays two questions through the uplink. Real Muse replies play on the board speaker. **The second command enables the physical microphone automatically** and sends continuous audio to Meta while connected. Speak after the live microphone message. Press Control-C to end early. The default live limit is five minutes. Both modes disable capture, disconnect and leave demo autostart held. Restart the board to restore its saved demo configuration. A power cycle can reactivate the original autostart behavior.

The ESP32 uses its onboard echo canceller and a short echo guard. Pipecat routes 16 kHz mono audio between SmallWebRTC and the Muse service. Muse handles turn detection through `native_vad` and delegates to hosted Responses. The aggregator consumes Muse's turn events. No local VAD, Smart Turn or manual commits run in this bot. The Watch retains its own endpoint detector and separate session. The Watch uses Cedar. During a conversation, tap the X to end it or turn the Digital Crown to adjust volume. The volume indicator replaces the X for a second after each volume change.

The devil blinks and glances around while listening. Its mouth follows the loudness of the reply as it plays. Reduce Motion and a dimmed display pause the animation.

### Hot dog debate

Install the current Watch build, set up both environments above, and stop any other Muse launchers. Place the unlocked Watch and USB-connected EchoEar about a handspan apart. With `META_API_KEY` exported, run the following command.

```sh
"./Muse Watch.command" --muse --debate
```

**This launch starts both microphones automatically and sends live audio to Meta.** Keep the Watch awake. The Mac waits for the Watch to request the opening and connect to Muse, then launches the ESP32 bot. Jade hosts and argues no. Cedar argues yes. A single byte signals the start of Jade’s opening, then both bots close the pipe. The devices hear each other through their speakers and microphones. The Watch uses Silero and Smart Turn, and Jade uses Muse’s native VAD. Either can interrupt. Each has its own persistent session with delegation disabled. The launcher prints the bots’ spoken lines and timings. Tap X on the Watch to end early. The Watch stops after 150 seconds. Relaunch the command for a fresh debate. A normal launch still requires a tap to start.

### Firmware and offline checks

Skip the firmware build for an already provisioned EchoEar with AEC. To build the manual ESP32-S3 image, activate an ESP-IDF 6.1 shell using the SDK’s `export.sh` and run the following from the repository root.

```sh
./esp32/build.sh
```

The build uses [the bundled firmware](esp32/firmware) and downloads the registry components pinned in its lockfile. Without a local config the script uses dummy Wi-Fi settings for a compile check. For a networked board, copy `esp32/sdkconfig.example` to `esp32/sdkconfig.local`, fill in your Wi-Fi settings and rebuild. Treat the file and the resulting image as private. The script prints the build directory and never flashes the board. Use the ESP-IDF flash instructions printed by the build only for a board you intend to reprovision. The manual image waits for the USB launcher. The animated Duo variant on an already provisioned board uses a separate display asset store.

To repeat the host checks without a board or API key, run the following after bootstrap.

```sh
.build/esp-env/bin/python -m unittest esp32.test_echoear
```
