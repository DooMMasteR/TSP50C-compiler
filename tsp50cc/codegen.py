"""Code generator: Typed AST -> TI ASM10 assembly for TSP50C0x/1x."""

from __future__ import annotations

from dataclasses import dataclass

from .ast_nodes import (
    AsmStmt,
    AssignExpr,
    BinaryExpr,
    BlockStmt,
    BreakStmt,
    CallExpr,
    CastExpr,
    ContinueStmt,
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
    TYPE_UINT8,
    UnaryExpr,
    VarDecl,
    WhileStmt,
)
from .ram_alloc import RamLayout
from .sema import INTRINSICS, AnalyzedFunction, AnalyzedProgram, Symbol


class CodegenError(Exception):
    pass


# Instructions that ALWAYS leave Status Flag = 1
_SF_ALWAYS_ONE_OPS = frozenset({
    "ANDCM",
    "AXCA",
    "AXMA",
    "AXTM",
    "BR",
    "BRA",
    "CALL",
    "CLA",
    "CLB",
    "CLX",
    "EXTSG",
    "INTGR",
    "LUAA",
    "LUAB",
    "LUAPS",
    "ORCM",
    "RETN",
    "SALA4",
    "SARA",
    "SBR",
    "TAB",
    "TAM",
    "TAMD",
    "TAMIX",
    "TAMODE",
    "TAPSC",
    "TASYN",
    "TATM",
    "TAX",
    "TBM",
    "TCA",
    "TCX",
    "TMA",
    "TMAD",
    "TMAIX",
    "TMXD",
    "TRNDA",
    "TTMA",
    "TXA",
    "XBA",
    "XBX",
})

_RESERVED_ASM_WORDS = frozenset({
    "ABAAC", "ACAAC", "AGEC", "AMAAC", "ANDCM", "ANEC", "AXCA", "AXMA", "AXTM",
    "BR", "BRA", "CALL", "CLA", "CLB", "CLX", "DECMN", "DECXN", "EXTSG", "GET",
    "IAC", "IBC", "INCMC", "INTGR", "IXC", "LUAA", "LUAB", "LUAPS", "ORCM",
    "RETI", "RETN", "SALA", "SALA4", "SARA", "SBAAN", "SBR", "SETOFF", "SMAAN",
    "TAB", "TAM", "TAMD", "TAMIX", "TAMODE", "TAPSC", "TASYN", "TATM", "TAX",
    "TBM", "TCA", "TCX", "TMA", "TMAD", "TMAIX", "TMXD", "TRNDA", "TSTCA",
    "TSTCM", "TTMA", "TXA", "XBA", "XBX", "XGEC",
    "AORG", "BYTE", "RBYTE", "DATA", "RDATA", "EQU", "END", "IDT", "LIST",
    "NARROW", "OPTION", "PAGE", "TEXT", "RTEXT", "TITL", "UNL", "WIDE", "COPY",
})


@dataclass
class AsmLine:
    label: str = ""
    op: str = ""
    operand: str = ""
    comment: str = ""

    def format(self) -> str:
        if self.op == "" and self.label == "":
            return f"* {self.comment}" if self.comment else ""
        lbl_col = f"{self.label:<10}" if self.label else " " * 10
        if self.operand:
            core = f"{lbl_col} {self.op:<7} {self.operand}"
        elif self.op:
            core = f"{lbl_col} {self.op}"
        else:
            core = lbl_col.rstrip()
        if self.comment:
            pad = max(1, 36 - len(core))
            return f"{core}{' ' * pad}; {self.comment}"
        return core.rstrip()


