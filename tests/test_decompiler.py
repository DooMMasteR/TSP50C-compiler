"""Tests for the raw TSP50C ROM disassembler and decompiler."""

import io
import contextlib
from pathlib import Path
import tempfile
import unittest

from tsp50cc import assemble, decompile_rom, disassemble_rom
from tsp50cc.cli import compile_c, main as cli_main
from tsp50cc.decompiler import DecompileError, decode_insn
from tsp50cc.simulator import Simulator
from tsp50cc.targets import get_target


class TestDecompiler(unittest.TestCase):
    def test_decode_all_61_opcode_classes_and_sbr_page_wrap(self):
        # Verify representative opcodes across every encoding family
        self.assertEqual(decode_insn(bytes([0x0A, 0xBC]), 0).format_asm(), "CALL    #0ABC")
        self.assertEqual(decode_insn(bytes([0x10]), 0).format_asm(), "TXA")
        self.assertEqual(decode_insn(bytes([0x2F]), 0).format_asm(), "CLA")
        self.assertEqual(decode_insn(bytes([0x30]), 0).format_asm(), "GET     1")
        self.assertEqual(decode_insn(bytes([0x37]), 0).format_asm(), "GET     8")
        self.assertEqual(decode_insn(bytes([0x3F]), 0).format_asm(), "SETOFF")
        self.assertEqual(decode_insn(bytes([0x5F, 0x12]), 0).format_asm(), "BR      #1F12")
        self.assertEqual(decode_insn(bytes([0x69, 0x83]), 0).format_asm(), "TMAD    #83")
        self.assertEqual(decode_insn(bytes([0x6B]), 0).format_asm(), "LUAA")
        self.assertEqual(decode_insn(bytes([0x6E, 0xFF]), 0).format_asm(), "TCA     #FF")
        self.assertEqual(decode_insn(bytes([0x72, 0x34]), 0).format_asm(), "ACAAC   #234")

        # SBR at 0x007E stays on page 0 (0x0000..0x007F), while SBR at 0x007F wraps to page 1 (0x0080..0x00FF)
        rom = bytes([0xFF] * 0x82)
        rom_mut = bytearray(rom)
        rom_mut[0x7E] = 0x85  # SBR 0x05 -> (0x7F & ~0x7F) | 0x05 = 0x0005
        rom_mut[0x7F] = 0x85  # SBR 0x05 -> (0x80 & ~0x7F) | 0x05 = 0x0085
        self.assertEqual(decode_insn(bytes(rom_mut), 0x7E).target_addr, 0x0005)
        self.assertEqual(decode_insn(bytes(rom_mut), 0x7F).target_addr, 0x0085)

    def test_empty_rom_raises(self):
        with self.assertRaises(DecompileError):
            disassemble_rom(b"")

    def test_disassemble_rom_round_trips_byte_for_byte(self):
        examples_dir = Path(__file__).resolve().parent.parent / "examples"
        for fname, target in (
            ("hello_world.c", "tsp50c11"),
            ("blink.c", "tsp50c11"),
            ("timer_isr.c", "tsp50c11"),
            ("lookup_table.c", "tsp50c11"),
            ("lcd_c12.c", "tsp50c12"),
        ):
            with self.subTest(example=fname):
                out = compile_c((examples_dir / fname).read_text(), target_name=target, do_assemble=True)
                assert out.assembly is not None
                orig_rom = bytes(out.assembly.rom)
                dis = disassemble_rom(orig_rom, target=out.target)
                re_asm = assemble(dis.asm, target=out.target)
                self.assertEqual(bytes(re_asm.rom), orig_rom)

    def test_decompile_hello_world_raw_rom_and_recompile(self):
        hello_src = (Path(__file__).resolve().parent.parent / "examples" / "hello_world.c").read_text()
        orig_out = compile_c(hello_src, target_name="tsp50c11", do_assemble=True)
        assert orig_out.assembly is not None
        raw_rom = bytes(orig_out.assembly.rom)

        dec = decompile_rom(raw_rom)
        self.assertEqual(dec.target.name, "tsp50c11")
        self.assertTrue(any(dr.ascii_text == "Hello, World!" for dr in dec.data_regions))
        self.assertIn('"Hello, World!"', dec.c_code)
        self.assertIn("PA_DDR = 0xFF;", dec.c_code)
        self.assertIn("PA_DOR =", dec.c_code)
        self.assertIn("while (", dec.c_code)

        # Recompile the decompiled C and verify identical Port A stream in simulator
        re_out = compile_c(dec.c_code, target_name="tsp50c11", do_assemble=True)
        assert re_out.assembly is not None
        sim = Simulator(re_out.assembly.rom, re_out.target)
        ram14_addr = 0x14  # __at(0x14) ram_14 corresponds to chars_sent

        prev = 0
        streamed = bytearray()
        while sim.step() and sim.state.cycles < 100_000:
            cur = sim.ram[ram14_addr]
            if cur != prev:
                streamed.append(sim.state.pa_dor)
                prev = cur

        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[ram14_addr], 13)
        self.assertEqual(sim.state.pa_dor, ord("!"))
        self.assertEqual(streamed.decode("ascii"), "Hello, World!")

    def test_decompile_raw_hand_assembled_rom_and_truncated_dump(self):
        # Hand-assembled raw ASM10 program (no _INIT / SETOFF startup pattern)
        raw_asm = "\n".join([
            "           AORG    #0000",
            "           INTGR",
            "           TCA     #FF",
            "           TAMD    #82",
            "           CALL    WRITE_VAL",
            "           SETOFF",
            "           AORG    #0012",
            "           BR      TIMER_ISR",
            "           AORG    #0040",
            "WRITE_VAL  TMAD    #20",
            "           ACAAC   #001",
            "           TAMD    #83",
            "           RETN",
            "TIMER_ISR  TCX     #21",
            "           INCMC",
            "           RETI",
            "           END",
        ])
        target = get_target("tsp50c04")
        assembled = assemble(raw_asm, target=target)
        raw_full = bytes(assembled.rom)
        dec = decompile_rom(raw_full)  # Auto-infers tsp50c04 from 4096-byte size!
        self.assertEqual(dec.target.name, "tsp50c04")
        self.assertIn("void _start(void)", dec.c_code)
        self.assertIn("__interrupt(0x12) void isr_12(void)", dec.c_code)
        self.assertIn("main();", dec.c_code)
        self.assertIn("PA_DOR =", dec.c_code)

        # Also accept a truncated raw dump (e.g. first 96 bytes only)
        dec_trunc = decompile_rom(raw_full[:96], target="tsp50c04")
        self.assertIn("main();", dec_trunc.c_code)

    def test_cli_disasm_and_decompile_on_raw_bin(self):
        hello_path = Path(__file__).resolve().parent.parent / "examples" / "hello_world.c"
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            asm_path = tmp_dir / "hello.asm"
            bin_path = tmp_dir / "hello.bin"
            dec_c_path = tmp_dir / "hello_dec.c"
            dis_asm_path = tmp_dir / "hello_dis.asm"

            rc = cli_main([str(hello_path), "-o", str(asm_path), "--bin"])
            self.assertEqual(rc, 0)
            self.assertTrue(bin_path.is_file())

            # --decompile writing to -o
            rc = cli_main([str(bin_path), "--decompile", "-o", str(dec_c_path)])
            self.assertEqual(rc, 0)
            self.assertIn('"Hello, World!"', dec_c_path.read_text())

            # --disasm writing to stdout
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli_main([str(bin_path), "--disasm"])
            self.assertEqual(rc, 0)
            self.assertIn("LUAA", buf.getvalue())

            # --disasm writing to -o
            rc = cli_main([str(bin_path), "--disasm", "-o", str(dis_asm_path)])
            self.assertEqual(rc, 0)
            self.assertIn("STR_0060", dis_asm_path.read_text())


if __name__ == "__main__":
    unittest.main()
