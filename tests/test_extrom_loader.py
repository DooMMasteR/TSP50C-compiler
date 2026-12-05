from pathlib import Path
import tempfile
import unittest

from tsp50cc.audio_tool import dac_log_to_pcm8, decode_dpcm4, encode_dpcm4
from tsp50cc.cli import compile_c, main as cli_main
from tsp50cc.extrom_compiler import (
    EXTLDR_MAGIC,
    EXTLDR_VERSION,
    ExtRomCompileError,
    build_bootloader_rom,
    compile_c_to_extrom,
    pack_extrom_indirect,
)
from tsp50cc.simulator import Simulator


ROOT = Path(__file__).resolve().parents[1]


class TestExtRomLoader(unittest.TestCase):
    def test_zero_overhead_on_hello_world_with_extrom_loader_header(self) -> None:
        src = (ROOT / "examples" / "hello_world.c").read_text(encoding="utf-8")
        out = compile_c(src, target_name="tsp50c11", filename=str(ROOT / "examples" / "hello_world.c"), do_assemble=True)
        assert out.assembly is not None
        self.assertEqual(out.assembly.byte_count, 99)
        self.assertEqual(out.ram.total_bytes_used, 8)

    def test_vm_arithmetic_signed_control_flow_calls_pointers_and_arrays(self) -> None:
        src = r"""
        #include <tsp50c.h>

        __at(0x01) uint8_t out0;
        __at(0x02) uint8_t out1;
        __at(0x03) uint8_t out2;
        __at(0x04) uint8_t out3;
        __at(0x05) uint8_t out4;
        __at(0x06) uint8_t out5;
        __at(0x07) uint8_t out6;
        __at(0x08) uint8_t out7;
        __at(0x09) uint8_t out8;
        __at(0x0A) uint8_t out9;

        uint8_t g_init = 7;
        uint8_t g_arr[3] = {10, 20, 30};

        static uint8_t add_mul(uint8_t a, uint8_t b) {
            return (uint8_t)(a * 3 + b);
        }

        static uint8_t nested_calc(uint8_t x) {
            uint8_t t = add_mul(x, 2);
            return (uint8_t)(t + 1);
        }

        void main(void) {
            // 1. Nested calls + overlaid locals + globals
            out0 = nested_calc(g_init); // (7*3+2)+1 = 24

            // 2. Signed arithmetic & comparisons
            int8_t sa = -25;
            int8_t sb = 4;
            int8_t q = (int8_t)(sa / sb);   // -6 (0xFA)
            int8_t r = (int8_t)(sa % sb);   // -1 (0xFF)
            uint8_t cmp = 0;
            if (sa < sb)  cmp |= 0x01;
            if (sa <= -25) cmp |= 0x02;
            if (sb > sa)  cmp |= 0x04;
            if (sb >= 4)  cmp |= 0x08;
            if (((uint8_t)250) > ((uint8_t)4)) cmp |= 0x10;
            if (sa >> 2 == -7) cmp |= 0x20;
            out1 = (uint8_t)q;
            out2 = (uint8_t)r;
            out3 = cmp; // 0x3F

            // 3. Pointers, pre/post ++/--, compound array assignment
            uint8_t buf[4] = {1, 2, 3, 4};
            uint8_t *p = &buf[1];
            uint8_t pre = ++(*p);      // buf[1]=3, pre=3
            uint8_t post = (*p)++;     // post=3, buf[1]=4
            buf[2] += g_arr[1];        // 3 + 20 = 23
            out4 = (uint8_t)(pre * 10 + post); // 33
            out5 = (uint8_t)(buf[1] + buf[2] + g_arr[2]); // 4 + 23 + 30 = 57

            // 4. Switch fallthrough + default + continue/break + goto
            uint8_t sw = 0;
            for (uint8_t i = 0; i < 5; i++) {
                if (i == 2) continue;
                switch (i) {
                    case 0: sw += 1;
                    case 1: sw += 2; break;
                    case 3: sw += 10; break;
                    default: sw += 20; break;
                }
                if (i == 3) goto after_loop;
            }
        after_loop:
            out6 = sw; // i=0: +1+2=3; i=1: +2=5; i=2:skip; i=3: +10=15

            // 5. Short-circuit, ternary, bitwise, do-while
            uint8_t side = 0;
            if (0 && (++side)) { side = 99; }
            if (1 || (++side)) { side += 5; }
            uint8_t acc = 1;
            uint8_t k = 0;
            do {
                acc = (uint8_t)((acc << 1) | 1);
                k++;
            } while (k < 3);
            out7 = (uint8_t)(side == 5 ? acc : 0); // 15

            // 6. Unsigned div/mod & XOR/NOT
            uint8_t uq = (uint8_t)(200 / 13); // 15
            uint8_t ur = (uint8_t)(200 % 13); // 5
            out8 = (uint8_t)((uq << 4) | ur); // 0xF5
            out9 = (uint8_t)((~0xF0) ^ 0x05); // 0x0F ^ 0x05 = 0x0A
        }
        """
        boot = build_bootloader_rom("tsp50c11")
        app = compile_c_to_extrom(src, target_name="tsp50c11")
        assert boot.assembly is not None

        sim = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(app.rom))
        st = sim.run(max_cycles=300_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 0)  # EXTLDR_OK
        self.assertEqual(sim.ram[0x01], 24)
        self.assertEqual(sim.ram[0x02], (-6) & 0xFF)
        self.assertEqual(sim.ram[0x03], (-1) & 0xFF)
        self.assertEqual(sim.ram[0x04], 0x3F)
        self.assertEqual(sim.ram[0x05], 33)
        self.assertEqual(sim.ram[0x06], 57)
        self.assertEqual(sim.ram[0x07], 15)
        self.assertEqual(sim.ram[0x08], 15)
        self.assertEqual(sim.ram[0x09], 0xF5)
        self.assertEqual(sim.ram[0x0A], 0x0A)

    def test_const_tables_strings_and_audio_pcm8_dpcm4_playback(self) -> None:
        pcm_samples = [0, 35, 70, 35, 0, -40, -75, -40, 0]
        pcm_u8 = [s & 0xFF for s in pcm_samples]
        dpcm_in = [0, 8, 18, 30, 44, 58, 70, 50, 20, -10, -40, -60, -30, 0]
        dpcm_bytes = encode_dpcm4(dpcm_in)
        expected_dpcm = decode_dpcm4(dpcm_bytes, len(dpcm_in))

        pcm_c = ", ".join(f"0x{b:02X}" for b in pcm_u8)
        dpcm_c = ", ".join(f"0x{b:02X}" for b in dpcm_bytes)
        src = f"""
        #include <tsp50c.h>
        __at(0x01) uint8_t hash_out;
        __at(0x02) uint8_t rom_b;

        static const char GREETING[] = "TSP50C";
        static const uint8_t CLIP_PCM8[] = {{{pcm_c}}};
        static const uint8_t CLIP_DPCM4[] = {{{dpcm_c}}};

        void main(void) {{
            uint8_t sum = 0;
            for (uint8_t i = 0; GREETING[i] != 0; i++) {{
                sum = (uint8_t)(sum + GREETING[i]);
            }}
            hash_out = sum;
            rom_b = __rom_read(__rom_addr_hi(CLIP_PCM8), __rom_addr_lo(CLIP_PCM8) + 2);
            AUDIO_PLAY_ROM_PCM8(CLIP_PCM8, {len(pcm_u8)}, 0);
            AUDIO_PLAY_ROM_DPCM4(CLIP_DPCM4, {len(dpcm_in)}, 0);
        }}
        """
        boot = build_bootloader_rom("tsp50c11")
        app = compile_c_to_extrom(src, target_name="tsp50c11")
        assert boot.assembly is not None

        sim = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(app.rom))
        st = sim.run(max_cycles=500_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 0)
        self.assertEqual(sim.ram[0x01], sum(b"TSP50C") & 0xFF)
        self.assertEqual(sim.ram[0x02], pcm_u8[2])

        decoded = dac_log_to_pcm8(sim.dac_log)
        self.assertEqual(decoded[: len(pcm_samples)], pcm_samples)
        self.assertEqual(decoded[len(pcm_samples)], 0)  # silence after PCM8
        dpcm_start = len(pcm_samples) + 1
        self.assertEqual(decoded[dpcm_start : dpcm_start + len(expected_dpcm)], expected_dpcm)
        self.assertEqual(decoded[-1], 0)

    def test_tsp50c12_lcd_and_timer_rand_intrinsics(self) -> None:
        src = r"""
        #include <tsp50c.h>
        __at(0x01) uint8_t timer_saw;
        __at(0x02) uint8_t rand_val;

        void main(void) {
            LCD_CONTRAST = 0x09;
            for (uint8_t i = 0; i < 4; i++) {
                LCD_RAM[i] = (uint8_t)(0x40 + i);
            }
            __set_prescale(255);
            __set_timer(200);
            __synth_write12(3, 0x0A, 0xBC);
            timer_saw = __get_timer();
            rand_val = __rand();
        }
        """
        boot = build_bootloader_rom("tsp50c12")
        app = compile_c_to_extrom(src, target_name="tsp50c12")
        assert boot.assembly is not None

        sim = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(app.rom))
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 0)
        self.assertEqual(sim.ram[0x98], 0x09)
        self.assertEqual(list(sim.ram[0x80:0x84]), [0x40, 0x41, 0x42, 0x43])
        self.assertEqual(sim.ram[0x01] < 200 and sim.ram[0x01] > 100, True)
        self.assertNotEqual(sim.ram[0x02], 0)
        self.assertEqual(sim.ram[0x03], 0xABC)

    def test_nonzero_base_relocation_and_compact_48b_target(self) -> None:
        src = r"""
        #include <tsp50c.h>
        __at(0x01) uint8_t res;
        static const uint8_t LUT[] = {11, 22, 33, 44};

        static uint8_t pick(uint8_t idx) {
            return LUT[idx];
        }

        void main(void) {
            uint8_t x = 1;
            res = (uint8_t)(pick(x) + pick(3)); // 22 + 44 = 66
        }
        """
        # Place T5EL image at non-zero offset 0x0200 in external ROM and boot on tsp50c19 (48B RAM, 32K ROM)
        boot = build_bootloader_rom("tsp50c19", base_hi=0x02, base_lo=0x00)
        app = compile_c_to_extrom(src, target_name="tsp50c19")
        assert boot.assembly is not None

        ext_rom = bytearray([0xFF] * 0x0200) + app.rom
        sim = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(ext_rom))
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 0)
        self.assertEqual(sim.ram[0x01], 66)

    def test_dynamic_direct_to_indirect8_fallback_at_slot0_and_slot3(self) -> None:
        pcm_samples = [0, 40, 80, -40, 0]
        pcm_c = ", ".join(f"0x{s & 0xFF:02X}" for s in pcm_samples)
        src = f"""
        #include <tsp50c.h>
        __at(0x01) uint8_t result;
        static const uint8_t LUT[] = {{5, 9, 13}};
        static const uint8_t CLIP[] = {{{pcm_c}}};

        static uint8_t add_lut(uint8_t idx, uint8_t bias) {{
            return (uint8_t)(LUT[idx] + bias);
        }}

        void main(void) {{
            uint8_t acc = 0;
            for (uint8_t i = 0; i < 3; i++) {{
                acc = (uint8_t)(acc + add_lut(i, 1));
            }}
            result = acc; // (5+1)+(9+1)+(13+1) = 30
            AUDIO_PLAY_ROM_PCM8(CLIP, {len(pcm_samples)}, 0);
        }}
        """
        app = compile_c_to_extrom(src, target_name="tsp50c11")

        # 1. Slot 0 via default extrom_loader_run() (probes 0x0000 direct -> falls back to indirect8(0))
        boot0 = build_bootloader_rom("tsp50c11")
        assert boot0.assembly is not None
        ext_slot0 = pack_extrom_indirect(app.rom, slot=0)
        sim0 = Simulator(boot0.assembly.rom, app.target, ext_rom=bytes(ext_slot0))
        st0 = sim0.run(max_cycles=300_000)
        self.assertTrue(st0.halted)
        self.assertEqual(st0.a & 0xFF, 0)
        self.assertEqual(sim0.ram[0x01], 30)
        self.assertEqual(dac_log_to_pcm8(sim0.dac_log)[: len(pcm_samples)], pcm_samples)

        # 2. Non-zero slot 3 via extrom_loader_run_indirect8(3) macro
        boot3_src = "#include <tsp50c.h>\nvoid main(void) { extrom_loader_run_indirect8(3); }\n"
        boot3 = compile_c(boot3_src, target_name="tsp50c11", do_assemble=True)
        assert boot3.assembly is not None
        ext_slot3 = pack_extrom_indirect(app.rom, slot=3)
        sim3 = Simulator(boot3.assembly.rom, app.target, ext_rom=bytes(ext_slot3))
        st3 = sim3.run(max_cycles=300_000)
        self.assertTrue(st3.halted)
        self.assertEqual(st3.a & 0xFF, 0)
        self.assertEqual(sim3.ram[0x01], 30)

    def test_dynamic_direct_to_indirect16_fallback(self) -> None:
        src = r"""
        #include <tsp50c.h>
        __at(0x01) uint8_t out_val;
        static const uint8_t TBL[] = {10, 25, 42};

        static uint8_t fetch(uint8_t i) {
            return TBL[i];
        }

        void main(void) {
            out_val = (uint8_t)(fetch(1) + fetch(2)); // 67
        }
        """
        app = compile_c_to_extrom(src, target_name="tsp50c11")
        # High pointer table starting at 0x0200, slot 2 -> pointer at byte 0x0204
        ext_ind16 = pack_extrom_indirect(app.rom, slot=2, table_base=0x0200)
        boot = build_bootloader_rom("tsp50c11", base_hi=0x02, base_lo=0x04)
        assert boot.assembly is not None

        sim = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(ext_ind16))
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 0)
        self.assertEqual(sim.ram[0x01], 67)

    def test_indirect_invalid_pointer_and_odd_address_return_err_magic(self) -> None:
        # 1. Pointer word at slot 0 points to 0x0040 which lacks T5EL magic -> EXTLDR_ERR_MAGIC (1)
        boot = build_bootloader_rom("tsp50c11")
        assert boot.assembly is not None
        bad_ptr_rom = bytearray([0xFF] * 0x80)
        bad_ptr_rom[0] = 0x00
        bad_ptr_rom[1] = 0x20  # word 0x0020 -> byte 0x0040 (all 0xFF)
        sim_bad_target = Simulator(boot.assembly.rom, boot.target, ext_rom=bytes(bad_ptr_rom))
        st1 = sim_bad_target.run(max_cycles=50_000)
        self.assertTrue(st1.halted)
        self.assertEqual(st1.a & 0xFF, 1)

        # 2. Odd pointer byte address (0x0001) cannot hold an indirect slot -> EXTLDR_ERR_MAGIC (1)
        boot_odd = build_bootloader_rom("tsp50c11", base_hi=0x00, base_lo=0x01)
        assert boot_odd.assembly is not None
        sim_odd = Simulator(boot_odd.assembly.rom, boot_odd.target, ext_rom=b"\xFF" * 32)
        st2 = sim_odd.run(max_cycles=50_000)
        self.assertTrue(st2.halted)
        self.assertEqual(st2.a & 0xFF, 1)

    def test_loader_error_codes_and_compiler_diagnostics(self) -> None:
        boot = build_bootloader_rom("tsp50c11")
        assert boot.assembly is not None

        # 1. Invalid magic -> EXTLDR_ERR_MAGIC (1)
        sim_bad_magic = Simulator(boot.assembly.rom, boot.target, ext_rom=b"\xFF" * 32)
        st = sim_bad_magic.run(max_cycles=50_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 1)

        # 2. Invalid opcode -> EXTLDR_ERR_OPCODE (2)
        bad_op_rom = bytes(EXTLDR_MAGIC) + bytes([EXTLDR_VERSION, 0x00, 0x00, 0x08, 0xFE])
        sim_bad_op = Simulator(boot.assembly.rom, boot.target, ext_rom=bad_op_rom)
        st = sim_bad_op.run(max_cycles=50_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 2)

        # 3. Stack underflow -> EXTLDR_ERR_STACK (3)
        underflow_rom = bytes(EXTLDR_MAGIC) + bytes([EXTLDR_VERSION, 0x00, 0x00, 0x08, 0x03])  # OP_POP on empty stack
        sim_stk = Simulator(boot.assembly.rom, boot.target, ext_rom=underflow_rom)
        st = sim_stk.run(max_cycles=50_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.a & 0xFF, 3)

        # 4. Compiler error diagnostics
        with self.assertRaises(ExtRomCompileError):
            compile_c_to_extrom("#include <tsp50c.h>\nvoid main(void) { __asm(\"NOP\"); }", "tsp50c11")
        with self.assertRaises(ExtRomCompileError):
            compile_c_to_extrom(
                "#include <tsp50c.h>\n__interrupt(INT2_TIMER) void isr(void) {}\nvoid main(void) {}",
                "tsp50c11",
            )
        with self.assertRaises(ExtRomCompileError):
            compile_c_to_extrom("#include <tsp50c.h>\nvoid main(void) { uint8_t big[60]; big[0] = 1; }", "tsp50c11")

    def test_cli_extrom_app_and_sim_on_example(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "app.ext.bin"
            rc = cli_main([str(ROOT / "examples" / "extrom_app.c"), "--extrom-app", "-o", str(out_bin), "--sim", "-v"])
            self.assertEqual(rc, 0)
            self.assertTrue(out_bin.is_file())
            self.assertEqual(out_bin.read_bytes()[:4], EXTLDR_MAGIC)

    def test_cli_extrom_app_indirect_and_slot_with_sim(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_bin = Path(tmp) / "app_ind.ext.bin"
            rc = cli_main([
                str(ROOT / "examples" / "extrom_app.c"),
                "--extrom-app",
                "--extrom-indirect",
                "--extrom-slot", "2",
                "-o", str(out_bin),
                "--sim",
                "-v",
            ])
            self.assertEqual(rc, 0)
            self.assertTrue(out_bin.is_file())
            data = out_bin.read_bytes()
            # Indirect slot 2 lives at byte offset 4..5 (word address pointing to T5EL header)
            ptr_word = (data[4] << 8) | data[5]
            self.assertEqual(data[ptr_word * 2 : ptr_word * 2 + 4], EXTLDR_MAGIC)


if __name__ == "__main__":
    unittest.main()
