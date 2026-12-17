#!/bin/bash
# Finder launcher for an installed Watch build. Keep this window open while speaking.
set -euo pipefail
cd "$(dirname "$0")"
umask 077
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
unset PYTHONPATH PYTHONHOME
export PYTHONNOUSERSITE=1
if [[ -f .build/signing && -z ${MUSE_WATCH_BUNDLE_ID:-} ]]; then source .build/signing; fi
: "${MUSE_WATCH_BUNDLE_ID:?Set a dedicated Watch bundle identifier}"
py=.build/direct/venv/bin/python
test -x "$py" || { echo "Run ./bootstrap.sh first."; exit 1; }
command -v ngrok >/dev/null || { echo "Install and configure ngrok first."; exit 1; }
exec 9>.build/launcher.lock
"$py" -c 'import fcntl; fcntl.flock(9,fcntl.LOCK_EX|fcntl.LOCK_NB)' 2>/dev/null || { echo "A Muse Watch launcher is already running."; exit 1; }
case "${1:-}" in
 --muse)
    shift
    if [[ ! -f vendor/meta_realtime/llm.py ]]; then
        echo "Install the Muse service with python3 install-muse.py first." >&2
        exit 1
    fi
    : "${META_API_KEY:?Set META_API_KEY for Muse early access}"
    case " $* " in
      *" --debate "*) echo "Live debate starts both microphones and sends audio to Meta. Tap X to stop." ;;
      *" --stream-input "*) echo "Live mode sends detected speech to Meta as you speak, including abandoned turns." ;;
      *) echo "Muse mode sends completed turns to Meta." ;;
    esac
    "$py" -m pushpull.runner device --backend muse "$@"
    ;;
 *)
    unset META_API_KEY
    if ! curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      OLLAMA_HOST=127.0.0.1:11434 ollama serve 9>&- >/dev/null 2>&1 &
      pid=$!
      trap 'kill "$pid" 2>/dev/null || true' EXIT
      for attempt in {1..30}; do
        if curl -fsS --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then break; fi
        sleep .3
      done
    fi
    model=${MUSE_WATCH_LLM:-qwen3:latest}
    OLLAMA_HOST=127.0.0.1:11434 ollama show "$model" >/dev/null || { echo "Run ollama pull $model"; exit 1; }
    echo "Local mode uses Whisper, Ollama and the Mac system voice."
    "$py" -m pushpull.runner device --backend cascade "$@"
    ;;
esac
