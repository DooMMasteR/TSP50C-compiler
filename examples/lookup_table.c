/* ROM const lookup table + PCM DAC tone waveform write */
#include <tsp50c.h>

const uint8_t SINE_Q7[8] = {0x00, 0x2D, 0x40, 0x2D, 0x00, 0xD3, 0xC0, 0xD3};
volatile uint8_t last_sample = 0;

void main(void) {
    __set_mode(MODE_PCM);
    for (uint8_t idx = 0; idx < sizeof(SINE_Q7); idx++) {
        uint8_t s = SINE_Q7[idx];
        __set_synth14(0x00, s);
        last_sample = s;
    }
    __set_mode(0);
}
