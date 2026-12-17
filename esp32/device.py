"""USB control of a provisioned dg-esp32 EchoEar. Never write flash or NVS."""

import asyncio
import json
import secrets
import threading
import time

import serial
from serial.tools.list_ports import comports


PLAYBACK_DB = -4


class Board:
    def __init__(self, port=None):
        devices = [
            p
            for p in comports()
            if (p.vid, p.pid) == (0x303A, 0x1001) and (port is None or p.device == port)
        ]
        if len(devices) != 1:
            raise RuntimeError("Connect exactly one EchoEar or select --port")
        self.link = serial.Serial(
            port=None, baudrate=115200, timeout=0.15, write_timeout=2, exclusive=True
        )
        self.identity = devices[0].serial_number
        self.link.port = devices[0].device
        self.lock = threading.Lock()
        self.abort = threading.Event()
        self.link.open()
        self.link.reset_input_buffer()
        self.seq = secrets.randbelow(1000000)
        self.held = False

    def exchange(self, command, timeout):
        with self.lock:
            return self.transact(command, timeout)

    def transact(self, command, timeout):
        self.seq += 1
        tag = f"#{self.seq}"
        self.link.reset_input_buffer()
        self.link.write(f"{tag} {command}\n".encode())
        end = time.monotonic() + timeout
        result = {}
        pending = bytearray()
        prefix = {"demo status": "DEMO {", "stats": "PERF {"}.get(command)
        while time.monotonic() < end and not self.abort.is_set():
            pending.extend(self.link.read_until(b"\n", size=65536))
            if len(pending) > 65536:
                raise RuntimeError("Oversized console line")
            if not pending.endswith(b"\n"):
                continue
            line = pending.decode(errors="ignore").strip()
            pending.clear()
            if prefix and line.startswith(prefix):
                try:
                    result = json.loads(line.split(" ", 1)[1])
                except ValueError:
                    continue
            if line.startswith(f"OK {tag} "):
                return result
            if line.startswith(f"ERR {tag} "):
                raise RuntimeError(f"Board rejected {command.split()[0]}")
        raise TimeoutError(f"No acknowledgement of {command.split()[0]}")

    async def command(self, command, timeout=7):
        # Keep the event loop free to answer the board's HTTP offer while
        # the console waits for the data channel to reach Ready.
        transaction = asyncio.create_task(
            asyncio.to_thread(self.exchange, command, timeout)
        )
        try:
            return await asyncio.shield(transaction)
        except asyncio.CancelledError:
            self.abort.set()
            await asyncio.gather(transaction, return_exceptions=True)
            self.abort.clear()
            raise

    async def prepare(self):
        await self.command("ping")
        status = await self.command("demo status")
        stats = await self.command("stats")
        if "held" not in status or stats.get("aec", {}).get("enabled") is not True:
            raise RuntimeError("Expected an EchoEar AEC image with the demo console")
        if status.get("duo") and not status.get("ready"):
            raise RuntimeError("Duo assets are not installed")
        if stats.get("connect_timings", {}).get("bot_ready_us"):
            # The board retains the last session's timings after disconnect.
            await asyncio.sleep(1.1)
            current = await self.command("stats")
            if current.get("received") != stats.get("received") or current.get(
                "liveness"
            ) != stats.get("liveness"):
                raise RuntimeError("EchoEar is in another session")
        self.held = True
        await self.command("demo hold", 45)
        if (await self.command("demo status")).get("held") is not True:
            raise RuntimeError("Autostart hold failed")
        await self.command("audio 0")
        await self.command(f"playback-volume {PLAYBACK_DB}")
        actual = (await self.command("stats")).get("output_volume_db")
        if actual != PLAYBACK_DB:
            raise RuntimeError(
                f"Expected EchoEar playback at {PLAYBACK_DB} dB, got {actual!r}"
            )
        print(
            f"EchoEar ready, playback {PLAYBACK_DB} dB, AEC on, capture off", flush=True
        )

    async def connect(self, url):
        await self.command(f"server-url {url}")
        await self.command("connect", 96)

    async def close(self):
        try:
            if self.held:
                for cmd in ("audio 0", "disconnect", "mic-fixture 0"):
                    try:
                        await self.command(cmd, 45 if cmd == "disconnect" else 5)
                    except (serial.SerialException, RuntimeError, TimeoutError):
                        print(f"Could not confirm {cmd}, check the board", flush=True)
        finally:
            self.link.close()
