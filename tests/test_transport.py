import asyncio
import base64
import hashlib
import json
import time
import unittest
from secrets import token_bytes

from aiohttp import web

from pushpull.session import CHUNK, MAX_PCM, Conversation, Host, Reply, decode
from pushpull.streaming import MEDIA, LiveInput, encoded_size, opened


async def speak(pcm, history, reply):
    reply.question = "ask"
    reply.answer = "reply"
    reply.audio(bytes(30000))


class TransportTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = Conversation(speak, lambda *a, **k: None)

    async def test_pairing_replaces_history_and_keys(self):
        host = Host(speak, lambda *a, **k: None)
        first = await host.exchange(dict(op="start", turn=1))
        old = host.child
        old.history.append("old")
        with self.assertRaises(web.HTTPConflict):
            await host.exchange(dict(op="start", turn=1))
        second = await host.exchange(dict(op="start", turn=2))
        self.assertNotEqual(first["key"], second["key"])
        self.assertFalse(host.child.history)
        self.assertTrue(old.done.is_set())

    async def test_aead_replay_direction(self):
        s = self.session
        nonce = token_bytes(12)
        msg = dict(turn=1, sent=time.time(), op="pull")
        packet = nonce + s.cipher.encrypt(
            nonce, json.dumps(msg).encode(), s.context + b"/request"
        )
        with self.assertRaises(web.HTTPForbidden):
            opened(s, packet, b"/open")
        with self.assertRaises(web.HTTPForbidden):
            opened(s, packet[:-1] + bytes([packet[-1] ^ 1]), b"/request")
        self.assertEqual(opened(s, packet, b"/request")[1], msg)
        with self.assertRaises(web.HTTPConflict):
            opened(s, packet, b"/request")

    async def test_delta_tail_precedes_delegation_pause(self):
        pending = asyncio.Event()

        async def split(pcm, history, reply):
            reply.audio(bytes(CHUNK + 4800))
            await pending.wait()
            reply.audio(bytes(1200))

        r = Reply(split, b"", [])
        try:
            async with asyncio.timeout(1):
                self.assertEqual(
                    len(base64.b64decode((await r.read(0))["audio"])), CHUNK
                )
                self.assertEqual(
                    len(base64.b64decode((await r.read(1))["audio"])), 4800
                )
                pending.set()
                self.assertEqual(
                    len(base64.b64decode((await r.read(2))["audio"])), 1200
                )
                self.assertEqual((await r.read(3))["event"], "done")
        finally:
            await r.cancel()

    async def test_thirty_seconds_in_twenty_ms_deltas(self):
        async def small(pcm, history, reply):
            for _ in range(1500):
                reply.audio(bytes(960))

        r = Reply(small, b"", [])
        await r.task
        self.assertFalse(r.failed.is_set())
        self.assertEqual(r.size, MAX_PCM)
        self.assertEqual(r.events.qsize(), 1501)

    async def test_max_reply_fits_watch(self):
        async def longest(pcm, history, reply):
            reply.audio(bytes(MAX_PCM))

        reply = Reply(longest, b"", [])
        await reply.task
        total = 0
        for index in range(128):
            packet = await reply.read(index)
            sealed_size = (
                len(json.dumps(dict(turn=2**53, op="pull", **packet)).encode()) + 28
            )
            self.assertLessEqual(sealed_size, 32768)
            if packet["last"]:
                self.assertEqual(packet["event"], "done")
                break
            self.assertLessEqual(len(base64.b64decode(packet["audio"])), CHUNK)
            total += len(base64.b64decode(packet["audio"]))
        self.assertEqual(total, MAX_PCM)

    async def test_pull_timing_reports_only_numeric_diagnostics(self):
        rows = []

        def report(event, **fields):
            rows.append((event, fields))

        session = Conversation(speak, report, timings=True)
        session.reply = Reply(
            speak, b"", [], trace=lambda stage, ms, **data: report(stage, ms=ms, **data)
        )
        await session.exchange(
            dict(
                op="pull",
                turn=1,
                index=0,
                metrics=dict(
                    ackMS=34.1255, secret="hidden", enqueueMS="private", pullMS=-1
                ),
            )
        )
        self.assertEqual(rows[-1][0], "pull")
        self.assertEqual(rows[-1][1]["previous"], {"ackMS": 34.13})
        self.assertGreaterEqual(rows[-1][1]["waitMS"], 0)
        self.assertNotIn("private", str(rows))
        self.assertNotIn("hidden", str(rows))
        await session.close()

    async def test_acked_history(self):
        s = self.session
        s.reply = Reply(speak, b"", [])
        pull = dict(op="pull", turn=1)
        with self.assertRaises(web.HTTPConflict):
            await s.exchange(dict(**pull, index=1))
        first = await s.exchange(dict(**pull, index=0))
        self.assertEqual(await s.exchange(dict(**pull, index=0)), first)
        second = await s.exchange(dict(**pull, index=1))
        self.assertEqual(
            sum(len(base64.b64decode(r["audio"])) for r in [first, second]), 30000
        )
        played = dict(
            op="played",
            turn=1,
            digest=base64.b64encode(hashlib.sha256(bytes(30000)).digest()).decode(),
        )
        with self.assertRaises(web.HTTPConflict):
            await s.exchange(played)
        self.assertEqual((await s.exchange(dict(**pull, index=2)))["event"], "done")
        self.assertFalse(s.history)
        with self.assertRaises(web.HTTPConflict):
            await s.exchange({**played, "digest": "bad"})
        await s.exchange(played)
        self.assertEqual(len(s.history), 2)
        self.assertTrue((await s.exchange(played))["last"])
        self.assertEqual(s.confirmed, 1)
        with self.assertRaises(web.HTTPConflict):
            await s.exchange({**played, "digest": "different"})

    async def test_interrupt_during_pull(self):
        async def stalled(*args):
            await asyncio.Event().wait()

        s = self.session
        s.reply = Reply(stalled, b"", [])
        pull = asyncio.create_task(s.exchange(dict(op="pull", turn=1, index=0)))
        await asyncio.sleep(0)
        await s.exchange(dict(op="interrupt", turn=1))
        with self.assertRaises(web.HTTPConflict):
            await asyncio.wait_for(pull, 1)
        self.assertFalse(s.history)
        self.assertEqual(s.turn, 2)

    async def test_end_while_interrupt_retires(self):
        stopping = asyncio.Event()
        release = asyncio.Event()

        async def busy(*args):
            try:
                await asyncio.Event().wait()
            finally:
                stopping.set()
                await release.wait()

        s = self.session
        s.reply = Reply(busy, b"", [])
        s.history.append("old")
        interrupt = asyncio.create_task(s.exchange(dict(op="interrupt", turn=1)))
        await asyncio.wait_for(stopping.wait(), 1)
        end = asyncio.create_task(s.exchange(dict(op="end", turn=1, result=1)))
        await asyncio.sleep(0)
        release.set()
        receipts = await asyncio.wait_for(asyncio.gather(interrupt, end), 1)
        self.assertTrue(all(r["last"] for r in receipts))
        self.assertTrue(s.done.is_set())
        self.assertEqual(s.history, [])

    async def test_bounds(self):
        for size in (0, 1, MAX_PCM + 2):

            async def invalid(pcm, history, reply):
                reply.audio(bytes(size))

            reply = Reply(invalid, b"", [])
            self.assertEqual((await reply.read(0))["event"], "error")
        for samples in (True, 5, 4000, 480001):
            with self.assertRaises(ValueError):
                decode(b"", samples)

    async def test_stream_requires_authenticated_commit(self):
        from types import SimpleNamespace

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        from pushpull.streaming import read_stream

        def record(block, final=False):
            return (len(block) | (0x8000 if final else 0)).to_bytes(2, "big") + block

        def packet(corrupt=False, incomplete=False):
            s = self.session
            token, iv, end = [token_bytes(12) for _ in range(3)]
            key = token_bytes(32)
            head = json.dumps(dict(sent=time.time(), turn=1, op="open")).encode()
            block = record(token + s.cipher.encrypt(token, head, s.context + b"/open"))
            frame = iv + AESGCM(key).encrypt(
                iv, b"x" * 40, s.context + b"/frame/" + token + b"0"
            )
            if corrupt:
                frame = frame[:-1] + bytes([frame[-1] ^ 1])
            block += record(frame)
            commit = json.dumps(
                dict(
                    sent=time.time(),
                    turn=1,
                    op="push",
                    samples=320,
                    chunks=1,
                    unlock=base64.b64encode(key).decode(),
                )
            ).encode()
            if not incomplete:
                block += record(
                    end
                    + s.cipher.encrypt(end, commit, s.context + b"/commit/" + token),
                    True,
                )
            reader = asyncio.StreamReader()
            reader.feed_data(block)
            reader.feed_eof()
            return SimpleNamespace(headers={}, query_string="", content=reader)

        for request in (packet(corrupt=True), packet(incomplete=True)):
            with self.assertRaises(web.HTTPBadRequest):
                await read_stream(self.session, request, time.monotonic(), {})
        _, msg, payload = await read_stream(
            self.session, packet(), time.monotonic(), {}
        )
        self.assertEqual(payload, b"x" * 40)
        self.assertNotIn("unlock", msg)

    async def test_opus_response_samples_and_receipt(self):
        for samples in (1, 323, 324, 325, 479, 480, 481, 720000):

            async def output(_, history, reply):
                remaining = samples
                for count in (6144, 11264, 15360):
                    if remaining:
                        n = min(count, remaining)
                        reply.audio(bytes(2 * n))
                        remaining -= n
                if remaining:
                    reply.audio(bytes(remaining * 2))

            reply = Reply(output, b"", [], opus_output=True)
            await reply.task
            total = wire = 0
            digest = hashlib.sha256()
            flushed = False
            for index in range(100):
                part = await reply.read(index)
                if part["last"]:
                    self.assertEqual(part["event"], "done")
                    break
                self.assertFalse(flushed)
                self.assertEqual(part["codec"], "opus24")
                data = base64.b64decode(part["audio"])
                self.assertLessEqual(len(data), 1600)
                self.assertEqual(len(data) % 80, 0)
                self.assertTrue(0 < part["samples"] <= 9600)
                digest.update(part["samples"].to_bytes(4, "big"))
                digest.update(data)
                flushed = part["flushed"]
                wire += len(data)
                total += part["samples"]
            self.assertTrue(flushed)
            self.assertEqual(total, samples)
            self.assertEqual(wire, ((samples + 156 + 479) // 480) * 80)
            self.assertEqual(digest.digest(), reply.digest.digest())

    async def test_live_opus_matches_batch(self):
        packet = b"\x48" + bytes(range(39))
        for samples in (3201, 3415, 3416, 3417, 480000):
            encoded = packet * (encoded_size(samples) // 40)
            live = LiveInput()
            live.append(encoded[:40])
            for i in range(40, len(encoded), 160):
                live.append(encoded[i : i + 160])
            live.finish(samples)
            self.assertEqual(
                b"".join([part async for part in live]), decode(encoded, samples)
            )
            with self.assertRaises(ValueError):
                live.finish(samples)

    async def test_reject_mismatched_live_mode(self):
        from types import SimpleNamespace

        for live in (False, True):
            session = Conversation(
                None,
                lambda *a, **kw: None,
                session_factory=lambda *args: None,
                stream_input=live,
            )
            header = dict(op="open", turn=1, sent=time.time())
            if not live:
                header["unlock"] = base64.b64encode(token_bytes(32)).decode()
            iv = token_bytes(12)
            data = iv + session.cipher.encrypt(
                iv, json.dumps(header).encode(), session.context + b"/open"
            )
            reader = asyncio.StreamReader()
            reader.feed_data(len(data).to_bytes(2, "big") + data)
            request = SimpleNamespace(
                content_type=MEDIA, content=reader, headers={}, query_string=""
            )
            with self.assertRaises(web.HTTPBadRequest):
                await asyncio.wait_for(session.handle(request, stream=True), 1)
            self.assertFalse(session.done.is_set())
            await session.close()

    async def test_live_input_commits_only_authenticated_final(self):
        from types import SimpleNamespace

        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        class Sink:
            def __init__(self, *args):
                self.ready = asyncio.Event()
                self.audio = bytearray()
                self.commits = 0
                self.closed = False

            async def __call__(self, stream, history, reply):
                async for chunk in stream:
                    self.audio.extend(chunk)
                    self.ready.set()
                self.commits += 1
                reply.audio(bytes(80))

            async def close(self):
                self.closed = True

        for case in (
            "valid",
            "truncated",
            "bad-count",
            "bad-key",
            "bad-length",
            "reordered",
            "end",
        ):
            with self.subTest(case=case):
                session = Conversation(
                    None, lambda *a, **kw: None, session_factory=Sink, stream_input=True
                )
                sink = session.live
                reader = asyncio.StreamReader()
                request = SimpleNamespace(
                    content_type=MEDIA, content=reader, headers={}, query_string=""
                )
                key = token_bytes(32)
                unlock = base64.b64encode(key).decode()
                cipher = AESGCM(key)

                def send(cipher, data, suffix, final=False):
                    iv = token_bytes(12)
                    record = iv + cipher.encrypt(iv, data, session.context + suffix)
                    reader.feed_data(
                        (len(record) | (0x8000 if final else 0)).to_bytes(2, "big")
                        + record
                    )
                    return iv

                head = dict(op="open", turn=1, sent=time.time(), unlock=unlock)
                token = send(session.cipher, json.dumps(head).encode(), b"/open")
                payload = (b"\x48" + bytes(range(39))) * 6
                prefix = b"/frame/" + token
                send(cipher, payload, prefix + b"0")
                task = asyncio.create_task(session.handle(request, stream=True))
                await asyncio.wait_for(sink.ready.wait(), 1)
                self.assertEqual(sink.commits, 0)
                self.assertTrue(sink.audio)
                with self.assertRaises(web.HTTPConflict):
                    await session.exchange(dict(op="pull", turn=1, index=0))
                if case == "end":
                    await session.close()
                if case != "truncated":
                    send(
                        cipher,
                        payload,
                        prefix + (b"0" if case == "reordered" else b"1"),
                    )
                    commit = dict(
                        head,
                        op="push",
                        samples=3200 if case == "bad-length" else 3600,
                        chunks=3 if case == "bad-count" else 2,
                        unlock=base64.b64encode(bytes(32)).decode()
                        if case == "bad-key"
                        else unlock,
                    )
                    send(
                        session.cipher,
                        json.dumps(commit).encode(),
                        b"/commit/" + token,
                        True,
                    )
                reader.feed_eof()
                if case == "valid":
                    self.assertEqual((await task).status, 200)
                    await session.reply.task
                    self.assertEqual(sink.commits, 1)
                    self.assertEqual(sink.audio, decode(payload * 2, 3600))
                    await session.close()
                else:
                    with self.assertRaises((web.HTTPBadRequest, web.HTTPGone)):
                        await task
                    self.assertEqual(sink.commits, 0)
                    self.assertTrue(session.done.is_set())
                self.assertTrue(sink.closed)

    async def test_failure_after_partial_audio(self):
        async def broken(pcm, history, reply):
            reply.audio(bytes(48000))
            raise ValueError("broken")

        r = Reply(broken, b"", [])
        await r.task
        self.assertEqual((await r.read(0))["event"], "error")

    async def test_error_ack_advances_once(self):
        s = self.session

        async def broken(*args):
            raise RuntimeError()

        s.reply = Reply(broken, b"", [])
        self.assertEqual(
            (await s.exchange(dict(op="pull", turn=1, index=0)))["event"], "error"
        )
        for _ in range(2):
            self.assertTrue((await s.exchange(dict(op="failed", turn=1)))["last"])
        self.assertEqual((s.turn, s.interrupted, s.confirmed), (2, 0, 0))
        self.assertFalse(s.history)
