"""Tests for TSP60C18/81 external ROM (EXTROM) emulation, CLI --ext-rom, and <extrom.h> helpers."""

import io
import contextlib
from pathlib import Path
import tempfile
import unittest

from tsp50cc import Simulator, assemble, get_target
from tsp50cc.cli import compile_c, main as cli_main
from tsp50cc.simulator import SimulatorError


class TestExternalRom(unittest.TestCase):
    def test_extrom_direct_even_and_odd_addresses_via_c_helper(self):
        # Build a 256-byte external TSP60C18 ROM image with known bytes at even & odd addresses
        ext_rom = bytearray(range(256))
        ext_rom[0x24] = 0xA5
        ext_rom[0x25] = 0x5A
        ext_rom[0x26] = 0xF1
        ext_rom[0x27] = 0x3C

        src = """
        #include <tsp50c.h>
        volatile uint8_t b_even, b_next, b_odd, nib_hi, nib_lo;

        void main(void) {
            /* 16-bit direct start at even byte address 0x0024 */
            extrom_init(0x00, 0x24);
            b_even = extrom_get_byte();
            b_next = extrom_get_byte();

            /* Re-initialize at odd byte address 0x0025 */
            extrom_init(0x00, 0x25);
            b_odd = extrom_get_byte();

            /* Test 4-bit GET nibbles directly (unflipped MSB-first) on 0x0026 */
            nib_hi = __rom_get_bits(4);
            nib_lo = __rom_get_bits(4);

            extrom_disable(0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target, ext_rom=bytes(ext_rom))
        sim.run(max_cycles=100_000)

        self.assertTrue(sim.state.halted)
        sym = out.assembly.symbols
        self.assertEqual(sim.ram[sym["B_EVEN"]], 0xA5)
        self.assertEqual(sim.ram[sym["B_NEXT"]], 0x5A)
        self.assertEqual(sim.ram[sym["B_ODD"]], 0x5A)
        self.assertEqual(sim.ram[sym["NIB_HI"]], 0x0F)
        self.assertEqual(sim.ram[sym["NIB_LO"]], 0x01)
        self.assertEqual(sim.state.mode & 0x10, 0)

    def test_extrom_16bit_high_address_and_indirect8_mode(self):
        # TSP60C18 word table at word 0x0003 (byte 0x0006) points to word 0x0200 (byte 0x0400)
        ext_rom = bytearray(2048)
        ext_rom[0x0006] = 0x02
        ext_rom[0x0007] = 0x00
        ext_rom[0x0400] = 0xDE
        ext_rom[0x0401] = 0xAD
        ext_rom[0x0402] = 0xBE
        ext_rom[0x0403] = 0xEF

        src = """
        #include <tsp50c.h>
        volatile uint8_t d0, d1, ind0, ind1;

        void main(void) {
            extrom_init(0x04, 0x00);
            d0 = extrom_get_byte();
            d1 = extrom_get_byte();

            extrom_init_indirect8(0x03);
            ind0 = extrom_get_byte();
            ind1 = extrom_get_byte();
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target, ext_rom=bytes(ext_rom))
        sim.run(max_cycles=100_000)

        self.assertTrue(sim.state.halted)
        sym = out.assembly.symbols
        self.assertEqual(sim.ram[sym["D0"]], 0xDE)
        self.assertEqual(sim.ram[sym["D1"]], 0xAD)
        self.assertEqual(sim.ram[sym["IND0"]], 0xDE)
        self.assertEqual(sim.ram[sym["IND1"]], 0xAD)

    def test_extrom_indirect16_mode(self):
        # 16-bit pointer at byte 0x0204 (word 0x0102) points to word 0x0300 (byte 0x0600)
        ext_rom = bytearray(2048)
        ext_rom[0x0204] = 0x03
        ext_rom[0x0205] = 0x00
        ext_rom[0x0600] = 0xCA
        ext_rom[0x0601] = 0xFE
        ext_rom[0x0602] = 0xBA
        ext_rom[0x0603] = 0xBE

        src = """
        #include <tsp50c.h>
        volatile uint8_t b0, b1, b2, b3;

        void main(void) {
            extrom_init_indirect16(0x02, 0x04);
            b0 = extrom_get_byte();
            b1 = extrom_get_byte();
            b2 = extrom_get_byte();
            b3 = extrom_get_byte();
            extrom_disable(0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target, ext_rom=bytes(ext_rom))
        sim.run(max_cycles=100_000)

        self.assertTrue(sim.state.halted)
        sym = out.assembly.symbols
        self.assertEqual(sim.ram[sym["B0"]], 0xCA)
        self.assertEqual(sim.ram[sym["B1"]], 0xFE)
        self.assertEqual(sim.ram[sym["B2"]], 0xBA)
        self.assertEqual(sim.ram[sym["B3"]], 0xBE)

    def test_extrom_get_over_4_bits_raises_and_ramrom_takes_priority(self):
        # Per TI Table 6-11: RAMROM=1 overrides EXTROM=1 -> reads RAM (and allows GET 8).
        # Per TI Section 6.9.2: GET 5..8 in EXTROM mode (RAMROM=0, EXTROM=1) is invalid.
        asm_ramrom = "\n".join([
            "           TCA     #30",      # MODE_RAMROM | MODE_EXTROM
            "           TAMODE",
            "           TCX     #20",
            "           TCA     #B7",
            "           TAM",
            "           LUAPS",
            "           GET     8",        # Legal because RAMROM=1 overrides EXTROM=1
            "           SETOFF",
            "           END",
        ])
        target = get_target("tsp50c11")
        rom_ok = assemble(asm_ramrom, target=target).rom
        sim_ok = Simulator(rom_ok, target, ext_rom=b"\x00" * 32)
        sim_ok.run()
        self.assertTrue(sim_ok.state.halted)

        asm_bad = "\n".join([
            "           TCA     #10",      # MODE_EXTROM only
            "           TAMODE",
            "           LUAPS",
            "           GET     5",        # >4 bits illegal in EXTROM
            "           SETOFF",
            "           END",
        ])
        rom_bad = assemble(asm_bad, target=target).rom
        sim_bad = Simulator(rom_bad, target, ext_rom=b"\x00" * 32)
        with self.assertRaises(SimulatorError):
            sim_bad.run()

    def test_hello_world_still_zero_overhead_with_extrom_header(self):
        # Ensure including tsp50c.h/extrom.h adds zero RAM/ROM when extrom helpers aren't called
        hello_src = (Path(__file__).resolve().parent.parent / "examples" / "hello_world.c").read_text()
        out = compile_c(hello_src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        self.assertEqual(out.ram.total_bytes_used, 8)
        self.assertEqual(out.assembly.byte_count, 99)

    def test_cli_ext_rom_flag(self):
        src = """
        #include <tsp50c.h>
        void main(void) {
            extrom_init(0x00, 0x04);
            PA_DDR = 0xFF;
            uint8_t val = extrom_get_byte();
            PA_DOR = val;
        }
        """
        ext_rom = bytes([0x00, 0x11, 0x22, 0x33, 0x7E, 0x55])
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            c_path = tmp_dir / "ext_test.c"
            asm_path = tmp_dir / "ext_test.asm"
            ext_path = tmp_dir / "voice.bin"
            c_path.write_text(src)
            ext_path.write_bytes(ext_rom)

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main([
                    str(c_path),
                    "-o", str(asm_path),
                    "--sim",
                    "--ext-rom", str(ext_path),
                ])
            self.assertEqual(rc, 0)
            self.assertIn("halted=True", buf.getvalue())
            self.assertIn("PA_DOR=0x7E", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
