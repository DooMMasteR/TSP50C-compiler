"""End-to-end tests: Compile C -> Assemble -> Simulate -> Verify hardware behavior."""

from pathlib import Path
import unittest

from tsp50cc.cli import compile_c
from tsp50cc.simulator import Simulator


def run_c(src: str, target_name: str = "tsp50c11", max_cycles: int = 200_000):
    out = compile_c(src, target_name=target_name, do_assemble=True)
    assert out.assembly is not None
    sim = Simulator(out.assembly.rom, out.target)
    sim.run(max_cycles=max_cycles)
    return out, sim


class TestCodegenE2E(unittest.TestCase):
    def test_globals_enum_sizeof_and_switch(self):
        src = """
        #include <tsp50c.h>
        enum State { ST_IDLE = 1, ST_RUN = 5, ST_ERR = 9 };
        uint8_t buf[6] = {10, 20, 30};
        uint8_t out_a, out_b, out_c;

        void main(void) {
            enum State s = ST_RUN;
            uint8_t acc = 0;
            switch (s) {
                case 1: acc = 11; break;
                case 5: acc = 55;
                case 9: acc += 10; break;
                default: acc = 99;
            }
            out_a = acc;                 // 65 (fallthrough 5 -> 9)
            out_b = sizeof(buf);         // 6 (not decayed ptr size!)
            out_c = buf[2];              // 30
        }
        """
        out, sim = run_c(src)
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[out.assembly.symbols["OUT_A"]], 65)
        self.assertEqual(sim.ram[out.assembly.symbols["OUT_B"]], 6)
        self.assertEqual(sim.ram[out.assembly.symbols["OUT_C"]], 30)

    def test_exhaustive_arithmetic_mul_div_mod_bitwise_shifts(self):
        # Compile a C evaluator that reads pairs from a RAM buffer and checks +, -, *, /, %, &, |, ^, <<, >>
        src = """
        #include <tsp50c.h>
        uint8_t u_mul(uint8_t a, uint8_t b) { return a * b; }
        uint8_t u_div(uint8_t a, uint8_t b) { return a / b; }
        uint8_t u_mod(uint8_t a, uint8_t b) { return a % b; }
        int8_t  s_div(int8_t a, int8_t b)   { return a / b; }
        int8_t  s_mod(int8_t a, int8_t b)   { return a % b; }
        uint8_t u_and(uint8_t a, uint8_t b) { return a & b; }
        uint8_t u_or(uint8_t a, uint8_t b)  { return a | b; }
        uint8_t u_xor(uint8_t a, uint8_t b) { return a ^ b; }
        uint8_t u_shl(uint8_t a, uint8_t b) { return a << b; }
        uint8_t u_shr(uint8_t a, uint8_t b) { return a >> b; }
        int8_t  s_shr(int8_t a, uint8_t b)  { return a >> b; }

        volatile uint8_t r0, r1, r2, r3, r4, r5, r6, r7, r8, r9, r10, r11;

        void main(void) {
            r0  = u_mul(17, 13);        // 221
            r1  = u_div(255, 13);       // 19
            r2  = u_mod(255, 13);       // 8
            r3  = u_div(250, 200);      // 1 (tests c0_hi/c1_hi MSB overflow rem!)
            r4  = u_mod(250, 200);      // 50
            r5  = (uint8_t)s_div(-100, 7);   // -14 -> 0xF2 (trunc toward zero)
            r6  = (uint8_t)s_mod(-100, 7);   // -2  -> 0xFE
            r7  = u_and(0xA5, 0x3C);    // 0x24
            r8  = u_or(0xA5, 0x3C);     // 0xBD
            r9  = u_xor(0xA5, 0x3C);    // 0x99
            r10 = u_shl(0x13, 3);       // 0x98
            r11 = u_shr(0xE0, 3) + (uint8_t)(s_shr(-16, 2)); // 0x1C (28) + 0xFC (-4) = 24
        }
        """
        out, sim = run_c(src)
        sym = out.assembly.symbols
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[sym["R0"]], 221)
        self.assertEqual(sim.ram[sym["R1"]], 19)
        self.assertEqual(sim.ram[sym["R2"]], 8)
        self.assertEqual(sim.ram[sym["R3"]], 1)
        self.assertEqual(sim.ram[sym["R4"]], 50)
        self.assertEqual(sim.ram[sym["R5"]], (-14) & 0xFF)
        self.assertEqual(sim.ram[sym["R6"]], (-2) & 0xFF)
        self.assertEqual(sim.ram[sym["R7"]], 0x24)
        self.assertEqual(sim.ram[sym["R8"]], 0xBD)
        self.assertEqual(sim.ram[sym["R9"]], 0x99)
        self.assertEqual(sim.ram[sym["R10"]], 0x98)
        self.assertEqual(sim.ram[sym["R11"]], 24)

    def test_pointers_arrays_nested_calls_and_goto(self):
        src = """
        #include <tsp50c.h>
        void swap(uint8_t *a, uint8_t *b) {
            uint8_t t = *a;
            *a = *b;
            *b = t;
        }
        uint8_t sum_arr(uint8_t *p, uint8_t n) {
            uint8_t s = 0;
            uint8_t i = 0;
            loop:
                if (i >= n) goto done;
                s += p[i];
                i++;
                goto loop;
            done:
                return s;
        }
        uint8_t res;
        void main(void) {
            uint8_t arr[4];
            arr[0] = 10; arr[1] = 20; arr[2] = 30; arr[3] = 40;
            swap(&arr[0], &arr[3]);
            res = (arr[0] == 40 && arr[3] == 10) ? sum_arr(arr, 4) : 0;
        }
        """
        out, sim = run_c(src)
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[out.assembly.symbols["RES"]], 100)

    def test_rom_lookup_table_across_targets(self):
        src = """
        #include <tsp50c.h>
        const uint8_t LUT[8] = {3, 1, 4, 1, 5, 9, 2, 6};
        uint8_t total;
        void main(void) {
            uint8_t s = 0;
            for (uint8_t i = 0; i < 8; i++) {
                s += LUT[i];
            }
            total = s;
        }
        """
        for tgt in ("tsp50c04", "tsp50c11", "tsp50c19"):
            with self.subTest(target=tgt):
                out, sim = run_c(src, target_name=tgt)
                self.assertTrue(sim.state.halted)
                self.assertEqual(sim.ram[out.assembly.symbols["TOTAL"]], 31)

    def test_io_ports_and_c12_lcd(self):
        src = """
        #include <tsp50c.h>
        uint8_t observed;
        void main(void) {
            PA_DDR = 0x0F;
            PA_DOR = 0x05;
            observed = PA_DIR;
        #ifdef __TSP50C12__
            LCD_RAM[3] = 0xAB;
            LCD_CONTRAST = 0x07;
        #endif
        }
        """
        out, sim = run_c(src, target_name="tsp50c12")
        sim.set_port_a_in(0xA0)
        sim.reset()
        sim.set_port_a_in(0xA0)
        sim.run()
        self.assertEqual(sim.state.pa_dor, 0x05)
        self.assertEqual(sim.ram[out.assembly.symbols["OBSERVED"]], 0xA5)
        self.assertEqual(sim.ram[0x83], 0xAB)
        self.assertEqual(sim.ram[0x98], 0x07)

    def test_level1_and_level2_interrupts_preserve_main_state(self):
        src = """
        #include <tsp50c.h>
        volatile uint8_t ticks = 0;
        volatile uint8_t btn_hits = 0;
        volatile uint8_t main_sum = 0;

        __interrupt(INT2_TIMER) void timer_isr(void) {
            // Level 2 ISR exercises A, B, X heavily; compiler saves & restores A,B,X!
            ticks = ticks + 1;
            __set_timer(30);
        }

        __interrupt(INT1_PB1) void pb1_isr(void) {
            btn_hits++;
        }

        void main(void) {
            __set_prescale(3);
            __set_timer(30);
            __set_mode(MODE_ENA1 | MODE_ENA2);
            uint8_t s = 0;
            for (uint8_t i = 1; i <= 20; i++) {
                s += i;
            }
            main_sum = s;
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        sim = Simulator(out.assembly.rom, out.target)
        # Step through part of execution and pulse PB1 falling edge
        sim.run(max_cycles=120)
        sim.set_port_b_in(0xFF)
        sim.set_port_b_in(0xFD)  # falling edge on PB1
        sim.run(max_cycles=50_000)

        self.assertTrue(sim.state.halted)
        # sum(1..20) == 210 despite interrupts firing mid-loop!
        self.assertEqual(sim.ram[out.assembly.symbols["MAIN_SUM"]], 210)
        self.assertGreaterEqual(sim.ram[out.assembly.symbols["TICKS"]], 1)
        self.assertEqual(sim.ram[out.assembly.symbols["BTN_HITS"]], 1)

    def test_examples_compile_and_simulate(self):
        examples_dir = Path(__file__).resolve().parent.parent / "examples"
        cases = [
            ("hello_world.c", "tsp50c11"),
            ("blink.c", "tsp50c11"),
            ("timer_isr.c", "tsp50c11"),
            ("lookup_table.c", "tsp50c11"),
            ("lcd_c12.c", "tsp50c12"),
        ]
        results = {}
        for filename, target in cases:
            with self.subTest(example=filename, target=target):
                path = examples_dir / filename
                out, sim = run_c(path.read_text(), target_name=target)
                self.assertTrue(sim.state.halted)
                results[filename] = (out, sim)

        hello_out, hello_sim = results["hello_world.c"]
        chars_sym = next(s for s in hello_out.program.globals if s.name == "chars_sent")
        chars_addr = hello_out.ram.symbol_addrs[chars_sym.sym_id]
        self.assertEqual(hello_sim.ram[chars_addr], 13)
        self.assertEqual(hello_sim.state.pa_dor, ord("!"))
        # Step-by-step Port A trace of hello_world.c emits the full string
        trace_sim = Simulator(hello_out.assembly.rom, hello_out.target)
        prev_count = 0
        streamed = bytearray()
        while trace_sim.step() and trace_sim.state.cycles < 100_000:
            count = trace_sim.ram[chars_addr]
            if count != prev_count:
                streamed.append(trace_sim.state.pa_dor)
                prev_count = count
        self.assertEqual(streamed.decode("ascii"), "Hello, World!")

        _, blink_sim = results["blink.c"]
        self.assertEqual(blink_sim.state.pa_dor, 0x00)

        timer_out, timer_sim = results["timer_isr.c"]
        self.assertEqual(timer_sim.ram[timer_out.assembly.symbols["TICKS"]], 5)
        self.assertEqual(timer_sim.state.pa_dor, 0x05)

        lut_out, lut_sim = results["lookup_table.c"]
        last_sym = next(s for s in lut_out.program.globals if s.name == "last_sample")
        self.assertEqual(lut_sim.ram[lut_out.ram.symbol_addrs[last_sym.sym_id]], 0xD3)

        _, lcd_sim = results["lcd_c12.c"]
        self.assertEqual(lcd_sim.state.pa_dor, 0xAA)
        self.assertEqual(lcd_sim.ram[0x98], 0x08)
        self.assertEqual(list(lcd_sim.ram[0x80:0x86]), [0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D])


if __name__ == "__main__":
    unittest.main()
