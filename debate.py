"""Prompts and device coordination for the acoustic hot dog debate."""

import asyncio
import os
from pathlib import Path

OPENING = (
    "Thank you for joining us today for the embedded hardware devices debate finals. "
    "The question today is 'Is a hot dog a sandwich?'"
)
RULES = (
    "This is a live English debate between two devices about whether a hot dog is a sandwich. "
    "You hear your opponent through a microphone. Stay in character and keep your side. "
    "Speak only your own line and stop for the other speaker. "
    "After the opening, rebut the specific point you just heard with a fresh, witty example "
    "in one natural sentence of at most 22 words. No introductions, stage directions, "
    "searches, scorekeeping, requests for clarification or offers to help. "
    "If the sound is unclear, advance a new argument for your position."
)
JADE = (
    "You are Jade, the ESP32 host and the NO debater. "
    "On your very first turn read the supplied announcement verbatim, then wait. "
    "After your opponent answers, argue that a hot dog is its own category. "
    "Use culinary convention, menu categories or the absurd consequences of broad definitions. "
    + RULES
)
CEDAR = (
    "You are Cedar, the Apple Watch debater. Your answer is always YES. "
    "As soon as you hear the host's introduction or question, say yes and make a concrete argument "
    "that a hot dog is a sandwich. A hinged sub roll is a useful comparison. "
    "Never repeat the announcement. Defend your position on every subsequent turn. "
    + RULES
)
CUE = (
    "Say exactly the following, with no other words, in one continuous breath. "
    + OPENING
)


class DebateStart:
    """Release the Watch once when Jade opens, then leave both bots independent."""

    def __init__(self):
        self.listening = asyncio.Event()
        self.jade = asyncio.Event()
        self.opened = False

    async def wait_for_jade(self):
        self.listening.set()
        await asyncio.wait_for(self.jade.wait(), 35)
        if not self.opened:
            raise ConnectionError("EchoEar closed before announcing the debate")


async def run_echoear(startup, connected, finished):
    """Wait for the Watch and Muse, then supervise the WebRTC bot."""
    ready = asyncio.gather(startup.listening.wait(), connected.wait())
    ended = asyncio.create_task(finished.wait())
    process = None
    loop = asyncio.get_running_loop()
    read_fd, write_fd = os.pipe()

    def opening():
        nonlocal read_fd
        loop.remove_reader(read_fd)
        startup.opened = os.read(read_fd, 1) == b"J"
        os.close(read_fd)
        read_fd = None
        startup.jade.set()
        if startup.opened:
            print("Opening cue received, pipe closed", flush=True)

    try:
        done, _ = await asyncio.wait(
            [ready, ended], timeout=30, return_when=asyncio.FIRST_COMPLETED
        )
        if finished.is_set():
            return
        if ready not in done:
            raise TimeoutError("Watch did not request the opening or connect to Muse")
        print("Watch listening, connecting EchoEar", flush=True)
        loop.add_reader(read_fd, opening)
        process = await asyncio.create_subprocess_exec(
            str(Path(__file__).parent / "esp32" / "run.sh"),
            "--muse",
            "--debate",
            "--cue-fd",
            str(write_fd),
            "--seconds",
            "150",
            stdin=asyncio.subprocess.DEVNULL,
            pass_fds=(write_fd,),
        )
        exited = asyncio.create_task(process.wait())
        os.close(write_fd)
        write_fd = None
        done, _ = await asyncio.wait(
            [ended, exited], timeout=155, return_when=asyncio.FIRST_COMPLETED
        )
        if exited in done and exited.result():
            raise RuntimeError("EchoEar stopped unexpectedly")
    finally:
        ready.cancel()
        ended.cancel()
        await asyncio.gather(ready, ended, return_exceptions=True)
        if read_fd is not None:
            loop.remove_reader(read_fd)
            os.close(read_fd)
            startup.jade.set()
        if write_fd is not None:
            os.close(write_fd)
        if process is not None:
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(exited), 55)
            except TimeoutError:
                process.kill()
                await exited
