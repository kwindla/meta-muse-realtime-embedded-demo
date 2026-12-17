"""Bounded encrypted upload. Optional live input with Watch-controlled commit."""

import asyncio
import base64
import binascii
import hmac
import json
import time

from aiohttp import web
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from direct.opus import FRAME_BYTES, FRAME_SAMPLES, Decoder

LOOKAHEAD = 104
MAX_RECORDS = 400


def encoded_size(samples):
    """Count whole Opus packets including encoder delay and final padding."""
    if type(samples) is not int or not 3200 < samples <= 480000:
        raise ValueError("Invalid turn length")
    return ((samples + LOOKAHEAD + FRAME_SAMPLES - 1) // FRAME_SAMPLES) * FRAME_BYTES


class LiveInput:
    """Decode a bounded turn in order, retaining one frame for final padding."""

    def __init__(self):
        self.decoder = Decoder()
        self.queue = asyncio.Queue(maxsize=MAX_RECORDS + 2)
        self.tail = b""
        self.encoded = self.sent = 0

    def close(self):
        self.decoder.close()

    def append(self, packet):
        if not self.decoder.close.alive:
            raise ValueError("Input closed")
        if self.encoded + len(packet) > encoded_size(480000):
            raise ValueError("Turn too long")
        pcm = self.decoder.decode(packet)
        if not self.encoded:
            pcm = pcm[2 * LOOKAHEAD :]
        self.encoded += len(packet)
        self.tail += pcm
        if len(self.tail) > 2 * FRAME_SAMPLES:
            ready, self.tail = (
                self.tail[: -2 * FRAME_SAMPLES],
                self.tail[-2 * FRAME_SAMPLES :],
            )
            self.queue.put_nowait(ready)
            self.sent += len(ready) // 2

    def finish(self, samples):
        if self.encoded != encoded_size(samples) or not self.decoder.close.alive:
            raise ValueError("Invalid final Opus length")
        self.close()
        self.queue.put_nowait(self.tail[: 2 * (samples - self.sent)])
        self.queue.put_nowait(None)

    async def __aiter__(self):
        while (pcm := await self.queue.get()) is not None:
            yield pcm


def turn_key(msg):
    if not isinstance(msg.get("unlock"), str):
        raise web.HTTPBadRequest()
    key = base64.b64decode(msg.pop("unlock"), validate=True)
    if len(key) != 32:
        raise web.HTTPBadRequest()
    return key


def ms(start):
    return round(1000 * (time.monotonic() - start), 2)


MEDIA = "application/vnd.muse.stream"


def opened(session, body, suffix):
    nonce = body[:12]
    try:
        raw = session.cipher.decrypt(nonce, body[12:], session.context + suffix)
        msg = json.loads(raw)
        now = time.time()
        if (
            not isinstance(msg, dict)
            or type(msg.get("turn")) is not int
            or type(msg.get("sent")) not in (int, float)
            or not abs(now - msg["sent"]) < 60
        ):
            raise ValueError()
    except (InvalidTag, ValueError, OverflowError, RecursionError):
        raise web.HTTPForbidden() from None
    session.seen = {n: t for n, t in session.seen.items() if t > now - 121}
    if nonce in session.seen or len(session.seen) >= 2048:
        raise web.HTTPConflict()
    session.seen[nonce] = now
    return nonce, msg


async def read_stream(session, request, start, timings):
    if "Content-Encoding" in request.headers or request.query_string:
        raise web.HTTPBadRequest()
    reader = request.content
    total = 0

    async def record():
        nonlocal total
        header = int.from_bytes(await reader.readexactly(2), "big")
        size = header & 0x7FFF
        total += size + 2
        if not 28 <= size <= 4096 or total > 90000:
            raise web.HTTPBadRequest()
        return bool(header & 0x8000), await reader.readexactly(size)

    try:
        async with asyncio.timeout(38):
            async with asyncio.timeout(6):
                final, block = await record()
                token, initial = opened(session, block, b"/open")
                if final or initial.get("op") != "open":
                    raise web.HTTPBadRequest()
                if (
                    session.done.is_set()
                    or initial["turn"] != session.turn
                    or session.reply
                ):
                    raise web.HTTPConflict()
            if ("unlock" in initial) != session.stream_input:
                raise web.HTTPBadRequest()
            early = turn_key(initial) if session.stream_input else None
            cipher = AESGCM(early) if early else None
            prefix = session.context + b"/frame/" + token
            live = None
            count = 0
            session.stream_opened(initial["turn"])
            timings["macOpenMS"] = ms(start)
            frames = []
            while True:
                final, block = await record()
                if final:
                    break
                if (
                    count >= MAX_RECORDS
                    or len(block) <= 28
                    or (len(block) - 28) % FRAME_BYTES
                ):
                    raise web.HTTPBadRequest()
                arrived = ms(start)
                if not count:
                    timings["macFirstChunkMS"] = arrived
                else:
                    delay = round(arrived - timings["macLastChunkMS"], 2)
                    timings["macMaxChunkGapMS"] = max(
                        delay, timings.get("macMaxChunkGapMS", 0)
                    )
                    if delay < 10:
                        timings["macBurstChunks"] = timings.get("macBurstChunks", 0) + 1
                timings["macLastChunkMS"] = arrived
                if cipher:
                    if session.done.is_set():
                        raise web.HTTPGone()
                    packet = cipher.decrypt(
                        block[:12], block[12:], prefix + str(count).encode()
                    )
                    if live is None:
                        live = LiveInput()
                        try:
                            live.append(packet)
                            session.begin_input(initial["turn"], live)
                        except Exception:
                            live.close()
                            raise
                    else:
                        live.append(packet)
                else:
                    frames.append(block)
                count += 1
            if await reader.read(1) or not count:
                raise web.HTTPBadRequest()
            timings["macBodyMS"] = ms(start)
            timings["macChunks"] = count
            nonce, msg = opened(session, block, b"/commit/" + token)
            if (
                msg.get("op") != "push"
                or msg["turn"] != initial["turn"]
                or type(msg.get("chunks")) is not int
                or msg["chunks"] != count
            ):
                raise web.HTTPBadRequest()
            key = turn_key(msg)
            if live:
                if not hmac.compare_digest(key, early):
                    raise web.HTTPBadRequest()
                return nonce, msg, live
            cipher = AESGCM(key)
            payload = b"".join(
                cipher.decrypt(frame[:12], frame[12:], prefix + str(i).encode())
                for i, frame in enumerate(frames)
            )
            return nonce, msg, payload
    except TimeoutError:
        raise web.HTTPRequestTimeout() from None
    except (
        asyncio.IncompleteReadError,
        ConnectionError,
        ValueError,
        binascii.Error,
        InvalidTag,
    ):
        raise web.HTTPBadRequest() from None
