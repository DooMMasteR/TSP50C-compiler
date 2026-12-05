"""Audio conversion tooling and ROM audio utilities for TI TSP50C0x/1x."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import wave

ENCODINGS = ("pcm8", "dpcm4")
FORMATS = ("c", "extrom", "asm", "raw")
DPCM4_STEPS = (1, 2, 4, 7, 12, 20, 32, 48)
DEFAULT_SAMPLE_RATE = 8000
DEFAULT_PEAK = 120  # TI Manual §6.10.1: DAC linear range is +-480 (120 << 2)


class AudioConvertError(Exception):
    pass


@dataclass
class DecodedAudio:
    samples: list[float]  # Mono normalized floats in [-1.0, 1.0]
    sample_rate: int
    channels: int
    source_path: Path | None = None


@dataclass
class EncodedClip:
    name: str
    symbol: str
    codec: str
    sample_rate: int
    num_samples: int
    data: bytes
    addr: int = 0


def sanitize_symbol(name: str) -> str:
    stem = Path(name).stem
    sym = re.sub(r"[^A-Za-z0-9]+", "_", stem).strip("_").upper()
    if not sym:
        sym = "CLIP"
    if sym[0].isdigit():
        sym = f"SND_{sym}"
    return sym


def _decode_pcm_frames(raw: bytes, sampwidth: int, nchannels: int) -> list[float]:
    if nchannels <= 0:
        raise AudioConvertError("Audio stream has 0 channels")
    if sampwidth not in (1, 2, 3, 4):
        raise AudioConvertError(f"Unsupported WAV sample width: {sampwidth * 8}-bit")

    frame_size = sampwidth * nchannels
    nframes = len(raw) // frame_size
    if nframes == 0:
        return []

    mono: list[float] = []
    if sampwidth == 1:
        # 8-bit WAV is unsigned [0..255] centered at 128
        for i in range(0, nframes * frame_size, frame_size):
            acc = 0.0
            for ch in range(nchannels):
                acc += (raw[i + ch] - 128) / 128.0
            mono.append(acc / nchannels)
    elif sampwidth == 2:
        vals = struct.unpack(f"<{nframes * nchannels}h", raw[: nframes * frame_size])
        for f in range(nframes):
            base = f * nchannels
            mono.append(sum(vals[base : base + nchannels]) / (nchannels * 32768.0))
    elif sampwidth == 3:
        for i in range(0, nframes * frame_size, frame_size):
            acc = 0.0
            for ch in range(nchannels):
                off = i + ch * 3
                v = raw[off] | (raw[off + 1] << 8) | (raw[off + 2] << 16)
                if v & 0x800000:
                    v -= 0x1000000
                acc += v / 8388608.0
            mono.append(acc / nchannels)
    else:  # sampwidth == 4
        vals = struct.unpack(f"<{nframes * nchannels}i", raw[: nframes * frame_size])
        for f in range(nframes):
            base = f * nchannels
            mono.append(sum(vals[base : base + nchannels]) / (nchannels * 2147483648.0))
    return mono


def _read_wav(path: Path) -> DecodedAudio:
    with wave.open(str(path), "rb") as wf:
        if wf.getcomptype() != "NONE":
            raise AudioConvertError(f"Compressed WAV ({wf.getcomptype()}) requires ffmpeg")
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)
    samples = _decode_pcm_frames(raw, sampwidth, channels)
    return DecodedAudio(samples=samples, sample_rate=rate, channels=channels, source_path=path)


def load_audio(path: str | Path) -> DecodedAudio:
    """Load WAV natively, or decode other audio formats (MP3/OGG/FLAC/M4A/etc.) via ffmpeg."""
    p = Path(path)
    if not p.is_file():
        raise AudioConvertError(f"Audio file not found: {p}")

    if p.suffix.lower() == ".wav":
        try:
            return _read_wav(p)
        except (wave.Error, EOFError, AudioConvertError):
            pass

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise AudioConvertError(
            f"Cannot decode '{p.name}': uncompressed PCM WAV is supported natively, "
            "and 'ffmpeg' was not found on PATH for other formats"
        )

    with tempfile.TemporaryDirectory() as tmp:
        wav_tmp = Path(tmp) / "decoded.wav"
        cmd = [
            ffmpeg,
            "-y",
            "-v",
            "error",
            "-i",
            str(p),
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            str(wav_tmp),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not wav_tmp.is_file():
            detail = proc.stderr.strip() or f"exit code {proc.returncode}"
            raise AudioConvertError(f"ffmpeg failed decoding '{p}': {detail}")
        decoded = _read_wav(wav_tmp)
        decoded.source_path = p
        return decoded


def resample_audio(samples: list[float], src_rate: int, dst_rate: int) -> list[float]:
    """Resample mono float audio using anti-aliased windowed filtering when downsampling."""
    if src_rate <= 0 or dst_rate <= 0:
        raise AudioConvertError("Sample rates must be positive")
    if not samples or src_rate == dst_rate:
        return list(samples)

    n_src = len(samples)
    ratio = src_rate / dst_rate
    n_dst = max(1, int(round(n_src / ratio)))
    out: list[float] = []

    if ratio > 1.0:
        # Downsampling: triangular low-pass kernel of half-width `radius`
        radius = max(1.0, ratio)
        for i in range(n_dst):
            center = i * ratio
            lo = max(0, int(center - radius))
            hi = min(n_src - 1, int(center + radius))
            wsum = 0.0
            vsum = 0.0
            for j in range(lo, hi + 1):
                w = 1.0 - abs(j - center) / radius
                if w > 0.0:
                    wsum += w
                    vsum += w * samples[j]
            out.append(vsum / wsum if wsum > 0.0 else 0.0)
    else:
        # Upsampling / equal rate: linear interpolation
        for i in range(n_dst):
            pos = i * ratio
            idx = int(pos)
            frac = pos - idx
            if idx + 1 < n_src:
                out.append(samples[idx] * (1.0 - frac) + samples[idx + 1] * frac)
            else:
                out.append(samples[n_src - 1])
    return out


def trim_silence(samples: list[float], threshold: float = 0.01) -> list[float]:
    """Trim leading and trailing silence below `threshold`."""
    if not samples:
        return []
    start = 0
    while start < len(samples) and abs(samples[start]) < threshold:
        start += 1
    end = len(samples)
    while end > start and abs(samples[end - 1]) < threshold:
        end -= 1
    if start >= end:
        return [0.0]
    return samples[start:end]


def quantize_samples(
    samples: list[float],
    normalize: bool = True,
    peak: int = DEFAULT_PEAK,
) -> list[int]:
    """Scale float samples in [-1.0, 1.0] to signed 8-bit integers bounded by [-peak, peak]."""
    if not samples:
        raise AudioConvertError("Audio clip contains zero samples")
    peak = max(1, min(127, peak))
    max_abs = max(abs(x) for x in samples)
    scale = (peak / max_abs) if (normalize and max_abs > 0.0) else float(peak)
    out: list[int] = []
    for x in samples:
        q = int(round(x * scale))
        if q > peak:
            q = peak
        elif q < -peak:
            q = -peak
        out.append(q)
    return out


def encode_pcm8(samples: list[int]) -> bytes:
    """Encode signed 8-bit samples [-128..127] as two's complement bytes."""
    return bytes((max(-128, min(127, s)) & 0xFF) for s in samples)


