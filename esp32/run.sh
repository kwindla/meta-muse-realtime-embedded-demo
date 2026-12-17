#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
if [[ " $* " == *" --muse "* && ! -f vendor/meta_realtime/llm.py ]]; then
    echo "Install the Muse service with python3 install-muse.py first." >&2
    exit 1
fi
exec .build/esp-env/bin/python -u -m esp32.client "$@"
