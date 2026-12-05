"""Tests for TSP50C12 192-segment LCD driver (<lcd.h>) and peripheral HAL (<hal.h>)."""

from pathlib import Path
import unittest

from tsp50cc.cli import compile_c
from tsp50cc.extrom_compiler import build_bootloader_rom, compile_c_to_extrom
from tsp50cc.simulator import Simulator


ROOT = Path(__file__).resolve().parents[1]


class TestLcdAndHal(unittest.TestCase):
    def test_zero_overhead_when_unused_on_c11_and_c12(self) -> None:
        hello_src = (ROOT / "examples" / "hello_world.c").read_text(encoding="utf-8")
        out11 = compile_c(hello_src, target_name="tsp50c11", do_assemble=True)
        assert out11.assembly is not None
        self.assertEqual(out11.assembly.byte_count, 99)
        self.assertEqual(out11.ram.total_bytes_used, 8)

        minimal_c12 = "#include <tsp50c.h>\nuint8_t x;\nvoid main(void) { x = 42; }\n"
        out12_min = compile_c(minimal_c12, target_name="tsp50c12", do_assemble=True)
        assert out12_min.assembly is not None
        self.assertLess(out12_min.assembly.byte_count, 80)

    def test_c12_192_segment_lcd_driver_linear_matrix_and_7seg(self) -> None:
        src = r"""
        #include <tsp50c.h>
        volatile uint8_t s0, s7, s191, cs0, cs1, nib46, nib47, c_rd, ch_h, ch_d;

        void main(void) {
            lcd_fill(0xAA);
            lcd_init(0x1B); /* clears LCD_RAM[0..23], masks contrast -> 0x0B */
            c_rd = lcd_get_contrast();

            /* Test 7-segment hex + dec + single digit with decimal point */
            lcd_print_hex(0, 0x5F);         /* [0]='5'(0x6D), [1]='F'(0x71) */
            lcd_print_dec(2, 192, 3);       /* [2]='1'(0x06), [3]='9'(0x6F), [4]='2'(0x5B) */
            lcd_write_7seg(5, 0x0A, true);  /* [5]='A.'(0x77 | 0x80 = 0xF7) */
            ch_h = lcd_7seg_char('H');      /* 0x76 */
            ch_d = lcd_7seg_char('3');      /* 0x4F */

            /* Linear 192-segment access across boundaries and bounds check */
            lcd_set_seg(48, true);          /* byte 6 bit 0 -> 0x01 */
            lcd_set_seg(55, true);          /* byte 6 bit 7 -> 0x81 */
            lcd_toggle_seg(55);             /* back off -> 0x01 */
            lcd_set_seg(191, true);         /* byte 23 bit 7 -> 0x80 */
            lcd_set_seg(192, true);         /* out of bounds, must be ignored */

            s0 = lcd_get_seg(48);
            s7 = lcd_get_seg(55);
            s191 = lcd_get_seg(191);

            /* 4-COM x 48-SEG matrix & nibbles */
            lcd_set_com_seg(0, 40, true);   /* byte 20 low nibble bit 0 */
            lcd_set_com_seg(3, 40, true);   /* byte 20 low nibble bit 3 -> 0x09 */
            lcd_set_com_seg(2, 41, true);   /* byte 20 high nibble bit 2 -> 0x49 */
            cs0 = lcd_get_com_seg(0, 40);
            cs1 = lcd_get_com_seg(2, 41);

            lcd_write_nibble(46, 0x0A);     /* byte 23 low nibble = 0x0A (preserves 0x80 at bit 7!) */
            nib46 = lcd_read_nibble(46);
            nib47 = lcd_read_nibble(47);    /* should still contain seg 191 (bit 3 of high nibble = 0x08) */
        }
        """
        out = compile_c(src, target_name="tsp50c12", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=300_000)
        self.assertTrue(st.halted)

        sym = out.assembly.symbols
        self.assertEqual(sim.ram[0x98], 0x0B)
        self.assertEqual(sim.ram[sym["C_RD"]], 0x0B)
        self.assertEqual(list(sim.ram[0x80:0x86]), [0x6D, 0x71, 0x06, 0x6F, 0x5B, 0xF7])
        self.assertEqual(sim.ram[sym["CH_H"]], 0x76)
        self.assertEqual(sim.ram[sym["CH_D"]], 0x4F)
        self.assertEqual(sim.ram[0x86], 0x01)
        self.assertEqual(sim.ram[0x80 + 20], 0x49)
        self.assertEqual(sim.ram[0x80 + 23], 0x8A)
        self.assertEqual(sim.ram[sym["S0"]], 1)
        self.assertEqual(sim.ram[sym["S7"]], 0)
        self.assertEqual(sim.ram[sym["S191"]], 1)
        self.assertEqual(sim.ram[sym["CS0"]], 1)
        self.assertEqual(sim.ram[sym["CS1"]], 1)
        self.assertEqual(sim.ram[sym["NIB46"]], 0x0A)
        self.assertEqual(sim.ram[sym["NIB47"]], 0x08)

    def test_hal_gpio_timer_rng_and_synth_on_tsp50c12(self) -> None:
        src = r"""
        #include <tsp50c.h>
        volatile uint8_t ticks = 0;
        volatile uint8_t pa_rd, pb_rd, pin3, pb0, tm_after, rnd_v, rnd_mod;

        __interrupt(INT2_TIMER) void isr_timer(void) {
            ticks++;
            hal_timer_set(40);
        }

        void main(void) {
            /* Port A: low nibble output, high nibble input with pullup */
            hal_gpio_pa_config(0x0F, 0xF0);
            hal_gpio_pa_write(0x05);
            hal_gpio_pa_set(0x02);      /* 0x07 */
            hal_gpio_pa_clear(0x01);    /* 0x06 */
            hal_gpio_pa_toggle(0x0C);   /* 0x0A */
            hal_gpio_pa_pin_mode(7, true, false);
            hal_gpio_pa_pin_write(7, true);
            pa_rd = hal_gpio_pa_read();
            pin3 = hal_gpio_pa_pin_read(3);

            /* Port B: PB0 output=1, PB1 input */
            hal_gpio_pb_config(0x01, 0x02);
            hal_gpio_pb_pin_write(0, true);
            pb_rd = hal_gpio_pb_read();
            pb0 = hal_gpio_pb_pin_read(0);

            /* Polled timer underflow first, then INT2_TIMER interrupt ticks */
            hal_timer_start(1, 20);
            hal_timer_wait_underflow();
            tm_after = hal_timer_get();

            hal_timer_start(1, 25);
            hal_irq_enable(0, MODE_ENA2);
            while (ticks < 2) {
                __nop();
            }
            hal_irq_disable(MODE_ENA2, MODE_ENA2);

            /* Hardware LFSR RNG */
            hal_delay_nops(10);
            rnd_v = hal_rand();
            rnd_mod = hal_rand_range(7);

            /* Synth RAM, pitch, excitation, and DAC */
            hal_synth_write12(4, 0x0C, 0x34);
            hal_synth_set_pitch(0, 0x15, 0x22);
            hal_synth_set_excitation(0, 0x2A, 0x11);
            hal_synth_set_dac12(0, 0x07, 0x89);
        }
        """
        out = compile_c(src, target_name="tsp50c12", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        sim.set_port_a_in(0x50)
        sim.set_port_b_in(0x02)
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)

        sym = out.assembly.symbols
        self.assertEqual(st.pa_ddr, 0x8F)
        self.assertEqual(st.pa_per, 0x70)
        self.assertEqual(st.pa_dor, 0x8A)
        self.assertEqual(sim.ram[sym["PA_RD"]], 0xDA)  # PA0..3=0xA, PA4..6 from in=0x50, PA7=out 1 -> 0xDA
        self.assertEqual(sim.ram[sym["PIN3"]], 1)
        self.assertEqual(sim.ram[sym["PB_RD"]], 0x03)
        self.assertEqual(sim.ram[sym["PB0"]], 1)
        self.assertGreater(sim.ram[sym["TM_AFTER"]], 200)
        self.assertGreaterEqual(sim.ram[sym["TICKS"]], 2)
        self.assertLess(sim.ram[sym["RND_MOD"]], 7)
        self.assertEqual(sim.ram[0x04], 0xC34)
        self.assertEqual(st.pitch_reg, (0x15 << 8) | 0x22)
        self.assertEqual(st.excitation_reg, (0x2A << 8) | 0x11)
        self.assertEqual(st.dac_reg, (0x07 << 8) | 0x89)

    def test_c12_lcd_hal_example_and_extrom_app_compatibility(self) -> None:
        # 1. Native firmware run of examples/c12_lcd_hal.c
        ex_src = (ROOT / "examples" / "c12_lcd_hal.c").read_text(encoding="utf-8")
        out = compile_c(ex_src, target_name="tsp50c12", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)
        self.assertEqual(sim.ram[0x98], 10)
        self.assertEqual(list(sim.ram[0x80:0x85]), [0x6D, 0x77, 0x06, 0x6F, 0x5B])
        self.assertEqual(sim.ram[0x80 + 20] & 0x01, 0x01)  # com 0, seg 40
        self.assertEqual(sim.ram[0x80 + 23] & 0x80, 0x80)  # seg 191
        self.assertEqual(st.pa_dor, 0xBC)
        self.assertEqual(sim.ram[0x02], 0x345)

        # 2. Same <lcd.h> + <hal.h> functions running via external ROM bytecode VM (--extrom-app)
        #    PA5/PA6 are preserved across extrom_init_mode bus cycles (PA0..4, PA7 are the ExtROM bus)
        ext_src = r"""
        #include <tsp50c.h>
        void main(void) {
            lcd_init(7);
            lcd_print_hex(0, 0x42);
            lcd_set_com_seg(1, 10, true);
            hal_gpio_pa_pin_mode(5, true, false);
            hal_gpio_pa_pin_mode(6, true, false);
            hal_gpio_pa_pin_write(5, true);
            hal_gpio_pa_pin_write(6, true);
            hal_synth_write12(3, 0x05, 0x67);
        }
        """
        boot = build_bootloader_rom("tsp50c12")
        app = compile_c_to_extrom(ext_src, target_name="tsp50c12")
        assert boot.assembly is not None
        sim_ext = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(app.rom))
        st_ext = sim_ext.run(max_cycles=200_000)
        self.assertTrue(st_ext.halted)
        self.assertEqual(st_ext.a & 0xFF, 0)
        self.assertEqual(sim_ext.ram[0x98], 7)
        self.assertEqual(list(sim_ext.ram[0x80:0x82]), [0x66, 0x5B])  # "42"
        self.assertEqual(sim_ext.ram[0x80 + 5] & 0x02, 0x02)         # com 1, seg 10
        self.assertEqual(st_ext.pa_dor & 0x60, 0x60)
        self.assertEqual(sim_ext.ram[0x03], 0x567)


if __name__ == "__main__":
    unittest.main()