def decode_pcm8(data: bytes) -> list[int]:
    """Decode two's complement PCM8 bytes back to signed integers [-128..127]."""
    return [(b - 256 if b >= 128 else b) for b in data]


def _dpcm4_step_biased(pred_biased: int, nibble: int) -> int:
    step = DPCM4_STEPS[nibble & 0x07]
    if nibble & 0x08:
        return 8 if pred_biased <= 8 + step else pred_biased - step
    return 248 if pred_biased >= 248 - step else pred_biased + step


def encode_dpcm4(samples: list[int]) -> bytes:
    """Closed-loop 4-bit DPCM encoder matching `audio_dpcm4_step` in <audio.h>."""
    pred_biased = 128  # 0 signed
    nibbles: list[int] = []
    for s in samples:
        target = max(-120, min(120, s)) + 128
        best_nib = 0
        best_pred = _dpcm4_step_biased(pred_biased, 0)
        best_err = abs(target - best_pred)
        for nib in range(1, 16):
            cand = _dpcm4_step_biased(pred_biased, nib)
            err = abs(target - cand)
            if err < best_err:
                best_err = err
                best_nib = nib
                best_pred = cand
        pred_biased = best_pred
        nibbles.append(best_nib)

    out = bytearray()
    for i in range(0, len(nibbles), 2):
        hi = nibbles[i]
        lo = nibbles[i + 1] if (i + 1) < len(nibbles) else 0
        out.append(((hi & 0x0F) << 4) | (lo & 0x0F))
    return bytes(out)


