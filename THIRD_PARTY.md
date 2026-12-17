# Components and provenance

## Pipecat

The Watch and ESP32 hosts use the pinned Pipecat 1.18.0 distribution. The Pipecat modules retain their [BSD 2-Clause license](vendor/LICENSE.pipecat). Imports point to the local packages so they work without replacing the installed Pipecat distribution.

- The [Muse Realtime service, events and adapter](vendor/meta_realtime/) and [test peer](tests/meta_realtime_peer.py) come from [Pipecat PR #7491](https://github.com/pipecat-ai/pipecat/pull/7491), merge commit [`cbda105`](https://github.com/pipecat-ai/pipecat/commit/cbda105cf69668429c51296bc913bee529ebc570). Pipecat 1.18.0 predates the merge. Only the module paths change to use `vendor.meta_realtime`.
- [SmallWebRTC transport, connection and request handler](vendor/smallwebrtc/), from [Pipecat](https://github.com/pipecat-ai/pipecat/tree/eaaf81a7d56a4fdc7549221a96ecba3c67beb292/src/pipecat/transports/smallwebrtc) with the ESP32 SDP helpers from the same revision. Candidate filtering checks the exact LAN address.

The host installs the [mono Opus encoder](esp32/lean_opus.py) on aiortc 1.17.2, which supplies per-packet SCTP flight accounting. The [RTVI liveness](esp32/demo_liveness.py) and [interruption](esp32/demo_interrupts.py) helpers are part of the ESP32 client.

## EchoEar

The [firmware](esp32/firmware), host helpers and character sprites derive from [the EchoEar project](https://github.com/kwindla/dg-esp32/tree/fb218e0629b2fbbbb8a13c8e2c36b4f28ddc52f3). The build targets the manual ESP32-S3 AEC configuration. The tree includes the board components, [ESP-IDF build adaptations](esp32/firmware/cmake/), two embedded diagnostic audio fixtures and the patched [Pipecat C++ client 1.1.0](esp32/firmware/third_party/pipecat-client-cxx/LICENSE). The [JSON header](esp32/firmware/components/nlohmann_json/LICENSE.MIT) is nlohmann/json 3.12.0. ESP-IDF resolves the standard registry components in [dependencies.lock](esp32/firmware/dependencies.lock).

The devil artwork adapts Jon Taylor’s [Little Voices](https://github.com/pipecat-ai/ios-little-voices) at `7f5613cd9071d4668d3aab9cfe8691ff8c59b4b2`. The Watch includes the [BSD 2-Clause notice](pushpull/App/Devil/DevilLicense.txt). See also the [firmware notices](esp32/firmware/THIRD_PARTY_NOTICES.md).

## Watch audio and models

- Xiph Opus 1.6.1 builds from a verified archive. The app includes [Opus notices](Watch/OpusLicense.txt).
- The pinned Pipecat package provides the Silero VAD and Smart Turn v3.2 ONNX graphs. The packers convert them to data embedded in native Rust libraries. Review model terms before redistributing app binaries.
- Faster Whisper downloads the base speech model into the Hugging Face cache. Ollama provides the local Qwen model. macOS supplies the system voice.
