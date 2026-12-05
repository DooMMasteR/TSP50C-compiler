/* Minimal "Hello, World!" example for TSP50C0x/1x */
#include <tsp50c.h>

const uint8_t HELLO[] = "Hello, World!";
volatile uint8_t chars_sent = 0;

void main(void) {
    PA_DDR = 0xFF;  /* Configure Port A (PA0..PA7) as output */

    for (uint8_t i = 0; HELLO[i] != 0; i++) {
        PA_DOR = HELLO[i];  /* Emit each ASCII character onto Port A */
        chars_sent++;
    }
}
