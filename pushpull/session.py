"""Authenticated push, indexed long pulls, and exclusive played/interrupt receipts."""

import asyncio
import base64
import hashlib
import hmac
import json
import secrets
import time

from aiohttp import web
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from direct.opus import Decoder
from direct.server import Endpoint, read_request

from .playback import PlaybackEncoder
from .streaming import LOOKAHEAD, MEDIA, LiveInput, encoded_size, opened, read_stream

CHUNK = 19200  # 400 ms, allowing room for base64 and metadata in a 32 KiB response
MAX_PCM = 30 * 24000 * 2
MAX_RECORDS = 2048  # 30 seconds in 20 ms deltas, with room for control records


def decode(payload, samples):
    """Trim the 104-sample Opus lookahead after verifying the flushed tail."""
    if len(payload) != encoded_size(samples):
        raise ValueError("Incomplete Opus")
    decoder = Decoder()
    try:
        return decoder.decode(payload)[2 * LOOKAHEAD : 2 * (LOOKAHEAD + samples)]
    finally:
        decoder.close()


class Reply:
    """A bounded, single-reader stream. Keep each packet until the next cursor."""

    def __init__(self, agent, pcm, history, *, trace=None, opus_output=False):
        self.started = time.monotonic()
        self.deadline = (
            None
            if isinstance(pcm, LiveInput)
            else asyncio.get_running_loop().time() + 55
        )
        self.timeout = None
        self.encoder = PlaybackEncoder() if opus_output else None
        self.trace = trace
        self.route = None
        self.events = asyncio.Queue(maxsize=MAX_RECORDS)
        self.question = self.answer = ""
        self.digest = hashlib.sha256()
        self.size = self.index = 0
        self.streaming = False
        self.stream_failed = False
        self.last = None
        self.read_lock = asyncio.Lock()
        self.failed = asyncio.Event()
        self.task = asyncio.create_task(self.run(agent, pcm, history))

    def accept_input(self):
        """Start the response timeout after the separately bounded upload."""
        self.deadline = asyncio.get_running_loop().time() + 55
        if self.timeout:
            self.timeout.reschedule(self.deadline)

    def mark(self, stage, **metrics):
        """Emit only stage names, counts and durations on the Mac monotonic clock."""
        if self.trace:
            self.trace(
                stage, round(1000 * (time.monotonic() - self.started), 2), **metrics
            )

    def event(self, event, **fields):
        try:
            self.events.put_nowait(
                dict(event=event, last=event in ("done", "error"), **fields)
            )
        except asyncio.QueueFull:
            self.failed.set()

    def audio(self, data: bytes):
        """Forward available PCM or whole Opus frames from each delta."""
        if self.failed.is_set():
            return
        if not data or len(data) % 2 or self.size + len(data) > MAX_PCM:
            self.failed.set()
            return
        self.mark("pcm", audioMS=len(data) / 48)
        self.size += len(data)
        if self.encoder:
            self.encode(data)
            return
        self.digest.update(data)
        for start in range(0, len(data), CHUNK):
            packet = data[start : start + CHUNK]
            self.mark("packet", audioMS=len(packet) / 48)
            self.event("audio", audio=base64.b64encode(packet).decode())

    def encode(self, data, *, final=False):
        try:
            for packet, samples in self.encoder.encode(data, final=final):
                self.digest.update(samples.to_bytes(4, "big"))
                self.digest.update(packet)
                self.mark("packet", audioMS=samples / 24, encodedBytes=len(packet))
                self.event(
                    "audio",
                    audio=base64.b64encode(packet).decode(),
                    codec="opus24",
                    samples=samples,
                    flushed=final,
                )
        except (ValueError, RuntimeError):
            self.failed.set()

    async def run(self, agent, pcm, history):
        try:
            async with asyncio.timeout_at(self.deadline) as self.timeout:
                await agent(pcm, history, self)
            if self.failed.is_set() or not self.size:
                raise ValueError("No playable reply")
            if self.encoder:
                self.encode(b"", final=True)
            if self.events.full() or self.failed.is_set():
                raise ValueError("Too many events")
            self.event("done")
        except Exception as exc:
            print("Turn failed", type(exc).__name__, flush=True)
            self.failed.set()
            while not self.events.empty():
                self.events.get_nowait()
            self.event("error")
        finally:
            if self.encoder:
                self.encoder.close()

    async def read(self, index):
        async with self.read_lock:
            return await self.next_packet(index)

    async def next_packet(self, index):
        if type(index) is not int:
            raise web.HTTPConflict()
        if index == self.index - 1 and self.last:
            return self.last
        if index != self.index or (self.last and self.last["last"]):
            raise web.HTTPConflict()
        try:
            packet = await asyncio.wait_for(self.events.get(), 3)
        except TimeoutError:
            packet = dict(event="waiting", last=False)
        if index == MAX_RECORDS - 1 and not packet["last"]:
            self.failed.set()
            packet = dict(event="error", last=True)
        self.last = dict(index=index, **packet)
        self.index += 1
        return self.last

    async def cancel(self):
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)
        if not self.last or not self.last["last"]:
            self.event("error")


