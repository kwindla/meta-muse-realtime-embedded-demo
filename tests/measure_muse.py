"""Time identical synthetic prompts on a single Meta WebSocket without Pipecat."""

import asyncio
import base64
import json
import os
import subprocess
import tempfile
import time
import uuid
import wave
from pathlib import Path

import numpy as np
from websockets.asyncio.client import connect


def speech():
    """Trim the system voice at -45 dBFS and leave 200 ms of endpoint silence."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "question.wav"
        subprocess.run(
            [
                "/usr/bin/say",
                "--file-format=WAVE",
                "-o",
                str(path),
                "--data-format=LEI16@24000",
                "What is two plus three? Just the number, please.",
            ],
            check=True,
        )
        with wave.open(str(path)) as source:
            assert (
                source.getframerate(),
                source.getsampwidth(),
                source.getnchannels(),
            ) == (24000, 2, 1)
            samples = np.frombuffer(source.readframes(source.getnframes()), "<i2")
    last = int(np.flatnonzero(np.abs(samples.astype(float)) > 184)[-1])
    return bytes(14400) + samples[: last + 1].tobytes() + bytes(9600)


async def measure(ws, audio, mode):
    times = {}
    start = time.monotonic()

    def ms():
        return round(1000 * (time.monotonic() - start), 2)

    async def send(kind, **data):
        await ws.send(
            json.dumps(
                dict(
                    type=kind,
                    event_id="evt_" + uuid.uuid4().hex,
                    message=dict(type=kind, **data),
                )
            )
        )

    async def until(kind):
        while True:
            message = json.loads(await ws.recv())
            now = ms()
            event = message["type"]
            if event == "error" or event.endswith(".failed"):
                raise RuntimeError("Meta reported an error")
            if event == "response.output_audio.delta" and not message.get(
                "message", {}
            ).get("delta"):
                continue
            times.setdefault(event, now)
            if event == kind:
                return message.get("message", {})

    async def append():
        for i in range(0, len(audio), 4800):
            block = audio[i : i + 4800]
            if mode == "paced":
                await asyncio.sleep(
                    max(0, start + (i + len(block)) / 48000 - time.monotonic())
                )
            await send(
                "input_audio_buffer.append", audio=base64.b64encode(block).decode()
            )

    await asyncio.gather(append(), until("input_audio_buffer.speech_started"))
    await send("input_audio_buffer.commit")
    commit = ms()
    await until("conversation.item.input_audio_transcription.completed")
    await send("response.create")
    request = ms()
    done = await until("response.done")
    if (
        done.get("response", {}).get("status") != "completed"
        or "conversation.delegation.created" in times
    ):
        raise RuntimeError("Expected a completed direct response")
    first = times["response.output_audio.delta"]
    # In batch mode t=0 is when the endpoint releases the retained audio.
    speech_end = len(audio) / 48 - 200 if mode == "paced" else -200
    return dict(
        mode=mode,
        speechEndToAudioMS=round(first - speech_end),
        commitToAudioMS=round(first - commit),
        endToCommitMS=round(commit - speech_end),
        transcriptionMS=round(request - commit),
        requestToAudioMS=round(first - request),
    )


async def main():
    audio = speech()
    fmt = dict(type="audio/pcm", rate=24000)
    config = dict(
        audio=dict(
            input=dict(
                format=fmt,
                turn_detection=dict(
                    create_response=False, vad_settings=dict(type="manual_endpointing")
                ),
            ),
            output=dict(format=fmt),
        ),
        instructions="You are a voice assistant on Apple Watch. Answer in conversational English in one short sentence. No markup, emoticons, or stage directions.",
        delegation=dict(
            type="RESPONSES",
            responses=dict(
                instructions="Answer the spoken question briefly and accurately.",
                tools=[dict(type="web_search")],
                reasoning=dict(effort="low"),
            ),
        ),
    )
    key = os.environ["META_API_KEY"]
    start = time.monotonic()
    async with connect(
        "wss://api.meta.ai/v1/voice/realtime", proxy=None, close_timeout=3
    ) as ws:
        await ws.send(
            json.dumps(
                dict(
                    model="muse-realtime-voice-1.0",
                    session=config,
                    authorization=dict(access_token=key),
                )
            )
        )
        first = json.loads(await asyncio.wait_for(ws.recv(), 15))
        if first.get("type") != "session.created":
            raise RuntimeError("Session rejected")
        print(
            json.dumps(
                dict(
                    sessionMS=round(1000 * (time.monotonic() - start)),
                    audioMS=round(len(audio) / 48),
                )
            ),
            flush=True,
        )
        for mode in ("batch", "paced", "paced", "batch", "batch", "paced"):
            await asyncio.sleep(0.4)
            async with asyncio.timeout(30):
                print(json.dumps(await measure(ws, audio, mode)), flush=True)


if __name__ == "__main__":
    asyncio.run(main())
