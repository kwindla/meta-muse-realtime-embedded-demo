"""Run a single USB-controlled EchoEar session. WebRTC carries all media."""

import argparse
import asyncio
import logging
import os
import signal
import uuid

from loguru import logger
from pipecat.frames.frames import LLMRunFrame, OutputAudioRawFrame
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import (
    PipelineParams,
    PipelineWorker,
    ProcessorUnusablePolicy,
)
from pipecat.processors.frameworks.rtvi.observer import RTVIObserverParams
from pipecat.transports.base_transport import TransportParams
from pipecat.workers.runner import WorkerRunner

from vendor.smallwebrtc.transport import SmallWebRTCTransport

from . import lean_opus
from .demo_interrupts import RTVIProcessor
from .demo_liveness import Liveness
from .device import Board
from .fixture import commands, prompt
from .lan import Signaling, lan_ip
from .muse import Metrics
from .muse import processors as muse_processors


class Session:
    def __init__(self, muse=False, *, debate=False):
        self.muse = muse
        self.debate = debate
        self.metrics = Metrics(debate=debate)
        self.ready = asyncio.Event()
        self.finished = asyncio.Event()
        self.failed = False
        self.task = None
        self.worker = None

    async def accept(self, connection):
        self.pc = connection.pc
        params = TransportParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=16000,
            audio_out_sample_rate=16000,
            audio_out_10ms_chunks=4,
        )
        transport = SmallWebRTCTransport(webrtc_connection=connection, params=params)
        processors = (
            muse_processors(transport, self.metrics, debate=self.debate)
            if self.muse
            else [transport.input(), transport.output()]
        )
        worker = self.worker = PipelineWorker(
            Pipeline(processors),
            params=PipelineParams(
                audio_in_sample_rate=16000, audio_out_sample_rate=16000
            ),
            processor_unusable_policy=ProcessorUnusablePolicy.END,
            rtvi_processor=RTVIProcessor(),
            rtvi_observer_params=RTVIObserverParams(
                metrics_enabled=False,
                user_input_enabled=False,
                bot_llm_enabled=False,
                bot_output_enabled=False,
                bot_tts_enabled=False,
            ),
        )
        runner = WorkerRunner(handle_sigint=False)
        liveness = Liveness(
            worker.rtvi.send_server_message, connection.pc.close, period=0.5
        )
        conn_id = uuid.uuid4().hex

        @worker.rtvi.event_handler("on_client_ready")
        async def ready(rtvi):
            print("RTVI ready", flush=True)
            liveness.start()
            if self.muse and not self.debate:
                await worker.queue_frame(LLMRunFrame())
            self.ready.set()

        @worker.rtvi.event_handler("on_client_message")
        async def message(rtvi, message):
            if message.type == "pong":
                liveness.pong(message.data)
            elif message.type == "duo":
                data = message.data
                # EchoEar Duo needs a display baseline even with a single voice.
                if (
                    isinstance(data, dict)
                    and data.get("have") in ("angel", "devil")
                    and type(data.get("seq")) is int
                    and isinstance(data.get("session"), str)
                    and len(data["session"]) <= 128
                ):
                    await rtvi.send_server_message(
                        dict(
                            type="duo",
                            v=1,
                            op="state",
                            session=data["session"],
                            conn=conn_id,
                            seq=data["seq"],
                            rev=0,
                            character=data["have"],
                        )
                    )

        @worker.event_handler("on_pipeline_error")
        async def error(worker, frame):
            self.failed = True
            print("Pipeline error", type(frame).__name__, flush=True)
            self.finished.set()

        @transport.event_handler("on_client_disconnected")
        async def disconnected(*args):
            self.finished.set()
            await worker.cancel()

        await runner.add_workers(worker)
        self.task = asyncio.create_task(self.run(runner, worker, liveness))
        self.task.add_done_callback(lambda _: self.finished.set())

    async def run(self, runner, worker, liveness):
        try:
            await runner.run()
        finally:
            await liveness.stop()
            await worker.rtvi.stop_interrupt_repeats()
            print("RTVI pongs", liveness.pongs, "alarms", liveness.alarms, flush=True)

    async def wait_ready(self):
        ready = asyncio.create_task(self.ready.wait())
        ended = asyncio.create_task(self.finished.wait())
        try:
            done, _ = await asyncio.wait(
                (ready, ended), timeout=6, return_when=asyncio.FIRST_COMPLETED
            )
            if ended in done:
                raise RuntimeError("Worker ended before audio startup")
            if ready not in done:
                raise TimeoutError("No RTVI ready event")
        finally:
            for task in (ready, ended):
                task.cancel()
            await asyncio.gather(ready, ended, return_exceptions=True)

    async def close(self):
        if self.task:
            if self.worker and not self.task.done():
                await self.worker.cancel()
            await asyncio.wait_for(self.task, 8)

    async def probe(self, board):
        await self.worker.queue_frame(OutputAudioRawFrame(bytes(16000), 16000, 1))
        await board.command("mic-tone 1")
        await board.command("audio 1")
        await asyncio.sleep(3)
        await board.command("audio 0")
        await self.report(board)

    async def report(self, board, *, check=True):
        stats = await board.command("stats")
        peer = await self.pc.getStats()
        received = sum(
            x.packetsReceived for x in peer.values() if x.type == "inbound-rtp"
        )
        decoded = stats.get("playout", {}).get("decoded_packets", 0)
        print(
            "EchoEar decoded",
            decoded,
            "Mac received",
            received,
            "RTP packets",
            flush=True,
        )
        print(
            "EchoEar speech frames",
            stats.get("speech_decode_frames"),
            "decode errors",
            stats.get("decode_errors"),
            "I2S underflows",
            stats.get("i2s_underflows"),
            flush=True,
        )
        if check and (
            not stats.get("liveness", {}).get("pongs") or min(received, decoded) < 60
        ):
            raise RuntimeError("Incomplete EchoEar media probe")
        return stats


