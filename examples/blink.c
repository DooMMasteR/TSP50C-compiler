/* Simple Port A blink / toggle pattern for TSP50C11 */
#include <tsp50c.h>

static void delay_cycles(uint8_t outer) {
    while (outer > 0) {
        uint8_t inner = 20;
        while (inner > 0) {
            inner--;
        }
        outer--;
    }
}

void main(void) {
    PA_DDR = 0x0F;  /* PA0..PA3 outputs */
    PA_DOR = 0x00;

    for (uint8_t i = 0; i < 6; i++) {
        PA_DOR = (PA_DOR ^ 0x05) & 0x0F;
        delay_cycles(4);
    }
}
