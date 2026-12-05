"""C compiler, TI ASM10 assembler, disassembler/decompiler, and simulator for the TSP50C0x/1x family."""

from .audio_tool import (
    EncodedClip,
    build_extrom_image,
    convert_audio_file,
    dac_log_to_pcm8,
    format_asm_table,
    format_c_header,
    format_extrom_header,
    write_wav,
)
from .assembler import AssemblyResult, assemble
from .decompiler import DecompileResult, DisassemblyResult, decompile_rom, disassemble_rom
from .extrom_compiler import (
    ExtRomCompileError,
    ExtRomCompileOutput,
    build_bootloader_rom,
    compile_c_to_extrom,
    pack_extrom_indirect,
)
from .simulator import SimState, Simulator
from .targets import DEFAULT_TARGET, TARGETS, TargetSpec, get_target

__version__ = "0.1.0"

__all__ = [
    "AssemblyResult",
    "DEFAULT_TARGET",
    "DecompileResult",
    "DisassemblyResult",
    "EncodedClip",
    "ExtRomCompileError",
    "ExtRomCompileOutput",
    "SimState",
    "Simulator",
    "TARGETS",
    "TargetSpec",
    "__version__",
    "assemble",
    "build_bootloader_rom",
    "build_extrom_image",
    "compile_c_to_extrom",
    "convert_audio_file",
    "dac_log_to_pcm8",
    "decompile_rom",
    "disassemble_rom",
    "format_asm_table",
    "format_c_header",
    "format_extrom_header",
    "get_target",
    "pack_extrom_indirect",
    "write_wav",
]