async def run(args):
    logger.remove()
    logging.disable(logging.CRITICAL)
    lean_opus.install()
    if args.muse and not os.getenv("META_API_KEY"):
        raise RuntimeError("Set META_API_KEY on the Mac")
    session = Session(args.muse, debate=args.debate)
    host = args.host or lan_ip()
    stop = asyncio.get_running_loop()
    main = asyncio.current_task()

    def shutdown():
        if not session.finished.is_set():
            session.finished.set()
            main.cancel()

    for sig in (signal.SIGTERM, signal.SIGINT):
        stop.add_signal_handler(sig, shutdown)
    board = Board(args.port)
    try:
        if args.debate:
            session.metrics.cue_fd = args.cue_fd
        server = Signaling(host, session.accept, board.identity)
        await board.prepare()
        if args.synthetic:
            pcm = await asyncio.to_thread(prompt)
            for cmd in commands(pcm):
                if session.finished.is_set():
                    return
                await board.command(cmd)
            print("Verified synthetic speech in board RAM", flush=True)
        async with server.serve() as url:
            try:
                if session.finished.is_set():
                    return
                await board.connect(url)
                await session.wait_ready()
                if not args.muse:
                    await session.probe(board)
                    return
                await board.command(
                    "mic-fixture 2" if args.synthetic else "mic-fixture 0"
                )
                if session.finished.is_set():
                    raise RuntimeError("Session ended before capture")
                await board.command("audio 1")
                if args.debate:
                    # Only start the seeded greeting after the board can play it.
                    await session.worker.queue_frame(LLMRunFrame())
                print(
                    "Synthetic input"
                    if args.synthetic
                    else "Live microphone to Meta, Ctrl-C to end",
                    flush=True,
                )
                duration = (
                    2 * len(pcm) / 32000 - 0.35 if args.synthetic else args.seconds
                )
                try:
                    await asyncio.wait_for(session.finished.wait(), duration)
                except TimeoutError:
                    pass
                await board.command("audio 0")
                if session.failed or session.finished.is_set():
                    raise RuntimeError("Session ended early")
                if args.synthetic:
                    # Stop the loop before a third question. Allow the second answer to arrive.
                    async with asyncio.timeout(15):
                        while (
                            session.metrics.answers < 2
                            and not session.finished.is_set()
                        ):
                            await asyncio.sleep(0.1)
                print(
                    "Muse turns",
                    session.metrics.turns,
                    "answers",
                    session.metrics.answers,
                    "output bytes",
                    session.metrics.output_bytes,
                    flush=True,
                )
                stats = await session.report(board, check=args.synthetic)
                if session.failed:
                    raise RuntimeError("Muse session failed")
                if args.synthetic and (
                    session.metrics.answers != 2
                    or session.metrics.turns != 2
                    or not session.metrics.output_bytes
                    or not stats.get("speech_decode_frames")
                    or stats.get("decode_errors")
                ):
                    raise RuntimeError("Expected two synthetic answers")
            finally:
                session.finished.set()
                await board.close()
                await session.close()
    except asyncio.CancelledError:
        if not session.finished.is_set():
            raise
    finally:
        if session.metrics.cue_fd is not None:
            os.close(session.metrics.cue_fd)
        if board.link.is_open:
            await board.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host")
    parser.add_argument("--port")
    parser.add_argument(
        "--muse", action="store_true", help="Enable live audio with Meta Muse Realtime"
    )
    parser.add_argument(
        "--synthetic",
        action="store_true",
        help="Use two test questions in place of the microphone",
    )
    parser.add_argument("--debate", action="store_true", help="Open the debate as Jade")
    parser.add_argument("--cue-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--seconds", type=int, default=300)
    args = parser.parse_args()
    if args.debate and (not args.muse or args.synthetic or args.cue_fd is None):
        parser.error("Start the debate from the Muse Watch launcher")
    if args.synthetic and not args.muse or not 1 <= args.seconds <= 3500:
        parser.error("Use --synthetic with --muse and select 1–3500 seconds")
    asyncio.run(run(args))
