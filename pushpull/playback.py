"""Continuous mono 24 kHz Opus for the Watch speaker."""

import ctypes as c
import weakref

from direct.opus import library

SAMPLES = 480
BYTES = 80
MAX_FRAMES = 20
LOOKAHEAD = 156
APPLICATION_AUDIO = 2049
SET_BITRATE = 4002
SET_VBR = 4006
GET_LOOKAHEAD = 4027


class PlaybackEncoder:
    """Keep the codec state across Muse deltas and flush the delay at EOF."""

    def __init__(self):
        lib = self.lib = library()
        lib.opus_encoder_create.argtypes = [
            c.c_int,
            c.c_int,
            c.c_int,
            c.POINTER(c.c_int),
        ]
        lib.opus_encoder_create.restype = c.c_void_p
        lib.opus_encoder_destroy.argtypes = [c.c_void_p]
        lib.opus_encoder_destroy.restype = None
        lib.opus_encoder_ctl.argtypes = [c.c_void_p, c.c_int]
        lib.opus_encoder_ctl.restype = c.c_int
        lib.opus_encode.argtypes = [
            c.c_void_p,
            c.c_char_p,
            c.c_int,
            c.c_char_p,
            c.c_int,
        ]
        lib.opus_encode.restype = c.c_int
        status = c.c_int()
        self.ptr = lib.opus_encoder_create(24000, 1, APPLICATION_AUDIO, c.byref(status))
        if not self.ptr or status.value:
            raise RuntimeError("Playback encoder unavailable")
        self.close = weakref.finalize(self, lib.opus_encoder_destroy, self.ptr)
        delay = c.c_int()
        if (
            lib.opus_encoder_ctl(self.ptr, SET_BITRATE, c.c_int(32000))
            or lib.opus_encoder_ctl(self.ptr, SET_VBR, c.c_int(0))
            or lib.opus_encoder_ctl(self.ptr, GET_LOOKAHEAD, c.byref(delay))
            or delay.value != LOOKAHEAD
        ):
            self.close()
            raise RuntimeError("Unexpected Opus settings")
        self.delay = delay.value
        self.pending = b""
        self.remaining = 0

    def encode(self, pcm, *, final=False):
        if not self.close.alive or len(pcm) % 2:
            raise ValueError("Invalid playback input")
        self.remaining += len(pcm) // 2
        data = self.pending + pcm
        if final:
            # Flush the encoder delay, then complete the last 20 ms frame.
            data += bytes(2 * LOOKAHEAD)
            data += bytes(-len(data) % (2 * SAMPLES))
        frame = c.create_string_buffer(BYTES)
        end = len(data) // (2 * SAMPLES) * (2 * SAMPLES)
        self.pending = data[end:]
        record = bytearray()
        for start in range(0, end, 2 * SAMPLES):
            block = data[start : start + 2 * SAMPLES]
            if self.lib.opus_encode(self.ptr, block, SAMPLES, frame, BYTES) != BYTES:
                raise RuntimeError("Opus encode failed")
            record.extend(frame.raw)
            if len(record) == MAX_FRAMES * BYTES or start + 2 * SAMPLES == end:
                samples = min(
                    self.remaining, len(record) // BYTES * SAMPLES - self.delay
                )
                self.delay = 0
                self.remaining -= samples
                yield bytes(record), samples
                record.clear()
        if final:
            self.close()
            if self.remaining:
                raise ValueError("Incomplete Opus flush")
