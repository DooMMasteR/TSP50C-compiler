/* TSP50C12 192-segment LCD driver & HAL demo (compile with -t tsp50c12) */
#include <tsp50c.h>

void main(void) {
    /* Clear all 192 segments (24 bytes) and set LCD contrast to 10/15 */
    lcd_init(10);

    /* Display "0x5A" and decimal "192" as 7-segment digits at LCD_RAM[0..4] */
    lcd_print_hex(0, 0x5A);
    lcd_print_dec(2, 192, 3);

    /* Toggle individual segments across the 4-COM x 48-SEG matrix */
    lcd_set_com_seg(0, 40, true);
    lcd_set_com_seg(3, 47, true);
    lcd_set_seg(120, true);

    /* Configure Port A output and read/seed timer & RNG via HAL */
    hal_gpio_pa_config(0xFF, 0x00);
    hal_gpio_pa_write(0x3C);
    hal_gpio_pa_set(0x80);

    hal_timer_start(15, 100);
    hal_synth_write12(2, 0x03, 0x45);
    if (hal_rand_range(10) < 10) {
        lcd_set_seg(191, true);
    }
}
