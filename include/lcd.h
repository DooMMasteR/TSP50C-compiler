#ifndef _TSP50C_LCD_H_
#define _TSP50C_LCD_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

#ifdef __TSP50C12__

/*
 * TSP50C12 192-Segment LCD Controller Driver
 *
 * Hardware layout:
 *   LCD_RAM[0..23] (0x80..0x97): 24 bytes = 192 segment bits
 *     - Linear addressing: seg_id 0..191 -> byte (seg_id >> 3), bit (seg_id & 7)
 *     - 4-COM x 48-SEG matrix: (com 0..3, seg_pin 0..47) -> byte (seg_pin >> 1),
 *       even seg_pin in bits 0..3 (COM0..3), odd seg_pin in bits 4..7 (COM0..3)
 *   LCD_CONTRAST (0x98): 4-bit LCD contrast control (0x00..0x0F)
 */

#define LCD_RAM_SIZE      24
#define LCD_NUM_SEGMENTS  192
#define LCD_NUM_COMS      4
#define LCD_NUM_SEG_PINS  48

#define LCD_CONTRAST_MIN  0x00
#define LCD_CONTRAST_MAX  0x0F

/* Standard 7-segment bit masks (byte-per-digit wiring) */
#define LCD_SEG_A   0x01
#define LCD_SEG_B   0x02
#define LCD_SEG_C   0x04
#define LCD_SEG_D   0x08
#define LCD_SEG_E   0x10
#define LCD_SEG_F   0x20
#define LCD_SEG_G   0x40
#define LCD_SEG_DP  0x80

/* Set 4-bit LCD contrast level (0..15). */
static void lcd_set_contrast(uint8_t level) {
    LCD_CONTRAST = (uint8_t)(level & 0x0F);
}

/* Read current LCD contrast register value. */
static uint8_t lcd_get_contrast(void) {
    return LCD_CONTRAST;
}

/* Fill all 24 bytes (192 segments) of LCD_RAM with `pattern`. */
static void lcd_fill(uint8_t pattern) {
    for (uint8_t i = 0; i < LCD_RAM_SIZE; i++) {
        LCD_RAM[i] = pattern;
    }
}

/* Clear all 192 segments in LCD_RAM to 0. */
static void lcd_clear(void) {
    for (uint8_t i = 0; i < LCD_RAM_SIZE; i++) {
        LCD_RAM[i] = 0x00;
    }
}

/* Initialize the TSP50C12 LCD controller: clear display RAM and set contrast. */
static void lcd_init(uint8_t contrast) {
    for (uint8_t i = 0; i < LCD_RAM_SIZE; i++) {
        LCD_RAM[i] = 0x00;
    }
    LCD_CONTRAST = (uint8_t)(contrast & 0x0F);
}

/* Write a full 8-segment byte at index 0..23. */
static void lcd_write_byte(uint8_t byte_idx, uint8_t value) {
    if (byte_idx < LCD_RAM_SIZE) {
        LCD_RAM[byte_idx] = value;
    }
}

/* Read a full 8-segment byte at index 0..23 (0 if out of bounds). */
static uint8_t lcd_read_byte(uint8_t byte_idx) {
    if (byte_idx >= LCD_RAM_SIZE) {
        return 0;
    }
    return LCD_RAM[byte_idx];
}

/* Write the 4 COM bits (COM0..COM3) for segment pin `seg_pin` (0..47). */
static void lcd_write_nibble(uint8_t seg_pin, uint8_t com_mask4) {
    if (seg_pin >= LCD_NUM_SEG_PINS) {
        return;
    }
    uint8_t byte_idx = (uint8_t)(seg_pin >> 1);
    uint8_t cur = LCD_RAM[byte_idx];
    uint8_t nib = (uint8_t)(com_mask4 & 0x0F);
    if ((seg_pin & 0x01) == 0) {
        LCD_RAM[byte_idx] = (uint8_t)((cur & 0xF0) | nib);
    } else {
        LCD_RAM[byte_idx] = (uint8_t)((cur & 0x0F) | (uint8_t)(nib << 4));
    }
}

/* Read the 4 COM bits (COM0..COM3) for segment pin `seg_pin` (0..47). */
static uint8_t lcd_read_nibble(uint8_t seg_pin) {
    if (seg_pin >= LCD_NUM_SEG_PINS) {
        return 0;
    }
    uint8_t cur = LCD_RAM[(uint8_t)(seg_pin >> 1)];
    if ((seg_pin & 0x01) == 0) {
        return (uint8_t)(cur & 0x0F);
    }
    return (uint8_t)((cur >> 4) & 0x0F);
}

/* Set or clear a single segment by linear segment index `seg_id` (0..191). */
static void lcd_set_seg(uint8_t seg_id, bool on) {
    if (seg_id >= LCD_NUM_SEGMENTS) {
        return;
    }
    uint8_t byte_idx = (uint8_t)(seg_id >> 3);
    uint8_t mask = (uint8_t)(1 << (seg_id & 0x07));
    uint8_t cur = LCD_RAM[byte_idx];
    if (on) {
        LCD_RAM[byte_idx] = (uint8_t)(cur | mask);
    } else {
        LCD_RAM[byte_idx] = (uint8_t)(cur & (uint8_t)(~mask));
    }
}

/* Read a single segment state (0 or 1) by linear segment index `seg_id` (0..191). */
static uint8_t lcd_get_seg(uint8_t seg_id) {
    if (seg_id >= LCD_NUM_SEGMENTS) {
        return 0;
    }
    uint8_t cur = LCD_RAM[(uint8_t)(seg_id >> 3)];
    uint8_t mask = (uint8_t)(1 << (seg_id & 0x07));
    return (cur & mask) != 0 ? 1 : 0;
}

