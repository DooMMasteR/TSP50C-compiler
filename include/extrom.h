#ifndef _TSP50C_EXTROM_H_
#define _TSP50C_EXTROM_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

/*
 * External ROM (TSP60C18 / TSP60C81) helpers for TSP50C0x/1x.
 *
 * Assumed pin wiring (TI Manual Figure 6-7 & Appendix C):
 *   PB0 -> STR (active-low strobe)
 *   PB1 -> R/W (0 = write address nibble, 1 = read data)
 *   PA0..PA3 -> C0..C3 (4-bit address/data bus)
 *   PA4 -> A0 (addressing mode; held low in 16-bit direct mode)
 *   PA7 -> SRCK / SCLK
 */

/* Initialize TSP60C18/81 in 16-bit direct mode at byte address (addr_hi << 8) | addr_lo. */
static void extrom_init_mode(uint8_t mode_flags, uint8_t addr_hi, uint8_t addr_lo) {
    uint8_t pb_base = PB_DOR & 0xFC;

    /* 1. PA7 (SRCK) output=1; PB0 (STR)=1, PB1 (R/W)=1 outputs */
    PA_DDR = (PA_DDR & 0x7F) | 0x80;
    PA_DOR = (PA_DOR & 0x7F) | 0x80;
    PB_DOR = pb_base | 0x03;
    PB_DDR = (PB_DDR & 0xFC) | 0x03;

    /* 2. Enable external ROM mode and execute dummy write/read cycle */
    __set_mode(mode_flags | MODE_EXTROM);
    PB_DOR = pb_base | 0x01;  /* R/W=0, STR=1 */
    PB_DOR = pb_base | 0x00;  /* R/W=0, STR=0 */
    PB_DOR = pb_base | 0x01;  /* R/W=0, STR=1 */
    PB_DOR = pb_base | 0x03;  /* R/W=1, STR=1 */

    /* 3. Initialize TSP50C internal P/S counters */
    __rom_init_stream(0, 0);

    /* 4. Drive PA0..PA3 (C0..C3), PA4 (A0=0), and PA7 (SRCK=1) */
    PA_DDR = PA_DDR | 0x9F;

    uint8_t n0 = (addr_lo >> 1) & 0x0F;
    uint8_t n1 = ((addr_lo >> 5) & 0x07) + ((addr_hi & 0x01) << 3);
    uint8_t n2 = (addr_hi >> 1) & 0x0F;
    uint8_t n3 = (addr_hi >> 5) & 0x07;
    uint8_t pa_base = (PA_DOR & 0x60) | 0x80;

    PA_DOR = pa_base + n0;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + n1;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + n2;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + n3;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    /* 5. Put PA0..PA3 into hi-Z input state and set R/W=1, STR=1 */
    PA_DDR = PA_DDR & 0xF0;
    PB_DOR = pb_base | 0x03;

    /* 6. Burn 8 cycles and prime the 4-bit P/S buffer (Section 6.8.8) */
    __nop(); __nop(); __nop(); __nop();
    __nop(); __nop(); __nop(); __nop();
    __rom_get_bits(2);
    __rom_get_bits(2);

    /* 7. If byte address is odd, advance past the first byte of the 16-bit word */
    if ((addr_lo & 0x01) != 0) {
        __rom_get_bits(2);
        __rom_get_bits(2);
        __rom_get_bits(4);
    }
}

#define extrom_init(addr_hi, addr_lo) extrom_init_mode(0, (addr_hi), (addr_lo))

/* Initialize TSP60C18 in 8-bit indirect mode using 16-bit pointer table entry `table_index`. */
static void extrom_init_indirect8_mode(uint8_t mode_flags, uint8_t table_index) {
    uint8_t pb_base = PB_DOR & 0xFC;

    PA_DDR = (PA_DDR & 0x7F) | 0x80;
    PA_DOR = (PA_DOR & 0x7F) | 0x80;
    PB_DOR = pb_base | 0x03;
    PB_DDR = (PB_DDR & 0xFC) | 0x03;

    __set_mode(mode_flags | MODE_EXTROM);
    PB_DOR = pb_base | 0x01;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;
    PB_DOR = pb_base | 0x03;

    __rom_init_stream(0, 0);

    /* Drive PA0..PA3, PA4 (A0=1), and PA7 (SRCK=1) */
    PA_DDR = PA_DDR | 0x9F;
    uint8_t pa_base = (PA_DOR & 0x60) | 0x90;

    PA_DOR = pa_base + (table_index & 0x0F);
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + ((table_index >> 4) & 0x0F);
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DDR = PA_DDR & 0xF0;
    PB_DOR = pb_base | 0x03;

    /* Burn 16 cycles and prime with two GET 2 calls (Section 6.8.9) */
    for (uint8_t i = 0; i < 4; i++) {
        __nop();
    }
    __rom_get_bits(2);
    __rom_get_bits(2);
}

#define extrom_init_indirect8(idx) extrom_init_indirect8_mode(0, (idx))

/* Initialize TSP60C18/81 in 16-bit indirect mode using pointer at byte address (ptr_hi << 8) | ptr_lo. */
static void extrom_init_indirect16_mode(uint8_t mode_flags, uint8_t ptr_hi, uint8_t ptr_lo) {
    uint8_t pb_base = PB_DOR & 0xFC;

    PA_DDR = (PA_DDR & 0x7F) | 0x80;
    PA_DOR = (PA_DOR & 0x7F) | 0x80;
    PB_DOR = pb_base | 0x03;
    PB_DDR = (PB_DDR & 0xFC) | 0x03;

    __set_mode(mode_flags | MODE_EXTROM);
    PB_DOR = pb_base | 0x01;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;
    PB_DOR = pb_base | 0x03;

    __rom_init_stream(0, 0);

    PA_DDR = PA_DDR | 0x9F;

    uint8_t n0 = (ptr_lo >> 1) & 0x0F;
    uint8_t n1 = ((ptr_lo >> 5) & 0x07) + ((ptr_hi & 0x01) << 3);
    uint8_t n2 = (ptr_hi >> 1) & 0x0F;
    uint8_t n3 = (ptr_hi >> 5) & 0x07;
    uint8_t pa_base = (PA_DOR & 0x60) | 0x80;

    /* A0 = 0 on nibbles 0..2, A0 = 1 on nibble 3 (Table 6-9 / Table 6-10) */
    PA_DOR = pa_base + n0;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + n1;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = pa_base + n2;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DOR = (uint8_t)(pa_base + 0x10) + n3;
    PB_DOR = pb_base | 0x00;
    PB_DOR = pb_base | 0x01;

    PA_DDR = PA_DDR & 0xF0;
    PB_DOR = pb_base | 0x03;

    __nop(); __nop(); __nop(); __nop();
    __nop(); __nop(); __nop(); __nop();
    __rom_get_bits(2);
    __rom_get_bits(2);
}

#define extrom_init_indirect16(ptr_hi, ptr_lo) extrom_init_indirect16_mode(0, (ptr_hi), (ptr_lo))

/* Read 1 byte from external ROM via two legal 4-bit GET operations. */
static uint8_t extrom_get_byte(void) {
    uint8_t hi = __rom_get_bits(4);
    uint8_t lo = __rom_get_bits(4);
    return (uint8_t)((hi << 4) + (lo & 0x0F));
}

/* Disable external ROM mode while preserving other mode flags. */
static void extrom_disable(uint8_t mode_flags) {
    __set_mode(mode_flags & 0xEF);
}

#endif /* _TSP50C_EXTROM_H_ */
