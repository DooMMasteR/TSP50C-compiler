"""Command-line interface and end-to-end compilation pipeline for tsp50cc."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .audio_tool import (
    DEFAULT_SAMPLE_RATE,
    ENCODINGS as AUDIO_ENCODINGS,
    FORMATS as AUDIO_FORMATS,
    AudioConvertError,
    run_audio_cli,
)
from .assembler import AssemblerError, AssemblyResult, assemble
from .codegen import CodegenError, CodeGenerator
from .decompiler import DecompileError, decompile_rom, disassemble_rom
from .extrom_compiler import (
    ExtRomCompileError,
    build_bootloader_rom,
    compile_c_to_extrom,
    pack_extrom_indirect,
)
from .lexer import LexerError, tokenize
from .parser import ParseError, Parser
from .preprocessor import Preprocessor, PreprocessorError
from .ram_alloc import RamAllocationError, RamLayout, allocate_ram
from .sema import AnalyzedProgram, SemanticAnalyzer, SemanticError
from .simulator import Simulator
from .targets import DEFAULT_TARGET, TARGETS, TargetSpec, get_target


class CompileError(Exception):
    pass


@dataclass
class CompileOutput:
    target: TargetSpec
    asm: str
    program: AnalyzedProgram
    ram: RamLayout
    assembly: AssemblyResult | None = None
    warnings: list[str] | None = None


def compile_c(
    source: str,
    target_name: str = DEFAULT_TARGET,
    filename: str = "<input>.c",
    include_dirs: list[str | Path] | None = None,
    defines: dict[str, str] | None = None,
    do_assemble: bool = False,
) -> CompileOutput:
    """Compile C source string through preprocessing, parsing, sema, RAM alloc, codegen, and optional assembly."""
    target = get_target(target_name)

    pp_defines: dict[str, str] = {
        "__TSP50C__": "1",
        "__IO_BASE__": f"0x{target.io_base:02X}",
        "__RAM_START__": f"0x{target.ram_start:02X}",
        "__RAM_END__": f"0x{target.ram_end:02X}",
        "__ROM_SIZE__": str(target.rom_size),
    }
    if target.macro_name:
        pp_defines[target.macro_name] = "1"
    if defines:
        pp_defines.update(defines)

    inc_dirs: list[str | Path] = []
    src_path = Path(filename)
    if filename != "<input>.c" and src_path.parent.exists():
        inc_dirs.append(src_path.parent)
    if include_dirs:
        inc_dirs.extend(include_dirs)

    try:
        pp = Preprocessor(include_dirs=inc_dirs, defines=pp_defines)
        expanded = pp.preprocess(source, filename=filename)
        tokens = tokenize(expanded, filename=filename)
        tu = Parser(tokens).parse()
        analyzed = SemanticAnalyzer(tu, target).analyze()
        ram = allocate_ram(analyzed)
        asm = CodeGenerator(analyzed, ram).generate()
    except (PreprocessorError, LexerError, ParseError, SemanticError, RamAllocationError, CodegenError) as exc:
        raise CompileError(str(exc)) from exc

    warnings = list(analyzed.warnings)
    asm_res: AssemblyResult | None = None
    if do_assemble:
        try:
            asm_res = assemble(asm, target=target, filename=Path(filename).with_suffix(".asm").name)
            warnings.extend(asm_res.warnings)
        except AssemblerError as exc:
            raise CompileError(str(exc)) from exc

    return CompileOutput(
        target=target,
        asm=asm,
        program=analyzed,
        ram=ram,
        assembly=asm_res,
        warnings=warnings,
    )


def _parse_define(item: str) -> tuple[str, str]:
    if "=" in item:
        k, v = item.split("=", 1)
        return k.strip(), v.strip()
    return item.strip(), "1"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tsp50cc",
        description="C compiler, ASM10 assembler, decompiler, and simulator for TI TSP50C0x/1x",
    )
    parser.add_argument("inputs", nargs="*", help="Input C source (.c), raw ROM dump (.bin), or audio file(s) with --audio")
    parser.add_argument(
        "-t",
        "--target",
        default=None,
        choices=sorted(TARGETS),
        help=f"Target TSP50C variant (default: {DEFAULT_TARGET}, or inferred from ROM size)",
    )
    parser.add_argument("-o", "--output", help="Output file path (.asm, .c with --decompile, or .h/.bin with --audio)")
    parser.add_argument("-I", "--include", action="append", default=[], help="Add include directory")
    parser.add_argument("-D", "--define", action="append", default=[], help="Define preprocessor macro")
    parser.add_argument("--bin", action="store_true", help="Also assemble into .bin ROM image and .lst listing")
    parser.add_argument("--sim", action="store_true", help="Assemble and run inside the built-in hardware simulator")
    parser.add_argument("--max-cycles", type=int, default=100_000, help="Max cycles for --sim (default: 100000)")
    parser.add_argument("--ext-rom", help="External TSP60C18/81 ROM binary file to attach during --sim")
    parser.add_argument(
        "--extrom-app",
        action="store_true",
        help="Compile C source into an external ROM bytecode image (.bin) for extrom_loader",
    )
    parser.add_argument(
        "--extrom-ram",
        type=int,
        default=None,
        help="Override VM RAM limit in bytes for --extrom-app (must match bootloader EXTLDR_RAM_SIZE)",
    )
    parser.add_argument(
        "--extrom-indirect",
        action="store_true",
        help="Wrap --extrom-app output behind a TSP60C18/81 indirect pointer table",
    )
    parser.add_argument(
        "--extrom-slot",
        type=int,
        default=None,
        help="Indirect pointer table slot index for --extrom-app (implies --extrom-indirect)",
    )
    parser.add_argument("--disasm", action="store_true", help="Disassemble raw ROM dump (.bin) to TI ASM10")
    parser.add_argument("--decompile", action="store_true", help="Decompile raw ROM dump (.bin) to C")
    parser.add_argument("--audio", action="store_true", help="Convert input audio file(s) (WAV, MP3, etc.) to ROM format")
    parser.add_argument("--audio-format", choices=AUDIO_FORMATS, default=None, help="Audio ROM format: c, extrom, asm, or raw")
    parser.add_argument("--audio-codec", choices=AUDIO_ENCODINGS, default="pcm8", help="Audio codec: pcm8 or dpcm4 (default: pcm8)")
    parser.add_argument("--rate", type=int, default=DEFAULT_SAMPLE_RATE, help=f"Audio target sample rate in Hz (default: {DEFAULT_SAMPLE_RATE})")
    parser.add_argument("--name", help="Audio C/ASM symbol prefix (single input file)")
    parser.add_argument("--header", help="Companion C header path when emitting extrom .bin with --audio")
    parser.add_argument("--trim", action="store_true", help="Trim leading/trailing silence when converting audio")
    parser.add_argument("--no-normalize", action="store_true", help="Keep original amplitude when converting audio")
    parser.add_argument("--bit-reverse", action="store_true", help="Emit ASM10 RBYTE instead of BYTE with --audio-format asm")
    parser.add_argument("-v", "--verbose", action="store_true", help="Print RAM/ROM usage and warnings")
    parser.add_argument("--list-targets", action="store_true", help="List supported TSP50C targets and exit")
    parser.add_argument("--version", action="version", version=f"tsp50cc {__version__}")

    args = parser.parse_args(argv)

    if args.list_targets:
        for name in sorted(TARGETS):
            t = TARGETS[name]
            extra = " [LCD]" if t.has_lcd else (" [Banked 32K]" if t.banked_rom else "")
            print(
                f"{t.name:<10} ROM={t.rom_size // 1024:>2}KB  "
                f"RAM=0x{t.ram_start:02X}..0x{t.ram_end:02X} ({t.gp_ram_size}B)  "
                f"IO=0x{t.io_base:02X}{extra}"
            )
        return 0

    if args.audio:
        if not args.inputs:
            parser.error("--audio requires at least one input audio file")
        try:
            return run_audio_cli(
                args.inputs,
                output=args.output,
                fmt=args.audio_format,
                codec=args.audio_codec,
                rate=args.rate,
                name=args.name,
                header=args.header,
                trim=args.trim,
                no_normalize=args.no_normalize,
                bit_reverse=args.bit_reverse,
            )
        except AudioConvertError as exc:
            print(f"tsp50cc: error: {exc}", file=sys.stderr)
            return 1

    if len(args.inputs) != 1:
        parser.error("Input file is required unless --list-targets is specified")

    in_path = Path(args.inputs[0])
    if not in_path.is_file():
        print(f"tsp50cc: error: file not found: {in_path}", file=sys.stderr)
        return 1

    if args.extrom_app:
        target_name = args.target or DEFAULT_TARGET
        defines = dict(_parse_define(d) for d in args.define)
        out_bin = Path(args.output) if args.output else in_path.with_suffix(".ext.bin")
        try:
            ext_out = compile_c_to_extrom(
                in_path.read_text(encoding="utf-8"),
                target_name=target_name,
                filename=str(in_path),
                include_dirs=args.include,
                defines=defines,
                vm_ram_size=args.extrom_ram,
            )
        except ExtRomCompileError as exc:
            print(f"tsp50cc: {exc}", file=sys.stderr)
            return 1

        out_bin.parent.mkdir(parents=True, exist_ok=True)
        ext_rom_data = ext_out.rom
        slot = 0
        if args.extrom_indirect or args.extrom_slot is not None:
            slot = 0 if args.extrom_slot is None else args.extrom_slot
            if slot < 0 or slot > 127:
                print("tsp50cc: error: --extrom-slot must be in range 0..127", file=sys.stderr)
                return 1
            ext_rom_data = pack_extrom_indirect(ext_out.rom, slot=slot)
        out_bin.write_bytes(ext_rom_data)
        if ext_out.warnings:
            for w in ext_out.warnings:
                print(w, file=sys.stderr)
        if args.verbose:
            mode_info = f"indirect slot={slot}" if (args.extrom_indirect or args.extrom_slot is not None) else "direct"
            print(
                f"[{ext_out.target.name}] wrote {out_bin} | "
                f"ExtROM ({mode_info}): {len(ext_rom_data)} bytes (code={ext_out.code_bytes}, data={ext_out.data_bytes}) | "
                f"VM RAM: {ext_out.vm_ram_used}/{ext_out.vm_ram_limit} bytes",
                file=sys.stderr,
            )
        if args.sim:
            try:
                boot = build_bootloader_rom(
                    target_name=target_name,
                    base_hi=0,
                    base_lo=(slot * 2) if (args.extrom_indirect or args.extrom_slot is not None) else 0,
                    ram_size=args.extrom_ram,
                )
            except CompileError as exc:
                print(f"tsp50cc: {exc}", file=sys.stderr)
                return 1
            assert boot.assembly is not None
            sim = Simulator(boot.assembly.rom, ext_out.target, ext_rom=bytes(ext_rom_data))
            st = sim.run(max_cycles=args.max_cycles)
            print(
                f"SIM[{ext_out.target.name}+extrom-loader] halted={st.halted} cycles={st.cycles} "
                f"A=0x{st.a:04X} (A8={st.a & 0xFF}) B=0x{st.b:04X} X=0x{st.x:02X} "
                f"PA_DOR=0x{st.pa_dor:02X} PB_DOR=0x{st.pb_dor:02X}"
            )
        return 0

    if args.decompile or args.disasm:
        try:
            if in_path.suffix.lower() == ".c":
                compiled = compile_c(
                    in_path.read_text(encoding="utf-8"),
                    target_name=args.target or DEFAULT_TARGET,
                    filename=str(in_path),
                    include_dirs=args.include,
                    defines=dict(_parse_define(d) for d in args.define),
                    do_assemble=True,
                )
                assert compiled.assembly is not None
                rom_bytes = bytes(compiled.assembly.rom)
                target_arg: str | None = compiled.target.name
            else:
                rom_bytes = in_path.read_bytes()
                target_arg = args.target

            if args.decompile:
                dec = decompile_rom(rom_bytes, target=target_arg)
                text_out = dec.c_code
                summary = (
                    f"[{dec.target.name}] decompiled {len(rom_bytes)} bytes | "
                    f"functions={len(dec.functions)} | data_regions={len(dec.data_regions)}"
                )
            else:
                dis = disassemble_rom(rom_bytes, target=target_arg)
                text_out = dis.asm
                summary = (
                    f"[{dis.target.name}] disassembled {len(rom_bytes)} bytes | "
                    f"insns={len(dis.instructions)} | data_regions={len(dis.data_regions)}"
                )
        except (CompileError, DecompileError, ValueError) as exc:
            print(f"tsp50cc: {exc}", file=sys.stderr)
            return 1

        if args.output:
            out_path = Path(args.output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(text_out, encoding="utf-8")
            if args.verbose:
                print(f"{summary} -> {out_path}", file=sys.stderr)
        else:
            if args.verbose:
                print(summary, file=sys.stderr)
            print(text_out, end="")
        return 0

    target_name = args.target or DEFAULT_TARGET
    defines = dict(_parse_define(d) for d in args.define)
    out_asm = Path(args.output) if args.output else in_path.with_suffix(".asm")
    need_asm = args.bin or args.sim or args.verbose

    try:
        result = compile_c(
            in_path.read_text(encoding="utf-8"),
            target_name=target_name,
            filename=str(in_path),
            include_dirs=args.include,
            defines=defines,
            do_assemble=need_asm,
        )
    except CompileError as exc:
        print(f"tsp50cc: {exc}", file=sys.stderr)
        return 1

    out_asm.parent.mkdir(parents=True, exist_ok=True)
    out_asm.write_text(result.asm, encoding="utf-8")

    if result.warnings:
        for w in result.warnings:
            print(w, file=sys.stderr)

    if args.bin and result.assembly is not None:
        out_bin = out_asm.with_suffix(".bin")
        out_lst = out_asm.with_suffix(".lst")
        out_bin.write_bytes(result.assembly.rom)
        out_lst.write_text(result.assembly.listing, encoding="utf-8")

    if args.verbose and result.assembly is not None:
        print(
            f"[{result.target.name}] wrote {out_asm} | "
            f"ROM: {result.assembly.byte_count}/{result.target.rom_size} bytes | "
            f"GP RAM: {result.ram.total_bytes_used}/{result.target.gp_ram_size} bytes",
            file=sys.stderr,
        )

    if args.sim and result.assembly is not None:
        ext_rom_bytes: bytes | None = None
        if args.ext_rom:
            ext_path = Path(args.ext_rom)
            if not ext_path.is_file():
                print(f"tsp50cc: error: external ROM file not found: {ext_path}", file=sys.stderr)
                return 1
            ext_rom_bytes = ext_path.read_bytes()
        sim = Simulator(result.assembly.rom, result.target, ext_rom=ext_rom_bytes)
        st = sim.run(max_cycles=args.max_cycles)
        print(
            f"SIM[{result.target.name}] halted={st.halted} cycles={st.cycles} "
            f"A=0x{st.a:04X} (A8={st.a & 0xFF}) B=0x{st.b:04X} X=0x{st.x:02X} "
            f"PA_DOR=0x{st.pa_dor:02X} PB_DOR=0x{st.pb_dor:02X}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
