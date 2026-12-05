"""Tests for hardware audio synthesizer library (<synth.h>) and examples/synth_demo.c."""

from pathlib import Path
import unittest

from tsp50cc import Simulator, dac_log_to_pcm8
from tsp50cc.cli import compile_c
from tsp50cc.extrom_compiler import build_bootloader_rom, compile_c_to_extrom


ROOT = Path(__file__).resolve().parents[1]


class TestSynth(unittest.TestCase):
    def test_zero_overhead_when_unused(self) -> None:
        hello_src = (ROOT / "examples" / "hello_world.c").read_text(encoding="utf-8")
        out = compile_c(hello_src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        self.assertEqual(out.assembly.byte_count, 99)
        self.assertEqual(out.ram.total_bytes_used, 8)

    def test_lpc_ram_pitch_excitation_and_rom_streaming(self) -> None:
        src = r"""
        #include <tsp50c.h>
        volatile uint8_t rd_slot2, rd_slot15;
        uint8_t hi_buf[4];
        uint8_t lo_buf[4];

        const uint8_t lpc_frames[20] = {
            /* Frame 0: pitch=0x0321, excit=0x15AA, slots 0..2 */
            0x03, 0x21, 0x15, 0xAA,  0x01, 0x10,  0x02, 0x20,  0x03, 0x30,
            /* Frame 1: pitch=0x0412, excit=0x2B55, slots 0..2 */
            0x04, 0x12, 0x2B, 0x55,  0x0C, 0x99,  0x0D, 0x88,  0x0E, 0x77,
        };

        void main(void) {
            synth_init(0);
            synth_ram_write(SYNTH_SLOT_K1, 0x0A, 0x5C);
            synth_ram_write(SYNTH_SLOT_USER3, 0x07, 0xE1);
            rd_slot2 = synth_ram_read_lo8(SYNTH_SLOT_K1);
            rd_slot15 = synth_ram_read_lo8(SYNTH_SLOT_USER3);

            hi_buf[0] = 0x05; lo_buf[0] = 0x11;
            hi_buf[1] = 0x06; lo_buf[1] = 0x22;
            synth_load_params(SYNTH_SLOT_K2, 2, hi_buf, lo_buf);

            synth_set_pitch14(0, 0x12, 0x34);
            synth_set_excitation14(0, 0x21, 0x43);

            SYNTH_PLAY_ROM_LPC(lpc_frames, 2, 3, 1, 0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=200_000)
        self.assertTrue(st.halted)

        sym = out.assembly.symbols
        self.assertEqual(sim.ram[sym["RD_SLOT2"]], 0x5C)
        self.assertEqual(sim.ram[sym["RD_SLOT15"]], 0xE1)

        # Frame 1 overwrote slots 0..2, slot 3..4 hold K2/K3 loaded earlier, slot 15 holds 0x7E1
        self.assertEqual(sim.ram[0x00], 0xC99)
        self.assertEqual(sim.ram[0x01], 0xD88)
        self.assertEqual(sim.ram[0x02], 0xE77)
        self.assertEqual(sim.ram[0x03], 0x511)
        self.assertEqual(sim.ram[0x04], 0x622)
        self.assertEqual(sim.ram[0x0F], 0x7E1)

        self.assertEqual(st.pitch_reg, 0x0412)
        self.assertEqual(st.excitation_reg, 0x2B55)
        self.assertEqual(sim.synth_log, [0x1234, 0x2143, 0x15AA, 0x0321, 0x2B55, 0x0412])

        # Verify synth_init zeroed DAC and left clean standby mode after LPC playback
        self.assertEqual(st.mode & 0x06, 0x00)
        self.assertEqual(sim.dac_log, [0])

    def test_dac_waveforms_decay_and_sweep(self) -> None:
        src = r"""
        #include <tsp50c.h>
        void main(void) {
            synth_pcm_enable(0);
            synth_dac_write12(0x01, 0xE0); /* +480 (+120 << 2) */
            synth_dac_write_s8((uint8_t)(-100));
            synth_dac_silence();

            synth_tone_square(0, 3, 60, 0);
            synth_tone_tri(30, 0, 1, 60, 0);
            synth_tone_saw(40, 0, 1, 60, 0);
            synth_tone_decay(0, 100, 25, 1, 0);
            synth_sweep(6, 2, 2, 1, 50, 0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=300_000)
        self.assertTrue(st.halted)

        # Raw 12-bit write + s8(-100) + silence at the start
        self.assertEqual(sim.dac_log[0], 0x1E0)
        pcm = dac_log_to_pcm8(sim.dac_log)
        self.assertEqual(pcm[1], -100)
        self.assertEqual(pcm[2], 0)

        # Square wave: 3 cycles of [+60, -60] + silence 0
        sq = pcm[3:10]
        self.assertEqual(sq, [60, -60, 60, -60, 60, -60, 0])

        # Triangle wave (step=30, peak=60): 30, 60, 30, 0, -30, -60, -30, 0, silence 0
        tri = pcm[10:19]
        self.assertEqual(tri, [30, 60, 30, 0, -30, -60, -30, 0, 0])

        # Sawtooth wave (step=40, peak=60 -> off=0,40,80,120): -60, -20, +20, +60, silence 0
        saw = pcm[19:24]
        self.assertEqual(saw, [-60, -20, 20, 60, 0])

        # Decay wave (100, step 25): +100, -100, +75, -75, +50, -50, +25, -25, 0
        dec = pcm[24:33]
        self.assertEqual(dec, [100, -100, 75, -75, 50, -50, 25, -25, 0])

        # Sweep (periods 6, 4, 2 -> 3 cycles * 2 + silence 0 = 7 samples)
        swp = pcm[33:]
        self.assertEqual(swp, [50, -50, 50, -50, 50, -50, 0])

    def test_lfsr_noise_notes_and_rom_melody(self) -> None:
        src = r"""
        #include <tsp50c.h>
        volatile uint8_t hp_c4, hp_c5, hp_c6, hp_rest;

        const uint8_t tune[6] = {
            SYNTH_NOTE_C5, 2,
            SYNTH_NOTE_REST, 1,
            SYNTH_NOTE_G5, 2,
        };

        void main(void) {
            hp_c4 = synth_note_half_period(SYNTH_NOTE_C4);
            hp_c5 = synth_note_half_period(SYNTH_NOTE_C5);
            hp_c6 = synth_note_half_period(SYNTH_NOTE_C6);
            hp_rest = synth_note_half_period(SYNTH_NOTE_REST);

            synth_noise(20, 1, 1, 0);
            synth_play_note(SYNTH_NOTE_A4, 2, 70, 0);
            SYNTH_PLAY_MELODY_ROM(tune, 3, 80, 0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=300_000)
        self.assertTrue(st.halted)

        sym = out.assembly.symbols
        self.assertEqual(sim.ram[sym["HP_C4"]], 96)
        self.assertEqual(sim.ram[sym["HP_C5"]], 48)
        self.assertEqual(sim.ram[sym["HP_C6"]], 24)
        self.assertEqual(sim.ram[sym["HP_REST"]], 0)

        pcm = dac_log_to_pcm8(sim.dac_log)
        # Noise: 20 LFSR samples in [-64, +63] + silence 0
        noise = pcm[:20]
        self.assertEqual(len(noise), 20)
        self.assertGreater(len(set(noise)), 5)
        self.assertTrue(all(-64 <= v <= 63 for v in noise))
        self.assertEqual(pcm[20], 0)

        # Single note A4: 2 cycles (+70, -70, +70, -70) + silence 0
        self.assertEqual(pcm[21:26], [70, -70, 70, -70, 0])

        # Melody: C5 (2 cycles) + REST (0) + G5 (2 cycles) + trailing 0
        self.assertEqual(pcm[26:], [80, -80, 80, -80, 0, 80, -80, 80, -80, 0])

    def test_synth_demo_example_and_extrom_app(self) -> None:
        demo_src = (ROOT / "examples" / "synth_demo.c").read_text(encoding="utf-8")
        out = compile_c(demo_src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=500_000)
        self.assertTrue(st.halted)
        self.assertEqual(st.pitch_reg, 0x0360)
        self.assertEqual(st.excitation_reg, 0x0820)
        pcm = dac_log_to_pcm8(sim.dac_log)
        self.assertGreater(len(pcm), 50)
        self.assertEqual(pcm[-1], 0)

        # Also verify <synth.h> works inside an external ROM bytecode application (--extrom-app)
        ext_src = r"""
        #include <tsp50c.h>
        uint8_t hi[2];
        uint8_t lo[2];

        const uint8_t melody[4] = {
            SYNTH_NOTE_C5, 1,
            SYNTH_NOTE_G5, 1,
        };

        void main(void) {
            synth_init(0);
            hi[0] = 0x03; lo[0] = 0x21;
            hi[1] = 0x09; lo[1] = 0x42;
            synth_load_params(1, 2, hi, lo);
            synth_set_pitch14(0, 0x05, 0x67);
            synth_tone_square(0, 2, 50, 0);
            synth_noise(6, 0, 1, 0);
            SYNTH_PLAY_MELODY_ROM(melody, 2, 70, 0);
        }
        """
        boot = build_bootloader_rom("tsp50c11")
        app = compile_c_to_extrom(ext_src, target_name="tsp50c11")
        assert boot.assembly is not None
        sim_ext = Simulator(boot.assembly.rom, app.target, ext_rom=bytes(app.rom))
        st_ext = sim_ext.run(max_cycles=1_500_000)
        self.assertTrue(st_ext.halted)
        self.assertEqual(st_ext.a & 0xFF, 0)
        self.assertEqual(sim_ext.ram[0x01], 0x321)
        self.assertEqual(sim_ext.ram[0x02], 0x942)
        self.assertEqual(st_ext.pitch_reg, 0x0567)

        ext_pcm = dac_log_to_pcm8(sim_ext.dac_log)
        # init(0) + square(50,-50,50,-50,0) + noise(6+0) + melody(70,-70,70,-70,0)
        self.assertEqual(ext_pcm[0:6], [0, 50, -50, 50, -50, 0])
        self.assertEqual(len(set(ext_pcm[6:12])), 6)
        self.assertEqual(ext_pcm[12:], [0, 70, -70, 70, -70, 0])


if __name__ == "__main__":
    unittest.main()