class Secure(Endpoint):
    def __init__(self):
        super().__init__()
        self.context = ("muse-watch-1/" + self.run).encode()
        self.cipher = AESGCM(hmac.digest(self._key, self.context + b"/push", "sha256"))
        self.outbound = AESGCM(
            hmac.digest(self._key, self.context + b"/pull", "sha256")
        )
        self.seen = {}
        self.readers = 0

    async def handle(self, request, stream=False):
        if self.readers >= 6:
            raise web.HTTPServiceUnavailable()
        is_upload = stream and request.content_type == MEDIA
        if is_upload:
            if self.uploading:
                raise web.HTTPConflict()
            self.uploading = True
        self.readers += 1
        try:
            payload = None
            if stream and request.content_type == MEDIA:
                timing = {}
                nonce, msg, payload = await read_stream(
                    self, request, time.monotonic(), timing
                )
                if self.timings:
                    self.report("upload", turn=msg["turn"], **timing)
            else:
                nonce, msg = opened(
                    self, await read_request(request, 4096), b"/request"
                )
            if stream and msg.get("op") == "stream" and not is_upload:
                return await self.stream_reply(request, msg, nonce)
            result = await self.exchange(msg, payload)
            data = json.dumps(dict(turn=msg["turn"], op=msg["op"], **result)).encode()
            iv = secrets.token_bytes(12)
            reply = iv + self.outbound.encrypt(
                iv, data, self.context + b"/reply/" + nonce
            )
            if len(reply) > 32768:
                raise web.HTTPInternalServerError()
            return web.Response(body=reply, headers={"Cache-Control": "no-store"})
        finally:
            self.readers -= 1
            if is_upload:
                try:
                    if self.pending_reply:
                        await self.close()
                finally:
                    self.uploading = False


