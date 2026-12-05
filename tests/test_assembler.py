"""Unit tests for the TI ASM10-compatible assembler."""

import unittest

from tsp50cc.assembler import AssemblerError, assemble
from tsp50cc.targets import get_target


class TestAssembler(unittest.TestCase):
    def test_all_61_opcodes_and_appendix_d_bytes(self):
        # Exact sequence from TI Manual Appendix D (DTMF.asm lines 0000..001F & 00B5..00C8)
        src = """
        OPTION BUNLIST,DUNLIST,PAGEOF
        AORG #0000
GO      TMAD 0
        CLA
        TAMODE
        CLX
RAM_L   TAMIX
        XGEC MAX_RAM+1
        BR GOGO
        BR RAM_L
        AORG #0010
        SBR INT1_10
        SBR INT1_10
        AORG #0020
INT1_10 BR GOGO
        CLA
        RETI
        AORG #00B5
GOGO    TCX #80
        TSTCM #01
        BR $+4
        BR GOGO
        SALA
        ACAAC #24
        LUAPS
        GET 8
        TAMD #00
        ANDCM ~#04
MAX_RAM EQU #7F
        END
        """
        res = assemble(src, target=get_target("tsp50c10"))
        # Verify exact opcodes from Appendix D
        self.assertEqual(list(res.rom[0x0000:0x000C]), [0x69, 0x00, 0x2F, 0x1D, 0x20, 0x13, 0x61, 0x80, 0x40, 0xB5, 0x40, 0x05])
        self.assertEqual(list(res.rom[0x0010:0x0012]), [0xA0, 0xA0])
        self.assertEqual(list(res.rom[0x0020:0x0024]), [0x40, 0xB5, 0x2F, 0x3E])
        self.assertEqual(
            list(res.rom[0x00B5:0x00C6]),
            [0x62, 0x80, 0x66, 0x01, 0x40, 0xBD, 0x40, 0xB5, 0x2E, 0x70, 0x24, 0x6C, 0x37, 0x6A, 0x00, 0x65, 0xFB],
        )

    def test_asm10_left_to_right_expressions(self):
        # Manual 4.8.1: 4 + 5 * 2 == 18 (not 14); ++ is OR, && is XOR
        src = """
A       EQU 4+5*2
B       EQU 4+(5*2)
C       EQU ?1010++?0011
D       EQU #F0&&#0F
E       EQU ~#04
        BYTE A,B,C,D,E&#FF
        END
        """
        res = assemble(src)
        self.assertEqual(list(res.rom[0:5]), [18, 14, 0b1011, 0xFF, 0xFB])

    def test_directives_rbyte_data_rdata_text_rtext(self):
        # Manual 4.9 examples: RBYTE #E0 -> #07, #05 -> #A0; DATA #E000,'AB' -> E0 00 41 42
        src = """
        RBYTE #E0,5
        DATA #E000,'AB'
        RDATA #E000,'AB'
        TEXT -'Hi'
        RTEXT -'Hi'
        END
        """
        res = assemble(src)
        self.assertEqual(list(res.rom[0:2]), [0x07, 0xA0])
        self.assertEqual(list(res.rom[2:6]), [0xE0, 0x00, 0x41, 0x42])
        self.assertEqual(list(res.rom[6:10]), [0x00, 0x07, 0x42, 0x82])
        self.assertEqual(list(res.rom[10:12]), [ord("H"), ord("i") | 0x80])
        self.assertEqual(list(res.rom[12:14]), [ord("i"), ord("H") | 0x80])

    def test_sbr_page_check_and_reserved_rom_check(self):
        # SBR crossing 128-byte page boundary
        with self.assertRaises(AssemblerError):
            assemble("AORG #0010\n SBR #0085\nEND", target=get_target("tsp50c11"))

        # CALL > 0x0FFF
        with self.assertRaises(AssemblerError):
            assemble("INTGR\n CALL #1200\nEND", target=get_target("tsp50c11"))

        # BR > 0x1FFF
        with self.assertRaises(AssemblerError):
            assemble("INTGR\n BR #2100\nEND", target=get_target("tsp50c11"))

        # Reserved TI Test ROM on TSP50C04 (0FE0..0FFF)
        with self.assertRaises(AssemblerError):
            assemble("AORG #0FE0\n CLA\nEND", target=get_target("tsp50c04"))


if __name__ == "__main__":
    unittest.main()
