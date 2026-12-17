"""Mac launcher for one foreground demo and any number of fresh conversations."""

import argparse
import asyncio
import base64
import json
import os
import subprocess
from functools import partial

from loguru import logger

from debate import DebateStart, run_echoear
from direct.launch import launch

from .agent import Cascade, pipeline, say
from .session import Host


async def fixture(pcm, history, reply):
    """Deterministic three-second playback for interruption tests."""
    import numpy as np

    reply.question = "test"
    reply.answer = "test reply"
    reply.audio((2000 * np.sin(np.arange(72000) * 0.08)).astype("<i2").tobytes())


async def sample():
    audio = await say("How long does it take to get there?", 16000)
    pcm = bytes(7 * 2560) + audio + bytes(52 * 2560)
    return base64.b64encode(pcm[: len(pcm) // 2560 * 2560]).decode()


def watch():
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as folder:
        dest = Path(folder) / "devices.json"
        subprocess.run(
            ["xcrun", "devicectl", "list", "devices", "--json-output", str(dest)],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        devices = json.loads(dest.read_text())["result"]["devices"]
    matches = [
        d["hardwareProperties"]
        for d in devices
        if d["hardwareProperties"]["platform"] == "watchOS"
        and d["connectionProperties"]["pairingState"] == "paired"
        and d["deviceProperties"].get("developerModeStatus") == "enabled"
    ]
    if len(matches) != 1:
        raise RuntimeError("Expected one paired developer Watch")
    hardware = matches[0]
    if not any(cpu["name"] == "arm64" for cpu in hardware["supportedCPUTypes"]):
        raise RuntimeError("The native Watch libraries require an arm64 device")
    return hardware["udid"]


async def run(args, *, simulated_peer=None):
    logger.remove()
    sim = args.destination == "sim"
    target = args.target if sim else watch()
    bundle = "org.example.MuseWatch.sim" if sim else os.environ["MUSE_WATCH_BUNDLE_ID"]
    test = sim or args.synthetic
    debate = getattr(args, "debate", False)
    if debate and (test or args.backend != "muse"):
        raise ValueError("The debate requires a live Watch and Muse")
    if args.backend == "fixture" and not test:
        raise ValueError("Fixture needs synthetic input")
    stream_input = debate or getattr(args, "stream_input", False)
    if stream_input and args.backend != "muse":
        raise ValueError("Live input requires Muse")
    startup = DebateStart() if debate else None
    factory = None
    if args.backend == "muse":
        from .muse import MuseSession

        options = (
            dict(url=simulated_peer.url, api_key="test-key")
            if sim and simulated_peer
            else dict(api_key=os.environ["META_API_KEY"])
        )
        factory = partial(MuseSession, startup=startup, **options)
        backend = None
    elif args.backend == "cascade":
        backend = partial(pipeline, Cascade())
    else:
        backend = fixture

    rows = []
    started = asyncio.Event()
    finished = asyncio.Event()
    connected = asyncio.Event()

    def report(event, **data):
        print(json.dumps(dict(event=event, **data)), flush=True)
        if debate:
            if event == "session" and data["stage"] == "session.created":
                connected.set()
            elif event == "ended":
                finished.set()
        if test:
            rows.append(dict(event=event, **data))
            if event == "started":
                started.set()
            if (
                event == "ended"
                and sum(r["event"] == "ended" for r in rows) >= args.sessions
            ):
                finished.set()

    timings = debate or getattr(args, "timings", False)
    opus_output = debate or getattr(args, "opus_output", False)
    host = Host(
        backend,
        report,
        timings=timings,
        session_factory=factory,
        stream_input=stream_input,
        opus_output=opus_output,
    )
    expiry = asyncio.create_task(host.expire())
    try:
        async with host.serve(
            "127.0.0.1", ngrok=not sim or args.tunnel, start_handler=host.start
        ) as config:
            config.update(
                turns=args.turns if test else 0,
                sessions=args.sessions if test else 0,
                debate=debate,
                backend=args.backend,
                streamInput=stream_input,
                opusOutput=opus_output,
                timings=timings,
                fixtures=[await sample()] if test else [],
                interruptAt=args.interrupt_at if test else None,
            )
            file = await asyncio.to_thread(launch, sim, target, config, bundle=bundle)
            try:
                print("Launched Muse Watch", args.backend, flush=True)
                if debate:
                    await run_echoear(startup, connected, finished)
                    return
                if not test:
                    await finished.wait()
                await asyncio.wait_for(started.wait(), 30)
                await asyncio.wait_for(
                    finished.wait(), args.sessions * args.turns * 110
                )
                ends = [r for r in rows if r["event"] == "ended"]
                cuts = int(args.interrupt_at is not None)
                if len(ends) != args.sessions or any(
                    r["result"] != 0
                    or r["confirmed"] != args.turns - cuts
                    or r["interrupted"] != cuts
                    for r in ends
                ):
                    raise RuntimeError("Unconfirmed conversation")
                if cuts and any(
                    r.get("guardedBatches") != 6
                    for r in rows
                    if r["event"] == "interrupt"
                ):
                    raise RuntimeError("Echo guard failed")
                print("Verified", len(ends), "conversation(s)", flush=True)
            finally:
                if file:
                    file.unlink(missing_ok=True)
    finally:
        expiry.cancel()
        await asyncio.gather(expiry, return_exceptions=True)
        if host.child:
            await host.child.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("destination", choices=["sim", "device"])
    parser.add_argument("target", nargs="?")
    parser.add_argument(
        "--backend", choices=["fixture", "cascade", "muse"], default="cascade"
    )
    parser.add_argument("--turns", type=int, default=1)
    parser.add_argument("--sessions", type=int, default=1)
    parser.add_argument("--interrupt-at", type=int)
    parser.add_argument(
        "--timings",
        action="store_true",
        help="Report per-turn Pipecat stages and Watch pull timing",
    )
    parser.add_argument(
        "--stream-input",
        action="store_true",
        help="Send detected speech to Muse before local endpointing, including abandoned turns",
    )
    parser.add_argument(
        "--opus-output",
        action="store_true",
        help="Compress 24 kHz replies for the Watch",
    )
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument(
        "--debate", action="store_true", help="Start both live debate bots"
    )
    parser.add_argument(
        "--tunnel",
        action="store_true",
        help="Exercise the device HTTPS path in a simulator",
    )
    args = parser.parse_args()
    if (
        (args.destination == "sim") != bool(args.target)
        or min(args.turns, args.sessions) < 1
        or (args.interrupt_at is not None and not 1 <= args.interrupt_at < args.turns)
    ):
        parser.error(
            "Provide a simulator ID only for sim and leave a turn after interruption"
        )
    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        pass
