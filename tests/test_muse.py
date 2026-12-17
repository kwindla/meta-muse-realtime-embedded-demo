"""Verify the Muse integration against the local WebSocket peer."""

import os
import unittest
from functools import partial

from loguru import logger

from pushpull.session import Reply


async def pipeline(config, pcm, history, reply):
    from pushpull.muse import MuseSession

    session = MuseSession(None, False, history=history, **config)
    try:
        await session(pcm, history, reply)
    finally:
        await session.close()


class MuseTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual(self):
        from meta_realtime_peer import pcm16_silence, pcm16_tone, running_peer

        logger.remove()
        async with running_peer() as peer:
            agent = partial(pipeline, dict(url=peer.url, api_key="test-key"))
            marks = []
            reply = Reply(
                agent,
                pcm16_tone(1.5, 16000) + pcm16_silence(0.3, 16000),
                [],
                trace=lambda stage, ms, **kwargs: marks.append((stage, ms)),
            )
            await reply.task
            self.assertFalse(reply.failed.is_set())
            self.assertGreater(reply.size, 0)
            self.assertEqual(reply.route, "direct")
            names = [stage for stage, _ in marks]
            self.assertLess(names.index("session.bind"), names.index("first.append"))
            self.assertLess(
                names.index("input_audio_buffer.commit"), names.index("response.create")
            )
            self.assertLess(
                names.index("response.output_audio.delta"), names.index("packet")
            )
            self.assertEqual(marks, sorted(marks, key=lambda pair: pair[1]))
            self.assertTrue(reply.answer and reply.question)
            self.assertEqual(
                peer.handshakes[0]["session"]["audio"]["output"]["voice"], "cedar"
            )
            self.assertEqual(
                peer.handshakes[0]["session"]["delegation"]["type"], "RESPONSES"
            )
            self.assertEqual(
                peer.handshakes[0]["session"]["audio"]["input"]["turn_detection"][
                    "vad_settings"
                ]["type"],
                "manual_endpointing",
            )
            self.assertEqual(len(peer.events("input_audio_buffer.commit")), 1)
            self.assertEqual(len(peer.events("response.create")), 1)
            self.assertGreater(peer.audio_bytes_received, 80000)
            self.assertFalse(peer.errors)

    async def test_streamed_manual_commit(self):
        import asyncio

        from meta_realtime_peer import pcm16_silence, pcm16_tone, running_peer

        release = asyncio.Event()

        async def blocks():
            yield pcm16_tone(0.8, 16000)
            await release.wait()
            yield pcm16_silence(0.3, 16000)

        async with running_peer() as peer:
            reply = Reply(
                partial(pipeline, dict(url=peer.url, api_key="test-key")), blocks(), []
            )
            async with asyncio.timeout(6):
                while peer.audio_bytes_received < 30000:
                    await asyncio.sleep(0.01)
                self.assertFalse(peer.events("input_audio_buffer.commit"))
                self.assertFalse(peer.events("response.create"))
                release.set()
                await reply.task
            self.assertFalse(reply.failed.is_set())
            kinds = [event["type"] for event in peer.received]
            commit = kinds.index("input_audio_buffer.commit")
            self.assertEqual(kinds.count("input_audio_buffer.commit"), 1)
            self.assertNotIn("input_audio_buffer.append", kinds[commit:])
            self.assertGreater(peer.audio_bytes_received, 50000)
            self.assertFalse(peer.errors)

    async def test_delegation_after_acknowledgement(self):
        """A short spoken acknowledgment can precede the delegated result."""
        import asyncio
        import base64
        import json

        from meta_realtime_peer import pcm16_silence, pcm16_tone, running_peer

        logger.remove()
        history = [
            {"role": "user", "content": "Say hello."},
            {"role": "assistant", "content": "Hello."},
        ]
        async with running_peer(done_delay=0.1) as peer:

            async def send(kind, **data):
                await peer.send_raw(
                    json.dumps({"type": kind, "message": {"type": kind, **data}})
                )

            reply = Reply(
                partial(pipeline, dict(url=peer.url, api_key="test-key")),
                pcm16_tone(0.6, 16000) + pcm16_silence(0.3, 16000),
                history,
            )
            async with asyncio.timeout(5):
                while not reply.size:
                    await asyncio.sleep(0.005)
                await send("conversation.delegation.created", delegation_id="job")
                await asyncio.sleep(0.3)
                self.assertFalse(reply.task.done())
                size = reply.size
                await send(
                    "delegation.response.done",
                    delegation_id="job",
                    status="completed",
                    output_text="Sunny",
                )
                await send(
                    "response.created",
                    response={"id": "second", "status": "in_progress"},
                )
                await send(
                    "response.output_audio.delta",
                    response_id="second",
                    item_id="result",
                    delta=base64.b64encode(bytes(9600)).decode(),
                )
                await send(
                    "response.done", response={"id": "second", "status": "completed"}
                )
                await reply.task
            self.assertFalse(reply.failed.is_set())
            self.assertEqual(reply.size, size + 9600)
            self.assertEqual(
                peer.handshakes[0]["session"]["preseeded_history"][-1]["text"], "Hello."
            )
            kinds = []
            for i in range(128):
                message = await reply.read(i)
                kinds.append(message["event"])
                if message["last"]:
                    break
            self.assertEqual(reply.route, "delegated")
            self.assertIn("delegation", kinds)
            self.assertEqual(kinds[-1], "done")

    async def test_interrupt_keeps_the_same_connection(self):
        import asyncio

        from meta_realtime_peer import pcm16_silence, pcm16_tone, running_peer

        from pushpull.muse import MuseSession

        pcm = (
            pcm16_silence(0.5, 16000)
            + pcm16_tone(0.6, 16000)
            + pcm16_silence(0.2, 16000)
        )
        async with running_peer(
            reply_chunks=16, chunk_delay=0.02, audio_after_cancel=2
        ) as peer:
            session = MuseSession(None, False, url=peer.url, api_key="test-key")
            try:
                async with asyncio.timeout(6):
                    first = Reply(session, pcm, [])
                    self.assertEqual((await first.read(0))["event"], "audio")
                    await first.cancel()
                    second = Reply(session, pcm, [])
                    await second.task
                    self.assertFalse(second.failed.is_set())
                    self.assertEqual(second.size, 16 * 960)
                    self.assertEqual(len(peer.handshakes), 1)
                    self.assertEqual(len(peer.events("input_audio_buffer.commit")), 2)
                    self.assertEqual(len(peer.events("response.create")), 2)
                    self.assertEqual(len(peer.events("response.cancel")), 1)
                    self.assertFalse(peer.errors)
            finally:
                await session.close()

    async def test_barge_in_before_muse_detects_speech(self):
        import asyncio

        from meta_realtime_peer import pcm16_silence, pcm16_tone, running_peer

        from pushpull.muse import MuseSession

        async with running_peer() as peer:
            session = MuseSession(None, False, url=peer.url, api_key="test-key")
            try:
                async with asyncio.timeout(5):
                    false_start = Reply(session, pcm16_silence(0.8, 16000), [])
                    while not peer.audio_bytes_received:
                        await asyncio.sleep(0.01)
                    await false_start.cancel()
                    answer = Reply(session, pcm16_tone(0.8, 16000), [])
                    await answer.task
                    self.assertFalse(answer.failed.is_set())
                    self.assertGreater(answer.size, 0)
                    self.assertEqual(len(peer.handshakes), 1)
                    self.assertEqual(len(peer.events("input_audio_buffer.commit")), 1)
                    self.assertEqual(len(peer.events("response.create")), 1)
                    self.assertFalse(peer.errors)
            finally:
                await session.close()

    async def test_failed_transcription(self):
        from meta_realtime_peer import pcm16_tone, running_peer

        async with running_peer(fail_transcription=True) as peer:
            reply = Reply(
                partial(pipeline, dict(url=peer.url, api_key="test-key")),
                pcm16_tone(0.6, 16000),
                [],
            )
            await reply.task
            self.assertTrue(reply.failed.is_set())
            self.assertFalse(peer.events("response.create"))

    @unittest.skipUnless(os.getenv("MUSE_SIMULATOR"), "no simulator selected")
    async def test_watch(self):
        from argparse import Namespace

        from meta_realtime_peer import running_peer

        from pushpull.runner import run

        for stream_input in (False, True):
            async with running_peer() as peer:
                await run(
                    Namespace(
                        destination="sim",
                        target=os.environ["MUSE_SIMULATOR"],
                        backend="muse",
                        stream_input=stream_input,
                        opus_output=stream_input,
                        tunnel=False,
                        turns=2,
                        sessions=1,
                        interrupt_at=None,
                    ),
                    simulated_peer=peer,
                )
                self.assertEqual(len(peer.handshakes), 1)
                self.assertEqual(len(peer.events("input_audio_buffer.commit")), 2)
                self.assertEqual(len(peer.events("response.create")), 2)
                self.assertFalse(peer.errors)
