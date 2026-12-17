"""Pipecat audio routing and the per-turn local cascade."""

import asyncio
import os
import tempfile
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import aiohttp
import numpy as np
from pipecat.frames.frames import (
    ErrorFrame,
    Frame,
    InputAudioRawFrame,
    TextFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    TTSTextFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.workers.runner import WorkerRunner

SYSTEM = (
    "You are a voice assistant on Apple Watch. Answer in conversational English "
    "in one short sentence. No markup, emoticons, or stage directions."
)


async def say(text: str, rate: int = 24000) -> bytes:
    """Use a local system voice and remove the private WAV after synthesis."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "speech.wav"
        process = await asyncio.create_subprocess_exec(
            "/usr/bin/say",
            "--file-format=WAVE",
            "-o",
            str(path),
            f"--data-format=LEI16@{rate}",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await process.communicate(text.replace("[[", " ").encode())
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
        if process.returncode:
            raise RuntimeError("Speech synthesis failed")
        with wave.open(str(path)) as audio:
            if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (
                1,
                2,
                rate,
            ):
                raise ValueError("Unexpected speech format")
            return audio.readframes(audio.getnframes())


class Stage(FrameProcessor):
    """Perform one STT, language model or TTS operation off the frame loop."""

    def __init__(self, kind, transform, failure):
        super().__init__()
        self.kind, self.transform, self.failure = kind, transform, failure
        self.job = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if type(frame) is self.kind and direction == FrameDirection.DOWNSTREAM:
            self.job = self.create_task(self.run_stage(frame))
        else:
            await self.push_frame(frame, direction)

    async def run_stage(self, frame: Frame):
        try:
            await self.push_frame(await self.transform(frame))
        except Exception as exc:
            self.failure.set()
            await self.push_error(f"Watch stage failed ({type(exc).__name__})")

    async def cleanup(self):
        if self.job and not self.job.done():
            await self.cancel_task(self.job)
        await super().cleanup()


class AudioSink(FrameProcessor):
    """Pass speech frames and turn completion to the HTTPS reply queue."""

    def __init__(self, reply, completion=None):
        super().__init__()
        self.reply, self.completion = reply, completion
        self.complete = asyncio.Event()

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if self.reply is None:
            return await self.push_frame(frame, direction)
        if isinstance(frame, TTSAudioRawFrame):
            if (frame.sample_rate, frame.num_channels) != (24000, 1):
                self.reply.failed.set()
            else:
                self.reply.audio(frame.audio)
            if self.completion is None:
                self.complete.set()
        elif isinstance(frame, TTSTextFrame):
            self.reply.answer += frame.text
        elif self.completion and isinstance(frame, self.completion):
            self.complete.set()
        await self.push_frame(frame, direction)


class InputMonitor(FrameProcessor):
    def __init__(self, reply, failure=None):
        super().__init__()
        self.reply = reply
        self.failure = failure

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, ErrorFrame):
            if self.failure:
                self.failure.set()
            if self.reply:
                self.reply.failed.set()
        elif self.reply and isinstance(frame, TranscriptionFrame):
            self.reply.question = frame.text
        await self.push_frame(frame, direction)


class Cascade:
    """Whisper, Ollama and the system voice run entirely on the Mac."""

    def __init__(self):
        from faster_whisper import WhisperModel

        self.executor = ThreadPoolExecutor(max_workers=1)
        self.whisper = WhisperModel("base", device="cpu", compute_type="int8")
        self.model = os.getenv("MUSE_WATCH_LLM", "qwen3:latest")

    def transcribe(self, pcm: bytes) -> str:
        chunks, _ = self.whisper.transcribe(
            np.frombuffer(pcm, "<i2").astype(np.float32) / 32768,
            language="en",
            vad_filter=False,
            beam_size=1,
        )
        return "".join(s.text for s in chunks).strip()

    def stages(self, history, reply):
        async def stt(frame):
            reply.question = await asyncio.get_running_loop().run_in_executor(
                self.executor, self.transcribe, frame.audio
            )
            if not reply.question:
                raise ValueError("Empty transcription")
            return TranscriptionFrame(reply.question, "", "")

        async def llm(frame):
            messages = [
                {"role": "system", "content": SYSTEM},
                *history,
                {
                    "role": "user",
                    "content": frame.text
                    + (" /no_think" if self.model.startswith("qwen3") else ""),
                },
            ]
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=35)
            ) as client:
                async with client.post(
                    "http://127.0.0.1:11434/api/chat",
                    json={
                        "model": self.model,
                        "messages": messages,
                        "think": False,
                        "stream": False,
                        "options": {"num_predict": 96},
                    },
                    allow_redirects=False,
                ) as response:
                    response.raise_for_status()
                    reply.answer = (await response.json())["message"]["content"].strip()
            if "<think>" in reply.answer:
                reply.answer = reply.answer.partition("</think>")[2].strip()
            if not reply.answer:
                raise ValueError("Empty answer")
            return TextFrame(reply.answer)

        async def tts(frame):
            return TTSAudioRawFrame(await say(frame.text), 24000, 1)

        return [
            Stage(kind, fn, reply.failed)
            for kind, fn in (
                (InputAudioRawFrame, stt),
                (TranscriptionFrame, llm),
                (TextFrame, tts),
            )
        ]


async def pipeline(backend, pcm: bytes, history: list, reply):
    """Isolate cancellation, errors and pending audio to a single Watch turn."""
    sink = AudioSink(reply)
    stages = backend.stages(history, reply)
    worker = PipelineWorker(
        Pipeline([InputMonitor(reply), *stages, sink]),
        idle_timeout_secs=None,
        enable_rtvi=False,
    )
    runner = WorkerRunner(handle_sigint=False)
    await runner.add_workers(worker)
    ready = asyncio.Event()

    @worker.event_handler("on_pipeline_started")
    async def started(*args):
        ready.set()

    async def feed():
        await ready.wait()
        await worker.queue_frame(InputAudioRawFrame(pcm, 16000, 1))
        await sink.complete.wait()

    run = asyncio.create_task(runner.run())
    work = asyncio.create_task(feed())
    error = asyncio.create_task(reply.failed.wait())
    try:
        await asyncio.wait([run, work, error], return_when=asyncio.FIRST_COMPLETED)
        if error.done() or run.done():
            raise RuntimeError("Pipeline failed")
        await work
    finally:
        work.cancel()
        error.cancel()
        await asyncio.gather(work, error, return_exceptions=True)
        if not run.done():
            await runner.cancel()
        await asyncio.wait_for(run, 5)