class Conversation(Secure):
    def __init__(
        self,
        agent,
        report,
        *,
        timings=False,
        session_factory=None,
        stream_input=False,
        opus_output=False,
    ):
        super().__init__()
        self.agent, self.report = agent, report
        self.timings = timings
        if stream_input and not session_factory:
            raise ValueError("Live input requires a persistent session")
        self.stream_input = stream_input
        self.opus_output = opus_output
        self.turn = 1
        self.history = []
        self.reply = None
        self.done = asyncio.Event()
        self.activity = time.monotonic()
        self.confirmed = self.interrupted = 0
        self.retiring = False
        self.mutations = asyncio.Lock()
        self.last_ack = None
        self.uploading = False
        self.pending_reply = self.input = None
        self.live = session_factory(report, timings) if session_factory else None

    def new_reply(self, pcm):
        turn = self.turn

        def trace(stage, ms, **metrics):
            self.report("timing", turn=turn, stage=stage, ms=ms, **metrics)

        return Reply(
            self.live or self.agent,
            pcm,
            list(self.history),
            trace=trace if self.timings else None,
            opus_output=self.opus_output,
        )

    def begin_input(self, turn, audio):
        """Reserve the session without exposing a reply before acceptance."""
        if (
            self.done.is_set()
            or self.retiring
            or self.turn != turn
            or self.reply
            or self.pending_reply
        ):
            raise web.HTTPConflict()
        self.pending_reply = self.new_reply(audio)
        self.input = audio

    async def stream_reply(self, request, msg, nonce):
        """One encrypted, ordered stream. A disconnected stream is never replayed."""
        current = self.reply
        if (
            self.done.is_set()
            or self.retiring
            or msg["turn"] != self.turn
            or current is None
            or current.streaming
            or current.index
            or current.read_lock.locked()
        ):
            raise web.HTTPConflict()
        current.streaming = True
        delivered = False
        response = web.StreamResponse(
            headers={
                "Content-Type": "application/octet-stream",
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
            }
        )
        try:
            async with asyncio.timeout(75):
                await response.prepare(request)
                for index in range(MAX_RECORDS):
                    part = await current.read(index)
                    if self.reply is not current or self.retiring or self.done.is_set():
                        break
                    data = json.dumps(
                        dict(op="stream", turn=msg["turn"], **part)
                    ).encode()
                    aad = self.context + b"/stream/" + nonce + index.to_bytes(4, "big")
                    iv = secrets.token_bytes(12)
                    sealed = iv + self.outbound.encrypt(iv, data, aad)
                    if len(sealed) > 32768:
                        break
                    await response.write(len(sealed).to_bytes(2, "big") + sealed)
                    self.activity = time.monotonic()
                    current.mark("write", index=index, kind=part["event"])
                    if part["last"]:
                        await response.write_eof()
                        delivered = True
                        break
                if not delivered:
                    response.force_close()
        except (ConnectionError, TimeoutError):
            response.force_close()
        finally:
            if not delivered:
                async with self.mutations:
                    if self.reply is current and not self.done.is_set():
                        current.stream_failed = True
                        await current.cancel()
        return response

    def stream_opened(self, turn):
        self.activity = time.monotonic()
        if self.timings:
            self.report("stream_opened", turn=turn)

    async def close(self):
        async with self.mutations:
            await self.dispose()

    async def dispose(self):
        self.done.set()
        if self.pending_reply:
            self.input.close()
            await self.pending_reply.cancel()
            self.pending_reply = self.input = None
        if self.reply:
            await self.reply.cancel()
        self.reply = None
        if self.live:
            await self.live.close()
            self.live = None
        self.history.clear()

    async def exchange(self, msg, payload=None):
        # Long polls must not hold the lock needed to cancel their producer.
        if msg.get("op") == "listen":
            startup = getattr(self.live, "startup", None)
            if (
                not startup
                or self.done.is_set()
                or msg["turn"] != 1
                or self.turn != 1
                or self.reply
            ):
                raise web.HTTPConflict()
            try:
                await startup.wait_for_jade()
            except (TimeoutError, ConnectionError) as exc:
                raise web.HTTPServiceUnavailable() from exc
            return dict(last=True)
        if msg.get("op") == "pull":
            return await self.dispatch(msg, payload)
        async with self.mutations:
            return await self.dispatch(msg, payload)

    async def dispatch(self, msg, payload):
        op = msg.get("op")
        if self.done.is_set() or self.retiring:
            raise web.HTTPGone()
        if op == "end":
            await self.dispose()
            self.report(
                "ended",
                result=msg.get("result"),
                confirmed=self.confirmed,
                interrupted=self.interrupted,
                stop=msg.get("stopCause"),
            )
            return dict(last=True)
        receipt = (msg["turn"], op, msg.get("digest"))
        if self.last_ack == receipt:
            return dict(last=True)
        if msg["turn"] != self.turn:
            raise web.HTTPConflict()
        self.activity = time.monotonic()
        current = self.reply
        if op == "push" and current is None and payload:
            samples = msg.get("samples")
            try:
                if self.stream_input:
                    if payload is not self.input or not self.pending_reply:
                        raise web.HTTPConflict()
                    if self.pending_reply.task.done():
                        raise web.HTTPBadGateway()
                    payload.finish(samples)
                    self.reply = self.pending_reply
                    self.pending_reply = self.input = None
                    self.reply.accept_input()
                else:
                    before_decode = time.monotonic()
                    pcm = decode(payload, samples)
                    self.reply = self.new_reply(pcm)
                    self.reply.mark(
                        "decoded",
                        decodeMS=round(1000 * (time.monotonic() - before_decode), 2),
                    )
            except ValueError:
                raise web.HTTPBadRequest() from None
            self.report("accepted", turn=self.turn, samples=samples)
            self.reply.mark("accepted")
            return dict(event="start", last=False)
        if current is None:
            raise web.HTTPConflict()
        if op == "pull":
            if current.streaming:
                raise web.HTTPConflict()
            before = time.monotonic()
            result = await current.read(msg.get("index"))
            wait = time.monotonic() - before
            if current is not self.reply or self.retiring or self.done.is_set():
                raise web.HTTPConflict()
            if self.timings:
                # Each pull reports the Watch timings of the preceding response.
                metrics = msg.get("metrics")
                previous = (
                    {
                        k: round(v, 2)
                        for k, v in metrics.items()
                        if k
                        in ("pullMS", "receivedMS", "enqueueMS", "emptyMS", "ackMS")
                        and type(v) in (float, int)
                        and 0 <= v < 180000
                    }
                    if isinstance(metrics, dict)
                    else {}
                )
                current.mark(
                    "pull",
                    index=result["index"],
                    kind=result["event"],
                    waitMS=round(1000 * wait, 2),
                    previous=previous,
                )
            return result
        if op == "played":
            if (
                not current.last
                or current.last["event"] != "done"
                or msg.get("digest")
                != base64.b64encode(current.digest.digest()).decode()
            ):
                raise web.HTTPConflict()
            self.confirmed += 1
            if not self.live and current.question and current.answer:
                self.history.extend(
                    [
                        dict(role="user", content=current.question),
                        dict(role="assistant", content=current.answer),
                    ]
                )
                self.history = self.history[-12:]
        elif op == "failed" and (
            current.stream_failed or (current.last and current.last["event"] == "error")
        ):
            pass
        elif op == "interrupt":
            self.retiring = True
            try:
                await current.cancel()
            finally:
                self.retiring = False
            self.interrupted += 1
        else:
            raise web.HTTPConflict()
        self.last_ack = receipt
        arrivals = msg.get("timings")
        if self.timings and isinstance(arrivals, list):
            for row in arrivals[:120]:
                if (
                    isinstance(row, list)
                    and len(row) == 3
                    and all(type(v) is int and 0 <= v <= 180000 for v in row)
                ):
                    current.mark(
                        "received", index=row[0], receivedMS=row[1], emptyMS=row[2]
                    )
        metrics = msg.get("metrics") or {}
        if not isinstance(metrics, dict):
            metrics = {}
        self.report(
            op,
            turn=self.turn,
            route=current.route,
            **{
                k: v
                for k, v in metrics.items()
                if k
                in (
                    "guardedBatches",
                    "held",
                    "resumed",
                    "detectorDeliveryMS",
                    "endpointMS",
                    "firstAudioMS",
                    "modelMS",
                    "fallback",
                    "gaps",
                    "ackMS",
                    "firstScheduleMS",
                    "maxArrivalMS",
                )
                and type(v) in (float, int)
            },
        )
        self.reply = None
        self.turn += 1
        return dict(last=True)


