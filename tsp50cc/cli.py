"""Command-line interface and end-to-end compilation pipeline for tsp50cc."""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from . import __version__
from .assembler import AssemblerError, AssemblyResult, assemble
from .codegen import CodegenError, CodeGenerator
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
        description="C compiler targeting TI TSP50C0x/1x family (ASM10 assembly output)",
    )
    parser.add_argument("input", nargs="?", help="Input C source file (.c)")
    parser.add_argument(
        "-t",
        "--target",
        default=DEFAULT_TARGET,
        choices=sorted(TARGETS),
        help=f"Target TSP50C variant (default: {DEFAULT_TARGET})",
    )
    parser.add_argument("-o", "--output", help="Output .asm file path")
    parser.add_argument("-I", "--include", action="append", default=[], help="Add include directory")
    parser.add_argument("-D", "--define", action="append", default=[], help="Define preprocessor macro")
    parser.add_argument("--bin", action="store_true", help="Also assemble into .bin ROM image and .lst listing")
    parser.add_argument("--sim", action="store_true", help="Assemble and run inside the built-in hardware simulator")
    parser.add_argument("--max-cycles", type=int, default=100_000, help="Max cycles for --sim (default: 100000)")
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

    if not args.input:
        parser.error("Input C source file is required unless --list-targets is specified")

    in_path = Path(args.input)
    if not in_path.is_file():
        print(f"tsp50cc: error: file not found: {in_path}", file=sys.stderr)
        return 1

    defines = dict(_parse_define(d) for d in args.define)
    out_asm = Path(args.output) if args.output else in_path.with_suffix(".asm")
    need_asm = args.bin or args.sim or args.verbose

    try:
        result = compile_c(
            in_path.read_text(encoding="utf-8"),
            target_name=args.target,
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
        sim = Simulator(result.assembly.rom, result.target)
        st = sim.run(max_cycles=args.max_cycles)
        print(
            f"SIM[{result.target.name}] halted={st.halted} cycles={st.cycles} "
            f"A=0x{st.a:04X} (A8={st.a & 0xFF}) B=0x{st.b:04X} X=0x{st.x:02X} "
            f"PA_DOR=0x{st.pa_dor:02X} PB_DOR=0x{st.pb_dor:02X}"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
