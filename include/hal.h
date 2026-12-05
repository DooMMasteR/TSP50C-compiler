#ifndef _TSP50C_HAL_H_
#define _TSP50C_HAL_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

/*
 * Lightweight Hardware Abstraction Layer (HAL) for TSP50C0x/1x peripherals:
 *   - GPIO Ports A (8-bit) and B (2-bit, or 4-bit on TSP50C19)
 *   - Programmable 8-bit Timer & Prescaler
 *   - Hardware 15-bit LFSR Pseudo-Random Generator (TRNDA)
 *   - Speech Synthesizer 16x12-bit RAM, Pitch, Excitation, and 12-bit PCM DAC
 *   - Mode / Interrupt Enable / Power Control & Internal ROM read
 *
 * Thin register/intrinsic wrappers are macros so they consume 0 hardware CALL
 * stack levels and are safe inside Level-1 / Level-2 interrupt handlers.
 */

#ifdef __TSP50C19__
#define HAL_PB_MASK 0x0F
#else
#define HAL_PB_MASK 0x03
#endif

/* --- GPIO: Port A (8-bit) --- */

#define hal_gpio_pa_config(ddr_mask, per_mask) \
    do { \
        PA_DDR = (uint8_t)(ddr_mask); \
        PA_PER = (uint8_t)(per_mask); \
    } while (0)

#define hal_gpio_pa_write(val)      do { PA_DOR = (uint8_t)(val); } while (0)
#define hal_gpio_pa_read()          PA_DIR
#define hal_gpio_pa_set(mask)       do { PA_DOR = (uint8_t)(PA_DOR | (uint8_t)(mask)); } while (0)
#define hal_gpio_pa_clear(mask)     do { PA_DOR = (uint8_t)(PA_DOR & (uint8_t)(~(uint8_t)(mask))); } while (0)
#define hal_gpio_pa_toggle(mask)    do { PA_DOR = (uint8_t)(PA_DOR ^ (uint8_t)(mask)); } while (0)

static void hal_gpio_pa_pin_mode(uint8_t pin, bool is_output, bool pullup_en) {
    uint8_t mask = (uint8_t)(1 << (pin & 0x07));
    if (is_output) {
        PA_DDR = (uint8_t)(PA_DDR | mask);
    } else {
        PA_DDR = (uint8_t)(PA_DDR & (uint8_t)(~mask));
    }
    if (pullup_en) {
        PA_PER = (uint8_t)(PA_PER | mask);
    } else {
        PA_PER = (uint8_t)(PA_PER & (uint8_t)(~mask));
    }
}

static void hal_gpio_pa_pin_write(uint8_t pin, bool high) {
    uint8_t mask = (uint8_t)(1 << (pin & 0x07));
    if (high) {
        PA_DOR = (uint8_t)(PA_DOR | mask);
    } else {
        PA_DOR = (uint8_t)(PA_DOR & (uint8_t)(~mask));
    }
}

static uint8_t hal_gpio_pa_pin_read(uint8_t pin) {
    uint8_t mask = (uint8_t)(1 << (pin & 0x07));
    return (PA_DIR & mask) != 0 ? 1 : 0;
}

/* --- GPIO: Port B (PB0..PB1 on TSP50C0x/1x, PB0..PB3 on TSP50C19) --- */

#define hal_gpio_pb_config(ddr_mask, per_mask) \
    do { \
        PB_DDR = (uint8_t)((ddr_mask) & HAL_PB_MASK); \
        PB_PER = (uint8_t)((per_mask) & HAL_PB_MASK); \
    } while (0)

#define hal_gpio_pb_write(val)      do { PB_DOR = (uint8_t)((val) & HAL_PB_MASK); } while (0)
#define hal_gpio_pb_read()          ((uint8_t)(PB_DIR & HAL_PB_MASK))
#define hal_gpio_pb_set(mask)       do { PB_DOR = (uint8_t)(PB_DOR | (uint8_t)((mask) & HAL_PB_MASK)); } while (0)
#define hal_gpio_pb_clear(mask)     do { PB_DOR = (uint8_t)(PB_DOR & (uint8_t)(~((mask) & HAL_PB_MASK))); } while (0)
#define hal_gpio_pb_toggle(mask)    do { PB_DOR = (uint8_t)(PB_DOR ^ (uint8_t)((mask) & HAL_PB_MASK)); } while (0)

static void hal_gpio_pb_pin_mode(uint8_t pin, bool is_output, bool pullup_en) {
    uint8_t mask = (uint8_t)((1 << (pin & 0x03)) & HAL_PB_MASK);
    if (is_output) {
        PB_DDR = (uint8_t)(PB_DDR | mask);
    } else {
        PB_DDR = (uint8_t)(PB_DDR & (uint8_t)(~mask));
    }
    if (pullup_en) {
        PB_PER = (uint8_t)(PB_PER | mask);
    } else {
        PB_PER = (uint8_t)(PB_PER & (uint8_t)(~mask));
    }
}

