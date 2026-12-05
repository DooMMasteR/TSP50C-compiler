/* Level-2 timer interrupt + Level-1 PB1 edge interrupt example */
#include <tsp50c.h>

volatile uint8_t ticks = 0;
volatile uint8_t button_count = 0;

__interrupt(INT2_TIMER) void on_timer(void) {
    ticks++;
    __set_timer(40);
    PA_DOR = ticks & 0x0F;
}

__interrupt(INT1_PB1) void on_pb1_falling(void) {
    button_count++;
}

void main(void) {
    PA_DDR = 0x0F;
    PA_DOR = 0x00;
    PB_DDR = 0x00;

    __set_prescale(4);
    __set_timer(40);
    __set_mode(MODE_ENA1 | MODE_ENA2);

    while (ticks < 5) {
        __nop();
    }
}
