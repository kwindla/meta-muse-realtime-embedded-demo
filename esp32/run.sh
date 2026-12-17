#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
exec .build/esp-env/bin/python -u -m esp32.client "$@"
