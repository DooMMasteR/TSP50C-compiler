"""Tests for <audio.h>, audio converter tooling, INT1_PCM, and ROM/EXTROM sample playback."""

import contextlib
import io
import math
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave

from tsp50cc import (
    Simulator,
    build_extrom_image,
    convert_audio_file,
    dac_log_to_pcm8,
    format_asm_table,
    format_c_header,
    format_extrom_header,
    write_wav,
)
from tsp50cc.audio_tool import AudioConvertError, decode_dpcm4, decode_pcm8, main as audio_cli_main
from tsp50cc.cli import compile_c, main as cli_main


def _make_wav(path: Path, samples_f: list[float], rate: int = 16000, channels: int = 1, sampwidth: int = 2) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(rate)
        frames = bytearray()
        for s in samples_f:
            s = max(-1.0, min(1.0, s))
            for _ in range(channels):
                if sampwidth == 1:
                    u = max(0, min(255, int(round(s * 127.0 + 128.0))))
                    frames.append(u)
                elif sampwidth == 2:
                    v = max(-32768, min(32767, int(round(s * 32767.0))))
                    frames.extend(struct.pack("<h", v))
                elif sampwidth == 3:
                    v = max(-8388608, min(8388607, int(round(s * 8388607.0))))
                    u = v & 0xFFFFFF
                    frames.extend(bytes((u & 0xFF, (u >> 8) & 0xFF, (u >> 16) & 0xFF)))
        wf.writeframes(bytes(frames))


