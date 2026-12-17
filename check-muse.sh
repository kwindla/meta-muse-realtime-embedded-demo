#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
unset META_API_KEY PYTHONPATH PYTHONHOME
if [[ ! -f vendor/meta_realtime/llm.py || ! -f tests/meta_realtime_peer.py ]]; then
    echo "Install the Muse service and peer with python3 install-muse.py first." >&2
    exit 1
fi
export MUSE_SIMULATOR="${1:-}"
.build/direct/venv/bin/python -m unittest discover -s tests -p test_muse.py