static void hal_gpio_pb_pin_write(uint8_t pin, bool high) {
    uint8_t mask = (uint8_t)((1 << (pin & 0x03)) & HAL_PB_MASK);
    if (high) {
        PB_DOR = (uint8_t)(PB_DOR | mask);
    } else {
        PB_DOR = (uint8_t)(PB_DOR & (uint8_t)(~mask));
    }
}

static uint8_t hal_gpio_pb_pin_read(uint8_t pin) {
    uint8_t mask = (uint8_t)((1 << (pin & 0x03)) & HAL_PB_MASK);
    return (PB_DIR & mask) != 0 ? 1 : 0;
}

/* --- Mode Register, Interrupts & Power --- */

#define hal_mode_set(mode_flags)               __set_mode((mode_flags))
#define hal_irq_enable(base_mode, irq_mask)    __set_mode((uint8_t)((base_mode) | (irq_mask)))
#define hal_irq_disable(base_mode, irq_mask)   __set_mode((uint8_t)((base_mode) & (uint8_t)(~(irq_mask))))
#define hal_halt()                             __setoff()

static void hal_delay_nops(uint8_t count) {
    for (uint8_t i = 0; i < count; i++) {
        __nop();
    }
}

/* --- Timer & Prescaler --- */

#define hal_timer_start(prescale, reload) \
    do { \
        __set_prescale((prescale)); \
        __set_timer((reload)); \
    } while (0)

#define hal_timer_set(value)          __set_timer((value))
#define hal_timer_set_prescale(p)     __set_prescale((p))
#define hal_timer_get()               __get_timer()

/* Wait until the down-counter wraps from 0x00 to 0xFF (polled mode). */
static void hal_timer_wait_underflow(void) {
    uint8_t prev = __get_timer();
    for (;;) {
        uint8_t cur = __get_timer();
        if (cur > prev) {
            break;
        }
        prev = cur;
    }
}

/* --- Hardware LFSR Pseudo-Random Generator --- */

#define hal_rand() __rand()

static uint8_t hal_rand_range(uint8_t max_exclusive) {
    if (max_exclusive == 0) {
        return 0;
    }
    return (uint8_t)(__rand() % max_exclusive);
}

/* --- Speech Synthesizer / LPC / Pitch / 12-bit DAC --- */

/* Write a 12-bit parameter into Synthesis RAM slot `reg_idx` (0x00..0x0F). */
#define hal_synth_write12(reg_idx, hi4, lo8) \
    __synth_write12((uint8_t)((reg_idx) & 0x0F), (uint8_t)((hi4) & 0x0F), (lo8))

/* Write the 14-bit synthesizer pitch register (clears MODE_PCM while preserving base_mode). */
#define hal_synth_set_pitch(base_mode, hi6, lo8) \
    do { \
        __set_mode((uint8_t)((base_mode) & (uint8_t)(~MODE_PCM))); \
        __set_synth14((uint8_t)((hi6) & 0x3F), (lo8)); \
    } while (0)

/* Write the 14-bit excitation register (selects MODE_PCM | MODE_LPC). */
#define hal_synth_set_excitation(base_mode, hi6, lo8) \
    do { \
        __set_mode((uint8_t)((base_mode) | MODE_PCM | MODE_LPC)); \
        __set_synth14((uint8_t)((hi6) & 0x3F), (lo8)); \
    } while (0)

/* Write a raw 12-bit value directly to the PCM DAC (selects MODE_PCM without MODE_LPC). */
#define hal_synth_set_dac12(base_mode, hi4, lo8) \
    do { \
        __set_mode((uint8_t)(((base_mode) & (uint8_t)(~MODE_LPC)) | MODE_PCM)); \
        __set_synth14((uint8_t)((hi4) & 0x0F), (lo8)); \
    } while (0)

#define hal_lpc_enable(base_mode)  __set_mode((uint8_t)(((base_mode) & (uint8_t)(~MODE_PCM)) | MODE_LPC))
#define hal_lpc_disable(base_mode) __set_mode((uint8_t)((base_mode) & (uint8_t)(~(MODE_PCM | MODE_LPC))))

/* --- Internal ROM Byte Access --- */

#define hal_rom_read(addr_hi, addr_lo) __rom_read((addr_hi), (addr_lo))

#ifdef __TSP50C19__
/* Select upper 8 KB ROM bank (0..2) via PB2/PB3 on TSP50C19. */
#define hal_c19_set_rom_bank(bank) \
    do { \
        PB_DDR = (uint8_t)(PB_DDR | 0x0C); \
        PB_DOR = (uint8_t)((PB_DOR & 0x03) | (uint8_t)(((bank) & 0x03) << 2)); \
    } while (0)
#endif

#endif /* _TSP50C_HAL_H_ */
