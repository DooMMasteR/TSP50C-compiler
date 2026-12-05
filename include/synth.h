#ifndef _TSP50C_SYNTH_H_
#define _TSP50C_SYNTH_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

/*
 * TSP50Cxx Hardware Audio Synthesizer Library
 *
 * Exposes the on-chip TSP50C0x/1x synthesizer subsystems:
 *   1. 16 x 12-bit Synthesis RAM (0x00..0x0F) & LPC-10 Lattice Filter
 *      (pitch_reg, excitation_reg, K1..K10, gain/energy slots)
 *   2. 12-bit PCM DAC Waveform & SFX Generators (square, triangle, sawtooth,
 *      decaying chime/bell envelope, pitch sweep, musical notes, ROM melodies)
 *   3. Hardware 15-bit LFSR Noise / Percussion Generator (TRNDA)
 *
 * Designed for zero ROM/RAM overhead when unused (macros and static helpers
 * only; note lookup uses a switch table rather than a global ROM array) and
 * shallow CALL nesting (<= 1 internal call) to respect the 3-level HW stack.
 */

/* Synthesizer mode presets (MODE[2:1] = PCM:LPC) */
#define SYNTH_MODE_STANDBY    0x00
#define SYNTH_MODE_LPC        MODE_LPC
#define SYNTH_MODE_PCM        MODE_PCM
#define SYNTH_MODE_EXCIT      (MODE_PCM | MODE_LPC)

/* 16 x 12-bit Synthesis RAM slots (0x00..0x0F) & conventional LPC-10 mapping */
#define SYNTH_RAM_SLOTS       16
#define SYNTH_SLOT_PITCH      0x00
#define SYNTH_SLOT_ENERGY     0x01
#define SYNTH_SLOT_K1         0x02
#define SYNTH_SLOT_K2         0x03
#define SYNTH_SLOT_K3         0x04
#define SYNTH_SLOT_K4         0x05
#define SYNTH_SLOT_K5         0x06
#define SYNTH_SLOT_K6         0x07
#define SYNTH_SLOT_K7         0x08
#define SYNTH_SLOT_K8         0x09
#define SYNTH_SLOT_K9         0x0A
#define SYNTH_SLOT_K10        0x0B
#define SYNTH_SLOT_USER0      0x0C
#define SYNTH_SLOT_USER1      0x0D
#define SYNTH_SLOT_USER2      0x0E
#define SYNTH_SLOT_USER3      0x0F

/* TI Manual §6.10.1: 12-bit DAC linear operating range is +-480 (+-120 << 2) */
#define SYNTH_PCM_ZERO        0
#define SYNTH_PCM_MAX_LINEAR  120

/* Musical note IDs (2 chromatic octaves C4..C6, 0 = rest) */
#define SYNTH_NOTE_REST       0
#define SYNTH_NOTE_C4         1
#define SYNTH_NOTE_CS4        2
#define SYNTH_NOTE_D4         3
#define SYNTH_NOTE_DS4        4
#define SYNTH_NOTE_E4         5
#define SYNTH_NOTE_F4         6
#define SYNTH_NOTE_FS4        7
#define SYNTH_NOTE_G4         8
#define SYNTH_NOTE_GS4        9
#define SYNTH_NOTE_A4         10
#define SYNTH_NOTE_AS4        11
#define SYNTH_NOTE_B4         12
#define SYNTH_NOTE_C5         13
#define SYNTH_NOTE_CS5        14
#define SYNTH_NOTE_D5         15
#define SYNTH_NOTE_DS5        16
#define SYNTH_NOTE_E5         17
#define SYNTH_NOTE_F5         18
#define SYNTH_NOTE_FS5        19
#define SYNTH_NOTE_G5         20
#define SYNTH_NOTE_GS5        21
#define SYNTH_NOTE_A5         22
#define SYNTH_NOTE_AS5        23
#define SYNTH_NOTE_B5         24
#define SYNTH_NOTE_C6         25

/* --- Zero-call hardware control macros (0 CALL stack levels) --- */

