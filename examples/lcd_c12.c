/* TSP50C12 LCD controller & I/O demo (compile with -t tsp50c12) */
#include <tsp50c.h>

const uint8_t MSG[6] = {0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D};

void main(void) {
    LCD_CONTRAST = 0x08;
    for (uint8_t i = 0; i < 6; i++) {
        LCD_RAM[i] = MSG[i];
    }
    PA_DDR = 0xFF;
    PA_DOR = 0xAA;
}
