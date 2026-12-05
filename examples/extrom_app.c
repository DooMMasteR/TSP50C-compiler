#include <tsp50c.h>

static const uint8_t CHIME_PCM8[] = {
    0x00, 0x38, 0x58, 0x38, 0x00, 0xC8, 0xA8, 0xC8, 0x00
};

static uint8_t scale_add(uint8_t base, uint8_t step) {
    return (uint8_t)(base + step * 3);
}

void main(void) {
    uint8_t acc = 0;
    for (uint8_t i = 0; i < 4; i++) {
        acc = scale_add(acc, i);
    }

    /* Drive user LED on free pin PA5 (does not conflict with TSP60C18/81 bus) */
    PA_DDR = (PA_DDR & 0x9F) | 0x20;
    PA_DOR = (PA_DOR & 0x9F) | (acc != 0 ? 0x20 : 0x00);

    /* Play PCM8 sample directly from the external ROM */
    AUDIO_PLAY_ROM_PCM8(CHIME_PCM8, sizeof(CHIME_PCM8), 1);
}