def decode_dpcm4(data: bytes, num_samples: int | None = None) -> list[int]:
    """Decode 4-bit DPCM bytes back to signed integers [-120..120], matching <audio.h>."""
    pred_biased = 128
    out: list[int] = []
    total = len(data) * 2 if num_samples is None else min(num_samples, len(data) * 2)
    for b in data:
        for nib in ((b >> 4) & 0x0F, b & 0x0F):
            if len(out) >= total:
                return out
            pred_biased = _dpcm4_step_biased(pred_biased, nib)
            out.append(pred_biased - 128)
    return out


def write_wav(path: str | Path, samples: list[int], sample_rate: int = DEFAULT_SAMPLE_RATE) -> None:
    """Write signed 8-bit integer samples [-128..127] as a 16-bit mono PCM WAV file."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    pcm16 = [max(-32768, min(32767, s * 256)) for s in samples]
    with wave.open(str(p), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(struct.pack(f"<{len(pcm16)}h", *pcm16))


def dac_log_to_pcm8(dac_log: list[int]) -> list[int]:
    """Convert Simulator `dac_log` 12-bit DAC entries back to signed 8-bit sample values."""
    out: list[int] = []
    for v in dac_log:
        v12 = v & 0xFFF
        signed12 = v12 - 0x1000 if (v12 & 0x800) else v12
        out.append(int(round(signed12 / 16.0)))
    return out


def convert_audio_file(
    path: str | Path,
    *,
    symbol: str | None = None,
    codec: str = "pcm8",
    target_rate: int = DEFAULT_SAMPLE_RATE,
    normalize: bool = True,
    peak: int = DEFAULT_PEAK,
    trim: bool = False,
) -> EncodedClip:
    """Load, resample, quantize, and encode an audio file into a TSP50C clip."""
    if codec not in ENCODINGS:
        raise AudioConvertError(f"Unknown audio codec '{codec}' (expected one of {ENCODINGS})")

    p = Path(path)
    decoded = load_audio(p)
    resampled = resample_audio(decoded.samples, decoded.sample_rate, target_rate)
    if trim:
        resampled = trim_silence(resampled)
    q = quantize_samples(resampled, normalize=normalize, peak=peak)
    encoded = encode_pcm8(q) if codec == "pcm8" else encode_dpcm4(q)
    sym = sanitize_symbol(symbol or p.stem)
    return EncodedClip(
        name=p.name,
        symbol=sym,
        codec=codec,
        sample_rate=target_rate,
        num_samples=len(q),
        data=encoded,
    )


def build_extrom_image(clips: list[EncodedClip], align_words: bool = True) -> tuple[bytes, list[EncodedClip]]:
    """Pack clips sequentially into a TSP60C18/81 external ROM binary (word-aligned by default)."""
    buf = bytearray()
    placed: list[EncodedClip] = []
    for clip in clips:
        if align_words and (len(buf) & 1):
            buf.append(0x00)
        addr = len(buf)
        buf.extend(clip.data)
        placed.append(
            EncodedClip(
                name=clip.name,
                symbol=clip.symbol,
                codec=clip.codec,
                sample_rate=clip.sample_rate,
                num_samples=clip.num_samples,
                data=clip.data,
                addr=addr,
            )
        )
    return bytes(buf), placed


def _format_c_bytes(data: bytes, cols: int = 12) -> list[str]:
    lines: list[str] = []
    for i in range(0, len(data), cols):
        chunk = ", ".join(f"0x{b:02X}" for b in data[i : i + cols])
        if i + cols < len(data):
            chunk += ","
        lines.append(f"    {chunk}")
    return lines


def format_c_header(clips: list[EncodedClip], guard: str = "_TSP50C_AUDIO_DATA_H_") -> str:
    """Format clips as a C header with `const uint8_t` ROM arrays and length/rate metadata."""
    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <tsp50c.h>",
        "",
    ]
    for clip in clips:
        s = clip.symbol
        fmt_macro = "AUDIO_FMT_PCM8" if clip.codec == "pcm8" else "AUDIO_FMT_DPCM4"
        nbytes = len(clip.data)
        lines.extend([
            f"/* Source: {clip.name} ({clip.codec}, {clip.sample_rate} Hz, {clip.num_samples} samples, {nbytes} bytes) */",
            f"#define {s}_FMT         {fmt_macro}",
            f"#define {s}_RATE        {clip.sample_rate}",
            f"#define {s}_SAMPLES     {clip.num_samples}",
            f"#define {s}_SAMPLES_HI  0x{(clip.num_samples >> 8) & 0xFF:02X}",
            f"#define {s}_SAMPLES_LO  0x{clip.num_samples & 0xFF:02X}",
            f"#define {s}_LEN         {nbytes}",
            f"#define {s}_LEN_HI      0x{(nbytes >> 8) & 0xFF:02X}",
            f"#define {s}_LEN_LO      0x{nbytes & 0xFF:02X}",
            f"const uint8_t {s}_DATA[{nbytes}] = {{",
            *_format_c_bytes(clip.data),
            "};",
            "",
        ])
    lines.append(f"#endif /* {guard} */")
    return "\n".join(lines) + "\n"


def format_extrom_header(clips: list[EncodedClip], guard: str = "_TSP50C_EXTROM_AUDIO_H_") -> str:
    """Format placed external ROM clips as a C header with TSP60C18/81 address/length constants."""
    lines = [
        f"#ifndef {guard}",
        f"#define {guard}",
        "",
        "#include <tsp50c.h>",
        "",
    ]
    for clip in clips:
        s = clip.symbol
        fmt_macro = "AUDIO_FMT_PCM8" if clip.codec == "pcm8" else "AUDIO_FMT_DPCM4"
        nbytes = len(clip.data)
        lines.extend([
            f"/* External ROM clip: {clip.name} @ 0x{clip.addr:04X} ({clip.codec}, {clip.sample_rate} Hz, {clip.num_samples} samples, {nbytes} bytes) */",
            f"#define {s}_FMT         {fmt_macro}",
            f"#define {s}_RATE        {clip.sample_rate}",
            f"#define {s}_ADDR_HI     0x{(clip.addr >> 8) & 0xFF:02X}",
            f"#define {s}_ADDR_LO     0x{clip.addr & 0xFF:02X}",
            f"#define {s}_SAMPLES     {clip.num_samples}",
            f"#define {s}_SAMPLES_HI  0x{(clip.num_samples >> 8) & 0xFF:02X}",
            f"#define {s}_SAMPLES_LO  0x{clip.num_samples & 0xFF:02X}",
            f"#define {s}_LEN         {nbytes}",
            f"#define {s}_LEN_HI      0x{(nbytes >> 8) & 0xFF:02X}",
            f"#define {s}_LEN_LO      0x{nbytes & 0xFF:02X}",
            "",
        ])
    lines.append(f"#endif /* {guard} */")
    return "\n".join(lines) + "\n"


def format_asm_table(clips: list[EncodedClip], bit_reverse: bool = False) -> str:
    """Format clips as TI ASM10 `BYTE` (or `RBYTE` for GET8 streaming) data tables."""
    directive = "RBYTE" if bit_reverse else "BYTE"
    lines = ["; Generated by tsp50cc audio converter"]
    for clip in clips:
        s = clip.symbol
        lines.append(f"; {clip.name}: {clip.codec}, {clip.sample_rate} Hz, {clip.num_samples} samples, {len(clip.data)} bytes")
        lines.append(f"{s}_LEN     EQU     #{len(clip.data) & 0xFFFF:04X}")
        lines.append(f"{s}_SMPS    EQU     #{clip.num_samples & 0xFFFF:04X}")
        for off in range(0, len(clip.data), 8):
            chunk = ",".join(f"#{b:02X}" for b in clip.data[off : off + 8])
            lbl = f"{s}_DATA" if off == 0 else ""
            lines.append(f"{lbl:<12}{directive:<8}{chunk}")
        lines.append("")
    return "\n".join(lines)


def _infer_format(out_path: Path | None, explicit: str | None) -> str:
    if explicit:
        return explicit
    if out_path is not None:
        ext = out_path.suffix.lower()
        if ext in (".h", ".c"):
            return "c"
        if ext in (".bin", ".rom"):
            return "extrom"
        if ext in (".asm", ".inc", ".s"):
            return "asm"
        if ext == ".raw":
            return "raw"
    return "c"


def _dedupe_symbols(clips: list[EncodedClip]) -> None:
    seen: dict[str, int] = {}
    for clip in clips:
        base = clip.symbol
        cnt = seen.get(base, 0) + 1
        seen[base] = cnt
        if cnt > 1:
            clip.symbol = f"{base}_{cnt}"


def run_audio_cli(
    inputs: list[str],
    *,
    output: str | None = None,
    fmt: str | None = None,
    codec: str = "pcm8",
    rate: int = DEFAULT_SAMPLE_RATE,
    name: str | None = None,
    header: str | None = None,
    trim: bool = False,
    no_normalize: bool = False,
    bit_reverse: bool = False,
    peak: int = DEFAULT_PEAK,
) -> int:
    if not inputs:
        raise AudioConvertError("At least one input audio file is required")
    if name and len(inputs) > 1:
        raise AudioConvertError("--name can only be used with a single input audio file")

    out_path = Path(output) if output else None
    resolved_fmt = _infer_format(out_path, fmt)
    if resolved_fmt not in FORMATS:
        raise AudioConvertError(f"Unsupported output format '{resolved_fmt}' (expected one of {FORMATS})")

    clips: list[EncodedClip] = []
    for inp in inputs:
        clips.append(
            convert_audio_file(
                inp,
                symbol=name,
                codec=codec,
                target_rate=rate,
                normalize=not no_normalize,
                peak=peak,
                trim=trim,
            )
        )
    _dedupe_symbols(clips)

    if resolved_fmt == "extrom":
        rom_bytes, placed = build_extrom_image(clips, align_words=True)
        if out_path is None:
            raise AudioConvertError("extrom format requires -o/--output <file.bin>")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(rom_bytes)
        if header:
            hdr_path = Path(header)
            hdr_path.parent.mkdir(parents=True, exist_ok=True)
            guard = f"_{sanitize_symbol(hdr_path.stem)}_H_"
            hdr_path.write_text(format_extrom_header(placed, guard=guard), encoding="utf-8")
        for c in placed:
            print(
                f"[extrom] {c.symbol}: addr=0x{c.addr:04X} samples={c.num_samples} "
                f"bytes={len(c.data)} codec={c.codec} rate={c.sample_rate}Hz",
                file=sys.stderr,
            )
        return 0

    if resolved_fmt == "raw":
        raw_bytes = b"".join(c.data for c in clips)
        if out_path is None:
            raise AudioConvertError("raw format requires -o/--output <file.raw>")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw_bytes)
        return 0

    if resolved_fmt == "c":
        guard = f"_{sanitize_symbol(out_path.stem)}_H_" if out_path else "_TSP50C_AUDIO_DATA_H_"
        text = format_c_header(clips, guard=guard)
    else:
        text = format_asm_table(clips, bit_reverse=bit_reverse)

    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text, encoding="utf-8")
        for c in clips:
            print(
                f"[{resolved_fmt}] {c.symbol}: samples={c.num_samples} "
                f"bytes={len(c.data)} codec={c.codec} rate={c.sample_rate}Hz -> {out_path}",
                file=sys.stderr,
            )
    else:
        print(text, end="")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tsp50cc-audio",
        description="Convert normal audio files (WAV, MP3, OGG, FLAC, etc.) into TSP50C0x/1x ROM format",
    )
    parser.add_argument("inputs", nargs="+", help="Input audio file(s)")
    parser.add_argument("-o", "--output", help="Output file (.h, .bin, .asm, or .raw)")
    parser.add_argument(
        "-f",
        "--format",
        dest="fmt",
        choices=FORMATS,
        default=None,
        help="Output ROM format (default: inferred from -o extension, or 'c')",
    )
    parser.add_argument(
        "-c",
        "--codec",
        choices=ENCODINGS,
        default="pcm8",
        help="Sample encoding: pcm8 (8-bit signed PCM) or dpcm4 (4-bit DPCM, 2x smaller)",
    )
    parser.add_argument("-r", "--rate", type=int, default=DEFAULT_SAMPLE_RATE, help="Target sample rate in Hz (default: 8000)")
    parser.add_argument("--name", help="C/ASM symbol prefix for single input file")
    parser.add_argument("--header", help="Companion C header path when emitting extrom .bin")
    parser.add_argument("--trim", action="store_true", help="Trim leading/trailing silence")
    parser.add_argument("--no-normalize", action="store_true", help="Preserve original amplitude instead of peak-normalizing")
    parser.add_argument("--peak", type=int, default=DEFAULT_PEAK, help="Peak 8-bit magnitude 1..127 (default: 120)")
    parser.add_argument("--bit-reverse", action="store_true", help="Emit ASM10 RBYTE instead of BYTE for LUAPS+GET8")

    args = parser.parse_args(argv)
    try:
        return run_audio_cli(
            args.inputs,
            output=args.output,
            fmt=args.fmt,
            codec=args.codec,
            rate=args.rate,
            name=args.name,
            header=args.header,
            trim=args.trim,
            no_normalize=args.no_normalize,
            bit_reverse=args.bit_reverse,
            peak=args.peak,
        )
    except AudioConvertError as exc:
        print(f"tsp50cc-audio: error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