/* Toggle a single segment by linear segment index `seg_id` (0..191). */
static void lcd_toggle_seg(uint8_t seg_id) {
    if (seg_id >= LCD_NUM_SEGMENTS) {
        return;
    }
    uint8_t byte_idx = (uint8_t)(seg_id >> 3);
    uint8_t mask = (uint8_t)(1 << (seg_id & 0x07));
    uint8_t cur = LCD_RAM[byte_idx];
    LCD_RAM[byte_idx] = (uint8_t)(cur ^ mask);
}

/* Set or clear a segment at (`com` 0..3, `seg_pin` 0..47) in 4-COM x 48-SEG mode. */
static void lcd_set_com_seg(uint8_t com, uint8_t seg_pin, bool on) {
    if (com >= LCD_NUM_COMS || seg_pin >= LCD_NUM_SEG_PINS) {
        return;
    }
    uint8_t byte_idx = (uint8_t)(seg_pin >> 1);
    uint8_t bit = (uint8_t)(((seg_pin & 0x01) << 2) | (com & 0x03));
    uint8_t mask = (uint8_t)(1 << bit);
    uint8_t cur = LCD_RAM[byte_idx];
    if (on) {
        LCD_RAM[byte_idx] = (uint8_t)(cur | mask);
    } else {
        LCD_RAM[byte_idx] = (uint8_t)(cur & (uint8_t)(~mask));
    }
}

/* Read a segment state (0 or 1) at (`com` 0..3, `seg_pin` 0..47). */
static uint8_t lcd_get_com_seg(uint8_t com, uint8_t seg_pin) {
    if (com >= LCD_NUM_COMS || seg_pin >= LCD_NUM_SEG_PINS) {
        return 0;
    }
    uint8_t byte_idx = (uint8_t)(seg_pin >> 1);
    uint8_t bit = (uint8_t)(((seg_pin & 0x01) << 2) | (com & 0x03));
    uint8_t mask = (uint8_t)(1 << bit);
    return (LCD_RAM[byte_idx] & mask) != 0 ? 1 : 0;
}

/* Encode hexadecimal digit (0..15) into standard 7-segment bitmask (a=0x01..g=0x40). */
static uint8_t lcd_7seg_digit(uint8_t val) {
    switch (val & 0x0F) {
        case 0x0: return 0x3F; /* 0 */
        case 0x1: return 0x06; /* 1 */
        case 0x2: return 0x5B; /* 2 */
        case 0x3: return 0x4F; /* 3 */
        case 0x4: return 0x66; /* 4 */
        case 0x5: return 0x6D; /* 5 */
        case 0x6: return 0x7D; /* 6 */
        case 0x7: return 0x07; /* 7 */
        case 0x8: return 0x7F; /* 8 */
        case 0x9: return 0x6F; /* 9 */
        case 0xA: return 0x77; /* A */
        case 0xB: return 0x7C; /* b */
        case 0xC: return 0x39; /* C */
        case 0xD: return 0x5E; /* d */
        case 0xE: return 0x79; /* E */
        default:  return 0x71; /* F */
    }
}

/* Encode common ASCII characters into standard 7-segment bitmask. */
static uint8_t lcd_7seg_char(uint8_t ch) {
    if (ch >= '0' && ch <= '9') {
        return lcd_7seg_digit((uint8_t)(ch - '0'));
    }
    if (ch >= 'A' && ch <= 'F') {
        return lcd_7seg_digit((uint8_t)(ch - 'A' + 10));
    }
    if (ch >= 'a' && ch <= 'f') {
        return lcd_7seg_digit((uint8_t)(ch - 'a' + 10));
    }
    switch (ch) {
        case '-': return 0x40;
        case '_': return 0x08;
        case 'H': return 0x76;
        case 'L': return 0x38;
        case 'P': return 0x73;
        case 'U': return 0x3E;
        case 'r': return 0x50;
        case 'o': return 0x5C;
        case 'n': return 0x54;
        default:  return 0x00;
    }
}

/* Write a single 7-segment hex digit (`0..15`) at `pos` (0..23) with optional decimal point. */
static void lcd_write_7seg(uint8_t pos, uint8_t val, bool dp) {
    if (pos >= LCD_RAM_SIZE) {
        return;
    }
    uint8_t seg = lcd_7seg_digit(val);
    if (dp) {
        seg = (uint8_t)(seg | LCD_SEG_DP);
    }
    LCD_RAM[pos] = seg;
}

/* Render an 8-bit value as two 7-segment hex digits at `pos` and `pos + 1`. */
static void lcd_print_hex(uint8_t pos, uint8_t val) {
    if (pos < LCD_RAM_SIZE) {
        LCD_RAM[pos] = lcd_7seg_digit((uint8_t)(val >> 4));
    }
    if ((uint8_t)(pos + 1) < LCD_RAM_SIZE) {
        LCD_RAM[(uint8_t)(pos + 1)] = lcd_7seg_digit((uint8_t)(val & 0x0F));
    }
}

/* Render an unsigned 8-bit integer in decimal across `digits` slots (1..3) starting at `pos`. */
static void lcd_print_dec(uint8_t pos, uint8_t val, uint8_t digits) {
    if (digits == 0 || digits > 3) {
        return;
    }
    uint8_t v = val;
    uint8_t i = digits;
    while (i > 0) {
        i--;
        uint8_t target = (uint8_t)(pos + i);
        if (target < LCD_RAM_SIZE) {
            LCD_RAM[target] = lcd_7seg_digit((uint8_t)(v % 10));
        }
        v = (uint8_t)(v / 10);
    }
}

#endif /* __TSP50C12__ */

#endif /* _TSP50C_LCD_H_ */