class TestAudio(unittest.TestCase):
    def test_wav_conversion_resampling_pcm8_and_dpcm4_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # 22050 Hz stereo 16-bit sine wave -> 8000 Hz mono normalized to +-120
            sr = 22050
            dur = 0.04
            n = int(sr * dur)
            wave_f = [0.5 * math.sin(2.0 * math.pi * 440.0 * i / sr) for i in range(n)]
            wav_path = tmp_dir / "tone.wav"
            _make_wav(wav_path, wave_f, rate=sr, channels=2, sampwidth=2)

            clip_p8 = convert_audio_file(wav_path, codec="pcm8", target_rate=8000)
            self.assertEqual(clip_p8.symbol, "TONE")
            self.assertEqual(clip_p8.sample_rate, 8000)
            self.assertEqual(len(clip_p8.data), clip_p8.num_samples)
            decoded_p8 = decode_pcm8(clip_p8.data)
            self.assertEqual(max(abs(x) for x in decoded_p8), 120)

            clip_d4 = convert_audio_file(wav_path, codec="dpcm4", target_rate=8000)
            self.assertEqual(clip_d4.num_samples, clip_p8.num_samples)
            self.assertEqual(len(clip_d4.data), (clip_d4.num_samples + 1) // 2)
            decoded_d4 = decode_dpcm4(clip_d4.data, num_samples=clip_d4.num_samples)
            self.assertEqual(len(decoded_d4), clip_d4.num_samples)
            # Smooth 440 Hz @ 8kHz tracks closely with DPCM4
            max_err = max(abs(a - b) for a, b in zip(decoded_p8, decoded_d4))
            self.assertLess(max_err, 25)

            # Verify 8-bit and 24-bit WAV loading + silence trimming
            wav8 = tmp_dir / "u8.wav"
            _make_wav(wav8, [0.0] * 20 + [0.8, -0.8, 0.4] + [0.0] * 20, rate=8000, sampwidth=1)
            clip_trim = convert_audio_file(wav8, codec="pcm8", target_rate=8000, trim=True)
            self.assertEqual(clip_trim.num_samples, 3)

            wav24 = tmp_dir / "s24.wav"
            _make_wav(wav24, [0.0, 0.5, -0.5, 0.0], rate=8000, sampwidth=3)
            clip24 = convert_audio_file(wav24, codec="pcm8", target_rate=8000)
            self.assertEqual(decode_pcm8(clip24.data), [0, 120, -120, 0])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_ffmpeg_decodes_non_wav_audio_format(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_wav = tmp_dir / "src.wav"
            src_flac = tmp_dir / "src.flac"
            sr = 16000
            samples = [0.75 * math.sin(2.0 * math.pi * 500.0 * i / sr) for i in range(400)]
            _make_wav(src_wav, samples, rate=sr, sampwidth=2)
            proc = subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(src_wav), str(src_flac)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

            clip = convert_audio_file(src_flac, codec="pcm8", target_rate=8000)
            self.assertEqual(clip.num_samples, 200)
            self.assertEqual(max(abs(x) for x in decode_pcm8(clip.data)), 120)

    def test_play_internal_rom_pcm8_over_256_bytes_and_dpcm4_in_simulator(self):
        # Generate >256-byte audio sample (320 samples) and verify full ROM playback in Simulator
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_path = tmp_dir / "chime.wav"
            sr = 8000
            samples = [0.9 * math.sin(2.0 * math.pi * 400.0 * i / sr) for i in range(320)]
            _make_wav(wav_path, samples, rate=sr, sampwidth=2)

            clip_p8 = convert_audio_file(wav_path, symbol="CHIME8", codec="pcm8", target_rate=8000)
            clip_d4 = convert_audio_file(wav_path, symbol="CHIME4", codec="dpcm4", target_rate=8000)
            hdr_path = tmp_dir / "chime_audio.h"
            hdr_path.write_text(format_c_header([clip_p8, clip_d4]), encoding="utf-8")

            c_src = """
            #include <tsp50c.h>
            #include "chime_audio.h"

            void main(void) {
                AUDIO_PLAY_ROM_PCM8(CHIME8_DATA, CHIME8_LEN, 0);
                AUDIO_PLAY_ROM_DPCM4(CHIME4_DATA, CHIME4_SAMPLES, 0);
            }
            """
            out = compile_c(c_src, target_name="tsp50c11", include_dirs=[tmp_dir], do_assemble=True)
            assert out.assembly is not None
            sim = Simulator(out.assembly.rom, out.target)
            st = sim.run(max_cycles=400_000)
            self.assertTrue(st.halted)

            # 320 PCM8 + silence + 320 DPCM4 + silence = 642 DAC writes
            expected_p8 = decode_pcm8(clip_p8.data)
            expected_d4 = decode_dpcm4(clip_d4.data, num_samples=clip_d4.num_samples)
            got = dac_log_to_pcm8(sim.dac_log)
            self.assertEqual(len(got), 320 + 1 + 320 + 1)
            self.assertEqual(got[:320], expected_p8)
            self.assertEqual(got[320], 0)
            self.assertEqual(got[321:641], expected_d4)
            self.assertEqual(got[641], 0)

    def test_play_extrom_pcm8_and_dpcm4_multi_clip_bank(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav1 = tmp_dir / "sfx_a.wav"
            wav2 = tmp_dir / "sfx_b.wav"
            _make_wav(wav1, [math.sin(2.0 * math.pi * 600.0 * i / 8000) for i in range(45)], rate=8000)
            _make_wav(wav2, [0.8 * math.cos(2.0 * math.pi * 350.0 * i / 8000) for i in range(51)], rate=8000)

            ext_bin = tmp_dir / "soundbank.bin"
            ext_hdr = tmp_dir / "soundbank.h"
            rc = cli_main([
                "--audio",
                str(wav1),
                str(wav2),
                "--audio-format", "extrom",
                "--audio-codec", "dpcm4",
                "--rate", "8000",
                "-o", str(ext_bin),
                "--header", str(ext_hdr),
            ])
            self.assertEqual(rc, 0)

            # Also test single PCM8 extrom playback and multi-clip DPCM4 bank
            clip1_p8 = convert_audio_file(wav1, symbol="P8_A", codec="pcm8", target_rate=8000)
            clip2_d4 = convert_audio_file(wav2, symbol="D4_B", codec="dpcm4", target_rate=8000)
            rom_bytes, placed = build_extrom_image([clip1_p8, clip2_d4], align_words=True)
            self.assertEqual(placed[0].addr, 0)
            self.assertEqual(placed[1].addr % 2, 0)

            mix_hdr = tmp_dir / "mix_bank.h"
            mix_hdr.write_text(format_extrom_header(placed), encoding="utf-8")

            c_src = """
            #include <tsp50c.h>
            #include "mix_bank.h"

            void main(void) {
                audio_play_extrom_pcm8(P8_A_ADDR_HI, P8_A_ADDR_LO, P8_A_LEN_HI, P8_A_LEN_LO, 0);
                audio_play_extrom_dpcm4(D4_B_ADDR_HI, D4_B_ADDR_LO, D4_B_SAMPLES_HI, D4_B_SAMPLES_LO, 0);
            }
            """
            out = compile_c(c_src, target_name="tsp50c11", include_dirs=[tmp_dir], do_assemble=True)
            assert out.assembly is not None
            sim = Simulator(out.assembly.rom, out.target, ext_rom=rom_bytes)
            st = sim.run(max_cycles=300_000)
            self.assertTrue(st.halted)

            got = dac_log_to_pcm8(sim.dac_log)
            exp1 = decode_pcm8(clip1_p8.data)
            exp2 = decode_dpcm4(clip2_d4.data, num_samples=clip2_d4.num_samples)
            self.assertEqual(got[:45], exp1)
            self.assertEqual(got[45], 0)
            self.assertEqual(got[46:97], exp2)
            self.assertEqual(got[97], 0)

    def test_pcm_level1_interrupt_30_cycle_rate_in_simulator(self):
        src = """
        #include <tsp50c.h>

        const uint8_t WAVE[4] = {0x00, 0x40, 0x00, 0xC0};
        volatile uint8_t idx = 0;
        volatile uint8_t irq_count = 0;

        __interrupt(INT1_PCM) void on_pcm(void) {
            if (idx < 4) {
                audio_dac_write_pcm8(WAVE[idx]);
                idx++;
            }
            irq_count++;
        }

        void main(void) {
            audio_pcm_start(MODE_ENA1);
            while (irq_count < 4) {
                __nop();
            }
            audio_pcm_stop(0);
        }
        """
        out = compile_c(src, target_name="tsp50c11", do_assemble=True)
        assert out.assembly is not None
        sim = Simulator(out.assembly.rom, out.target)
        st = sim.run(max_cycles=50_000)
        self.assertTrue(st.halted)
        self.assertGreaterEqual(sim.ram[out.assembly.symbols["IRQ_COUNT"]], 4)
        self.assertEqual(dac_log_to_pcm8(sim.dac_log[:4]), [0, 64, 0, -64])
        self.assertEqual(sim.dac_log[-1], 0)

    def test_audio_example_and_zero_overhead_on_hello_world(self):
        root = Path(__file__).resolve().parent.parent
        hello_out = compile_c((root / "examples" / "hello_world.c").read_text(), do_assemble=True)
        assert hello_out.assembly is not None
        self.assertEqual(hello_out.ram.total_bytes_used, 8)
        self.assertEqual(hello_out.assembly.byte_count, 99)

        audio_out = compile_c((root / "examples" / "audio_sample.c").read_text(), do_assemble=True)
        assert audio_out.assembly is not None
        sim = Simulator(audio_out.assembly.rom, audio_out.target)
        st = sim.run(max_cycles=100_000)
        self.assertTrue(st.halted)
        self.assertEqual(len(sim.dac_log), 17)
        self.assertEqual(dac_log_to_pcm8(sim.dac_log[:4]), [0, 45, 85, 112])

    def test_cli_audio_tool_c_asm_raw_and_wav_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            wav_in = tmp_dir / "123-beep.wav"
            _make_wav(wav_in, [0.0, 0.5, -0.5, 0.25], rate=8000)

            h_out = tmp_dir / "beep.h"
            asm_out = tmp_dir / "beep.asm"
            raw_out = tmp_dir / "beep.raw"

            self.assertEqual(audio_cli_main([str(wav_in), "-o", str(h_out)]), 0)
            h_text = h_out.read_text(encoding="utf-8")
            self.assertIn("SND_123_BEEP_DATA", h_text)
            self.assertIn("#define SND_123_BEEP_LEN", h_text)

            self.assertEqual(cli_main(["--audio", str(wav_in), "--audio-format", "asm", "--bit-reverse", "-o", str(asm_out)]), 0)
            self.assertIn("RBYTE", asm_out.read_text(encoding="utf-8"))

            self.assertEqual(audio_cli_main([str(wav_in), "-f", "raw", "-o", str(raw_out)]), 0)
            self.assertEqual(len(raw_out.read_bytes()), 4)

            wav_check = tmp_dir / "out.wav"
            write_wav(wav_check, decode_pcm8(raw_out.read_bytes()), 8000)
            self.assertTrue(wav_check.is_file())

            with self.assertRaises(AudioConvertError):
                convert_audio_file(tmp_dir / "missing.wav")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = audio_cli_main([str(wav_in)])
            self.assertEqual(rc, 0)
            self.assertIn("SND_123_BEEP_DATA", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
