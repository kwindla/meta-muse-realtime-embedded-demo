"""One board and one non-reusable SmallWebRTC session on a trusted LAN."""

import asyncio
import ipaddress
import re
import secrets
import subprocess
from contextlib import asynccontextmanager

from aiohttp import web

from vendor.smallwebrtc.request_handler import (
    SmallWebRTCRequest,
    SmallWebRTCRequestHandler,
)


def lan_ip():
    route = subprocess.check_output(["route", "-n", "get", "default"], text=True)
    interface = next(
        line.split()[1]
        for line in route.splitlines()
        if line.strip().startswith("interface:")
    )
    return subprocess.check_output(
        ["ipconfig", "getifaddr", interface], text=True
    ).strip()


def same_board(remote, identity):
    """Match the on-link Wi-Fi station to the EchoEar USB serial number on macOS."""
    if not identity or not re.fullmatch(
        r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", identity
    ):
        return False
    address = str(ipaddress.IPv4Address(remote))
    entry = subprocess.run(
        ["arp", "-n", address], capture_output=True, text=True, timeout=2
    )
    mac = ":".join(f"{int(x, 16):x}" for x in identity.split(":"))
    return entry.returncode == 0 and f" at {mac} " in entry.stdout.lower()


async def body_json(request):
    try:
        return await request.json()
    except (ValueError, RecursionError):
        raise web.HTTPBadRequest() from None


class Signaling:
    def __init__(self, host, accept, identity):
        self.identity = identity
        addr = ipaddress.IPv4Address(host)
        if not any(
            addr in ipaddress.ip_network(net)
            for net in ("192.168.0.0/16", "172.16.0.0/12", "10.0.0.0/8")
        ):
            raise ValueError("Select a private LAN IPv4 address")
        self.host = host
        self.accept = accept
        self.prefix = "/" + secrets.token_hex(16)
        self.session = secrets.token_hex(16)
        self.remote = None
        self.used = False
        self.handler = SmallWebRTCRequestHandler(
            ice_servers=[], esp32_mode=True, host=host
        )

    async def start(self, request):
        body = await body_json(request)
        if not isinstance(body, dict) or body.get("transport") != "webrtc":
            raise web.HTTPBadRequest()
        data = body.get("body")
        audio = data.get("audio") if isinstance(data, dict) else None
        if (
            not isinstance(audio, dict)
            or type(audio.get("v")) is not int
            or audio["v"] != 1
            or audio.get("aec") is not True
        ):
            raise web.HTTPBadRequest()
        if self.remote or not request.remote:
            raise web.HTTPConflict()
        if not await asyncio.to_thread(same_board, request.remote, self.identity):
            print("Rejected peer outside the USB board's LAN address", flush=True)
            raise web.HTTPForbidden()
        if self.remote:
            raise web.HTTPConflict()
        self.remote = request.remote
        print("EchoEar requested WebRTC with AEC", flush=True)
        return web.json_response(
            dict(sessionId=self.session, iceConfig=dict(iceServers=[]))
        )

    async def offer(self, request):
        body = await body_json(request)
        if not self.remote or request.remote != self.remote or self.used:
            raise web.HTTPForbidden()
        if (
            not isinstance(body, dict)
            or body.get("type") != "offer"
            or not isinstance(body.get("sdp"), str)
        ):
            raise web.HTTPBadRequest()
        self.used = True
        offer = SmallWebRTCRequest(sdp=body["sdp"], type="offer")
        async with asyncio.timeout(15):
            answer = await self.handler.handle_web_request(offer, self.accept)
        print("WebRTC answer ready", flush=True)
        return web.json_response(answer)

    @asynccontextmanager
    async def serve(self):
        app = web.Application(client_max_size=32768)
        app.router.add_post(self.prefix + "/start", self.start)
        app.router.add_post(
            self.prefix + "/sessions/" + self.session + "/api/offer", self.offer
        )
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)
        await runner.setup()
        try:
            await web.TCPSite(runner, self.host, 0).start()
            port = runner.addresses[0][1]
            yield f"http://{self.host}:{port}{self.prefix}"
        finally:
            await runner.cleanup()
            await self.handler.close()
