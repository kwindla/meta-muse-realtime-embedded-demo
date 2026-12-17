#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// One exclusively owned handle per stream. No calls on the audio callback.
typedef struct MuseVAD MuseVAD;
typedef struct {
    float scores[3];
    uint32_t count, state, resets;
    double volume;
} MuseVADResult;
// False accepts raw 512-sample frames. True accepts Pipecat 1280-sample batches.
// PCM is 16 kHz signed mono. State and volume apply only in call mode.
MuseVAD *muse_vad_create(bool call_mode);
bool muse_vad_process(MuseVAD *stream, const int16_t *pcm, size_t count, MuseVADResult *out);
// Consecutive classified non-speech samples, excluding a partial frame.
uint32_t muse_vad_quiet_samples(const MuseVAD *stream);
void muse_vad_reset(MuseVAD *stream);
void muse_vad_destroy(MuseVAD *stream);
