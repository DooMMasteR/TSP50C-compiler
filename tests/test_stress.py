"""Stress & edge-case tests across all 8 TSP50C targets, operators, and intrinsics."""

import unittest

from tsp50cc.assembler import assemble
from tsp50cc.cli import compile_c
from tsp50cc.simulator import Simulator
from tsp50cc.targets import TARGETS


class TestStressAndIntrinsics(unittest.TestCase):
    def test_signed_and_unsigned_comparisons_var_and_const(self):
        src = """
        #include <tsp50c.h>
        volatile uint8_t u_flags = 0;
        volatile uint8_t s_flags = 0;

        uint8_t cmp_u(uint8_t a, uint8_t b) {
            uint8_t m = 0;
            if (a < b)  m |= 0x01;
            if (a <= b) m |= 0x02;
            if (a > b)  m |= 0x04;
            if (a >= b) m |= 0x08;
            if (a == b) m |= 0x10;
            if (a != b) m |= 0x20;
            if (a >= 200) m |= 0x40;
            if (100 < a)  m |= 0x80;
            return m;
        }

        uint8_t cmp_s(int8_t a, int8_t b) {
            uint8_t m = 0;
            if (a < b)  m |= 0x01;
            if (a <= b) m |= 0x02;
            if (a > b)  m |= 0x04;
            if (a >= b) m |= 0x08;
            if (a == b) m |= 0x10;
            if (a != b) m |= 0x20;
            if (a < -10) m |= 0x40;
            if (a >= 0)  m |= 0x80;
            return m;
        }

        volatile uint8_t c0, c1, c2, c3, c4, c5;
        void main(void) {
            c0 = cmp_u(10, 250);
            c1 = cmp_u(250, 10);
            c2 = cmp_u(200, 200);
            c3 = cmp_s(-20, 5);
            c4 = cmp_s(5, -20);
            c5 = cmp_s(-5, -5);
        }
        """
        out = compile_c(src, do_assemble=True)
        sim = Simulator(out.assembly.rom, out.target)
        sim.run()
        sym = out.assembly.symbols
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[sym["C0"]], 0x01 | 0x02 | 0x20)
        self.assertEqual(sim.ram[sym["C1"]], 0x04 | 0x08 | 0x20 | 0x40 | 0x80)
        self.assertEqual(sim.ram[sym["C2"]], 0x02 | 0x08 | 0x10 | 0x40 | 0x80)
        self.assertEqual(sim.ram[sym["C3"]], 0x01 | 0x02 | 0x20 | 0x40)
        self.assertEqual(sim.ram[sym["C4"]], 0x04 | 0x08 | 0x20 | 0x80)
        self.assertEqual(sim.ram[sym["C5"]], 0x02 | 0x08 | 0x10)

    def test_div_mod_comprehensive_matrix(self):
        # Run a matrix of tricky inputs (including 0, 1, powers of 2, >127, negative signed, -128)
        src = """
        #include <tsp50c.h>
        volatile uint8_t a[12] = {0, 1, 7, 13, 127, 128, 200, 250, 255, 255, 199, 100};
        volatile uint8_t b[12] = {5, 1, 7, 20, 128, 127, 13,  200, 1,   255, 200, 0};
        uint8_t q[12];
        uint8_t r[12];
        int8_t sa[6] = {-100, -100, 100, -128, -1, 0};
        int8_t sb[6] = {7,    -7,   -7,  3,    -1, -5};
        int8_t sq[6];
        int8_t sr[6];

        void main(void) {
            for (uint8_t i = 0; i < 12; i++) {
                uint8_t x = a[i];
                uint8_t y = b[i];
                q[i] = x / y;
                r[i] = x % y;
            }
            for (uint8_t i = 0; i < 6; i++) {
                int8_t x = sa[i];
                int8_t y = sb[i];
                sq[i] = x / y;
                sr[i] = x % y;
            }
        }
        """
        out = compile_c(src, do_assemble=True)
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=500_000)
        self.assertTrue(st.halted)

        sym = out.assembly.symbols
        ua = [0, 1, 7, 13, 127, 128, 200, 250, 255, 255, 199, 100]
        ub = [5, 1, 7, 20, 128, 127, 13, 200, 1, 255, 200, 0]
        for i, (av, bv) in enumerate(zip(ua, ub)):
            exp_q = av // bv if bv else 0
            exp_r = av % bv if bv else 0
            self.assertEqual(sim.ram[sym["Q"] + i], exp_q, f"u_div({av},{bv})")
            self.assertEqual(sim.ram[sym["R"] + i], exp_r, f"u_mod({av},{bv})")

        sa = [-100, -100, 100, -128, -1, 0]
        sb = [7, -7, -7, 3, -1, -5]
        for i, (av, bv) in enumerate(zip(sa, sb)):
            exp_q = int(av / bv)
            exp_r = av - exp_q * bv
            self.assertEqual(sim.ram[sym["SQ"] + i], exp_q & 0xFF, f"s_div({av},{bv})")
            self.assertEqual(sim.ram[sym["SR"] + i], exp_r & 0xFF, f"s_mod({av},{bv})")

    def test_short_circuit_ternary_and_indirect_inc_dec(self):
        src = """
        #include <tsp50c.h>
        uint8_t side = 0;
        uint8_t bump(void) {
            side++;
            return 1;
        }
        uint8_t out_a, out_b, out_c, out_d;
        void main(void) {
            uint8_t arr[3] = {10, 20, 30};
            uint8_t *p = &arr[1];
            uint8_t z = 0;
            // Short-circuit must NOT call bump()
            uint8_t ok1 = (z != 0) && bump();
            uint8_t ok2 = (z == 0) || bump();
            out_a = side;            // 0
            out_b = (*p)++;          // 20 (arr[1] becomes 21)
            out_c = ++arr[1];        // 22
            arr[2] += 5;             // 35
            out_d = (ok1 == 0 && ok2 == 1) ? arr[2] : 99;
        }
        """
        out = compile_c(src, do_assemble=True)
        sim = Simulator(out.assembly.rom, out.target)
        sim.run()
        sym = out.assembly.symbols
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[sym["OUT_A"]], 0)
        self.assertEqual(sim.ram[sym["OUT_B"]], 20)
        self.assertEqual(sim.ram[sym["OUT_C"]], 22)
        self.assertEqual(sim.ram[sym["OUT_D"]], 35)

    def test_hardware_intrinsics_at_and_inline_asm(self):
        src = """
        #include <tsp50c.h>
        __at(0x01) uint8_t synth_en;
        volatile uint8_t r_hi, r_lo, rnd_val;

        const uint8_t STREAM[2] = {0b10110111, 0b11000010};

        void main(void) {
            __synth_write12(1, 0x0A, 0xBC);
            __set_mode(MODE_PCM);
            __set_synth14(0x05, 0xAA);
            __set_mode(0);
            __rom_init_stream(0, 0); // dummy overwritten below
            __asm("INTGR\\n TCA #55\\n TAMD #2F");
            // Read STREAM bits via __rom_get_bits after init
            uint8_t hi = 0;
            uint8_t lo = 0;
            // Use inline asm or __rom_read on STREAM via __at / known address? Test __rom_read(0, 0) reads opcode at 0x0000 (#3B = INTGR)
            r_hi = __rom_read(0, 0);
            for (uint8_t i = 0; i < 200; i++) {
                __nop();
            }
            rnd_val = __rand();
            (void)lo;
            (void)hi;
        }
        """
        out = compile_c(src, do_assemble=True)
        sim = Simulator(out.assembly.rom, out.target)
        sim.run()
        sym = out.assembly.symbols
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[0x01], 0xABC)
        self.assertEqual(sim.dac_log, [0x5AA])
        self.assertEqual(sim.ram[0x2F], 0x55)
        self.assertEqual(sim.ram[sym["R_HI"]], 0x3B)  # INTGR opcode at 0x0000
        self.assertNotEqual(sim.ram[sym["RND_VAL"]], 0)

    def test_all_eight_targets_compile_and_simulate(self):
        src = """
        #include <tsp50c.h>
        const uint8_t TBL[4] = {11, 22, 33, 44};
        volatile uint8_t ans;
        void main(void) {
            uint8_t s = 0;
            for (uint8_t i = 0; i < 4; i++) {
                s += TBL[i];
            }
            ans = s;
        }
        """
        for tgt_name in TARGETS:
            with self.subTest(target=tgt_name):
                out = compile_c(src, target_name=tgt_name, do_assemble=True)
                sim = Simulator(out.assembly.rom, out.target)
                sim.run()
                self.assertTrue(sim.state.halted)
                self.assertEqual(sim.ram[out.assembly.symbols["ANS"]], 110)

    def test_tsp50c19_rom_lookup_in_block3_and_block4(self):
        # Verify the exact ASM10 banked-ROM lookup sequence emitted for tsp50c19
        # works when table is at #4100 (Block 3) and #6200 (Block 4)
        asm = """
        AORG #0000
        INTGR
        TCA #02
        TAB
        TCX #86
        ORCM #0C
        TCX #87
        ANDCM #F3
        ORCM TBL3/8192*2/3*4
        TCA (TBL3&8191)+(TBL3/8192+3/4*8192)/256
        SALA4
        SALA4
        ACAAC TBL3&255
        ABAAC
        LUAA
        TAMD #10

        TCA #01
        TAB
        TCX #87
        ANDCM #F3
        ORCM TBL4/8192*2/3*4
        TCA (TBL4&8191)+(TBL4/8192+3/4*8192)/256
        SALA4
        SALA4
        ACAAC TBL4&255
        ABAAC
        LUAA
        TAMD #11
        SETOFF

        AORG #4100
TBL3    BYTE #11,#22,#33,#44
        AORG #62FF
TBL4    BYTE #A1,#B2,#C3,#D4
        END
        """
        from tsp50cc.targets import get_target
        tgt = get_target("tsp50c19")
        res = assemble(asm, target=tgt)
        sim = Simulator(res.rom, tgt)
        sim.run()
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[0x10], 0x33)  # TBL3[2]
        self.assertEqual(sim.ram[0x11], 0xB2)  # TBL4[1] crossing 0x62FF->0x6300!


if __name__ == "__main__":
    unittest.main()
