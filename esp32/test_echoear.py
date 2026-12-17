"""Offline checks for the EchoEar's transport and fixture contracts."""

import asyncio
import base64
import threading
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiortc import RTCConfiguration, RTCPeerConnection

from vendor.smallwebrtc.request_handler import (
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)
from vendor.smallwebrtc.sdp import smallwebrtc_sdp_munging

from . import lean_opus
from .client import Session
from .device import Board
from .fixture import commands
from .lan import Signaling


class EchoTests(unittest.IsolatedAsyncioTestCase):
    def test_fixture(self):
        data = bytes(range(256)) * 9
        start, *parts, last = commands(data)
        self.assertEqual(start, f"mic-load-begin {len(data) // 2}")
        out = b""
        for line in parts:
            self.assertLess(len(f"#1234567890 {line}\r\n"), 1024)
            _, offset, n, crc, encoded = line.split()
            block = base64.b64decode(encoded)
            self.assertEqual(int(offset), len(out) // 2)
            self.assertEqual(int(n), len(block) // 2)
            self.assertEqual(int(crc, 16), zlib.crc32(block))
            out += block
        self.assertEqual(data, out)
        self.assertEqual(last, f"mic-load-end {len(data) // 2} {zlib.crc32(data):08x}")

    async def test_local_webrtc_offer_starts_pipecat(self):
        peer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        peer.addTransceiver("audio", direction="sendrecv")
        peer.createDataChannel("chat")
        handler = SmallWebRTCRequestHandler(
            ice_servers=[], esp32_mode=True, host="192.0.2.1"
        )
        session = Session()
        started = asyncio.Event()

        async def accept(connection):
            await session.accept(connection)

            @session.worker.event_handler("on_pipeline_started")
            async def on_started(worker, frame):
                started.set()

        try:
            offer = await peer.createOffer()
            answer = await handler.handle_web_request(
                SmallWebRTCRequest(sdp=offer.sdp, type=offer.type), accept
            )
            self.assertEqual(answer["type"], "answer")
            self.assertIn("a=fingerprint:sha-256", answer["sdp"])
            self.assertNotIn("a=fingerprint:sha-384", answer["sdp"])
            self.assertIsNotNone(session.task)
            await asyncio.wait_for(started.wait(), timeout=5)
            self.assertFalse(session.task.done())
            self.assertFalse(session.failed)
        finally:
            await session.close()
            await handler.close()
            await peer.close()

    def test_esp32_sdp_selects_exact_lan_address(self):
        local = "a=candidate:1 1 udp 100 192.168.1.1 5000 typ host"
        sdp = "\r\n".join(
            [
                "v=0",
                local,
                "a=candidate:2 1 udp 100 192.168.1.10 5001 typ host",
                "a=candidate:3 1 udp 100 192.168.1.1 5002 typ srflx raddr 192.168.1.2 rport 5002",
                "a=fingerprint:sha-256 AB:CD",
                "a=fingerprint:sha-384 AB:CD",
                "a=fingerprint:sha-512 AB:CD",
            ]
        )
        self.assertEqual(
            smallwebrtc_sdp_munging(sdp, "192.168.1.1"),
            f"v=0\r\n{local}\r\na=fingerprint:sha-256 AB:CD\r\n",
        )

    def test_mono_on_reset(self):
        lean_opus.install()
        lean_opus.install()

    async def test_playback_volume_on_each_launch(self):
        board = Board.__new__(Board)
        log = []
        apply_volume = True

        async def command(cmd, *args):
            nonlocal level
            log.append(cmd)
            if cmd == "demo status":
                return {"held": True}
            if cmd == "stats":
                return {"aec": {"enabled": True}, "output_volume_db": level}
            if apply_volume and cmd == "playback-volume -4":
                level = -4

        board.command = command
        for _ in range(2):
            level = -20
            await board.prepare()
            self.assertEqual(level, -4)
            self.assertEqual(log[-3:], ["audio 0", "playback-volume -4", "stats"])
        apply_volume = False
        level = -20
        with self.assertRaisesRegex(RuntimeError, "playback"):
            await board.prepare()
        self.assertNotIn("audio 1", log)

    def test_partial_serial_response(self):
        chunks = iter(
            [b"OK #123 stats\n", b'PERF {"received":', b"52}\n", b"OK #", b"12 stats\n"]
        )
        board = Board.__new__(Board)
        board.seq = 11
        board.abort = threading.Event()
        board.lock = threading.Lock()
        board.link = SimpleNamespace(
            reset_input_buffer=lambda: None,
            write=lambda b: None,
            read_until=lambda *a, **kw: next(chunks),
        )
        self.assertEqual(board.exchange("stats", 1), {"received": 52})

    async def test_unsupported_network(self):
        for ip in ("0.0.0.0", "127.0.0.1", "192.0.2.1"):
            with self.assertRaises(ValueError):
                Signaling(ip, AsyncMock(), "test")

    @patch("esp32.lan.same_board")
    async def test_one_private_offer(self, match):
        server = Signaling("192.168.1.1", AsyncMock(), "test")
        remote = "192.168.1.2"

        def request(body, addr=remote):
            return SimpleNamespace(remote=addr, json=AsyncMock(return_value=body))

        def start(aec):
            return request(
                dict(transport="webrtc", body=dict(audio=dict(v=1, aec=aec)))
            )

        with self.assertRaises(web.HTTPBadRequest):
            await server.start(start(False))
        match.return_value = False
        with self.assertRaises(web.HTTPForbidden):
            await server.start(start(True))
        match.return_value = True
        await server.start(start(True))
        with self.assertRaises(web.HTTPConflict):
            await server.start(start(True))
        body = dict(sdp="media", type="offer")
        with self.assertRaises(web.HTTPForbidden):
            await server.offer(request(body, "192.168.1.3"))
        server.handler.handle_web_request = AsyncMock(return_value=dict(type="answer"))
        await server.offer(request(body))
        with self.assertRaises(web.HTTPForbidden):
            await server.offer(request(body))
