"""C-to-External-ROM Bytecode compiler for the TSP50C extrom_loader VM."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .ast_nodes import (
    AsmStmt,
    AssignExpr,
    BinaryExpr,
    BlockStmt,
    BreakStmt,
    CallExpr,
    CastExpr,
    ContinueStmt,
    CType,
    DoWhileStmt,
    EmptyStmt,
    Expr,
    ExprStmt,
    ForStmt,
    GotoStmt,
    IdentExpr,
    IfStmt,
    IndexExpr,
    IntLiteral,
    LabelStmt,
    ReturnStmt,
    SizeofExpr,
    Stmt,
    StringLiteral,
    SwitchStmt,
    TernaryExpr,
    TYPE_BOOL,
    TYPE_INT8,
    TYPE_UINT8,
    UnaryExpr,
    VarDecl,
    WhileStmt,
)
from .lexer import LexerError, tokenize
from .parser import ParseError, Parser
from .preprocessor import Preprocessor, PreprocessorError
from .sema import INTRINSICS, AnalyzedFunction, AnalyzedProgram, SemanticAnalyzer, SemanticError, Symbol
from .targets import DEFAULT_TARGET, TargetSpec, get_target


class ExtRomCompileError(Exception):
    pass


# 8-byte T5EL image header constants (must match include/extrom_loader.h)
EXTLDR_MAGIC = b"T5EL"
EXTLDR_VERSION = 0x01
EXTLDR_HEADER_SIZE = 8

# VM Opcodes (must match include/extrom_loader.h)
OP_HALT = 0x00
OP_NOP = 0x01
OP_PUSHC = 0x02
OP_POP = 0x03
OP_DUP = 0x04
OP_SWAP = 0x05
OP_OVER = 0x06

OP_LD = 0x10
OP_ST = 0x11
OP_LDI = 0x12
OP_STI = 0x13
OP_HW_RD = 0x18
OP_HW_WR = 0x19

OP_ADD = 0x20
OP_SUB = 0x21
OP_MUL = 0x22
OP_UDIV = 0x23
OP_UMOD = 0x24
OP_SDIV = 0x25
OP_SMOD = 0x26
OP_NEG = 0x27
OP_AND = 0x28
OP_OR = 0x29
OP_XOR = 0x2A
OP_NOT = 0x2B
OP_LNOT = 0x2C
OP_BOOL = 0x2D
OP_SHL = 0x2E
OP_USHR = 0x2F
OP_SSHR = 0x30

OP_EQ = 0x31
OP_NE = 0x32
OP_ULT = 0x33
OP_ULE = 0x34
OP_SLT = 0x35
OP_SLE = 0x36

OP_JMP = 0x40
OP_JZ = 0x41
OP_JNZ = 0x42
OP_CALL = 0x43
OP_RET = 0x44

OP_ROMRD = 0x50
OP_ROMRD_OFF = 0x51
OP_ADDR_HI = 0x52
OP_ADDR_LO = 0x53

OP_SET_MODE = 0x60
OP_SET_TIMER = 0x61
OP_GET_TIMER = 0x62
OP_SET_PRESC = 0x63
OP_SET_SYNTH = 0x64
OP_SET_SYNTH14 = 0x65
OP_SYNTH_WR12 = 0x66
OP_RAND = 0x67
OP_DAC_PCM8 = 0x68

OP_PLAY_PCM8 = 0x70
OP_PLAY_DPCM4 = 0x71

# Built-in <audio.h> helpers lowered to single native VM opcodes
_AUDIO_PLAY_PCM8_FUNCS = frozenset({"audio_play_rom_pcm8", "audio_play_extrom_pcm8"})
_AUDIO_PLAY_DPCM4_FUNCS = frozenset({"audio_play_rom_dpcm4", "audio_play_extrom_dpcm4"})


def default_vm_ram_size(target: TargetSpec) -> int:
    return 6 if target.gp_ram_size <= 48 else 48


@dataclass
class ExtRomCompileOutput:
    target: TargetSpec
    rom: bytearray
    program: AnalyzedProgram
    ram_addrs: dict[int, int]
    vm_ram_used: int
    vm_ram_limit: int
    code_bytes: int
    data_bytes: int
    warnings: list[str] = field(default_factory=list)


def allocate_vm_ram(program: AnalyzedProgram, vm_ram_limit: int, reserve_tmp: int = 1) -> tuple[dict[int, int], int, int]:
    """Overlay-allocate VM RAM slots [0..vm_ram_limit-1] across call tree."""
    cursor = 0
    tmp_slot = 0
    if reserve_tmp > 0:
        tmp_slot = cursor
        cursor += reserve_tmp

    sym_addrs: dict[int, int] = {}

    # 1. Globals & static locals
    for g in program.globals:
        sz = g.ctype.size_bytes()
        sym_addrs[g.sym_id] = cursor
        cursor += sz

    def frame_syms(af: AnalyzedFunction) -> list[Symbol]:
        return af.params + af.locals

    def frame_size(af: AnalyzedFunction) -> int:
        return sum(s.ctype.size_bytes() for s in frame_syms(af))

    # Build caller map over reachable functions only
    reachable_fns = {fn for fn, af in program.functions.items() if af.reachable_from_main}
    callers: dict[str, set[str]] = {fn: set() for fn in reachable_fns}
    for fn in reachable_fns:
        for callee in program.functions[fn].callees:
            if callee in callers:
                callers[callee].add(fn)

    indegree = {fn: len(cs) for fn, cs in callers.items()}
    queue = [fn for fn, deg in indegree.items() if deg == 0]
    topo: list[str] = []
    while queue:
        cur = queue.pop(0)
        topo.append(cur)
        for callee in program.functions[cur].callees:
            if callee in indegree:
                indegree[callee] -= 1
                if indegree[callee] == 0:
                    queue.append(callee)

    frame_offset: dict[str, int] = {}
    peak = cursor
    for fn in topo:
        af = program.functions[fn]
        if not af.reachable_from_main:
            continue
        if fn == "main":
            off = cursor
        else:
            parent_ends = [
                frame_offset[c] + frame_size(program.functions[c])
                for c in callers[fn]
                if c in frame_offset
            ]
            off = max(parent_ends) if parent_ends else cursor
        frame_offset[fn] = off
        end = off + frame_size(af)
        if end > peak:
            peak = end
        cur_off = off
        for sym in frame_syms(af):
            sym_addrs[sym.sym_id] = cur_off
            cur_off += sym.ctype.size_bytes()

    if peak > vm_ram_limit:
        raise ExtRomCompileError(
            f"ExtROM VM RAM overflow for {program.target.name}: program requires {peak} bytes "
            f"(limit {vm_ram_limit} bytes; override with EXTLDR_RAM_SIZE / --extrom-ram)"
        )
    return sym_addrs, peak, tmp_slot


def _is_volatile_ptr_expr(expr: Expr) -> bool:
    t = expr.inferred_type
    if t is None:
        return False
    if t.is_volatile:
        return True
    if t.base is not None and t.base.is_volatile:
        return True
    return False


class ExtRomCodegen:
    def __init__(self, program: AnalyzedProgram, ram_addrs: dict[int, int], tmp_slot: int):
        self.program = program
        self.ram_addrs = ram_addrs
        self.tmp_slot = tmp_slot
        self.code = bytearray()
        self._label_counter = 0
        self._labels: dict[str, int] = {}
        self._label_fixups: list[tuple[int, str]] = []  # (offset of 2-byte addr, label)
        self._rom_fixups: list[tuple[int, int]] = []    # (offset of 2-byte addr, sym_id)

        self._cur_fn: AnalyzedFunction | None = None
        self._break_stack: list[str] = []
        self._continue_stack: list[str] = []
        self._user_labels: dict[str, str] = {}

    def _new_label(self, prefix: str = "L") -> str:
        self._label_counter += 1
        return f"{prefix}{self._label_counter}"

    def _def_label(self, name: str) -> None:
        self._labels[name] = EXTLDR_HEADER_SIZE + len(self.code)

    def _emit_u8(self, b: int) -> None:
        self.code.append(b & 0xFF)

    def _emit_u16_label(self, op: int, label: str) -> None:
        self._emit_u8(op)
        pos = len(self.code)
        self._emit_u8(0)
        self._emit_u8(0)
        self._label_fixups.append((pos, label))

    def _emit_u16_rom(self, op: int, sym_id: int) -> None:
        self._emit_u8(op)
        pos = len(self.code)
        self._emit_u8(0)
        self._emit_u8(0)
        self._rom_fixups.append((pos, sym_id))

    def _emit_pushc(self, v: int) -> None:
        self._emit_u8(OP_PUSHC)
        self._emit_u8(v & 0xFF)

    def _const_eval(self, expr: Expr) -> int | None:
        if isinstance(expr, IntLiteral):
            return expr.value & 0xFF
        if isinstance(expr, IdentExpr) and expr.name in self.program.enum_consts:
            return self.program.enum_consts[expr.name] & 0xFF
        if isinstance(expr, SizeofExpr):
            if expr.target_type is not None:
                return expr.target_type.size_bytes() & 0xFF
            if isinstance(expr.expr, StringLiteral):
                return (len(expr.expr.value) + 1) & 0xFF
            if isinstance(expr.expr, IdentExpr):
                sym = self.program.expr_symbols.get(id(expr.expr))
                if sym is not None:
                    return sym.ctype.size_bytes() & 0xFF
            if expr.expr is not None and expr.expr.inferred_type is not None:
                return expr.expr.inferred_type.size_bytes() & 0xFF
            return 1
        if isinstance(expr, CastExpr):
            v = self._const_eval(expr.expr)
            if v is None:
                return None
            if expr.target_type.kind == "bool":
                return 1 if (v & 0xFF) != 0 else 0
            return v & 0xFF
        if isinstance(expr, UnaryExpr):
            v = self._const_eval(expr.operand)
            if v is None:
                return None
            if expr.op == "+":
                return v & 0xFF
            if expr.op == "-":
                return (-v) & 0xFF
            if expr.op == "~":
                return (~v) & 0xFF
            if expr.op == "!":
                return 1 if (v & 0xFF) == 0 else 0
            return None
        if isinstance(expr, BinaryExpr):
            lv = self._const_eval(expr.left)
            rv = self._const_eval(expr.right)
            if lv is None or rv is None:
                return None
            l8, r8 = lv & 0xFF, rv & 0xFF
            is_signed = (expr.inferred_type or TYPE_UINT8).is_signed()
            sl = l8 - 256 if l8 >= 128 else l8
            sr = r8 - 256 if r8 >= 128 else r8
            if expr.op == "+":
                return (l8 + r8) & 0xFF
            if expr.op == "-":
                return (l8 - r8) & 0xFF
            if expr.op == "*":
                return (l8 * r8) & 0xFF
            if expr.op == "/":
                if r8 == 0:
                    return 0
                if is_signed:
                    return int(sl / sr) & 0xFF
                return (l8 // r8) & 0xFF
            if expr.op == "%":
                if r8 == 0:
                    return 0
                if is_signed:
                    q = int(sl / sr)
                    return (sl - q * sr) & 0xFF
                return (l8 % r8) & 0xFF
            if expr.op == "&":
                return l8 & r8
            if expr.op == "|":
                return l8 | r8
            if expr.op == "^":
                return l8 ^ r8
            if expr.op == "<<":
                return (l8 << r8) & 0xFF if r8 < 8 else 0
            if expr.op == ">>":
                if is_signed:
                    return (sl >> min(r8, 7)) & 0xFF
                return (l8 >> r8) & 0xFF if r8 < 8 else 0
        return None

    def generate(self) -> tuple[bytearray, int, int]:
        if self.program.isr_vectors:
            raise ExtRomCompileError(
                "Interrupt handlers (__interrupt) cannot be placed in external ROM bytecode; "
                "use main-loop polling (e.g. __get_timer()) or implement ISRs in the mask ROM firmware"
            )

        # Startup prologue at offset 0x0008: init globals/statics, then JMP main
        for g in self.program.globals:
            g_slot = self.ram_addrs[g.sym_id]
            if g.init_scalar is not None and (g.init_scalar & 0xFF) != 0:
                self._emit_pushc(g.init_scalar & 0xFF)
                self._emit_u8(OP_ST)
                self._emit_u8(g_slot)
            elif g.const_bytes is not None:
                for i, b in enumerate(g.const_bytes):
                    if b != 0:
                        self._emit_pushc(b)
                        self._emit_u8(OP_ST)
                        self._emit_u8(g_slot + i)

        self._emit_u16_label(OP_JMP, "__fn_main")

        # Compile reachable functions (excluding header audio fast-paths that aren't called as bytecode)
        ordered = ["main"] + [fn for fn in self.program.functions if fn != "main"]
        for fn in ordered:
            af = self.program.functions[fn]
            if not af.reachable_from_main:
                continue
            self._emit_function(af)

        code_bytes = len(self.code)

        # Append ROM constants & string literals right after bytecode
        rom_offsets: dict[int, int] = {}
        data = bytearray()
        for sym in self.program.rom_consts:
            assert sym.const_bytes is not None
            rom_offsets[sym.sym_id] = EXTLDR_HEADER_SIZE + code_bytes + len(data)
            data.extend(b & 0xFF for b in sym.const_bytes)
        data_bytes = len(data)

        total_size = EXTLDR_HEADER_SIZE + code_bytes + data_bytes
        if total_size > 0x10000:
            raise ExtRomCompileError(
                f"External ROM image ({total_size} bytes) exceeds 16-bit byte address limit (65536 bytes)"
            )

        # Patch label jumps/calls
        for pos, lbl in self._label_fixups:
            addr = self._labels[lbl]
            self.code[pos] = (addr >> 8) & 0xFF
            self.code[pos + 1] = addr & 0xFF

        # Patch ROM constant addresses
        for pos, sym_id in self._rom_fixups:
            addr = rom_offsets[sym_id]
            self.code[pos] = (addr >> 8) & 0xFF
            self.code[pos + 1] = addr & 0xFF

        # Build 8-byte T5EL header
        header = bytearray(
            [
                EXTLDR_MAGIC[0],
                EXTLDR_MAGIC[1],
                EXTLDR_MAGIC[2],
                EXTLDR_MAGIC[3],
                EXTLDR_VERSION,
                0x00,
                0x00,
                EXTLDR_HEADER_SIZE,
            ]
        )
        image = header + self.code + data
        return image, code_bytes, data_bytes

    def _emit_function(self, af: AnalyzedFunction) -> None:
        assert af.decl.body is not None
        self._cur_fn = af
        self._break_stack = []
        self._continue_stack = []
        self._user_labels = {}

        self._def_label(f"__fn_{af.decl.name}")
        self._emit_block(af.decl.body)

        if af.decl.name == "main":
            self._emit_u8(OP_HALT)
        else:
            if af.decl.return_type.kind != "void":
                self._emit_pushc(0)
            self._emit_u8(OP_RET)

        self._cur_fn = None

    def _emit_block(self, block: BlockStmt) -> None:
        for item in block.items:
            if isinstance(item, VarDecl):
                self._emit_local_init(item)
            else:
                self._emit_stmt(item)

    def _emit_local_init(self, decl: VarDecl) -> None:
        if decl.is_static or decl.init is None:
            return
        sym = self.program.decl_symbols[id(decl)]
        slot = self.ram_addrs[sym.sym_id]
        if isinstance(decl.init, Expr) and not isinstance(decl.init, StringLiteral):
            self._emit_expr(decl.init, want_result=True)
            self._emit_u8(OP_ST)
            self._emit_u8(slot)
        elif isinstance(decl.init, StringLiteral):
            bs = decl.init.value.encode("latin-1", errors="replace") + b"\x00"
            arr_len = sym.ctype.array_len or len(bs)
            for i in range(arr_len):
                b = bs[i] if i < len(bs) else 0
                self._emit_pushc(b)
                self._emit_u8(OP_ST)
                self._emit_u8(slot + i)
        elif isinstance(decl.init, list):
            arr_len = sym.ctype.array_len or len(decl.init)
            for i in range(arr_len):
                if i < len(decl.init):
                    self._emit_expr(decl.init[i], want_result=True)
                else:
                    self._emit_pushc(0)
                self._emit_u8(OP_ST)
                self._emit_u8(slot + i)

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, EmptyStmt):
            return
        if isinstance(stmt, AsmStmt):
            raise ExtRomCompileError("__asm() is not supported inside external ROM bytecode apps")
        if isinstance(stmt, BlockStmt):
            self._emit_block(stmt)
            return
        if isinstance(stmt, ExprStmt):
            self._emit_expr(stmt.expr, want_result=False)
            return
        if isinstance(stmt, IfStmt):
            else_lbl = self._new_label("ELSE")
            end_lbl = self._new_label("IFEND")
            self._emit_expr(stmt.cond, want_result=True)
            self._emit_u16_label(OP_JZ, else_lbl if stmt.else_branch is not None else end_lbl)
            self._emit_stmt(stmt.then_branch)
            if stmt.else_branch is not None:
                self._emit_u16_label(OP_JMP, end_lbl)
                self._def_label(else_lbl)
                self._emit_stmt(stmt.else_branch)
            self._def_label(end_lbl)
            return
        if isinstance(stmt, WhileStmt):
            top_lbl = self._new_label("WHTOP")
            end_lbl = self._new_label("WHEND")
            self._break_stack.append(end_lbl)
            self._continue_stack.append(top_lbl)
            self._def_label(top_lbl)
            self._emit_expr(stmt.cond, want_result=True)
            self._emit_u16_label(OP_JZ, end_lbl)
            self._emit_stmt(stmt.body)
            self._emit_u16_label(OP_JMP, top_lbl)
            self._def_label(end_lbl)
            self._break_stack.pop()
            self._continue_stack.pop()
            return
        if isinstance(stmt, DoWhileStmt):
            top_lbl = self._new_label("DWTOP")
            cond_lbl = self._new_label("DWCND")
            end_lbl = self._new_label("DWEND")
            self._break_stack.append(end_lbl)
            self._continue_stack.append(cond_lbl)
            self._def_label(top_lbl)
            self._emit_stmt(stmt.body)
            self._def_label(cond_lbl)
            self._emit_expr(stmt.cond, want_result=True)
            self._emit_u16_label(OP_JNZ, top_lbl)
            self._def_label(end_lbl)
            self._break_stack.pop()
            self._continue_stack.pop()
            return
        if isinstance(stmt, ForStmt):
            if isinstance(stmt.init, VarDecl):
                self._emit_local_init(stmt.init)
            elif stmt.init is not None:
                self._emit_stmt(stmt.init)
            top_lbl = self._new_label("FRTOP")
            cont_lbl = self._new_label("FRCNT")
            end_lbl = self._new_label("FREND")
            self._break_stack.append(end_lbl)
            self._continue_stack.append(cont_lbl)
            self._def_label(top_lbl)
            if stmt.cond is not None:
                self._emit_expr(stmt.cond, want_result=True)
                self._emit_u16_label(OP_JZ, end_lbl)
            self._emit_stmt(stmt.body)
            self._def_label(cont_lbl)
            if stmt.post is not None:
                self._emit_expr(stmt.post, want_result=False)
            self._emit_u16_label(OP_JMP, top_lbl)
            self._def_label(end_lbl)
            self._break_stack.pop()
            self._continue_stack.pop()
            return
        if isinstance(stmt, SwitchStmt):
            end_lbl = self._new_label("SWEND")
            self._break_stack.append(end_lbl)
            self._emit_expr(stmt.expr, want_result=True)
            case_lbls: list[str] = []
            default_lbl: str | None = None
            for c in stmt.cases:
                lbl = self._new_label("SWC")
                case_lbls.append(lbl)
                if c.value is None:
                    default_lbl = lbl
                else:
                    matched_lbl = self._new_label("SWM")
                    self._emit_u8(OP_DUP)
                    self._emit_pushc(c.value & 0xFF)
                    self._emit_u8(OP_EQ)
                    self._emit_u16_label(OP_JNZ, matched_lbl)
                    skip_lbl = self._new_label("SWN")
                    self._emit_u16_label(OP_JMP, skip_lbl)
                    self._def_label(matched_lbl)
                    self._emit_u8(OP_POP)
                    self._emit_u16_label(OP_JMP, lbl)
                    self._def_label(skip_lbl)
            self._emit_u8(OP_POP)
            self._emit_u16_label(OP_JMP, default_lbl if default_lbl is not None else end_lbl)
            for lbl, c in zip(case_lbls, stmt.cases):
                self._def_label(lbl)
                for s in c.stmts:
                    self._emit_stmt(s)
            self._def_label(end_lbl)
            self._break_stack.pop()
            return
        if isinstance(stmt, BreakStmt):
            self._emit_u16_label(OP_JMP, self._break_stack[-1])
            return
        if isinstance(stmt, ContinueStmt):
            self._emit_u16_label(OP_JMP, self._continue_stack[-1])
            return
        if isinstance(stmt, ReturnStmt):
            assert self._cur_fn is not None
            if self._cur_fn.decl.name == "main":
                if stmt.value is not None:
                    self._emit_expr(stmt.value, want_result=False)
                self._emit_u8(OP_HALT)
                return
            if stmt.value is not None:
                self._emit_expr(stmt.value, want_result=True)
            elif self._cur_fn.decl.return_type.kind != "void":
                self._emit_pushc(0)
            self._emit_u8(OP_RET)
            return
        if isinstance(stmt, LabelStmt):
            lbl = self._user_labels.get(stmt.name)
            if lbl is None:
                lbl = f"__usr_{self._cur_fn.decl.name}_{stmt.name}" if self._cur_fn else f"__usr_{stmt.name}"
                self._user_labels[stmt.name] = lbl
            self._def_label(lbl)
            self._emit_stmt(stmt.stmt)
            return
        if isinstance(stmt, GotoStmt):
            lbl = self._user_labels.get(stmt.label)
            if lbl is None:
                lbl = f"__usr_{self._cur_fn.decl.name}_{stmt.label}" if self._cur_fn else f"__usr_{stmt.label}"
                self._user_labels[stmt.label] = lbl
            self._emit_u16_label(OP_JMP, lbl)
            return
        raise ExtRomCompileError(f"Unsupported statement {type(stmt).__name__}")

    def _emit_lvalue_addr(self, expr: Expr) -> tuple[bool, int | None]:
        """
        Emit lvalue address onto operand stack if needed.
        Returns (is_hw, direct_vram_slot).
        If direct_vram_slot is not None, nothing was pushed onto the stack.
        """
        if isinstance(expr, IdentExpr):
            sym = self.program.expr_symbols[id(expr)]
            if sym.scope_kind == "at_addr":
                assert sym.at_addr is not None
                self._emit_pushc(sym.at_addr)
                return True, None
            return False, self.ram_addrs[sym.sym_id]

        if isinstance(expr, UnaryExpr) and expr.op == "*":
            self._emit_expr(expr.operand, want_result=True)
            return _is_volatile_ptr_expr(expr.operand), None

        if isinstance(expr, IndexExpr):
            is_hw = False
            if isinstance(expr.base, IdentExpr):
                sym = self.program.expr_symbols[id(expr.base)]
                if sym.ctype.is_array():
                    if sym.scope_kind == "at_addr":
                        assert sym.at_addr is not None
                        is_hw = True
                        base_addr = sym.at_addr
                    else:
                        base_addr = self.ram_addrs[sym.sym_id]
                    ic = self._const_eval(expr.index)
                    if ic is not None and not is_hw:
                        return False, (base_addr + ic) & 0xFF
                    self._emit_pushc(base_addr)
                    self._emit_expr(expr.index, want_result=True)
                    self._emit_u8(OP_ADD)
                    return is_hw, None
                is_hw = _is_volatile_ptr_expr(expr.base)
            else:
                is_hw = _is_volatile_ptr_expr(expr.base)

            self._emit_expr(expr.base, want_result=True)
            self._emit_expr(expr.index, want_result=True)
            self._emit_u8(OP_ADD)
            return is_hw, None

        raise ExtRomCompileError("Expression is not an assignable lvalue")

    def _emit_expr(self, expr: Expr, want_result: bool) -> None:
        cval = self._const_eval(expr)
        if cval is not None:
            if want_result:
                self._emit_pushc(cval)
            return

        if isinstance(expr, CastExpr):
            self._emit_expr(expr.expr, want_result=want_result)
            if want_result and expr.target_type.kind == "bool":
                self._emit_u8(OP_BOOL)
            return

        if isinstance(expr, IdentExpr):
            if expr.name in self.program.enum_consts:
                if want_result:
                    self._emit_pushc(self.program.enum_consts[expr.name])
                return
            sym = self.program.expr_symbols[id(expr)]
            if not want_result:
                return
            if sym.scope_kind == "at_addr":
                assert sym.at_addr is not None
                self._emit_pushc(sym.at_addr)
                self._emit_u8(OP_HW_RD)
                return
            if sym.ctype.is_array():
                self._emit_pushc(self.ram_addrs[sym.sym_id])
                return
            self._emit_u8(OP_LD)
            self._emit_u8(self.ram_addrs[sym.sym_id])
            return

        if isinstance(expr, UnaryExpr):
            if expr.op == "+":
                self._emit_expr(expr.operand, want_result=want_result)
                return
            if expr.op == "-":
                self._emit_expr(expr.operand, want_result=want_result)
                if want_result:
                    self._emit_u8(OP_NEG)
                return
            if expr.op == "~":
                self._emit_expr(expr.operand, want_result=want_result)
                if want_result:
                    self._emit_u8(OP_NOT)
                return
            if expr.op == "!":
                self._emit_expr(expr.operand, want_result=want_result)
                if want_result:
                    self._emit_u8(OP_LNOT)
                return
            if expr.op == "&":
                if not want_result:
                    return
                is_hw, direct_slot = self._emit_lvalue_addr(expr.operand)
                if direct_slot is not None:
                    self._emit_pushc(direct_slot)
                return
            if expr.op == "*":
                is_hw = _is_volatile_ptr_expr(expr.operand)
                self._emit_expr(expr.operand, want_result=True)
                if want_result:
                    self._emit_u8(OP_HW_RD if is_hw else OP_LDI)
                else:
                    self._emit_u8(OP_POP)
                return
            if expr.op in ("pre++", "pre--", "post++", "post--"):
                is_inc = expr.op.endswith("++")
                is_pre = expr.op.startswith("pre")
                step_op = OP_ADD if is_inc else OP_SUB
                is_hw, direct_slot = self._emit_lvalue_addr(expr.operand)
                if direct_slot is not None:
                    self._emit_u8(OP_LD)
                    self._emit_u8(direct_slot)
                    if want_result and not is_pre:
                        self._emit_u8(OP_DUP)
                    self._emit_pushc(1)
                    self._emit_u8(step_op)
                    if want_result and is_pre:
                        self._emit_u8(OP_DUP)
                    self._emit_u8(OP_ST)
                    self._emit_u8(direct_slot)
                    return
                self._emit_u8(OP_DUP)
                self._emit_u8(OP_HW_RD if is_hw else OP_LDI)
                if want_result and not is_pre:
                    self._emit_u8(OP_DUP)
                    self._emit_u8(OP_ST)
                    self._emit_u8(self.tmp_slot)
                self._emit_pushc(1)
                self._emit_u8(step_op)
                if want_result and is_pre:
                    self._emit_u8(OP_DUP)
                    self._emit_u8(OP_ST)
                    self._emit_u8(self.tmp_slot)
                self._emit_u8(OP_HW_WR if is_hw else OP_STI)
                if want_result:
                    self._emit_u8(OP_LD)
                    self._emit_u8(self.tmp_slot)
                return

        if isinstance(expr, IndexExpr):
            if isinstance(expr.base, IdentExpr):
                sym = self.program.expr_symbols[id(expr.base)]
                if sym.scope_kind == "rom_const":
                    assert sym.const_bytes is not None
                    ic = self._const_eval(expr.index)
                    if ic is not None and 0 <= ic < len(sym.const_bytes):
                        if want_result:
                            self._emit_pushc(sym.const_bytes[ic])
                        return
                    self._emit_expr(expr.index, want_result=True)
                    self._emit_u16_rom(OP_ROMRD_OFF, sym.sym_id)
                    if not want_result:
                        self._emit_u8(OP_POP)
                    return
            elif isinstance(expr.base, StringLiteral):
                sym = self.program.rom_strings[expr.base.value]
                assert sym.const_bytes is not None
                ic = self._const_eval(expr.index)
                if ic is not None and 0 <= ic < len(sym.const_bytes):
                    if want_result:
                        self._emit_pushc(sym.const_bytes[ic])
                    return
                self._emit_expr(expr.index, want_result=True)
                self._emit_u16_rom(OP_ROMRD_OFF, sym.sym_id)
                if not want_result:
                    self._emit_u8(OP_POP)
                return

            is_hw, direct_slot = self._emit_lvalue_addr(expr)
            if not want_result:
                if direct_slot is None:
                    self._emit_u8(OP_POP)
                return
            if direct_slot is not None:
                self._emit_u8(OP_LD)
                self._emit_u8(direct_slot)
            else:
                self._emit_u8(OP_HW_RD if is_hw else OP_LDI)
            return

        if isinstance(expr, BinaryExpr):
            self._emit_binary(expr, want_result=want_result)
            return

        if isinstance(expr, AssignExpr):
            self._emit_assign(expr, want_result=want_result)
            return

        if isinstance(expr, TernaryExpr):
            else_lbl = self._new_label("TELSE")
            end_lbl = self._new_label("TEND")
            self._emit_expr(expr.cond, want_result=True)
            self._emit_u16_label(OP_JZ, else_lbl)
            self._emit_expr(expr.then_expr, want_result=want_result)
            self._emit_u16_label(OP_JMP, end_lbl)
            self._def_label(else_lbl)
            self._emit_expr(expr.else_expr, want_result=want_result)
            self._def_label(end_lbl)
            return

        if isinstance(expr, CallExpr):
            self._emit_call(expr, want_result=want_result)
            return

        raise ExtRomCompileError(f"Unsupported expression {type(expr).__name__}")

    def _emit_binary_op_opcode(self, op: str, is_signed: bool) -> None:
        if op == "+":
            self._emit_u8(OP_ADD)
        elif op == "-":
            self._emit_u8(OP_SUB)
        elif op == "*":
            self._emit_u8(OP_MUL)
        elif op == "/":
            self._emit_u8(OP_SDIV if is_signed else OP_UDIV)
        elif op == "%":
            self._emit_u8(OP_SMOD if is_signed else OP_UMOD)
        elif op == "&":
            self._emit_u8(OP_AND)
        elif op == "|":
            self._emit_u8(OP_OR)
        elif op == "^":
            self._emit_u8(OP_XOR)
        elif op == "<<":
            self._emit_u8(OP_SHL)
        elif op == ">>":
            self._emit_u8(OP_SSHR if is_signed else OP_USHR)
        else:
            raise ExtRomCompileError(f"Unsupported binary operator '{op}'")

    def _emit_binary(self, expr: BinaryExpr, want_result: bool) -> None:
        if expr.op == ",":
            self._emit_expr(expr.left, want_result=False)
            self._emit_expr(expr.right, want_result=want_result)
            return

        if expr.op == "&&":
            false_lbl = self._new_label("LANDF")
            end_lbl = self._new_label("LANDE")
            self._emit_expr(expr.left, want_result=True)
            self._emit_u16_label(OP_JZ, false_lbl)
            self._emit_expr(expr.right, want_result=True)
            if want_result:
                self._emit_u8(OP_BOOL)
                self._emit_u16_label(OP_JMP, end_lbl)
                self._def_label(false_lbl)
                self._emit_pushc(0)
                self._def_label(end_lbl)
            else:
                self._emit_u8(OP_POP)
                self._def_label(false_lbl)
            return

        if expr.op == "||":
            true_lbl = self._new_label("LORT")
            end_lbl = self._new_label("LORE")
            self._emit_expr(expr.left, want_result=True)
            self._emit_u16_label(OP_JNZ, true_lbl)
            self._emit_expr(expr.right, want_result=True)
            if want_result:
                self._emit_u8(OP_BOOL)
                self._emit_u16_label(OP_JMP, end_lbl)
                self._def_label(true_lbl)
                self._emit_pushc(1)
                self._def_label(end_lbl)
            else:
                self._emit_u8(OP_POP)
                self._def_label(true_lbl)
            return

        if expr.op in ("==", "!=", "<", "<=", ">", ">="):
            lt = expr.left.inferred_type or TYPE_UINT8
            rt = expr.right.inferred_type or TYPE_UINT8
            is_signed = lt.is_signed() and rt.is_signed()
            if expr.op in (">", ">="):
                self._emit_expr(expr.right, want_result=True)
                self._emit_expr(expr.left, want_result=True)
                cmp_op = "<" if expr.op == ">" else "<="
            else:
                self._emit_expr(expr.left, want_result=True)
                self._emit_expr(expr.right, want_result=True)
                cmp_op = expr.op
            if cmp_op == "==":
                self._emit_u8(OP_EQ)
            elif cmp_op == "!=":
                self._emit_u8(OP_NE)
            elif cmp_op == "<":
                self._emit_u8(OP_SLT if is_signed else OP_ULT)
            elif cmp_op == "<=":
                self._emit_u8(OP_SLE if is_signed else OP_ULE)
            if not want_result:
                self._emit_u8(OP_POP)
            return

        self._emit_expr(expr.left, want_result=True)
        self._emit_expr(expr.right, want_result=True)
        is_signed = (expr.inferred_type or TYPE_UINT8).is_signed()
        self._emit_binary_op_opcode(expr.op, is_signed=is_signed)
        if not want_result:
            self._emit_u8(OP_POP)

    def _emit_assign(self, expr: AssignExpr, want_result: bool) -> None:
        op = expr.op
        is_hw, direct_slot = self._emit_lvalue_addr(expr.target)
        is_signed = (expr.inferred_type or TYPE_UINT8).is_signed()

        if direct_slot is not None:
            if op == "=":
                self._emit_expr(expr.value, want_result=True)
            else:
                self._emit_u8(OP_LD)
                self._emit_u8(direct_slot)
                self._emit_expr(expr.value, want_result=True)
                self._emit_binary_op_opcode(op[:-1], is_signed=is_signed)
            if want_result:
                self._emit_u8(OP_DUP)
            self._emit_u8(OP_ST)
            self._emit_u8(direct_slot)
            return

        # Indirect target: stack currently holds [addr]
        if op == "=":
            self._emit_expr(expr.value, want_result=True)
        else:
            self._emit_u8(OP_DUP)
            self._emit_u8(OP_HW_RD if is_hw else OP_LDI)
            self._emit_expr(expr.value, want_result=True)
            self._emit_binary_op_opcode(op[:-1], is_signed=is_signed)

        if want_result:
            self._emit_u8(OP_DUP)
            self._emit_u8(OP_ST)
            self._emit_u8(self.tmp_slot)
        self._emit_u8(OP_HW_WR if is_hw else OP_STI)
        if want_result:
            self._emit_u8(OP_LD)
            self._emit_u8(self.tmp_slot)

    def _emit_call(self, expr: CallExpr, want_result: bool) -> None:
        name = expr.callee
        args = expr.args

        if name in INTRINSICS:
            self._emit_intrinsic(expr, want_result=want_result)
            return

        # Lower standard <audio.h> playback functions into fast VM opcodes
        if name in _AUDIO_PLAY_PCM8_FUNCS:
            for a in args:
                self._emit_expr(a, want_result=True)
            self._emit_u8(OP_PLAY_PCM8)
            return
        if name in _AUDIO_PLAY_DPCM4_FUNCS:
            for a in args:
                self._emit_expr(a, want_result=True)
            self._emit_u8(OP_PLAY_DPCM4)
            return
        if name == "audio_dac_write_pcm8":
            self._emit_expr(args[0], want_result=True)
            self._emit_u8(OP_DAC_PCM8)
            return
        if name == "audio_dac_silence":
            self._emit_pushc(0)
            self._emit_u8(OP_DAC_PCM8)
            return

        af = self.program.functions[name]
        # Evaluate all arguments BEFORE writing callee parameter slots (matches codegen.py!)
        for a in args:
            self._emit_expr(a, want_result=True)
        for param in reversed(af.params):
            self._emit_u8(OP_ST)
            self._emit_u8(self.ram_addrs[param.sym_id])

        self._emit_u16_label(OP_CALL, f"__fn_{name}")
        if af.decl.return_type.kind != "void" and not want_result:
            self._emit_u8(OP_POP)

    def _emit_intrinsic(self, expr: CallExpr, want_result: bool) -> None:
        name = expr.callee
        args = expr.args

        if name == "__nop":
            self._emit_u8(OP_NOP)
            return
        if name == "__setoff":
            self._emit_u8(OP_HALT)
            return
        if name == "__set_mode":
            self._emit_expr(args[0], want_result=True)
            self._emit_u8(OP_SET_MODE)
            return
        if name == "__set_timer":
            self._emit_expr(args[0], want_result=True)
            self._emit_u8(OP_SET_TIMER)
            return
        if name == "__get_timer":
            self._emit_u8(OP_GET_TIMER)
            if not want_result:
                self._emit_u8(OP_POP)
            return
        if name == "__set_prescale":
            self._emit_expr(args[0], want_result=True)
            self._emit_u8(OP_SET_PRESC)
            return
        if name == "__set_synth":
            self._emit_expr(args[0], want_result=True)
            self._emit_u8(OP_SET_SYNTH)
            return
        if name == "__set_synth14":
            self._emit_expr(args[0], want_result=True)
            self._emit_expr(args[1], want_result=True)
            self._emit_u8(OP_SET_SYNTH14)
            return
        if name == "__synth_write12":
            self._emit_expr(args[0], want_result=True)
            self._emit_expr(args[1], want_result=True)
            self._emit_expr(args[2], want_result=True)
            self._emit_u8(OP_SYNTH_WR12)
            return
        if name == "__rand":
            self._emit_u8(OP_RAND)
            if not want_result:
                self._emit_u8(OP_POP)
            return
        if name == "__rom_read":
            self._emit_expr(args[0], want_result=True)
            self._emit_expr(args[1], want_result=True)
            self._emit_u8(OP_ROMRD)
            if not want_result:
                self._emit_u8(OP_POP)
            return
        if name in ("__rom_addr_hi", "__rom_addr_lo"):
            if want_result:
                arg = args[0]
                assert isinstance(arg, IdentExpr)
                sym = self.program.expr_symbols[id(arg)]
                self._emit_u16_rom(OP_ADDR_HI if name == "__rom_addr_hi" else OP_ADDR_LO, sym.sym_id)
            return
        if name in ("__rom_init_stream", "__rom_get_bits"):
            raise ExtRomCompileError(
                f"{name}() is not supported in --extrom-app bytecode (the VM owns the external ROM stream); "
                "use const arrays, __rom_read(), or <audio.h> playback helpers instead"
            )
        raise ExtRomCompileError(f"Unsupported intrinsic '{name}'")


def compile_c_to_extrom(
    source: str,
    target_name: str = DEFAULT_TARGET,
    filename: str = "<input>.c",
    include_dirs: list[str | Path] | None = None,
    defines: dict[str, str] | None = None,
    vm_ram_size: int | None = None,
) -> ExtRomCompileOutput:
    """Compile a C source string directly into a T5EL external ROM bytecode image."""
    target = get_target(target_name)
    limit = vm_ram_size if vm_ram_size is not None else default_vm_ram_size(target)

    pp_defines: dict[str, str] = {
        "__TSP50C__": "1",
        "__TSP50C_EXTROM_APP__": "1",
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
    except (PreprocessorError, LexerError, ParseError, SemanticError) as exc:
        raise ExtRomCompileError(str(exc)) from exc

    ram_addrs, vm_ram_used, tmp_slot = allocate_vm_ram(analyzed, vm_ram_limit=limit, reserve_tmp=1)
    image, code_bytes, data_bytes = ExtRomCodegen(analyzed, ram_addrs, tmp_slot).generate()

    return ExtRomCompileOutput(
        target=target,
        rom=image,
        program=analyzed,
        ram_addrs=ram_addrs,
        vm_ram_used=vm_ram_used,
        vm_ram_limit=limit,
        code_bytes=code_bytes,
        data_bytes=data_bytes,
        warnings=list(analyzed.warnings),
    )


def pack_extrom_indirect(
    images: bytes | bytearray | dict[int, bytes | bytearray],
    slot: int = 0,
    table_entries: int | None = None,
    table_base: int = 0,
) -> bytearray:
    """
    Wrap T5EL image(s) behind a TSP60C18/81 indirect 16-bit word-pointer table.

    - For 8-bit indirect mode (`table_base == 0`), slot index `idx` lives at byte `idx * 2`.
    - For 16-bit indirect mode (`table_base >= 0x0200`), slot `idx` lives at `table_base + idx * 2`.
    Each image is aligned to a 2-byte word boundary (`word_addr = byte_addr // 2`).
    """
    if table_base < 0 or (table_base & 1) != 0:
        raise ValueError("table_base must be a non-negative even byte address")

    if isinstance(images, (bytes, bytearray)):
        slot_map: dict[int, bytes] = {slot: bytes(images)}
    else:
        slot_map = {k: bytes(v) for k, v in images.items()}
    if not slot_map:
        raise ValueError("At least one image must be provided")

    max_slot = max(slot_map)
    entries = table_entries if table_entries is not None else max(max_slot + 1, 8)
    if entries <= max_slot:
        raise ValueError(f"table_entries ({entries}) must exceed max slot index ({max_slot})")

    out = bytearray([0xFF] * (table_base + entries * 2))
    for s in sorted(slot_map):
        if len(out) & 1:
            out.append(0xFF)
        byte_addr = len(out)
        word_addr = byte_addr >> 1
        if word_addr >= 0x8000:
            raise ExtRomCompileError(
                f"Indirect image byte address 0x{byte_addr:04X} exceeds 16-bit byte space"
            )
        ptr_off = table_base + s * 2
        out[ptr_off] = (word_addr >> 8) & 0xFF
        out[ptr_off + 1] = word_addr & 0xFF
        out.extend(slot_map[s])
    return out


def build_bootloader_rom(
    target_name: str = DEFAULT_TARGET,
    base_hi: int = 0,
    base_lo: int = 0,
    ram_size: int | None = None,
    stack_size: int | None = None,
    call_depth: int | None = None,
):
    """Compile the fixed internal mask-ROM bootloader for `target_name`."""
    from .cli import compile_c

    defines: dict[str, str] = {}
    if ram_size is not None:
        defines["EXTLDR_RAM_SIZE"] = str(ram_size)
    if stack_size is not None:
        defines["EXTLDR_STACK_SIZE"] = str(stack_size)
    if call_depth is not None:
        defines["EXTLDR_CALL_DEPTH"] = str(call_depth)

    src = f"#include <tsp50c.h>\nvoid main(void) {{ extrom_loader_run_at({base_hi & 0xFF}, {base_lo & 0xFF}); }}\n"
    return compile_c(src, target_name=target_name, filename="<extrom_bootloader>.c", defines=defines, do_assemble=True)
