#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
unset PYTHONHOME PYTHONPATH META_API_KEY
py=.build/direct/venv/bin/python
shasum -a 256 -c assets.sha256
"$py" -m unittest discover -s tests -p test_transport.py
"$py" -m unittest discover -s tests -p test_debate.py
for lib in native/smart-turn native/silero; do
  cargo +nightly test --release --locked --manifest-path "$lib/Cargo.toml"
done
xcrun clang -fsanitize=address,undefined tests/opus.c -L.build/opus/macosx -lopus -Wl,-rpath,"$PWD/.build/opus/macosx" -o .build/codec
.build/codec
xcrun swiftc -parse-as-library pushpull/App/NetworkSpeaker.swift pushpull/App/Devil/DevilAnimation.swift tests/Playback.swift -o .build/playback
.build/playback
./build.sh sim
./build.sh unsigned
if [[ $# -gt 0 ]]; then
  sim=$1
  xcrun simctl install "$sim" .build/watchsimulator/Build/Products/Release-watchsimulator/MuseWatch.app
  "$py" -m pushpull.runner sim "$sim" --backend fixture --turns 3 --interrupt-at 1
  "$py" -m pushpull.runner sim "$sim" --backend fixture --sessions 2
  "$py" -m pushpull.runner sim "$sim" --backend fixture --turns 2 --interrupt-at 1 --opus-output
  if [[ ${2:-} == --cascade ]]; then
    "$py" -m unittest discover -s tests -p test_cascade.py
    "$py" -m pushpull.runner sim "$sim" --backend cascade --turns 2
  fi
fi
