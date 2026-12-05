#ifndef _TSP50C_AUDIO_H_
#define _TSP50C_AUDIO_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

#define AUDIO_FMT_PCM8   0
#define AUDIO_FMT_DPCM4  1
#define AUDIO_DPCM4_BIAS 128

/* Write an 8-bit signed PCM sample (-128..+127 in two's complement) to the DAC. */
static void audio_dac_write_pcm8(uint8_t sample) {
    uint8_t hi = (uint8_t)(sample >> 4);
    if ((sample & 0x80) != 0) {
        hi |= 0x30;
    }
    __set_synth14(hi, (uint8_t)(sample << 4));
}

/* Write silence (0) to the PCM DAC. */
static void audio_dac_silence(void) {
    __set_synth14(0x00, 0x00);
}

/* Enable PCM DAC mode (pass MODE_ENA1 in mode_flags for INT1_PCM interrupts). */
static void audio_pcm_start(uint8_t mode_flags) {
    __set_mode(mode_flags | MODE_PCM);
}

/* Silence the DAC and disable PCM mode while preserving other mode flags. */
static void audio_pcm_stop(uint8_t mode_flags) {
    __set_synth14(0x00, 0x00);
    __set_mode(mode_flags & 0xFB);
}

/*
 * Decode one 4-bit DPCM nibble against an excess-128 biased state [8..248].
 * Initialize pred_biased = AUDIO_DPCM4_BIAS (128).
 * Convert returned biased state to signed 8-bit PCM with (pred_biased ^ 0x80).
 */
static uint8_t audio_dpcm4_step(uint8_t pred_biased, uint8_t nibble) {
    uint8_t step;
    switch (nibble & 0x07) {
        case 0:  step = 1;  break;
        case 1:  step = 2;  break;
        case 2:  step = 4;  break;
        case 3:  step = 7;  break;
        case 4:  step = 12; break;
        case 5:  step = 20; break;
        case 6:  step = 32; break;
        default: step = 48; break;
    }
    if ((nibble & 0x08) != 0) {
        if (pred_biased <= (uint8_t)(8 + step)) {
            return 8;
        }
        return (uint8_t)(pred_biased - step);
    } else {
        if (pred_biased >= (uint8_t)(248 - step)) {
            return 248;
        }
        return (uint8_t)(pred_biased + step);
    }
}