class CodeGenerator:
    def __init__(self, program: AnalyzedProgram, ram: RamLayout):
        self.program = program
        self.ram = ram
        self.target = program.target
        self.lines: list[AsmLine] = []

        self._label_counter = 0
        self._used_labels_upper: set[str] = set()
        self._func_asm_labels: dict[str, str] = {}
        self._rom_asm_labels: dict[int, str] = {}
        self._sym_asm_names: dict[int, str] = {}

        self._needed_helpers_main: set[str] = set()
        self._needed_helpers_isr: set[str] = set()

        self._cur_fn: AnalyzedFunction | None = None
        self._cur_is_isr = False
        self._cur_isr_vec: int | None = None
        self._sf_one = False
        self._a_clean_u8 = False
        self._spill_depth = 0
        self._break_stack: list[str] = []
        self._continue_stack: list[str] = []
        self._user_labels: dict[str, str] = {}

    # --- Label & Symbol Naming (<= 10 chars, unique case-insensitively) ---

    def _alloc_label(self, prefix: str = "L") -> str:
        while True:
            self._label_counter += 1
            cand = f"{prefix}{self._label_counter:04d}"
            up = cand.upper()
            if up not in self._used_labels_upper:
                self._used_labels_upper.add(up)
                return cand

    def _reserve_name(self, preferred: str, fallback_prefix: str) -> str:
        clean = "".join(c for c in preferred.upper() if c.isalnum() or c in "_@$")
        if clean and not clean[0].isalpha() and clean[0] not in ("_", "@", "$"):
            clean = fallback_prefix + clean
        if clean and len(clean) <= 10 and clean not in self._used_labels_upper and clean not in _RESERVED_ASM_WORDS:
            self._used_labels_upper.add(clean)
            return clean
        return self._alloc_label(fallback_prefix)

    def _scratch(self, idx: int) -> str:
        return f"_IS{idx}" if self._cur_is_isr else f"_T{idx}"

    def _push_spill(self) -> str:
        assert self._cur_fn is not None
        base = self.ram.spill_bases[self._cur_fn.decl.name]
        count = self.ram.spill_counts[self._cur_fn.decl.name]
        if self._spill_depth >= count:
            raise CodegenError(f"Internal error: spill overflow in {self._cur_fn.decl.name}")
        addr = base + self._spill_depth
        self._spill_depth += 1
        return f"#{addr:02X}"

    def _pop_spill(self) -> None:
        assert self._spill_depth > 0
        self._spill_depth -= 1

    def _helper_name(self, base: str) -> str:
        if self._cur_is_isr:
            self._needed_helpers_isr.add(base)
            return f"_I{base}"
        self._needed_helpers_main.add(base)
        return f"_{base}"

    def _emit(self, op: str = "", operand: str = "", label: str = "", comment: str = "") -> None:
        self.lines.append(AsmLine(label=label, op=op, operand=operand, comment=comment))
        if op in _SF_ALWAYS_ONE_OPS:
            self._sf_one = True
        elif op:
            self._sf_one = False

        if op in ("CLA", "TCA", "TMA", "TMAD", "TMAIX", "TXA", "TTMA", "TRNDA", "LUAA"):
            self._a_clean_u8 = True
        elif op in (
            "INTGR", "EXTSG", "CLX", "CLB", "TAM", "TAMD", "TAMIX", "TCX", "TMXD",
            "TAX", "TBM", "TAB", "TAMODE", "TAPSC", "TASYN", "TATM",
            "ANDCM", "ORCM", "TSTCM", "TSTCA", "ANEC", "AGEC", "XGEC",
            "IXC", "DECXN", "INCMC", "DECMN", "IBC", "BR", "SBR",
        ):
            pass
        elif op:
            self._a_clean_u8 = False

    def _emit_label(self, label: str, comment: str = "") -> None:
        self.lines.append(AsmLine(label=label, comment=comment))
        self._sf_one = False
        self._a_clean_u8 = False

    def _ensure_sf_one(self) -> None:
        if not self._sf_one:
            self._emit("INTGR")

    def _emit_br(self, target: str) -> None:
        self._ensure_sf_one()
        self._emit("BR", target)

    def _emit_call(self, target: str) -> None:
        self._ensure_sf_one()
        self._emit("CALL", target)

    def _emit_clean_a_u8(self) -> None:
        if not self._a_clean_u8:
            t0 = self._scratch(0)
            self._emit("TAMD", t0)
            self._emit("TMAD", t0)
            self._a_clean_u8 = True

    def _sym_addr_expr(self, sym: Symbol) -> str:
        if sym.scope_kind == "at_addr":
            assert sym.at_addr is not None
            return f"#{sym.at_addr:02X}"
        if sym.scope_kind == "rom_const":
            return self._rom_asm_labels[sym.sym_id]
        return self._sym_asm_names[sym.sym_id]

    def _sym_addr_int(self, sym: Symbol) -> int | None:
        if sym.scope_kind == "at_addr":
            return sym.at_addr
        return self.ram.symbol_addrs.get(sym.sym_id)

    # --- Top-Level Generation ---

    def generate(self) -> str:
        for fixed in ("_START", "_INIT", "_ISRRET", "_RAMCLR", "MAIN"):
            self._used_labels_upper.add(fixed)

        for fname in self.program.functions:
            if fname == "main":
                self._func_asm_labels[fname] = "MAIN"
            else:
                self._func_asm_labels[fname] = self._reserve_name(fname, "F")

        for sym in self.program.rom_consts:
            self._rom_asm_labels[sym.sym_id] = self._reserve_name(sym.name, "C")

        for sym in self.program.globals:
            self._sym_asm_names[sym.sym_id] = self._reserve_name(sym.name, "G")
        for af in self.program.functions.values():
            for sym in af.params + af.locals:
                self._sym_asm_names[sym.sym_id] = self._reserve_name(
                    f"{af.decl.name[:4]}_{sym.name[:4]}", "V"
                )

        vec_tramps: dict[int, str] = {}
        for vec in sorted(self.program.isr_vectors):
            lbl = f"_V{vec:02X}"
            self._used_labels_upper.add(lbl)
            vec_tramps[vec] = lbl

        self._emit(comment=f"Generated by tsp50cc for {self.target.name}")
        self._emit("OPTION", "BUNLIST,PAGEOF")
        self._emit(comment=f"GP RAM used: {self.ram.total_bytes_used}/{self.target.gp_ram_size} bytes")

        for i in range(self.ram.main_scratch_count):
            self._emit("EQU", f"#{self.ram.main_scratch_base + i:02X}", label=f"_T{i}")
        if self.ram.isr_scratch_base is not None:
            for i in range(self.ram.isr_scratch_count):
                self._emit("EQU", f"#{self.ram.isr_scratch_base + i:02X}", label=f"_IS{i}")
        if self.ram.isr2_save_base is not None:
            for idx, suffix in enumerate(("AL", "AH", "BL", "BH", "X")):
                self._emit("EQU", f"#{self.ram.isr2_save_base + idx:02X}", label=f"_I2{suffix}")

        for sym in self.program.globals:
            addr = self.ram.symbol_addrs[sym.sym_id]
            self._emit("EQU", f"#{addr:02X}", label=self._sym_asm_names[sym.sym_id], comment=sym.name)

        for af in self.program.functions.values():
            if not (af.reachable_from_main or af.reachable_from_isr):
                continue
            for sym in af.params + af.locals:
                addr = self.ram.symbol_addrs[sym.sym_id]
                self._emit(
                    "EQU",
                    f"#{addr:02X}",
                    label=self._sym_asm_names[sym.sym_id],
                    comment=f"{af.decl.name}:{sym.name}",
                )

        # Reset vector 0000h
        self._emit("AORG", "#0000")
        self._emit("INTGR", label="_START", comment="Integer mode + SF=1")
        self._emit("CLA")
        self._emit("TAMODE", comment="Disable interrupts & synth")
        self._emit("BR", "_INIT")

        # Interrupt vectors 0010h..001Fh
        self._emit("AORG", "#0010")
        for vec in (0x10, 0x12, 0x14, 0x16, 0x18, 0x1A, 0x1C, 0x1E):
            target_lbl = vec_tramps.get(vec, "_ISRRET")
            self._emit("SBR", target_lbl, comment=f"Vector #{vec:02X}")
            self._emit("SBR", target_lbl)

        # Page-0 trampolines and _ISRRET starting at 0020h
        self._emit("AORG", "#0020")
        self._emit("CLA", label="_ISRRET", comment="Safe RETI (preceded by CLA)")
        self._emit("RETI")

        for vec in sorted(vec_tramps):
            fn = self.program.isr_vectors[vec]
            self._emit("BR", self._func_asm_labels[fn], label=vec_tramps[vec])

        self._emit_startup_init()

        reachable = [
            fn
            for fn, af in self.program.functions.items()
            if af.reachable_from_main or af.reachable_from_isr
        ]
        leaves = [
            fn
            for fn in reachable
            if fn != "main" and not self.program.functions[fn].callees and self.program.functions[fn].decl.interrupt_vector is None
        ]
        mains = ["main"] if "main" in reachable else []
        others = [fn for fn in reachable if fn not in leaves and fn not in mains]
        # Order remaining non-leaf functions bottom-up (callees before callers)
        ordered_others: list[str] = []
        seen_others: set[str] = set()

        def _visit_other(fn: str) -> None:
            if fn in seen_others:
                return
            seen_others.add(fn)
            for callee in sorted(self.program.functions[fn].callees):
                if callee in others:
                    _visit_other(callee)
            ordered_others.append(fn)

        for fn in others:
            _visit_other(fn)

        # Buffer functions first so _needed_helpers_* is populated, then place runtime
        # helpers and leaves before main/larger functions so 12-bit CALL targets stay <= 0x0FFF.
        saved_lines = self.lines
        self.lines = []
        for fn in leaves + mains + ordered_others:
            self._emit_function(self.program.functions[fn])
        func_lines = self.lines

        self.lines = []
        self._emit_runtime_helpers()
        helper_lines = self.lines

        self.lines = saved_lines
        self.lines.extend(helper_lines)
        self.lines.extend(func_lines)

        if self.program.rom_consts:
            self._emit(comment="ROM constant data")
            for sym in self.program.rom_consts:
                assert sym.const_bytes is not None
                lbl = self._rom_asm_labels[sym.sym_id]
                data = sym.const_bytes
                if len(data) == 0:
                    self._emit_label(lbl)
                    continue
                chunk = 8
                for off in range(0, len(data), chunk):
                    part = ",".join(f"#{b:02X}" for b in data[off : off + chunk])
                    self._emit("BYTE", part, label=(lbl if off == 0 else ""))

        self._emit("END")
        self._peephole_optimize()
        return "\n".join(line.format() for line in self.lines) + "\n"

    def _emit_startup_init(self) -> None:
        self._emit_label("_INIT", comment="Initialize GP RAM & globals")
        self._emit("CLA")
        self._emit("TCX", f"#{self.target.ram_start:02X}")
        clr_lbl = "_RAMCLR"
        done_lbl = self._alloc_label("L")
        self._emit("TAMIX", label=clr_lbl)
        self._emit("XGEC", f"#{self.target.ram_end + 1:02X}")
        self._emit("BR", done_lbl)
        self._emit("INTGR")
        self._emit("BR", clr_lbl)
        self._emit_label(done_lbl)

        for g in self.program.globals:
            g_addr = self.ram.symbol_addrs[g.sym_id]
            if g.init_scalar is not None and g.init_scalar != 0:
                self._emit("TCA", f"#{g.init_scalar:02X}")
                self._emit("TAMD", f"#{g_addr:02X}")
            elif g.const_bytes is not None:
                for i, b in enumerate(g.const_bytes):
                    if b != 0:
                        self._emit("TCA", f"#{b:02X}")
                        self._emit("TAMD", f"#{g_addr + i:02X}")

        self._emit_call("MAIN")
        self._emit("SETOFF", comment="Halt after main returns")

    # --- Function Emission ---

    def _emit_function(self, af: AnalyzedFunction) -> None:
        assert af.decl.body is not None
        self._cur_fn = af
        self._cur_isr_vec = af.decl.interrupt_vector
        self._cur_is_isr = af.reachable_from_isr
        self._sf_one = False
        self._a_clean_u8 = False
        self._spill_depth = 0
        self._break_stack = []
        self._continue_stack = []
        self._user_labels = {}

        fn_lbl = self._func_asm_labels[af.decl.name]
        self._emit_label(fn_lbl, comment=f"function {af.decl.name}")

        if self._cur_isr_vec is not None and self._cur_isr_vec < 0x18:
            self._emit_isr2_save()

        self._emit("INTGR")
        self._emit_block(af.decl.body)
        self._emit_function_epilogue(af)

        self._cur_fn = None
        self._cur_isr_vec = None
        self._cur_is_isr = False

    def _emit_isr2_save(self) -> None:
        self._emit("INTGR")
        self._emit("TAMD", "_I2AL")
        for _ in range(8):
            self._emit("SARA")
        self._emit("TAMD", "_I2AH")
        self._emit("TCX", "_I2AH")
        self._emit("ANDCM", "#3F")
        self._emit("XBA")
        self._emit("TAMD", "_I2BL")
        for _ in range(8):
            self._emit("SARA")
        self._emit("TAMD", "_I2BH")
        self._emit("TCX", "_I2BH")
        self._emit("ANDCM", "#3F")
        self._emit("TXA")
        self._emit("TAMD", "_I2X")

    def _emit_isr2_restore(self) -> None:
        self._emit("INTGR")
        self._emit("TMAD", "_I2BH")
        self._emit("SALA4")
        self._emit("SALA4")
        self._emit("TCX", "_I2BL")
        self._emit("AMAAC")
        self._emit("TAB")
        self._emit("TMAD", "_I2AH")
        self._emit("SALA4")
        self._emit("SALA4")
        self._emit("TCX", "_I2AL")
        self._emit("AMAAC")
        self._emit("TMXD", "_I2X")

    def _emit_function_epilogue(self, af: AnalyzedFunction) -> None:
        if af.decl.interrupt_vector is not None:
            if af.decl.interrupt_vector < 0x18:
                self._emit_isr2_restore()
            else:
                self._emit("INTGR")
            self._emit("RETI")
        else:
            self._emit("RETN")

    # --- Statements ---

    def _emit_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, EmptyStmt):
            return
        if isinstance(stmt, AsmStmt):
            for raw in stmt.lines:
                parts = raw.strip().split(None, 1)
                if parts:
                    op = parts[0].upper()
                    operand = parts[1].strip() if len(parts) > 1 else ""
                    self._emit(op, operand)
            self._sf_one = False
            self._a_clean_u8 = False
            return
        if isinstance(stmt, ExprStmt):
            self._emit_expr(stmt.expr, want_result=False)
            return
        if isinstance(stmt, BlockStmt):
            self._emit_block(stmt)
            return
        if isinstance(stmt, IfStmt):
            self._emit_if(stmt)
            return
        if isinstance(stmt, WhileStmt):
            self._emit_while(stmt)
            return
        if isinstance(stmt, DoWhileStmt):
            self._emit_do_while(stmt)
            return
        if isinstance(stmt, ForStmt):
            self._emit_for(stmt)
            return
        if isinstance(stmt, SwitchStmt):
            self._emit_switch(stmt)
            return
        if isinstance(stmt, BreakStmt):
            self._emit_br(self._break_stack[-1])
            return
        if isinstance(stmt, ContinueStmt):
            self._emit_br(self._continue_stack[-1])
            return
        if isinstance(stmt, ReturnStmt):
            assert self._cur_fn is not None
            if stmt.value is not None:
                self._emit_expr(stmt.value, want_result=True)
            self._emit_function_epilogue(self._cur_fn)
            return
        if isinstance(stmt, LabelStmt):
            lbl = self._user_labels.get(stmt.name)
            if lbl is None:
                lbl = self._alloc_label("U")
                self._user_labels[stmt.name] = lbl
            self._emit_label(lbl)
            self._emit_stmt(stmt.stmt)
            return
        if isinstance(stmt, GotoStmt):
            lbl = self._user_labels.get(stmt.label)
            if lbl is None:
                lbl = self._alloc_label("U")
                self._user_labels[stmt.label] = lbl
            self._emit_br(lbl)
            return

    def _emit_block(self, block: BlockStmt) -> None:
        for item in block.items:
            if isinstance(item, VarDecl):
                self._emit_local_init(item)
            else:
                self._emit_stmt(item)

    def _emit_local_init(self, v: VarDecl) -> None:
        if v.is_static or v.init is None:
            return
        sym = self.program.decl_symbols[id(v)]
        addr_lbl = self._sym_addr_expr(sym)
        if sym.ctype.is_array():
            assert sym.const_bytes is not None
            base_addr = self.ram.symbol_addrs[sym.sym_id]
            for i, b in enumerate(sym.const_bytes):
                self._emit("CLA" if b == 0 else "TCA", "" if b == 0 else f"#{b:02X}")
                self._emit("TAMD", f"#{base_addr + i:02X}")
        else:
            assert isinstance(v.init, Expr)
            self._emit_expr(v.init, want_result=True)
            self._emit("TAMD", addr_lbl)

    def _emit_if(self, stmt: IfStmt) -> None:
        if stmt.else_branch is None:
            end_lbl = self._alloc_label("L")
            then_lbl = self._alloc_label("L")
            self._emit_cond_branch(stmt.cond, then_lbl, end_lbl)
            self._emit_label(then_lbl)
            self._emit_stmt(stmt.then_branch)
            self._emit_label(end_lbl)
        else:
            then_lbl = self._alloc_label("L")
            else_lbl = self._alloc_label("L")
            end_lbl = self._alloc_label("L")
            self._emit_cond_branch(stmt.cond, then_lbl, else_lbl)
            self._emit_label(then_lbl)
            self._emit_stmt(stmt.then_branch)
            self._emit_br(end_lbl)
            self._emit_label(else_lbl)
            self._emit_stmt(stmt.else_branch)
            self._emit_label(end_lbl)

    def _emit_while(self, stmt: WhileStmt) -> None:
        cond_lbl = self._alloc_label("L")
        body_lbl = self._alloc_label("L")
        end_lbl = self._alloc_label("L")
        self._break_stack.append(end_lbl)
        self._continue_stack.append(cond_lbl)

        self._emit_label(cond_lbl)
        self._emit_cond_branch(stmt.cond, body_lbl, end_lbl)
        self._emit_label(body_lbl)
        self._emit_stmt(stmt.body)
        self._emit_br(cond_lbl)
        self._emit_label(end_lbl)

        self._continue_stack.pop()
        self._break_stack.pop()

    def _emit_do_while(self, stmt: DoWhileStmt) -> None:
        body_lbl = self._alloc_label("L")
        cond_lbl = self._alloc_label("L")
        end_lbl = self._alloc_label("L")
        self._break_stack.append(end_lbl)
        self._continue_stack.append(cond_lbl)

        self._emit_label(body_lbl)
        self._emit_stmt(stmt.body)
        self._emit_label(cond_lbl)
        self._emit_cond_branch(stmt.cond, body_lbl, end_lbl)
        self._emit_label(end_lbl)

        self._continue_stack.pop()
        self._break_stack.pop()

    def _emit_for(self, stmt: ForStmt) -> None:
        if isinstance(stmt.init, VarDecl):
            self._emit_local_init(stmt.init)
        elif isinstance(stmt.init, BlockStmt):
            for item in stmt.init.items:
                if isinstance(item, VarDecl):
                    self._emit_local_init(item)
        elif isinstance(stmt.init, Stmt):
            self._emit_stmt(stmt.init)

        cond_lbl = self._alloc_label("L")
        body_lbl = self._alloc_label("L")
        post_lbl = self._alloc_label("L")
        end_lbl = self._alloc_label("L")

        self._break_stack.append(end_lbl)
        self._continue_stack.append(post_lbl if stmt.post is not None else cond_lbl)

        self._emit_label(cond_lbl)
        if stmt.cond is not None:
            self._emit_cond_branch(stmt.cond, body_lbl, end_lbl)
        self._emit_label(body_lbl)
        self._emit_stmt(stmt.body)
        if stmt.post is not None:
            self._emit_label(post_lbl)
            self._emit_expr(stmt.post, want_result=False)
        self._emit_br(cond_lbl)
        self._emit_label(end_lbl)

        self._continue_stack.pop()
        self._break_stack.pop()

    def _emit_switch(self, stmt: SwitchStmt) -> None:
        end_lbl = self._alloc_label("L")
        self._break_stack.append(end_lbl)

        self._emit_expr(stmt.expr, want_result=True)
        case_labels: list[str] = []
        default_lbl: str | None = None
        for c in stmt.cases:
            lbl = self._alloc_label("L")
            case_labels.append(lbl)
            if c.value is None:
                default_lbl = lbl

        for c, lbl in zip(stmt.cases, case_labels):
            if c.value is not None:
                nxt = self._alloc_label("L")
                self._emit("ANEC", f"#{c.value & 0xFF:02X}")
                self._emit("BR", nxt)
                self._emit_br(lbl)
                self._emit_label(nxt)
        self._emit_br(default_lbl if default_lbl is not None else end_lbl)

        for c, lbl in zip(stmt.cases, case_labels):
            self._emit_label(lbl)
            for s in c.stmts:
                self._emit_stmt(s)
        self._emit_label(end_lbl)
        self._break_stack.pop()

    # --- Constant Evaluation & Helpers ---

    def _const_eval(self, expr: Expr) -> int | None:
        if isinstance(expr, IntLiteral):
            return expr.value
        if isinstance(expr, IdentExpr):
            if id(expr) in self.program.expr_symbols:
                return None
            if expr.name in self.program.enum_consts:
                return self.program.enum_consts[expr.name]
            return None
        if isinstance(expr, SizeofExpr):
            if expr.target_type is not None:
                return expr.target_type.size_bytes()
            if isinstance(expr.expr, StringLiteral):
                return len(expr.expr.value) + 1
            if isinstance(expr.expr, IdentExpr):
                sym = self.program.expr_symbols.get(id(expr.expr))
                if sym is not None:
                    return sym.ctype.size_bytes()
                return 1
            if expr.expr is not None and expr.expr.inferred_type is not None:
                return expr.expr.inferred_type.size_bytes()
            return 1
        if isinstance(expr, CastExpr):
            v = self._const_eval(expr.expr)
            if v is None:
                return None
            if expr.target_type.kind == "uint8":
                return v & 0xFF
            if expr.target_type.kind == "int8":
                v &= 0xFF
                return v - 256 if v >= 128 else v
            if expr.target_type.kind == "bool":
                return 1 if v else 0
            return v
        if isinstance(expr, UnaryExpr):
            v = self._const_eval(expr.operand)
            if v is None:
                return None
            if expr.op == "+":
                return v
            if expr.op == "-":
                return -v
            if expr.op == "~":
                return ~v
            if expr.op == "!":
                return 0 if v else 1
            return None
        if isinstance(expr, BinaryExpr):
            l = self._const_eval(expr.left)
            r = self._const_eval(expr.right)
            if l is None or r is None:
                return None
            ops = {
                "+": lambda a, b: a + b,
                "-": lambda a, b: a - b,
                "*": lambda a, b: a * b,
                "/": lambda a, b: int(a / b) if b != 0 else 0,
                "%": lambda a, b: a % b if b != 0 else 0,
                "<<": lambda a, b: a << b,
                ">>": lambda a, b: a >> b,
                "&": lambda a, b: a & b,
                "|": lambda a, b: a | b,
                "^": lambda a, b: a ^ b,
                "==": lambda a, b: int(a == b),
                "!=": lambda a, b: int(a != b),
                "<": lambda a, b: int(a < b),
                "<=": lambda a, b: int(a <= b),
                ">": lambda a, b: int(a > b),
                ">=": lambda a, b: int(a >= b),
                "&&": lambda a, b: int(bool(a) and bool(b)),
                "||": lambda a, b: int(bool(a) or bool(b)),
            }
            if expr.op in ops:
                return ops[expr.op](l, r)
        return None

    def _direct_ram_operand(self, expr: Expr) -> str | None:
        if isinstance(expr, IdentExpr):
            sym = self.program.expr_symbols.get(id(expr))
            if sym is not None and sym.scope_kind in ("global", "param", "local", "at_addr"):
                if not sym.ctype.is_array():
                    return self._sym_addr_expr(sym)
        if isinstance(expr, UnaryExpr) and expr.op == "*":
            c = self._const_eval(expr.operand)
            if c is not None:
                return f"#{c & 0xFF:02X}"
        return None

    def _is_leaf(self, expr: Expr) -> bool:
        if self._const_eval(expr) is not None:
            return True
        return self._direct_ram_operand(expr) is not None

    # --- Conditional Branching ---

    def _emit_cond_branch(self, cond: Expr, true_lbl: str, false_lbl: str) -> None:
        cval = self._const_eval(cond)
        if cval is not None:
            self._emit_br(true_lbl if (cval & 0xFF) != 0 else false_lbl)
            return

        if isinstance(cond, UnaryExpr) and cond.op == "!":
            self._emit_cond_branch(cond.operand, false_lbl, true_lbl)
            return

        if isinstance(cond, BinaryExpr):
            if cond.op == "&&":
                mid = self._alloc_label("L")
                self._emit_cond_branch(cond.left, mid, false_lbl)
                self._emit_label(mid)
                self._emit_cond_branch(cond.right, true_lbl, false_lbl)
                return
            if cond.op == "||":
                mid = self._alloc_label("L")
                self._emit_cond_branch(cond.left, true_lbl, mid)
                self._emit_label(mid)
                self._emit_cond_branch(cond.right, true_lbl, false_lbl)
                return

            if cond.op in ("==", "!="):
                rc = self._const_eval(cond.right)
                if rc == 0 and isinstance(cond.left, BinaryExpr) and cond.left.op == "&":
                    t_lbl, f_lbl = (false_lbl, true_lbl) if cond.op == "==" else (true_lbl, false_lbl)
                    if self._emit_bit_test_branch(cond.left, t_lbl, f_lbl):
                        return

            if cond.op == "&":
                if self._emit_bit_test_branch(cond, true_lbl, false_lbl):
                    return

            if cond.op in ("==", "!=", "<", "<=", ">", ">="):
                self._emit_cmp_branch(cond.op, cond.left, cond.right, true_lbl, false_lbl)
                return

        self._emit_expr(cond, want_result=True)
        self._emit("ANEC", "#00")
        self._emit("BR", true_lbl)
        self._emit_br(false_lbl)

    def _emit_bit_test_branch(self, expr: BinaryExpr, true_lbl: str, false_lbl: str) -> bool:
        rc = self._const_eval(expr.right)
        lc = self._const_eval(expr.left)
        if rc is not None:
            mask = rc & 0xFF
            target_expr = expr.left
        elif lc is not None:
            mask = lc & 0xFF
            target_expr = expr.right
        else:
            return False

        if mask == 0:
            self._emit_br(false_lbl)
            return True
        if (mask & (mask - 1)) == 0:
            ram_op = self._direct_ram_operand(target_expr)
            if ram_op is not None:
                self._emit("TCX", ram_op)
                self._emit("TSTCM", f"#{mask:02X}")
            else:
                self._emit_expr(target_expr, want_result=True)
                self._emit("TSTCA", f"#{mask:02X}")
            self._emit("BR", true_lbl)
            self._emit_br(false_lbl)
            return True
        return False

    def _is_signed_cmp(self, left: Expr, right: Expr) -> bool:
        lt = left.inferred_type or TYPE_UINT8
        rt = right.inferred_type or TYPE_UINT8
        return lt.is_signed() and rt.is_signed()

    def _emit_cmp_branch(self, op: str, left: Expr, right: Expr, true_lbl: str, false_lbl: str) -> None:
        rc = self._const_eval(right)
        lc = self._const_eval(left)
        is_signed = self._is_signed_cmp(left, right)

        if rc is None and lc is not None:
            flip = {"==": "==", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
            self._emit_cmp_branch(flip[op], right, left, true_lbl, false_lbl)
            return

        if rc is not None:
            c8 = rc & 0xFF
            if op in ("==", "!="):
                self._emit_expr(left, want_result=True)
                self._emit("ANEC", f"#{c8:02X}")
                if op == "!=":
                    self._emit("BR", true_lbl)
                    self._emit_br(false_lbl)
                else:
                    self._emit("BR", false_lbl)
                    self._emit_br(true_lbl)
                return

            if is_signed:
                self._emit_expr(left, want_result=True)
                self._emit("ACAAC", "#80")
                c8 = (c8 ^ 0x80) & 0xFF
            else:
                self._emit_expr(left, want_result=True)

            if op == ">=":
                self._emit("AGEC", f"#{c8:02X}")
                self._emit("BR", true_lbl)
                self._emit_br(false_lbl)
            elif op == "<":
                self._emit("AGEC", f"#{c8:02X}")
                self._emit("BR", false_lbl)
                self._emit_br(true_lbl)
            elif op == ">":
                if c8 == 255:
                    self._emit_br(false_lbl)
                else:
                    self._emit("AGEC", f"#{c8 + 1:02X}")
                    self._emit("BR", true_lbl)
                    self._emit_br(false_lbl)
            elif op == "<=":
                if c8 == 255:
                    self._emit_br(true_lbl)
                else:
                    self._emit("AGEC", f"#{c8 + 1:02X}")
                    self._emit("BR", false_lbl)
                    self._emit_br(true_lbl)
            return

        if op in (">", "<="):
            op = "<" if op == ">" else ">="
            left, right = right, left

        if op in ("==", "!="):
            ram_r = self._direct_ram_operand(right)
            if ram_r is not None:
                self._emit_expr(left, want_result=True)
                self._emit("TCX", ram_r)
                self._emit("SMAAN")
            else:
                sp = self._push_spill()
                self._emit_expr(right, want_result=True)
                self._emit("TAMD", sp)
                self._emit_expr(left, want_result=True)
                self._emit("TCX", sp)
                self._emit("SMAAN")
                self._pop_spill()
            self._emit("ANEC", "#00")
            if op == "!=":
                self._emit("BR", true_lbl)
                self._emit_br(false_lbl)
            else:
                self._emit("BR", false_lbl)
                self._emit_br(true_lbl)
            return

        if is_signed:
            sp = self._push_spill()
            self._emit_expr(right, want_result=True)
            self._emit("ACAAC", "#80")
            self._emit("TAMD", sp)
            self._emit_expr(left, want_result=True)
            self._emit("ACAAC", "#80")
            self._emit("TCX", sp)
            self._emit("SMAAN")
            self._pop_spill()
        else:
            ram_r = self._direct_ram_operand(right)
            if ram_r is not None:
                self._emit_expr(left, want_result=True)
                self._emit("TCX", ram_r)
                self._emit("SMAAN")
            else:
                sp = self._push_spill()
                self._emit_expr(right, want_result=True)
                self._emit("TAMD", sp)
                self._emit_expr(left, want_result=True)
                self._emit("TCX", sp)
                self._emit("SMAAN")
                self._pop_spill()

        if op == "<":
            self._emit("BR", true_lbl)
            self._emit_br(false_lbl)
        else:
            self._emit("BR", false_lbl)
            self._emit_br(true_lbl)

    # --- Expressions (result left in lower 8 bits of A when want_result=True) ---

    def _emit_expr(self, expr: Expr, want_result: bool = True) -> None:
        cval = self._const_eval(expr)
        if cval is not None:
            if want_result:
                c8 = cval & 0xFF
                self._emit("CLA" if c8 == 0 else "TCA", "" if c8 == 0 else f"#{c8:02X}")
            return

        if isinstance(expr, IdentExpr):
            if not want_result:
                return
            sym = self.program.expr_symbols[id(expr)]
            if sym.ctype.is_array():
                assert sym.scope_kind != "rom_const"
                addr = self.ram.symbol_addrs[sym.sym_id]
                self._emit("TCA", f"#{addr:02X}")
            else:
                self._emit("TMAD", self._sym_addr_expr(sym))
            return

        if isinstance(expr, CastExpr):
            self._emit_expr(expr.expr, want_result=want_result)
            if want_result and expr.target_type.kind == "bool":
                nz_lbl = self._alloc_label("L")
                end_lbl = self._alloc_label("L")
                self._emit("ANEC", "#00")
                self._emit("BR", nz_lbl)
                self._emit_br(end_lbl)
                self._emit_label(nz_lbl)
                self._emit("TCA", "#01")
                self._emit_label(end_lbl)
            return

        if isinstance(expr, UnaryExpr):
            self._emit_unary(expr, want_result=want_result)
            return

        if isinstance(expr, IndexExpr):
            self._emit_index_load(expr, want_result=want_result)
            return

        if isinstance(expr, BinaryExpr):
            self._emit_binary(expr, want_result=want_result)
            return

        if isinstance(expr, AssignExpr):
            self._emit_assign(expr, want_result=want_result)
            return

        if isinstance(expr, TernaryExpr):
            then_lbl = self._alloc_label("L")
            else_lbl = self._alloc_label("L")
            end_lbl = self._alloc_label("L")
            self._emit_cond_branch(expr.cond, then_lbl, else_lbl)
            self._emit_label(then_lbl)
            self._emit_expr(expr.then_expr, want_result=want_result)
            self._emit_br(end_lbl)
            self._emit_label(else_lbl)
            self._emit_expr(expr.else_expr, want_result=want_result)
            self._emit_label(end_lbl)
            return

        if isinstance(expr, CallExpr):
            self._emit_call_expr(expr, want_result=want_result)
            return

        raise CodegenError(f"Unsupported expression in codegen: {type(expr).__name__}")

    def _emit_unary(self, expr: UnaryExpr, want_result: bool) -> None:
        if expr.op == "+":
            self._emit_expr(expr.operand, want_result=want_result)
            return

        if expr.op == "-":
            self._emit_expr(expr.operand, want_result=want_result)
            if want_result:
                t0 = self._scratch(0)
                self._emit("TAMD", t0)
                self._emit("CLA")
                self._emit("TCX", t0)
                self._emit("SMAAN")
            return

        if expr.op == "~":
            self._emit_expr(expr.operand, want_result=want_result)
            if want_result:
                t0 = self._scratch(0)
                self._emit("TAMD", t0)
                self._emit("TCA", "#FF")
                self._emit("TCX", t0)
                self._emit("SMAAN")
            return

        if expr.op == "!":
            t_lbl = self._alloc_label("L")
            f_lbl = self._alloc_label("L")
            end_lbl = self._alloc_label("L")
            self._emit_cond_branch(expr.operand, t_lbl, f_lbl)
            self._emit_label(t_lbl)
            if want_result:
                self._emit("CLA")
            self._emit_br(end_lbl)
            self._emit_label(f_lbl)
            if want_result:
                self._emit("TCA", "#01")
            self._emit_label(end_lbl)
            return

        if expr.op == "&":
            if not want_result:
                return
            if isinstance(expr.operand, IdentExpr):
                sym = self.program.expr_symbols[id(expr.operand)]
                addr = self._sym_addr_int(sym)
                assert addr is not None
                self._emit("TCA", f"#{addr:02X}")
            elif isinstance(expr.operand, IndexExpr):
                self._emit_lvalue_addr_to_a(expr.operand)
            return

        if expr.op == "*":
            caddr = self._const_eval(expr.operand)
            if caddr is not None:
                if want_result:
                    self._emit("TMAD", f"#{caddr & 0xFF:02X}")
                return
            self._emit_expr(expr.operand, want_result=want_result)
            if want_result:
                self._emit("TAX")
                self._emit("TMA")
            return

        if expr.op in ("pre++", "pre--", "post++", "post--"):
            is_inc = expr.op.endswith("++")
            is_pre = expr.op.startswith("pre")
            ram_op = self._direct_ram_operand(expr.operand)
            if ram_op is not None:
                if not want_result:
                    self._emit("TCX", ram_op)
                    self._emit("INCMC" if is_inc else "DECMN")
                    return
                if is_pre:
                    self._emit("TCX", ram_op)
                    self._emit("INCMC" if is_inc else "DECMN")
                    self._emit("TMA")
                else:
                    self._emit("TCX", ram_op)
                    self._emit("TMA")
                    self._emit("INCMC" if is_inc else "DECMN")
                return
            sp = self._push_spill()
            self._emit_lvalue_addr_to_a(expr.operand)
            self._emit("TAX")
            if want_result and not is_pre:
                self._emit("TMA")
                self._emit("TAMD", sp)
                self._emit("INCMC" if is_inc else "DECMN")
                self._emit("TMAD", sp)
            else:
                self._emit("INCMC" if is_inc else "DECMN")
                if want_result:
                    self._emit("TMA")
            self._pop_spill()
            return

    def _emit_lvalue_addr_to_a(self, expr: Expr) -> None:
        if isinstance(expr, IdentExpr):
            sym = self.program.expr_symbols[id(expr)]
            addr = self._sym_addr_int(sym)
            assert addr is not None
            self._emit("TCA", f"#{addr:02X}")
            return
        if isinstance(expr, UnaryExpr) and expr.op == "*":
            self._emit_expr(expr.operand, want_result=True)
            return
        if isinstance(expr, IndexExpr):
            if isinstance(expr.base, IdentExpr):
                sym = self.program.expr_symbols[id(expr.base)]
                if sym.ctype.is_array():
                    base_addr = self._sym_addr_int(sym)
                    assert base_addr is not None
                    ic = self._const_eval(expr.index)
                    if ic is not None:
                        self._emit("TCA", f"#{(base_addr + ic) & 0xFF:02X}")
                        return
                    self._emit_expr(expr.index, want_result=True)
                    self._emit("ACAAC", f"#{base_addr:02X}")
                    return
            cbase = self._const_eval(expr.base)
            if cbase is not None:
                ic = self._const_eval(expr.index)
                if ic is not None:
                    self._emit("TCA", f"#{(cbase + ic) & 0xFF:02X}")
                    return
                self._emit_expr(expr.index, want_result=True)
                self._emit("ACAAC", f"#{cbase & 0xFF:02X}")
                return
            sp = self._push_spill()
            self._emit_expr(expr.index, want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(expr.base, want_result=True)
            self._emit("TCX", sp)
            self._emit("AMAAC")
            self._pop_spill()
            return
        raise CodegenError("Cannot take address of non-lvalue")

    def _emit_index_load(self, expr: IndexExpr, want_result: bool) -> None:
        if isinstance(expr.base, IdentExpr):
            sym = self.program.expr_symbols[id(expr.base)]
            if sym.scope_kind == "rom_const":
                assert sym.const_bytes is not None
                ic = self._const_eval(expr.index)
                if ic is not None and 0 <= ic < len(sym.const_bytes):
                    if want_result:
                        b = sym.const_bytes[ic]
                        self._emit("CLA" if b == 0 else "TCA", "" if b == 0 else f"#{b:02X}")
                    return
                lbl = self._rom_asm_labels[sym.sym_id]
                self._emit_expr(expr.index, want_result=True)
                if want_result:
                    self._emit_clean_a_u8()
                    self._emit_rom_lookup(lbl)
                return

        if not want_result:
            self._emit_expr(expr.base, want_result=False)
            self._emit_expr(expr.index, want_result=False)
            return

        self._emit_lvalue_addr_to_a(expr)
        self._emit("TAX")
        self._emit("TMA")

    def _emit_rom_lookup(self, rom_label: str) -> None:
        """Expects 8-bit clean index in A. Loads ROM[rom_label + A] into A."""
        self._emit("TAB", comment=f"ROM lookup {rom_label}")
        if self.target.rom_size <= 4096:
            self._emit("CLA")
            self._emit("ACAAC", rom_label)
            self._emit("ABAAC")
            self._emit("LUAA")
            return

        if self.target.banked_rom:
            self._emit("TCX", f"#{self.target.pb_ddr:02X}")
            self._emit("ORCM", "#0C")
            self._emit("TCX", f"#{self.target.pb_dor:02X}")
            self._emit("ANDCM", "#F3")
            self._emit("ORCM", f"{rom_label}/8192*2/3*4")
            self._emit("TCA", f"({rom_label}&8191)+({rom_label}/8192+3/4*8192)/256")
            self._emit("SALA4")
            self._emit("SALA4")
            self._emit("ACAAC", f"{rom_label}&255")
            self._emit("ABAAC")
            self._emit("LUAA")
            return

        self._emit("TCA", f"{rom_label}/256")
        self._emit("SALA4")
        self._emit("SALA4")
        self._emit("ACAAC", f"{rom_label}&255")
        self._emit("ABAAC")
        self._emit("LUAA")

    def _emit_binary(self, expr: BinaryExpr, want_result: bool) -> None:
        if expr.op == ",":
            self._emit_expr(expr.left, want_result=False)
            self._emit_expr(expr.right, want_result=want_result)
            return

        if expr.op in ("&&", "||", "==", "!=", "<", "<=", ">", ">="):
            t_lbl = self._alloc_label("L")
            f_lbl = self._alloc_label("L")
            end_lbl = self._alloc_label("L")
            self._emit_cond_branch(expr, t_lbl, f_lbl)
            self._emit_label(t_lbl)
            if want_result:
                self._emit("TCA", "#01")
            self._emit_br(end_lbl)
            self._emit_label(f_lbl)
            if want_result:
                self._emit("CLA")
            self._emit_label(end_lbl)
            return

        if not want_result:
            self._emit_expr(expr.left, want_result=False)
            self._emit_expr(expr.right, want_result=False)
            return

        lc = self._const_eval(expr.left)
        rc = self._const_eval(expr.right)

        if expr.op == "+":
            if rc is not None:
                c8 = rc & 0xFF
                self._emit_expr(expr.left, want_result=True)
                if c8 == 1:
                    self._emit("IAC")
                elif c8 != 0:
                    self._emit("ACAAC", f"#{c8:02X}")
                return
            if lc is not None:
                c8 = lc & 0xFF
                self._emit_expr(expr.right, want_result=True)
                if c8 == 1:
                    self._emit("IAC")
                elif c8 != 0:
                    self._emit("ACAAC", f"#{c8:02X}")
                return
            ram_r = self._direct_ram_operand(expr.right)
            if ram_r is not None:
                self._emit_expr(expr.left, want_result=True)
                self._emit("TCX", ram_r)
                self._emit("AMAAC")
                return
            sp = self._push_spill()
            self._emit_expr(expr.right, want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(expr.left, want_result=True)
            self._emit("TCX", sp)
            self._emit("AMAAC")
            self._pop_spill()
            return

        if expr.op == "-":
            if rc is not None:
                c8 = rc & 0xFF
                self._emit_expr(expr.left, want_result=True)
                if c8 != 0:
                    neg = (-c8) & 0xFF
                    self._emit("ACAAC", f"#{neg:02X}")
                return
            ram_r = self._direct_ram_operand(expr.right)
            if ram_r is not None:
                self._emit_expr(expr.left, want_result=True)
                self._emit("TCX", ram_r)
                self._emit("SMAAN")
                return
            sp = self._push_spill()
            self._emit_expr(expr.right, want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(expr.left, want_result=True)
            self._emit("TCX", sp)
            self._emit("SMAAN")
            self._pop_spill()
            return

        if expr.op == "<<":
            if rc is not None:
                sh = rc & 0xFF
                if sh >= 8:
                    self._emit_expr(expr.left, want_result=False)
                    self._emit("CLA")
                    return
                self._emit_expr(expr.left, want_result=True)
                if sh >= 4:
                    self._emit("SALA4")
                    sh -= 4
                for _ in range(sh):
                    self._emit("SALA")
                return
            self._emit_helper_call2("SHL8", expr.left, expr.right)
            return

        if expr.op == ">>":
            is_signed = (expr.inferred_type or TYPE_UINT8).is_signed()
            if rc is not None:
                sh = rc & 0xFF
                if sh == 0:
                    self._emit_expr(expr.left, want_result=True)
                    return
                if sh >= 8:
                    self._emit_expr(expr.left, want_result=True)
                    if not is_signed:
                        self._emit("CLA")
                        return
                    sh = 7
                self._emit_expr(expr.left, want_result=True)
                if is_signed:
                    t0 = self._scratch(0)
                    self._emit("EXTSG")
                    self._emit("TAMD", t0)
                    self._emit("TMAD", t0)
                    self._emit("AXCA", f"#{1 << (7 - sh):02X}")
                    self._emit("INTGR")
                else:
                    self._emit_clean_a_u8()
                    self._emit("AXCA", f"#{1 << (7 - sh):02X}")
                return
            self._emit_helper_call2("ASHR8" if is_signed else "LSHR8", expr.left, expr.right)
            return

        if expr.op == "&":
            if rc is not None:
                c8 = rc & 0xFF
                if c8 == 0:
                    self._emit_expr(expr.left, want_result=False)
                    self._emit("CLA")
                    return
                if c8 == 0xFF:
                    self._emit_expr(expr.left, want_result=True)
                    return
                t0 = self._scratch(0)
                self._emit_expr(expr.left, want_result=True)
                self._emit("TAMD", t0)
                self._emit("TCX", t0)
                self._emit("ANDCM", f"#{c8:02X}")
                self._emit("TMA")
                return
            if lc is not None:
                self._emit_binary(BinaryExpr(expr.loc, "&", expr.right, expr.left), want_result=True)
                return
            self._emit_helper_call2("AND8", expr.left, expr.right)
            return

        if expr.op == "|":
            if rc is not None:
                c8 = rc & 0xFF
                if c8 == 0:
                    self._emit_expr(expr.left, want_result=True)
                    return
                if c8 == 0xFF:
                    self._emit_expr(expr.left, want_result=False)
                    self._emit("TCA", "#FF")
                    return
                t0 = self._scratch(0)
                self._emit_expr(expr.left, want_result=True)
                self._emit("TAMD", t0)
                self._emit("TCX", t0)
                self._emit("ORCM", f"#{c8:02X}")
                self._emit("TMA")
                return
            if lc is not None:
                self._emit_binary(BinaryExpr(expr.loc, "|", expr.right, expr.left), want_result=True)
                return
            self._emit_helper_call2("OR8", expr.left, expr.right)
            return

        if expr.op == "^":
            if rc is not None and (rc & 0xFF) == 0:
                self._emit_expr(expr.left, want_result=True)
                return
            if rc is not None and (rc & 0xFF) == 0xFF:
                self._emit_unary(UnaryExpr(expr.loc, "~", expr.left), want_result=True)
                return
            self._emit_helper_call2("XOR8", expr.left, expr.right)
            return

        if expr.op == "*":
            if rc is not None:
                c8 = rc & 0xFF
                if c8 == 0:
                    self._emit_expr(expr.left, want_result=False)
                    self._emit("CLA")
                    return
                if c8 == 1:
                    self._emit_expr(expr.left, want_result=True)
                    return
                if (c8 & (c8 - 1)) == 0:
                    sh = c8.bit_length() - 1
                    self._emit_expr(expr.left, want_result=True)
                    if sh >= 4:
                        self._emit("SALA4")
                        sh -= 4
                    for _ in range(sh):
                        self._emit("SALA")
                    return
            if lc is not None and (lc & 0xFF) in (0, 1, 2, 4, 8, 16, 32, 64, 128):
                self._emit_binary(BinaryExpr(expr.loc, "*", expr.right, expr.left), want_result=True)
                return
            self._emit_helper_call2("MUL8", expr.left, expr.right)
            return

        if expr.op in ("/", "%"):
            is_signed = (expr.inferred_type or TYPE_UINT8).is_signed()
            if not is_signed and rc is not None and (rc & 0xFF) != 0:
                c8 = rc & 0xFF
                if c8 == 1:
                    self._emit_expr(expr.left, want_result=True)
                    if expr.op == "%":
                        self._emit("CLA")
                    return
                if (c8 & (c8 - 1)) == 0:
                    if expr.op == "/":
                        sh = c8.bit_length() - 1
                        self._emit_expr(expr.left, want_result=True)
                        self._emit_clean_a_u8()
                        self._emit("AXCA", f"#{1 << (7 - sh):02X}")
                        return
                    t0 = self._scratch(0)
                    self._emit_expr(expr.left, want_result=True)
                    self._emit("TAMD", t0)
                    self._emit("TCX", t0)
                    self._emit("ANDCM", f"#{c8 - 1:02X}")
                    self._emit("TMA")
                    return
            if is_signed:
                helper = "SDIV8" if expr.op == "/" else "SMOD8"
            else:
                helper = "UDIV8" if expr.op == "/" else "UMOD8"
            self._emit_helper_call2(helper, expr.left, expr.right)
            return

        raise CodegenError(f"Unsupported binary operator {expr.op}")

    def _emit_helper_call2(self, base: str, left: Expr, right: Expr) -> None:
        sp = self._push_spill()
        self._emit_expr(right, want_result=True)
        self._emit("TAMD", sp)
        self._emit_expr(left, want_result=True)
        self._emit("TAMD", self._scratch(0))
        self._emit("TMAD", sp)
        self._emit("TAMD", self._scratch(1))
        self._pop_spill()
        self._emit_call(self._helper_name(base))

    # --- Assignment ---

    def _emit_assign(self, expr: AssignExpr, want_result: bool) -> None:
        ram_target = self._direct_ram_operand(expr.target)
        op = expr.op

        # Fast direct RAM compound assignments: x |= c, x &= c, x += c, x -= c
        if ram_target is not None and op != "=":
            base_op = op[:-1]
            rc = self._const_eval(expr.value)
            if base_op == "&" and rc is not None:
                self._emit("TCX", ram_target)
                self._emit("ANDCM", f"#{rc & 0xFF:02X}")
                if want_result:
                    self._emit("TMA")
                return
            if base_op == "|" and rc is not None:
                self._emit("TCX", ram_target)
                self._emit("ORCM", f"#{rc & 0xFF:02X}")
                if want_result:
                    self._emit("TMA")
                return
            if base_op == "+" and rc == 1:
                self._emit("TCX", ram_target)
                self._emit("INCMC")
                if want_result:
                    self._emit("TMA")
                return
            if base_op == "-" and rc == 1:
                self._emit("TCX", ram_target)
                self._emit("DECMN")
                if want_result:
                    self._emit("TMA")
                return

        if op != "=":
            base_op = op[:-1]
            synth_bin = BinaryExpr(expr.loc, base_op, expr.target, expr.value)
            synth_bin.inferred_type = expr.inferred_type
            val_expr: Expr = synth_bin
        else:
            val_expr = expr.value

        if ram_target is not None:
            self._emit_expr(val_expr, want_result=True)
            self._emit("TAMD", ram_target)
            return

        # Indirect lvalue (*p = v or arr[i] = v)
        sp = self._push_spill()
        self._emit_expr(val_expr, want_result=True)
        self._emit("TAMD", sp)
        self._emit_lvalue_addr_to_a(expr.target)
        self._emit("TAX")
        self._emit("TMAD", sp)
        self._emit("TAM")
        self._pop_spill()

    # --- Calls & Hardware Intrinsics ---

    def _emit_call_expr(self, expr: CallExpr, want_result: bool) -> None:
        if expr.callee in INTRINSICS:
            self._emit_intrinsic(expr, want_result=want_result)
            return

        af = self.program.functions[expr.callee]
        if len(expr.args) == 0:
            self._emit_call(self._func_asm_labels[expr.callee])
            return

        # Evaluate all arguments into spill slots BEFORE copying to callee params,
        # because evaluating later arguments (which may call functions) could overlay callee params!
        if len(expr.args) == 1:
            self._emit_expr(expr.args[0], want_result=True)
            self._emit("TAMD", self._sym_addr_expr(af.params[0]))
            self._emit_call(self._func_asm_labels[expr.callee])
            return

        spills: list[str] = []
        for arg in expr.args:
            sp = self._push_spill()
            spills.append(sp)
            self._emit_expr(arg, want_result=True)
            self._emit("TAMD", sp)

        for sp, param in zip(spills, af.params):
            self._emit("TMAD", sp)
            self._emit("TAMD", self._sym_addr_expr(param))

        for _ in spills:
            self._pop_spill()

        self._emit_call(self._func_asm_labels[expr.callee])

    def _emit_intrinsic(self, expr: CallExpr, want_result: bool) -> None:
        name = expr.callee
        args = expr.args

        if name == "__nop":
            self._emit("INTGR")
            return
        if name == "__setoff":
            self._emit("SETOFF")
            return
        if name == "__set_mode":
            self._emit_expr(args[0], want_result=True)
            self._emit("TAMODE")
            return
        if name == "__set_timer":
            self._emit_expr(args[0], want_result=True)
            self._emit("TATM")
            return
        if name == "__get_timer":
            if want_result:
                self._emit("TTMA")
            return
        if name == "__set_prescale":
            self._emit_expr(args[0], want_result=True)
            self._emit("TAPSC")
            return
        if name == "__set_synth":
            self._emit_expr(args[0], want_result=True)
            self._emit("TASYN")
            return
        if name == "__set_synth14":
            sp = self._push_spill()
            self._emit_expr(args[1], want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(args[0], want_result=True)
            self._emit("SALA4")
            self._emit("SALA4")
            self._emit("TCX", sp)
            self._emit("AMAAC")
            self._pop_spill()
            self._emit("TASYN")
            return
        if name == "__synth_write12":
            sp_idx = self._push_spill()
            sp_lo = self._push_spill()
            self._emit_expr(args[0], want_result=True)
            self._emit("TAMD", sp_idx)
            self._emit_expr(args[2], want_result=True)
            self._emit("TAMD", sp_lo)
            self._emit_expr(args[1], want_result=True)
            self._emit("SALA4")
            self._emit("SALA4")
            self._emit("TCX", sp_lo)
            self._emit("AMAAC")
            self._emit("TMXD", sp_idx)
            self._emit("TAM")
            self._pop_spill()
            self._pop_spill()
            return
        if name == "__rand":
            if want_result:
                self._emit("TRNDA")
            return
        if name == "__rom_read":
            sp = self._push_spill()
            self._emit_expr(args[1], want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(args[0], want_result=True)
            self._emit("SALA4")
            self._emit("SALA4")
            self._emit("TCX", sp)
            self._emit("AMAAC")
            self._pop_spill()
            self._emit("LUAA")
            return
        if name == "__rom_init_stream":
            sp = self._push_spill()
            self._emit_expr(args[1], want_result=True)
            self._emit("TAMD", sp)
            self._emit_expr(args[0], want_result=True)
            self._emit("SALA4")
            self._emit("SALA4")
            self._emit("TCX", sp)
            self._emit("AMAAC")
            self._pop_spill()
            self._emit("LUAPS")
            return
        if name == "__rom_get_bits":
            n = self._const_eval(args[0])
            assert n is not None and 1 <= n <= 8
            self._emit("CLA")
            self._emit("GET", str(n))
            return
        if name in ("__rom_addr_hi", "__rom_addr_lo"):
            if want_result:
                arg = args[0]
                assert isinstance(arg, IdentExpr)
                sym = self.program.expr_symbols[id(arg)]
                lbl = self._rom_asm_labels[sym.sym_id]
                if name == "__rom_addr_hi":
                    self._emit("TCA", f"{lbl}/256")
                else:
                    self._emit("TCA", f"{lbl}&255")
            return

    # --- Runtime Helpers ---

    def _emit_runtime_helpers(self) -> None:
        if self._needed_helpers_main:
            self._emit_helper_suite(self._needed_helpers_main, is_isr=False)
        if self._needed_helpers_isr:
            self._emit_helper_suite(self._needed_helpers_isr, is_isr=True)

    def _emit_helper_suite(self, needed: set[str], is_isr: bool) -> None:
        p = "_I" if is_isr else "_"
        s = (lambda i: f"_IS{i}") if is_isr else (lambda i: f"_T{i}")

        if "MUL8" in needed:
            lbl = f"{p}MUL8"
            loop = f"{p}MUL8L"
            add = f"{p}MUL8A"
            shf = f"{p}MUL8S"
            self._emit("CLA", label=lbl, comment="8x8->8 multiply")
            self._emit("TAMD", s(2))
            self._emit("TCX", s(1), label=loop)
            self._emit("TSTCM", "#01")
            self._emit("BR", add)
            self._emit("BR", shf)
            self._emit("TMAD", s(2), label=add)
            self._emit("TCX", s(0))
            self._emit("AMAAC")
            self._emit("TAMD", s(2))
            self._emit("TMAD", s(0), label=shf)
            self._emit("SALA")
            self._emit("TAMD", s(0))
            self._emit("TMAD", s(1))
            self._emit("AXCA", "#40")
            self._emit("TAMD", s(1))
            self._emit("ANEC", "#00")
            self._emit("BR", loop)
            self._emit("TMAD", s(2))
            self._emit("RETN")

        if needed & {"UDIV8", "UMOD8", "SDIV8", "SMOD8"}:
            self._emit_divmod_helpers(needed, p, s)

        for bitop in ("AND8", "OR8", "XOR8"):
            if bitop in needed:
                self._emit_bitwise_helper(bitop, p, s)

        if "SHL8" in needed:
            lbl = f"{p}SHL8"
            loop = f"{p}SHLL"
            zero = f"{p}SHLZ"
            done = f"{p}SHLD"
            self._emit("TMAD", s(1), label=lbl, comment="8-bit left shift")
            self._emit("ANEC", "#00")
            self._emit("BR", f"{p}SHLN")
            self._emit("TMAD", s(0))
            self._emit("RETN")
            self._emit("AGEC", "#08", label=f"{p}SHLN")
            self._emit("BR", zero)
            self._emit("CLA")
            self._emit("TCX", s(1))
            self._emit("SMAAN")
            self._emit("TAB")
            self._emit("TMAD", s(0))
            self._emit("SALA", label=loop)
            self._emit("IBC")
            self._emit("BR", done)
            self._emit("INTGR")
            self._emit("BR", loop)
            self._emit("CLA", label=zero)
            self._emit("RETN", label=done)

        if "LSHR8" in needed:
            lbl = f"{p}LSHR8"
            loop = f"{p}LSRL"
            zero = f"{p}LSRZ"
            done = f"{p}LSRD"
            self._emit("TMAD", s(1), label=lbl, comment="8-bit logical right shift")
            self._emit("ANEC", "#00")
            self._emit("BR", f"{p}LSRN")
            self._emit("TMAD", s(0))
            self._emit("RETN")
            self._emit("AGEC", "#08", label=f"{p}LSRN")
            self._emit("BR", zero)
            self._emit("CLA")
            self._emit("TCX", s(1))
            self._emit("SMAAN")
            self._emit("TAB")
            self._emit("TMAD", s(0))
            self._emit("AXCA", "#40", label=loop)
            self._emit("TAMD", s(0))
            self._emit("TMAD", s(0))
            self._emit("IBC")
            self._emit("BR", done)
            self._emit("INTGR")
            self._emit("BR", loop)
            self._emit("CLA", label=zero)
            self._emit("RETN", label=done)

        if "ASHR8" in needed:
            lbl = f"{p}ASHR8"
            loop = f"{p}ASRL"
            sat = f"{p}ASRS"
            done = f"{p}ASRD"
            self._emit("TMAD", s(1), label=lbl, comment="8-bit arithmetic right shift")
            self._emit("ANEC", "#00")
            self._emit("BR", f"{p}ASRN")
            self._emit("TMAD", s(0))
            self._emit("RETN")
            self._emit("AGEC", "#08", label=f"{p}ASRN")
            self._emit("BR", sat)
            self._emit("CLA")
            self._emit("TCX", s(1))
            self._emit("SMAAN")
            self._emit("TAB")
            self._emit("EXTSG")
            self._emit("TMAD", s(0))
            self._emit("AXCA", "#40", label=loop)
            self._emit("IBC")
            self._emit("BR", done)
            self._emit("INTGR")
            self._emit("BR", loop)
            self._emit("EXTSG", label=sat)
            self._emit("TMAD", s(0))
            self._emit("AXCA", "#01")
            self._emit("INTGR", label=done)
            self._emit("RETN")

    def _emit_divmod_helpers(self, needed: set[str], p: str, s) -> None:
        # s(0)=dividend, s(1)=divisor, s(2)=remainder, s(3)=flags (bit0: mod, bit6: neg_q, bit5: neg_r)
        go = f"{p}DIVGO"
        ok = f"{p}DIVOK"
        loop = f"{p}DIVL"
        c1 = f"{p}DIVC1"
        c0 = f"{p}DIVC0"
        c1_hi = f"{p}DIV1H"
        c0_hi = f"{p}DIV0H"
        sub_ok = f"{p}DIVSB"
        nxt = f"{p}DIVNX"
        done = f"{p}DIVDN"
        ret_q = f"{p}DIVRQ"
        chk_neg = f"{p}DIVNG"

        if "UDIV8" in needed:
            self._emit("CLA", label=f"{p}UDIV8", comment="unsigned 8-bit div")
            self._emit("TAMD", s(3))
            self._emit("BR", go)
        if "UMOD8" in needed:
            self._emit("TCA", "#01", label=f"{p}UMOD8", comment="unsigned 8-bit mod")
            self._emit("TAMD", s(3))
            self._emit("BR", go)
        if "SDIV8" in needed or "SMOD8" in needed:
            if "SDIV8" in needed:
                self._emit("CLA", label=f"{p}SDIV8", comment="signed 8-bit div")
                self._emit("TAMD", s(3))
                if "SMOD8" in needed:
                    self._emit("BR", f"{p}SDVG")
            if "SMOD8" in needed:
                self._emit("TCA", "#01", label=f"{p}SMOD8", comment="signed 8-bit mod")
                self._emit("TAMD", s(3))
            self._emit("TCX", s(0), label=f"{p}SDVG")
            self._emit("TSTCM", "#80")
            self._emit("BR", f"{p}SDV0")
            self._emit("BR", f"{p}SDV1")
            # s0 < 0: negate s0, set bit6 and bit5 in s3
            self._emit("CLA", label=f"{p}SDV0")
            self._emit("TCX", s(0))
            self._emit("SMAAN")
            self._emit("TAMD", s(0))
            self._emit("TCX", s(3))
            self._emit("ORCM", "#60")
            # Check s1 < 0
            self._emit("TCX", s(1), label=f"{p}SDV1")
            self._emit("TSTCM", "#80")
            self._emit("BR", f"{p}SDV2")
            self._emit("BR", go)
            self._emit("CLA", label=f"{p}SDV2")
            self._emit("TCX", s(1))
            self._emit("SMAAN")
            self._emit("TAMD", s(1))
            # Toggle bit6 of s3
            self._emit("TCX", s(3))
            self._emit("TSTCM", "#40")
            self._emit("BR", f"{p}SDVC")
            self._emit("ORCM", "#40")
            self._emit("BR", go)
            self._emit("ANDCM", "#BF", label=f"{p}SDVC")
            self._emit("BR", go)

        # Core unsigned div/mod loop
        self._emit("TMAD", s(1), label=go)
        self._emit("ANEC", "#00")
        self._emit("BR", ok)
        self._emit("CLA")
        self._emit("RETN")

        self._emit("CLA", label=ok)
        self._emit("TAMD", s(2))
        self._emit("TCA", "#F8")
        self._emit("TAB")

        self._emit("TMAD", s(0), label=loop)
        self._emit("SALA")
        self._emit("BR", c1)
        # carry = 0
        self._emit("TAMD", s(0), label=c0)
        self._emit("TMAD", s(2))
        self._emit("SALA")
        self._emit("BR", c0_hi)
        self._emit("TAMD", s(2))
        self._emit("TCX", s(1))
        self._emit("SMAAN")
        self._emit("BR", nxt)
        self._emit("BR", sub_ok)
        self._emit("TCX", s(1), label=c0_hi)
        self._emit("SMAAN")
        self._emit("BR", sub_ok)
        self._emit("BR", sub_ok)

        # carry = 1
        self._emit("TAMD", s(0), label=c1)
        self._emit("TMAD", s(2))
        self._emit("SALA")
        self._emit("BR", c1_hi)
        self._emit("IAC")
        self._emit("TAMD", s(2))
        self._emit("TCX", s(1))
        self._emit("SMAAN")
        self._emit("BR", nxt)
        self._emit("BR", sub_ok)
        self._emit("IAC", label=c1_hi)
        self._emit("TCX", s(1))
        self._emit("SMAAN")
        self._emit("BR", sub_ok)
        self._emit("BR", sub_ok)

        self._emit("TAMD", s(2), label=sub_ok)
        self._emit("TCX", s(0))
        self._emit("ORCM", "#01")

        self._emit("IBC", label=nxt)
        self._emit("BR", done)
        self._emit("INTGR")
        self._emit("BR", loop)

        self._emit("TCX", s(3), label=done)
        self._emit("TSTCM", "#01")
        self._emit("BR", f"{p}DIVRM")
        self._emit("BR", ret_q)

        # Return remainder (negate if s3 & #20)
        self._emit("TMAD", s(2), label=f"{p}DIVRM")
        self._emit("TCX", s(3))
        self._emit("TSTCM", "#20")
        self._emit("BR", chk_neg)
        self._emit("RETN")

        # Return quotient (negate if s3 & #40)
        self._emit("TMAD", s(0), label=ret_q)
        self._emit("TCX", s(3))
        self._emit("TSTCM", "#40")
        self._emit("BR", chk_neg)
        self._emit("RETN")

        self._emit("TAMD", s(2), label=chk_neg)
        self._emit("CLA")
        self._emit("TCX", s(2))
        self._emit("SMAAN")
        self._emit("RETN")

    def _emit_bitwise_helper(self, bitop: str, p: str, s) -> None:
        lbl = f"{p}{bitop}"
        loop = f"{p}{bitop[0]}L"
        s0_1 = f"{p}{bitop[0]}1"
        s0_0 = f"{p}{bitop[0]}0"
        set1 = f"{p}{bitop[0]}S"
        nxt = f"{p}{bitop[0]}N"
        done = f"{p}{bitop[0]}D"

        self._emit("CLA", label=lbl, comment=f"8-bit {bitop}")
        self._emit("TAMD", s(2))
        self._emit("TCA", "#F8")
        self._emit("TAB")

        self._emit("TMAD", s(2), label=loop)
        self._emit("SALA")
        self._emit("TAMD", s(2))

        self._emit("TCX", s(0))
        self._emit("TSTCM", "#80")
        self._emit("BR", s0_1)
        self._emit("BR", s0_0)

        if bitop == "AND8":
            self._emit("TCX", s(1), label=s0_1)
            self._emit("TSTCM", "#80")
            self._emit("BR", set1)
            self._emit("BR", nxt)
            self._emit("BR", nxt, label=s0_0)
        elif bitop == "OR8":
            self._emit("BR", set1, label=s0_1)
            self._emit("TCX", s(1), label=s0_0)
            self._emit("TSTCM", "#80")
            self._emit("BR", set1)
            self._emit("BR", nxt)
        else:  # XOR8
            self._emit("TCX", s(1), label=s0_1)
            self._emit("TSTCM", "#80")
            self._emit("BR", nxt)
            self._emit("BR", set1)
            self._emit("TCX", s(1), label=s0_0)
            self._emit("TSTCM", "#80")
            self._emit("BR", set1)
            self._emit("BR", nxt)

        self._emit("TCX", s(2), label=set1)
        self._emit("ORCM", "#01")

        self._emit("TMAD", s(0), label=nxt)
        self._emit("SALA")
        self._emit("TAMD", s(0))
        self._emit("TMAD", s(1))
        self._emit("SALA")
        self._emit("TAMD", s(1))
        self._emit("IBC")
        self._emit("BR", done)
        self._emit("INTGR")
        self._emit("BR", loop)

        self._emit("TMAD", s(2), label=done)
        self._emit("RETN")

    # --- Peephole Optimizer ---

    def _peephole_optimize(self) -> None:
        out: list[AsmLine] = []
        i = 0
        lines = self.lines
        extsg_active = False
        while i < len(lines):
            cur = lines[i]
            # Remove `BR L` immediately followed by label `L`
            if cur.op == "BR" and not cur.label and i + 1 < len(lines):
                nxt = lines[i + 1]
                if nxt.label == cur.operand and nxt.op == "":
                    i += 1
                    continue
            # Remove redundant `INTGR` immediately after an instruction that guarantees SF=1
            # unless EXTSG is active and INTGR is required to restore integer mode (IF=1).
            if (
                cur.op == "INTGR"
                and not cur.label
                and not extsg_active
                and out
                and out[-1].op in _SF_ALWAYS_ONE_OPS
                and not (i + 1 < len(lines) and lines[i + 1].op in ("RETI",))
            ):
                i += 1
                continue
            if cur.op == "EXTSG":
                extsg_active = True
            elif cur.op == "INTGR":
                extsg_active = False
            out.append(cur)
            i += 1
        self.lines = out
