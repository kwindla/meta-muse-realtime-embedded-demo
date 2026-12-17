#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
unset META_API_KEY PYTHONPATH PYTHONHOME
export MUSE_SIMULATOR="${1:-}"
.build/direct/venv/bin/python -m unittest discover -s tests -p test_muse.py
