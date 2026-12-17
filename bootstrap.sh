#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
unset PYTHONPATH PYTHONHOME WATCHOS_DEPLOYMENT_TARGET SDKROOT
venv=.build/direct/venv
test -x "$venv/bin/python" || uv venv --python 3.12 "$venv"
uv pip sync --python "$venv/bin/python" --require-hashes requirements.lock
uv pip check --python "$venv/bin/python"
"$venv/bin/python" smartturn/pack.py
"$venv/bin/python" silero/pack.py
shasum -a 256 -c assets.sha256
./build-opus.sh
export WATCHOS_DEPLOYMENT_TARGET=11.0
for lib in native/smart-turn native/silero; do
  cargo +nightly test --release --locked --manifest-path "$lib/Cargo.toml"
  for triple in aarch64-apple-watchos-sim aarch64-apple-watchos; do
    cargo +nightly build --release --locked --manifest-path "$lib/Cargo.toml" --target "$triple" -Zbuild-std=std,panic_abort
  done
done