/* Set synthesizer mode bits (SYNTH_MODE_*) while preserving other base_mode bits. */
#define synth_set_mode(base_mode, synth_bits) \
    __set_mode((uint8_t)(((base_mode) & 0xF9) | ((synth_bits) & 0x06)))

/* Enable PCM DAC synthesizer mode preserving base_mode. */
#define synth_pcm_enable(base_mode) \
    __set_mode((uint8_t)(((base_mode) & 0xF9) | SYNTH_MODE_PCM))

/* Enable LPC speech synthesizer mode preserving base_mode. */
#define synth_lpc_enable(base_mode) \
    __set_mode((uint8_t)(((base_mode) & 0xF9) | SYNTH_MODE_LPC))

/* Stop synthesizer output, zero the DAC, and restore standby mode. */
#define synth_stop(base_mode) \
    do { \
        __set_synth14(0x00, 0x00); \
        __set_mode((uint8_t)((base_mode) & 0xF9)); \
    } while (0)

/* Write one 12-bit word into Synthesis RAM slot (0x00..0x0F). */
#define synth_ram_write(slot, hi4, lo8) \
    __synth_write12((uint8_t)((slot) & 0x0F), (uint8_t)((hi4) & 0x0F), (lo8))

/* Read the lower 8 bits of Synthesis RAM slot (0x00..0x0F). */
#define synth_ram_read_lo8(slot) \
    (*((volatile uint8_t *)((uint8_t)((slot) & 0x0F))))

/* Write the 14-bit pitch register (PCM=0) while preserving base_mode. */
#define synth_set_pitch14(base_mode, hi6, lo8) \
    do { \
        __set_mode((uint8_t)(((base_mode) & 0xF9) | ((base_mode) & MODE_LPC))); \
        __set_synth14((uint8_t)((hi6) & 0x3F), (lo8)); \
    } while (0)

/* Write the 14-bit excitation register (PCM=1, LPC=1) preserving base_mode. */
#define synth_set_excitation14(base_mode, hi6, lo8) \
    do { \
        __set_mode((uint8_t)(((base_mode) & 0xF9) | SYNTH_MODE_EXCIT)); \
        __set_synth14((uint8_t)((hi6) & 0x3F), (lo8)); \
    } while (0)

/* Write raw 12-bit two's-complement DAC sample (assumes MODE_PCM is active). */
#define synth_dac_write12(hi4, lo8) \
    __set_synth14((uint8_t)((hi4) & 0x0F), (lo8))

/* Write silence (0) to the DAC. */
#define synth_dac_silence() \
    __set_synth14(0x00, 0x00)

/* --- Initialization & Synthesis RAM / LPC Helpers --- */

/* Clear all 16 x 12-bit Synthesis RAM slots (0x00..0x0F). */
static void synth_ram_clear(void) {
    for (uint8_t i = 0; i < SYNTH_RAM_SLOTS; i++) {
        __synth_write12(i, 0x00, 0x00);
    }
}