class Host(Secure):
    """One reusable pairing. Only a start request can spend the pairing key."""

    def __init__(
        self,
        agent,
        report,
        *,
        timings=False,
        session_factory=None,
        stream_input=False,
        opus_output=False,
    ):
        super().__init__()
        self.agent, self.report = agent, report
        self.timings = timings
        if stream_input and not session_factory:
            raise ValueError("Live input requires a persistent session")
        self.stream_input = stream_input
        self.opus_output = opus_output
        self.session_factory = session_factory
        self.serial = 0
        self.child = None
        self.lock = asyncio.Lock()

    async def start(self, request):
        return await self.handle(request)

    async def _poll(self, request):
        child = self.child
        if not child or child.done.is_set():
            raise web.HTTPGone()
        return await child.handle(request, stream=True)

    async def exchange(self, msg, payload=None):
        async with self.lock:
            if msg.get("op") != "start" or not self.serial < msg["turn"] < 2**53:
                raise web.HTTPConflict()
            if self.child:
                await self.child.close()
            self.serial = msg["turn"]
            self.child = Conversation(
                self.agent,
                self.report,
                timings=self.timings,
                session_factory=self.session_factory,
                stream_input=self.stream_input,
                opus_output=self.opus_output,
            )
            self.report("started", serial=self.serial)
            return dict(
                last=True,
                run=self.child.run,
                key=base64.b64encode(self.child._key).decode(),
            )

    async def expire(self):
        while True:
            await asyncio.sleep(5)
            child = self.child
            if (
                child
                and not child.done.is_set()
                and time.monotonic() - child.activity > 120
            ):
                await child.close()
