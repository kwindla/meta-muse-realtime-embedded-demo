"""Load a looping synthetic voice in RAM through the dg-esp32 fixture protocol."""

import base64
import subprocess
import tempfile
import wave
import zlib
from pathlib import Path


def prompt():
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "prompt.wav"
        subprocess.run(
            [
                "/usr/bin/say",
                "--file-format=WAVE",
                "--data-format=LEI16@16000",
                "-o",
                str(path),
                "What is the capital of France?",
            ],
            check=True,
        )
        with wave.open(str(path)) as wav:
            if (wav.getnchannels(), wav.getframerate(), wav.getsampwidth()) != (
                1,
                16000,
                2,
            ):
                raise ValueError("Unexpected voice format")
            audio = wav.readframes(wav.getnframes())
    return bytes(16000) + audio + bytes(6 * 32000)


def commands(pcm):
    if not pcm or len(pcm) % 2 or len(pcm) > 960000:
        raise ValueError("Expected 1 to 480000 PCM16 samples")
    yield f"mic-load-begin {len(pcm) // 2}"
    # Keep every numbered line inside the 1024-byte USB receive ring.
    for start in range(0, len(pcm), 720):
        block = pcm[start : start + 720]
        yield f"mic-load-data {start // 2} {len(block) // 2} {zlib.crc32(block):08x} {base64.b64encode(block).decode()}"
    yield f"mic-load-end {len(pcm) // 2} {zlib.crc32(pcm):08x}"