/* Initialize hardware synthesizer: clear Synthesis RAM, zero DAC, set base_mode. */
static void synth_init(uint8_t base_mode) {
    for (uint8_t i = 0; i < SYNTH_RAM_SLOTS; i++) {
        __synth_write12(i, 0x00, 0x00);
    }
    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Load `count` 12-bit synthesis parameters into Synthesis RAM from RAM buffers. */
static void synth_load_params(
    uint8_t start_slot,
    uint8_t count,
    uint8_t *hi4_buf,
    uint8_t *lo8_buf
) {
    uint8_t base = (uint8_t)(start_slot & 0x0F);
    for (uint8_t i = 0; i < count; i++) {
        uint8_t slot = (uint8_t)(base + i);
        if (slot >= SYNTH_RAM_SLOTS) {
            break;
        }
        __synth_write12(slot, (uint8_t)(hi4_buf[i] & 0x0F), lo8_buf[i]);
    }
}

/* Write a signed 8-bit PCM sample (-128..+127 in uint8_t two's complement) to the DAC. */
static void synth_dac_write_s8(uint8_t sample) {
    uint8_t hi = (uint8_t)(sample >> 4);
    if ((sample & 0x80) != 0) {
        hi |= 0x30;
    }
    __set_synth14(hi, (uint8_t)(sample << 4));
}

/*
 * Play LPC-10 frames stored in ROM at (addr_hi << 8) | addr_lo.
 * Frame layout: [pitch_hi, pitch_lo, excit_hi, excit_lo, c0_hi4, c0_lo8, ...].
 */
static void synth_play_rom_lpc(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t nframes,
    uint8_t coeffs_per_frame,
    uint8_t frame_delay,
    uint8_t base_mode
) {
    uint8_t hi = addr_hi;
    uint8_t lo = addr_lo;
    uint8_t ncoeffs = (coeffs_per_frame > SYNTH_RAM_SLOTS) ? SYNTH_RAM_SLOTS : coeffs_per_frame;
    uint8_t mode_clean = (uint8_t)(base_mode & 0xF9);

    for (uint8_t f = 0; f < nframes; f++) {
        uint8_t p_hi = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        uint8_t p_lo = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        uint8_t e_hi = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        uint8_t e_lo = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        for (uint8_t s = 0; s < ncoeffs; s++) {
            uint8_t c_hi = __rom_read(hi, lo);
            lo++;
            if (lo == 0) { hi++; }

            uint8_t c_lo = __rom_read(hi, lo);
            lo++;
            if (lo == 0) { hi++; }

            __synth_write12(s, (uint8_t)(c_hi & 0x0F), c_lo);
        }

        __set_mode((uint8_t)(mode_clean | SYNTH_MODE_EXCIT));
        __set_synth14((uint8_t)(e_hi & 0x3F), e_lo);

        __set_mode((uint8_t)(mode_clean | SYNTH_MODE_LPC));
        __set_synth14((uint8_t)(p_hi & 0x3F), p_lo);

        for (uint8_t d = 0; d < frame_delay; d++) {
            __nop();
        }
    }
    __set_mode(mode_clean);
}

#define SYNTH_PLAY_ROM_LPC(arr, nframes, coeffs_per_frame, frame_delay, base_mode) \
    synth_play_rom_lpc( \
        __rom_addr_hi(arr), __rom_addr_lo(arr), \
        (nframes), (coeffs_per_frame), (frame_delay), (base_mode) \
    )

/* --- 12-bit PCM DAC Waveform & SFX Synthesizers --- */

/* Play a square wave of `cycles` periods with half-period delay and amplitude `amp` (<= 127). */
static void synth_tone_square(
    uint8_t half_period,
    uint8_t cycles,
    uint8_t amp,
    uint8_t base_mode
) {
    uint8_t pos = (amp > 127) ? 127 : amp;
    uint8_t neg = (uint8_t)(0 - pos);
    uint8_t pos_hi = (uint8_t)(pos >> 4);
    uint8_t pos_lo = (uint8_t)(pos << 4);
    uint8_t neg_hi = (uint8_t)(neg >> 4);
    uint8_t neg_lo = (uint8_t)(neg << 4);
    if ((neg & 0x80) != 0) {
        neg_hi |= 0x30;
    }

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    for (uint8_t c = 0; c < cycles; c++) {
        __set_synth14(pos_hi, pos_lo);
        for (uint8_t d = 0; d < half_period; d++) {
            __nop();
        }
        __set_synth14(neg_hi, neg_lo);
        for (uint8_t d = 0; d < half_period; d++) {
            __nop();
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Play a symmetric triangle wave stepping between -peak and +peak (peak <= 120). */
static void synth_tone_tri(
    uint8_t step_size,
    uint8_t step_delay,
    uint8_t cycles,
    uint8_t peak,
    uint8_t base_mode
) {
    uint8_t p = (peak > SYNTH_PCM_MAX_LINEAR) ? SYNTH_PCM_MAX_LINEAR : peak;
    uint8_t step = (step_size == 0) ? 1 : step_size;
    if (p == 0) {
        return;
    }

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    for (uint8_t c = 0; c < cycles; c++) {
        uint8_t mag = 0;
        /* 0 -> +peak */
        while (mag < p) {
            uint8_t nxt = (uint8_t)(mag + step);
            mag = (nxt > p || nxt < mag) ? p : nxt;
            __set_synth14((uint8_t)(mag >> 4), (uint8_t)(mag << 4));
            for (uint8_t d = 0; d < step_delay; d++) { __nop(); }
        }
        /* +peak -> 0 */
        while (mag > 0) {
            mag = (mag <= step) ? 0 : (uint8_t)(mag - step);
            __set_synth14((uint8_t)(mag >> 4), (uint8_t)(mag << 4));
            for (uint8_t d = 0; d < step_delay; d++) { __nop(); }
        }
        /* 0 -> -peak */
        while (mag < p) {
            uint8_t nxt = (uint8_t)(mag + step);
            mag = (nxt > p || nxt < mag) ? p : nxt;
            uint8_t neg = (uint8_t)(0 - mag);
            uint8_t nhi = (uint8_t)(neg >> 4);
            if ((neg & 0x80) != 0) { nhi |= 0x30; }
            __set_synth14(nhi, (uint8_t)(neg << 4));
            for (uint8_t d = 0; d < step_delay; d++) { __nop(); }
        }
        /* -peak -> 0 */
        while (mag > 0) {
            mag = (mag <= step) ? 0 : (uint8_t)(mag - step);
            uint8_t neg = (uint8_t)(0 - mag);
            uint8_t nhi = (uint8_t)(neg >> 4);
            if ((neg & 0x80) != 0) { nhi |= 0x30; }
            __set_synth14(nhi, (uint8_t)(neg << 4));
            for (uint8_t d = 0; d < step_delay; d++) { __nop(); }
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Play a rising sawtooth wave ramping from -peak to +peak (peak <= 120). */
static void synth_tone_saw(
    uint8_t step_size,
    uint8_t step_delay,
    uint8_t cycles,
    uint8_t peak,
    uint8_t base_mode
) {
    uint8_t p = (peak > SYNTH_PCM_MAX_LINEAR) ? SYNTH_PCM_MAX_LINEAR : peak;
    uint8_t step = (step_size == 0) ? 1 : step_size;
    if (p == 0) {
        return;
    }
    uint8_t limit = (uint8_t)(p << 1);

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    for (uint8_t c = 0; c < cycles; c++) {
        uint8_t off = 0;
        for (;;) {
            uint8_t s = (off < p) ? (uint8_t)(0 - (uint8_t)(p - off)) : (uint8_t)(off - p);
            uint8_t shi = (uint8_t)(s >> 4);
            if ((s & 0x80) != 0) { shi |= 0x30; }
            __set_synth14(shi, (uint8_t)(s << 4));
            for (uint8_t d = 0; d < step_delay; d++) { __nop(); }

            if (off >= limit) {
                break;
            }
            uint8_t nxt = (uint8_t)(off + step);
            off = (nxt > limit || nxt < off) ? limit : nxt;
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Play a decaying square-wave chime/pluck from amplitude `amp` down by `decay_step`. */
static void synth_tone_decay(
    uint8_t half_period,
    uint8_t amp,
    uint8_t decay_step,
    uint8_t cycles_per_step,
    uint8_t base_mode
) {
    uint8_t a = (amp > 127) ? 127 : amp;
    uint8_t step = (decay_step == 0) ? 16 : decay_step;

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    while (a > 0) {
        uint8_t neg = (uint8_t)(0 - a);
        uint8_t phi = (uint8_t)(a >> 4);
        uint8_t plo = (uint8_t)(a << 4);
        uint8_t nhi = (uint8_t)(neg >> 4);
        uint8_t nlo = (uint8_t)(neg << 4);
        if ((neg & 0x80) != 0) {
            nhi |= 0x30;
        }
        for (uint8_t c = 0; c < cycles_per_step; c++) {
            __set_synth14(phi, plo);
            for (uint8_t d = 0; d < half_period; d++) { __nop(); }
            __set_synth14(nhi, nlo);
            for (uint8_t d = 0; d < half_period; d++) { __nop(); }
        }
        if (a <= step) {
            break;
        }
        a = (uint8_t)(a - step);
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/*
 * Generate white noise / percussion via the hardware 15-bit LFSR (__rand()).
 * `amp_shift` attenuates by 2^amp_shift (0 = +-128, 1 = +-64, 2 = +-32, ...).
 */
static void synth_noise(
    uint8_t samples,
    uint8_t step_delay,
    uint8_t amp_shift,
    uint8_t base_mode
) {
    uint8_t sh = (uint8_t)(amp_shift & 0x07);
    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    for (uint8_t i = 0; i < samples; i++) {
        int8_t s = (int8_t)(__rand() ^ 0x80);
        switch (sh) {
            case 0: break;
            case 1: s = (int8_t)(s >> 1); break;
            case 2: s = (int8_t)(s >> 2); break;
            case 3: s = (int8_t)(s >> 3); break;
            case 4: s = (int8_t)(s >> 4); break;
            case 5: s = (int8_t)(s >> 5); break;
            case 6: s = (int8_t)(s >> 6); break;
            default: s = (int8_t)(s >> 7); break;
        }
        uint8_t u = (uint8_t)s;
        uint8_t hi = (uint8_t)(u >> 4);
        if ((u & 0x80) != 0) {
            hi |= 0x30;
        }
        __set_synth14(hi, (uint8_t)(u << 4));
        for (uint8_t d = 0; d < step_delay; d++) { __nop(); }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Sweep square-wave half-period from `start_period` to `end_period` (ascending or descending). */
static void synth_sweep(
    uint8_t start_period,
    uint8_t end_period,
    uint8_t step_delta,
    uint8_t cycles_per_step,
    uint8_t amp,
    uint8_t base_mode
) {
    uint8_t pos = (amp > 127) ? 127 : amp;
    uint8_t neg = (uint8_t)(0 - pos);
    uint8_t pos_hi = (uint8_t)(pos >> 4);
    uint8_t pos_lo = (uint8_t)(pos << 4);
    uint8_t neg_hi = (uint8_t)(neg >> 4);
    uint8_t neg_lo = (uint8_t)(neg << 4);
    if ((neg & 0x80) != 0) {
        neg_hi |= 0x30;
    }
    uint8_t step = (step_delta == 0) ? 1 : step_delta;
    uint8_t p = start_period;
    uint8_t done = 0;

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    while (!done) {
        for (uint8_t c = 0; c < cycles_per_step; c++) {
            __set_synth14(pos_hi, pos_lo);
            for (uint8_t d = 0; d < p; d++) { __nop(); }
            __set_synth14(neg_hi, neg_lo);
            for (uint8_t d = 0; d < p; d++) { __nop(); }
        }
        if (p == end_period) {
            done = 1;
        } else if (start_period < end_period) {
            if ((uint8_t)(end_period - p) <= step) {
                p = end_period;
            } else {
                p = (uint8_t)(p + step);
            }
        } else {
            if ((uint8_t)(p - end_period) <= step) {
                p = end_period;
            } else {
                p = (uint8_t)(p - step);
            }
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/* Map SYNTH_NOTE_* (C4..C6) to a relative half-period delay loop count (0 for rest). */
static uint8_t synth_note_half_period(uint8_t note) {
    switch (note) {
        case SYNTH_NOTE_C4:  return 96;
        case SYNTH_NOTE_CS4: return 91;
        case SYNTH_NOTE_D4:  return 86;
        case SYNTH_NOTE_DS4: return 81;
        case SYNTH_NOTE_E4:  return 76;
        case SYNTH_NOTE_F4:  return 72;
        case SYNTH_NOTE_FS4: return 68;
        case SYNTH_NOTE_G4:  return 64;
        case SYNTH_NOTE_GS4: return 60;
        case SYNTH_NOTE_A4:  return 57;
        case SYNTH_NOTE_AS4: return 54;
        case SYNTH_NOTE_B4:  return 51;
        case SYNTH_NOTE_C5:  return 48;
        case SYNTH_NOTE_CS5: return 45;
        case SYNTH_NOTE_D5:  return 43;
        case SYNTH_NOTE_DS5: return 40;
        case SYNTH_NOTE_E5:  return 38;
        case SYNTH_NOTE_F5:  return 36;
        case SYNTH_NOTE_FS5: return 34;
        case SYNTH_NOTE_G5:  return 32;
        case SYNTH_NOTE_GS5: return 30;
        case SYNTH_NOTE_A5:  return 29;
        case SYNTH_NOTE_AS5: return 27;
        case SYNTH_NOTE_B5:  return 25;
        case SYNTH_NOTE_C6:  return 24;
        default:             return 0;
    }
}

/* Play a single musical note (`SYNTH_NOTE_*`) for `cycles` periods at amplitude `amp`. */
static void synth_play_note(
    uint8_t note,
    uint8_t cycles,
    uint8_t amp,
    uint8_t base_mode
) {
    uint8_t hp = synth_note_half_period(note);
    uint8_t pos = (amp > 127) ? 127 : amp;
    uint8_t neg = (uint8_t)(0 - pos);
    uint8_t pos_hi = (uint8_t)(pos >> 4);
    uint8_t pos_lo = (uint8_t)(pos << 4);
    uint8_t neg_hi = (uint8_t)(neg >> 4);
    uint8_t neg_lo = (uint8_t)(neg << 4);
    if ((neg & 0x80) != 0) {
        neg_hi |= 0x30;
    }

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    if (hp == 0) {
        __set_synth14(0x00, 0x00);
        for (uint8_t c = 0; c < cycles; c++) {
            for (uint8_t d = 0; d < 32; d++) { __nop(); }
        }
    } else {
        for (uint8_t c = 0; c < cycles; c++) {
            __set_synth14(pos_hi, pos_lo);
            for (uint8_t d = 0; d < hp; d++) { __nop(); }
            __set_synth14(neg_hi, neg_lo);
            for (uint8_t d = 0; d < hp; d++) { __nop(); }
        }
        __set_synth14(0x00, 0x00);
    }
    __set_mode((uint8_t)(base_mode & 0xF9));
}

/*
 * Play a sequence of `num_notes` (note, cycles) byte pairs stored in ROM at
 * (addr_hi << 8) | addr_lo.
 */
static void synth_play_melody_rom(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t num_notes,
    uint8_t amp,
    uint8_t base_mode
) {
    uint8_t hi = addr_hi;
    uint8_t lo = addr_lo;
    uint8_t pos = (amp > 127) ? 127 : amp;
    uint8_t neg = (uint8_t)(0 - pos);
    uint8_t pos_hi = (uint8_t)(pos >> 4);
    uint8_t pos_lo = (uint8_t)(pos << 4);
    uint8_t neg_hi = (uint8_t)(neg >> 4);
    uint8_t neg_lo = (uint8_t)(neg << 4);
    if ((neg & 0x80) != 0) {
        neg_hi |= 0x30;
    }

    __set_mode((uint8_t)((base_mode & 0xF9) | SYNTH_MODE_PCM));
    for (uint8_t n = 0; n < num_notes; n++) {
        uint8_t note = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        uint8_t cycles = __rom_read(hi, lo);
        lo++;
        if (lo == 0) { hi++; }

        uint8_t hp = synth_note_half_period(note);
        if (hp == 0) {
            __set_synth14(0x00, 0x00);
            for (uint8_t c = 0; c < cycles; c++) {
                for (uint8_t d = 0; d < 32; d++) { __nop(); }
            }
        } else {
            for (uint8_t c = 0; c < cycles; c++) {
                __set_synth14(pos_hi, pos_lo);
                for (uint8_t d = 0; d < hp; d++) { __nop(); }
                __set_synth14(neg_hi, neg_lo);
                for (uint8_t d = 0; d < hp; d++) { __nop(); }
            }
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode((uint8_t)(base_mode & 0xF9));
}

#define SYNTH_PLAY_MELODY_ROM(arr, num_notes, amp, base_mode) \
    synth_play_melody_rom( \
        __rom_addr_hi(arr), __rom_addr_lo(arr), \
        (num_notes), (amp), (base_mode) \
    )

#endif /* _TSP50C_SYNTH_H_ */
