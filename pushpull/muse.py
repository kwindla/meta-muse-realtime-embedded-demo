"""A Pipecat worker and Muse Realtime session for one Watch conversation."""

import asyncio
import time
from dataclasses import dataclass

from pipecat.frames.frames import (
    DataFrame,
    InputAudioRawFrame,
    LLMContextFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineWorker
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.workers.runner import WorkerRunner

from debate import CEDAR
from vendor.meta_realtime import events
from vendor.meta_realtime.llm import MetaRealtimeLLMService

from .agent import SYSTEM, AudioSink, InputMonitor


@dataclass
class Finished(DataFrame):
    """Drain the sink after the last audio frame, including any delegated answer."""


class Voice(MetaRealtimeLLMService):
    """Route the Muse session, speech and hosted delegation events to the active turn."""

    def __init__(self, report, *, api_key, url=None, debate=False):
        super().__init__(
            api_key=api_key,
            **({"url": url} if url else {}),
            turn_detection="manual_endpointing",
            settings=self.Settings(
                system_instruction=CEDAR if debate else SYSTEM, voice="cedar"
            ),
            delegation=None
            if debate
            else self.ResponsesDelegation(
                instructions="Answer the spoken question briefly and accurately.",
                reasoning_effort="low",
                web_search=True,
            ),
        )
        self.report = report
        self.reply = None
        self.ready = asyncio.Event()
        self.speech_started = False
        self.input_ready = asyncio.Event()
        self.lost = asyncio.Event()
        self.pending = set()
        self.awaiting_followup = False
        self.discard = False
        self.sent_audio = False
        self.requested = False
        self.generating = False
        self.expecting = False
        self.response_id = None

    async def _start_receiving(self, websocket, handshake):
        await super()._start_receiving(websocket, handshake)
        self.report("session.created")
        self.ready.set()

    async def _handle_session_closed(self, websocket):
        # The provider holds the live history. Never silently continue in an
        # empty session or resubmit speech with an uncertain commit.
        self.report("session.closed")
        self.ready.clear()
        self.lost.set()

    async def _send(self, event):
        if isinstance(event, events.ResponseCreateEvent):
            self.expecting = True
            self.requested = True
        await super()._send(event)
        if not self.reply:
            return
        if (
            isinstance(event, events.InputAudioBufferAppendEvent)
            and not self.sent_audio
        ):
            self.sent_audio = True
            self.reply.mark("first.append")
        elif isinstance(
            event,
            (
                events.InputAudioBufferCommitEvent,
                events.ResponseCreateEvent,
                events.ResponseCancelEvent,
            ),
        ):
            self.reply.mark(event.type)

    async def _handle_server_event(self, event):
        reply = self.reply
        if reply and isinstance(
            event,
            (
                events.InputAudioBufferSpeechStartedEvent,
                events.InputAudioTranscriptionCompletedEvent,
                events.ConversationDelegationCreatedEvent,
                events.DelegationResponseDoneEvent,
                events.ResponseCreatedEvent,
                events.ResponseDoneEvent,
                events.ResponseOutputAudioDeltaEvent,
            ),
        ):
            reply.mark(event.type)
        if (
            isinstance(event, events.DelegationResponseDoneEvent)
            and event.delegation_id not in self.pending
        ):
            return
        if isinstance(event, events.ResponseCreatedEvent):
            if not reply or not (self.expecting or self.awaiting_followup):
                # An abandoned delegation may finish between turns.
                await self._send_cancel(event.response.id)
                return
            self.expecting = False
            self.generating = True
            self.response_id = event.response.id
        elif isinstance(
            event,
            (
                events.ResponseOutputAudioDeltaEvent,
                events.ResponseOutputAudioTranscriptDeltaEvent,
            ),
        ):
            if (
                not self.generating
                or self.discard
                or (
                    event.response_id
                    and self.response_id
                    and event.response_id != self.response_id
                )
            ):
                return
        elif isinstance(event, events.ResponseDoneEvent):
            if not self.generating or (
                event.response.id
                and self.response_id
                and event.response.id != self.response_id
            ):
                return
            self.generating = False
            self.response_id = None
        await super()._handle_server_event(event)
        if isinstance(event, events.ResponseCreatedEvent) and self.discard:
            await self._interrupt_response()
            return
        if isinstance(event, events.InputAudioBufferSpeechStartedEvent):
            self.speech_started = True
            self.input_ready.set()
        if not reply:
            return
        if (
            isinstance(event, events.ConversationDelegationCreatedEvent)
            and not self.discard
        ):
            self.pending.add(event.delegation_id)
            reply.route = "delegated"
            reply.event("delegation")
        elif isinstance(event, events.DelegationResponseDoneEvent):
            self.pending.discard(event.delegation_id)
            if not self.discard:
                if event.status != "completed" or not event.output_text:
                    reply.failed.set()
                else:
                    self.awaiting_followup = True
        elif isinstance(event, events.ResponseCreatedEvent):
            self.awaiting_followup = False
        elif isinstance(event, events.ResponseDoneEvent) and self.requested:
            if self.discard:
                await self.push_frame(Finished())
            elif event.response.status != "completed":
                reply.failed.set()
            elif not self.pending and not self.awaiting_followup:
                if reply.route == "pending":
                    reply.route = "direct"
                await self.push_frame(Finished())
        elif isinstance(event, events.InputAudioTranscriptionFailedEvent):
            reply.failed.set()

    async def interrupt(self):
        self.discard = True
        self.input_ready.set()
        if self.generating:
            await self._interrupt_response()
        elif self.pending or self.awaiting_followup:
            # The acknowledgment is over. A superseded delegation can still
            # report its status while the next utterance is being committed.
            self.pending.clear()
            await self.push_frame(Finished())

    async def feed(self, worker, pcm):
        await asyncio.wait_for(self.ready.wait(), 20)
        if self.lost.is_set():
            raise ConnectionError("Muse session closed")
        if not self.speech_started and not self.discard:
            self.input_ready.clear()
        self.pending.clear()
        self.expecting = self.awaiting_followup = self.sent_audio = self.requested = (
            False
        )

        async def enqueue(block):
            for i in range(0, len(block), 3200):
                await worker.queue_frame(
                    InputAudioRawFrame(block[i : i + 3200], 16000, 1)
                )

        if isinstance(pcm, bytes):
            await enqueue(pcm)
        else:
            async for block in pcm:
                await enqueue(block)
        # Input audio and the stop marker are both FIFO system frames.
        await asyncio.wait_for(self.input_ready.wait(), 8)
        if self.discard:
            # A local false start may never produce a Muse speech event. Leave
            # uncommitted audio in the same session for the next utterance.
            return False
        self.speech_started = False
        await worker.queue_frame(UserStoppedSpeakingFrame())
        return True


class MuseSession:
    """Keep one worker alive from authenticated Start to End or expiry."""

    def __init__(
        self, report, timings, *, api_key, url=None, history=None, startup=None
    ):
        opened = time.monotonic()

        def log(stage):
            if timings:
                report(
                    "session",
                    stage=stage,
                    ms=round((time.monotonic() - opened) * 1000, 2),
                )

        self.startup = startup
        self.report = report
        self.voice = Voice(log, api_key=api_key, url=url, debate=startup is not None)
        self.monitor = InputMonitor(None, self.voice.lost)
        self.sink = AudioSink(None, Finished)
        self.worker = PipelineWorker(
            Pipeline([self.monitor, self.voice, self.sink]),
            idle_timeout_secs=None,
            enable_rtvi=False,
        )
        self.runner = WorkerRunner(handle_sigint=False)
        self.active = None
        self.started = asyncio.Event()

        @self.worker.event_handler("on_pipeline_started")
        async def start(*args):
            self.started.set()
            log("context")
            await self.worker.queue_frame(LLMContextFrame(LLMContext(history or [])))

        self.run_task = asyncio.create_task(self.run())

    async def run(self):
        try:
            await self.runner.add_workers(self.worker)
            await self.runner.run()
        finally:
            self.voice.lost.set()

    async def produce(self, pcm):
        if await self.voice.feed(self.worker, pcm):
            await self.sink.complete.wait()

    async def __call__(self, pcm, history, reply):
        if self.active is not None:
            # A barge-in can arrive before response.created. Settle the
            # cancellation before letting another turn use the same sink.
            try:
                await asyncio.wait_for(asyncio.shield(self.active), 8)
            except Exception:
                self.voice.lost.set()
                raise
            self.active = None
        if self.voice.lost.is_set():
            raise ConnectionError("Muse session closed")
        reply.route = "pending"
        self.sink.complete.clear()
        self.voice.discard = False
        self.voice.reply = self.monitor.reply = self.sink.reply = reply
        reply.mark("session.bind", ready=self.voice.ready.is_set())
        self.active = asyncio.create_task(self.finish_turn(pcm, reply))
        try:
            await asyncio.shield(self.active)
        except asyncio.CancelledError:
            if not self.active.done():
                await self.voice.interrupt()
            raise
        finally:
            if self.active and self.active.done():
                self.active = None

    async def finish_turn(self, pcm, reply):
        work = asyncio.create_task(self.produce(pcm))
        error = asyncio.create_task(reply.failed.wait())
        lost = asyncio.create_task(self.voice.lost.wait())
        try:
            await asyncio.wait([work, error, lost], return_when=asyncio.FIRST_COMPLETED)
            if error.done() or lost.done():
                raise RuntimeError("Muse turn failed")
            await work
            if self.startup and reply.answer:
                self.report("speech", speaker="Cedar", line=reply.answer)
        finally:
            for task in (work, error, lost):
                task.cancel()
            await asyncio.gather(work, error, lost, return_exceptions=True)
            self.voice.reply = self.monitor.reply = self.sink.reply = None

    async def close(self):
        if self.active:
            self.active.cancel()
            await asyncio.gather(self.active, return_exceptions=True)
        try:
            async with asyncio.timeout(5):
                if not self.run_task.done():
                    if self.started.is_set():
                        await self.runner.cancel()
                    else:
                        self.run_task.cancel()
                await asyncio.gather(self.run_task, return_exceptions=True)
        except TimeoutError:
            self.run_task.cancel()
            await asyncio.gather(self.run_task, return_exceptions=True)
