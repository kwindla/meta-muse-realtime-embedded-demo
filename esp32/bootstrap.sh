#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
unset PYTHONHOME PYTHONPATH META_API_KEY
venv=.build/esp-env
test -x "$venv/bin/python" || uv venv --python 3.12 "$venv"
uv pip sync --python "$venv/bin/python" --require-hashes esp32/requirements.lock
uv pip check --python "$venv/bin/python"
"$venv/bin/python" -m unittest esp32.test_echoear
