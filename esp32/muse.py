"""Persistent Muse Realtime audio with provider-driven user turns."""

import json
import os
import time

from pipecat.frames.frames import (
    LLMFullResponseStartFrame,
    TTSAudioRawFrame,
    TTSStoppedFrame,
    TTSTextFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.turns.user_turn_strategies import ExternalUserTurnStrategies

from debate import CUE, JADE


class Metrics(FrameProcessor):
    """Count media and report only the bot’s own lines during a debate."""

    def __init__(self, *, debate=False):
        super().__init__()
        self.debate = debate
        self.cue_fd = None
        self.line = ""
        self.turns = 0
        self.answers = 0
        self.stopped = None
        self.output_bytes = 0

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if self.cue_fd is not None and isinstance(frame, LLMFullResponseStartFrame):
            try:
                os.write(self.cue_fd, b"J")
            except BrokenPipeError:
                # The Watch ended the session during the opening handshake.
                pass
            finally:
                os.close(self.cue_fd)
                self.cue_fd = None
        if isinstance(frame, UserStartedSpeakingFrame):
            self.turns += 1
            self.stopped = None
            print("Muse speech start", self.turns, flush=True)
        elif isinstance(frame, UserStoppedSpeakingFrame):
            self.stopped = time.monotonic()
            print("Muse speech stop", self.turns, flush=True)
        elif isinstance(frame, TTSAudioRawFrame):
            self.output_bytes += len(frame.audio)
            if self.stopped is not None:
                self.answers += 1
                print(
                    "Muse stop to first PCM ms",
                    round((time.monotonic() - self.stopped) * 1000),
                    flush=True,
                )
                self.stopped = None
        elif self.debate and isinstance(frame, TTSTextFrame):
            self.line += frame.text
        elif self.debate and isinstance(frame, TTSStoppedFrame):
            print(json.dumps({"speaker": "Jade", "line": self.line}), flush=True)
            self.line = ""
        await self.push_frame(frame, direction)


def processors(transport, metrics, *, debate=False):
    from vendor.meta_realtime.llm import MetaRealtimeLLMService

    llm = MetaRealtimeLLMService(
        api_key=os.environ["META_API_KEY"],
        turn_detection="native_vad",
        settings=MetaRealtimeLLMService.Settings(
            voice="jade" if debate else None,
            system_instruction=JADE
            if debate
            else "You are a voice assistant on a small speaker. Answer in one short conversational sentence in English. Wait for a question.",
        ),
        delegation=None
        if debate
        else MetaRealtimeLLMService.ResponsesDelegation(
            instructions="Answer the spoken question briefly and accurately.",
            reasoning_effort="low",
            web_search=True,
        ),
    )
    user, assistant = LLMContextAggregatorPair(
        LLMContext([{"role": "user", "content": CUE}] if debate else []),
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=ExternalUserTurnStrategies()
        ),
    )

    @llm.event_handler("on_delegation_created")
    async def delegated(*args):
        print("Muse delegated", flush=True)

    return [transport.input(), user, llm, metrics, transport.output(), assistant]
