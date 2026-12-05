/* Hardware Audio Synthesizer demo using <synth.h> (LPC-10 + 12-bit PCM DAC + LFSR noise) */
#include <tsp50c.h>

/* 2 frames of LPC-10 synth RAM + excitation + pitch data (4 + 4*2 = 12 bytes/frame) */
const uint8_t lpc_phrase[24] = {
    /* Frame 0: pitch=0x0320, excit=0x1144, slots 0..3 */
    0x03, 0x20, 0x11, 0x44,  0x01, 0x20,  0x0A, 0x80,  0x04, 0x11,  0x0B, 0x22,
    /* Frame 1: pitch=0x0360, excit=0x0820, slots 0..3 */
    0x03, 0x60, 0x08, 0x20,  0x01, 0x40,  0x06, 0x40,  0x03, 0x08,  0x09, 0x10,
};

/* Short 4-note startup fanfare: (note, cycles) pairs */
const uint8_t fanfare_notes[8] = {
    SYNTH_NOTE_C5, 4,
    SYNTH_NOTE_E5, 4,
    SYNTH_NOTE_G5, 4,
    SYNTH_NOTE_C6, 6,
};

void main(void) {
    /* 1. Clear Synthesis RAM (0x00..0x0F) and DAC */
    synth_init(0);

    /* 2. Stream parameterized LPC-10 frames into Synthesis RAM + pitch/excitation */
    SYNTH_PLAY_ROM_LPC(lpc_phrase, 2, 4, 2, 0);

    /* 3. Play ROM musical fanfare, decaying bell chime, sweep, and LFSR snare burst */
    SYNTH_PLAY_MELODY_ROM(fanfare_notes, 4, 96, 0);
    synth_tone_decay(20, 100, 25, 2, 0);
    synth_sweep(24, 8, 8, 2, 80, 0);
    synth_noise(16, 2, 1, 0);
}