/* Play an internal ROM 8-bit signed PCM sample starting at (addr_hi << 8) | addr_lo. */
static void audio_play_rom_pcm8(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t len_hi,
    uint8_t len_lo,
    uint8_t step_delay
) {
    uint8_t hi = addr_hi;
    uint8_t lo = addr_lo;
    uint8_t rem_hi = len_hi;
    uint8_t rem_lo = len_lo;

    __set_mode(MODE_PCM);
    while (rem_hi != 0 || rem_lo != 0) {
        uint8_t s = __rom_read(hi, lo);
        uint8_t shi = (uint8_t)(s >> 4);
        if ((s & 0x80) != 0) {
            shi |= 0x30;
        }
        __set_synth14(shi, (uint8_t)(s << 4));

        lo++;
        if (lo == 0) {
            hi++;
        }
        if (rem_lo == 0) {
            rem_hi--;
        }
        rem_lo--;

        for (uint8_t d = 0; d < step_delay; d++) {
            __nop();
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode(0);
}

/* Play an internal ROM 4-bit DPCM sample starting at (addr_hi << 8) | addr_lo. */
static void audio_play_rom_dpcm4(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t nsamples_hi,
    uint8_t nsamples_lo,
    uint8_t step_delay
) {
    uint8_t hi = addr_hi;
    uint8_t lo = addr_lo;
    uint8_t rem_hi = nsamples_hi;
    uint8_t rem_lo = nsamples_lo;
    uint8_t pred = AUDIO_DPCM4_BIAS;
    uint8_t cur_byte = 0;
    uint8_t half = 0;

    __set_mode(MODE_PCM);
    while (rem_hi != 0 || rem_lo != 0) {
        uint8_t nib;
        if (half == 0) {
            cur_byte = __rom_read(hi, lo);
            lo++;
            if (lo == 0) {
                hi++;
            }
            nib = (uint8_t)(cur_byte >> 4);
            half = 1;
        } else {
            nib = (uint8_t)(cur_byte & 0x0F);
            half = 0;
        }

        pred = audio_dpcm4_step(pred, nib);
        uint8_t s = (uint8_t)(pred + 128);
        uint8_t shi = (uint8_t)(s >> 4);
        if ((s & 0x80) != 0) {
            shi |= 0x30;
        }
        __set_synth14(shi, (uint8_t)(s << 4));

        if (rem_lo == 0) {
            rem_hi--;
        }
        rem_lo--;

        for (uint8_t d = 0; d < step_delay; d++) {
            __nop();
        }
    }
    __set_synth14(0x00, 0x00);
    __set_mode(0);
}

/* Play an external ROM (TSP60C18/81) 8-bit signed PCM sample at (addr_hi << 8) | addr_lo. */
static void audio_play_extrom_pcm8(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t len_hi,
    uint8_t len_lo,
    uint8_t step_delay
) {
    uint8_t rem_hi = len_hi;
    uint8_t rem_lo = len_lo;

    extrom_init_mode(MODE_PCM, addr_hi, addr_lo);
    while (rem_hi != 0 || rem_lo != 0) {
        uint8_t s = extrom_get_byte();
        uint8_t shi = (uint8_t)(s >> 4);
        if ((s & 0x80) != 0) {
            shi |= 0x30;
        }
        __set_synth14(shi, (uint8_t)(s << 4));

        if (rem_lo == 0) {
            rem_hi--;
        }
        rem_lo--;

        for (uint8_t d = 0; d < step_delay; d++) {
            __nop();
        }
    }
    __set_synth14(0x00, 0x00);
    extrom_disable(0);
}

/* Play an external ROM (TSP60C18/81) 4-bit DPCM sample at (addr_hi << 8) | addr_lo. */
static void audio_play_extrom_dpcm4(
    uint8_t addr_hi,
    uint8_t addr_lo,
    uint8_t nsamples_hi,
    uint8_t nsamples_lo,
    uint8_t step_delay
) {
    uint8_t rem_hi = nsamples_hi;
    uint8_t rem_lo = nsamples_lo;
    uint8_t pred = AUDIO_DPCM4_BIAS;

    extrom_init_mode(MODE_PCM, addr_hi, addr_lo);
    while (rem_hi != 0 || rem_lo != 0) {
        uint8_t nib = __rom_get_bits(4);
        pred = audio_dpcm4_step(pred, nib);
        uint8_t s = (uint8_t)(pred + 128);
        uint8_t shi = (uint8_t)(s >> 4);
        if ((s & 0x80) != 0) {
            shi |= 0x30;
        }
        __set_synth14(shi, (uint8_t)(s << 4));

        if (rem_lo == 0) {
            rem_hi--;
        }
        rem_lo--;

        for (uint8_t d = 0; d < step_delay; d++) {
            __nop();
        }
    }
    __set_synth14(0x00, 0x00);
    extrom_disable(0);
}

#define AUDIO_PLAY_ROM_PCM8(arr, len, delay) \
    audio_play_rom_pcm8( \
        __rom_addr_hi(arr), __rom_addr_lo(arr), \
        (uint8_t)(((len) >> 8) & 0xFF), (uint8_t)((len) & 0xFF), (delay) \
    )

#define AUDIO_PLAY_ROM_DPCM4(arr, nsamples, delay) \
    audio_play_rom_dpcm4( \
        __rom_addr_hi(arr), __rom_addr_lo(arr), \
        (uint8_t)(((nsamples) >> 8) & 0xFF), (uint8_t)((nsamples) & 0xFF), (delay) \
    )

#endif /* _TSP50C_AUDIO_H_ */
