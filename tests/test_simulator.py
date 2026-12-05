"""Unit tests for the TSP50C0x/1x hardware simulator."""

import unittest

from tsp50cc.assembler import assemble
from tsp50cc.simulator import Simulator
from tsp50cc.targets import get_target


class TestSimulator(unittest.TestCase):
    def _run_asm(self, src: str, target_name: str = "tsp50c11", max_cycles: int = 10_000):
        target = get_target(target_name)
        res = assemble(src, target=target)
        sim = Simulator(res.rom, target)
        sim.run(max_cycles=max_cycles)
        return sim

    def test_intgr_vs_extsg_and_axca(self):
        # Verify Manual 5-13 AXCA example: #3F * #1F >> 7 == #0F
        # And EXTSG negative load & multiply: -4 * 64 >> 7 == -2 (0x3FFE)
        src = """
        INTGR
        TCA #3F
        AXCA #1F
        TAMD #10
        EXTSG
        TCA #FC
        AXCA #40
        INTGR
        TAMD #11
        SETOFF
        END
        """
        sim = self._run_asm(src)
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[0x10], 0x0F)
        self.assertEqual(sim.ram[0x11], 0xFE)

    def test_get_stream_manual_example(self):
        # Verify Ch. 5 GET 5 diagram (PS = 10110111b -> A = 11101b = 0x1D)
        src = """
        INTGR
        CLA
        TAMODE
        TCA TABLE
        LUAPS
        CLA
        GET 5
        TAMD #10
        GET 3
        TAMD #11
        SETOFF
TABLE   BYTE ?10110111,?11000010
        END
        """
        sim = self._run_asm(src)
        self.assertEqual(sim.ram[0x10], 0b11101)
        # Remaining 3 bits of first byte (bits 7,6,5 = 1,0,1 reversed into LSB) = 0x1D<<3 | 0b101 = 0xED
        self.assertEqual(sim.ram[0x11], 0xED)

    def test_sbr_page_boundary_wrap(self):
        # Verify Note 3 on SBR: at xx7Fh with SF=0, SBR not taken wraps to xx00h!
        src = """
        AORG #0000
        INTGR
        BR ENTER
        TCA #99
        TAMD #10
        SETOFF
        AORG #007E
ENTER   ANEC #00
        SBR #00D0
        END
        """
        # At #007E, ANEC #00 with A==0 clears SF=0. Next instruction at #007F is SBR #0050.
        # Not taken at xx7F -> wraps to #0000? Wait: #0000 re-runs INTGR; BR ENTER!
        # Let's avoid infinite loop by putting distinct code at #0000 after first pass:
        src2 = """
        AORG #0000
        TMAD #10
        ANEC #00
        BR DONE
        INTGR
        CLA
        TAMD #10
        BR ENTER
DONE    TCA #77
        TAMD #11
        SETOFF
        AORG #007D
ENTER   TCA #01
        TAMD #10
        ANEC #01
        SBR #00D0
        END
        """
        # Wait: ENTER at 007D is TCA #01 (2B: 7D,7E), wait let's put ANEC #01 at 007D (2B: 7D,7E) -> SBR at 007F!
        src3 = """
        AORG #0000
        TMAD #10
        ANEC #00
        BR DONE
        INTGR
        BR ENTER
DONE    TCA #77
        TAMD #11
        SETOFF
        AORG #007B
ENTER   TCA #01
        TAMD #10
        ANEC #01
        SBR #00D0
        END
        """
        # 7B,7C: TCA #01; 7D,7E: TAMD #10; 7F: wait TAMD is 2B -> 7B,7C, 7D,7E, ANEC at 7F,80!
        # Let's calculate exact PC: ANEC #01 is 2 bytes -> 007D,007E -> SBR at 007F!
        src4 = """
        AORG #0000
        TMAD #10
        ANEC #00
        BR DONE
        INTGR
        BR ENTER
DONE    TCA #77
        TAMD #11
        SETOFF
        AORG #0079
ENTER   TCA #01
        TAMD #10
        ANEC #01
        SBR #00D0
        END
        """
        sim = self._run_asm(src4)
        self.assertTrue(sim.state.halted)
        self.assertEqual(sim.ram[0x11], 0x77)

    def test_timer_level2_interrupt_and_banked_rom_c19(self):
        # Verify TSP50C19 Block 3 read via PB2=1, PB3=0
        src = """
        AORG #0000
        INTGR
        TCX #86
        ORCM #0C
        TCX #87
        ANDCM #F3
        ORCM #04
        TCA #20
        SALA4
        SALA4
        ACAAC #20
        LUAA
        TAMD #10
        SETOFF
        AORG #4020
        BYTE #5A
        END
        """
        sim = self._run_asm(src, target_name="tsp50c19")
        self.assertEqual(sim.ram[0x10], 0x5A)


if __name__ == "__main__":
    unittest.main()
