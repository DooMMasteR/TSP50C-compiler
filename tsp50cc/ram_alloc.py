"""Call-graph-aware static RAM overlay allocator for TSP50C0x/1x."""

from __future__ import annotations

from dataclasses import dataclass

from .ast_nodes import (
    AssignExpr,
    BinaryExpr,
    BlockStmt,
    CallExpr,
    CastExpr,
    DoWhileStmt,
    Expr,
    ExprStmt,
    ForStmt,
    IfStmt,
    IndexExpr,
    IntLiteral,
    ReturnStmt,
    Stmt,
    SwitchStmt,
    TernaryExpr,
    UnaryExpr,
    VarDecl,
    WhileStmt,
)
from .sema import AnalyzedFunction, AnalyzedProgram, Symbol


class RamAllocationError(Exception):
    pass


@dataclass
class RamLayout:
    symbol_addrs: dict[int, int]  # sym_id -> RAM addr
    spill_bases: dict[str, int]   # func_name -> RAM base for expr spills
    spill_counts: dict[str, int]  # func_name -> number of spill bytes
    main_scratch_base: int
    main_scratch_count: int
    isr_scratch_base: int | None
    isr_scratch_count: int
    isr2_save_base: int | None  # 5 bytes: AL, AH, BL, BH, X
    total_bytes_used: int
    ram_start: int
    ram_end: int


def _expr_spill_need(expr: Expr) -> int:
    if isinstance(expr, IntLiteral):
        return 0
    if isinstance(expr, CastExpr):
        return _expr_spill_need(expr.expr)
    if isinstance(expr, UnaryExpr):
        need = _expr_spill_need(expr.operand)
        if expr.op in ("pre++", "pre--", "post++", "post--"):
            return 1 + need
        return need
    if isinstance(expr, IndexExpr):
        return 1 + max(_expr_spill_need(expr.index), _expr_spill_need(expr.base))
    if isinstance(expr, BinaryExpr):
        if expr.op in ("&&", "||", ","):
            return max(_expr_spill_need(expr.left), _expr_spill_need(expr.right))
        return 1 + max(_expr_spill_need(expr.left), _expr_spill_need(expr.right))
    if isinstance(expr, AssignExpr):
        extra = 1 if expr.op != "=" else 0
        return 1 + extra + max(_expr_spill_need(expr.target), _expr_spill_need(expr.value))
    if isinstance(expr, TernaryExpr):
        return max(
            _expr_spill_need(expr.cond),
            _expr_spill_need(expr.then_expr),
            _expr_spill_need(expr.else_expr),
        )
    if isinstance(expr, CallExpr):
        best = 2 if expr.callee == "__synth_write12" else (1 if expr.callee in ("__set_synth14", "__rom_read", "__rom_init_stream") else 0)
        for i, a in enumerate(expr.args):
            best = max(best, i + 1 + _expr_spill_need(a))
        return best
    return 0


def _stmt_spill_need(stmt: Stmt | VarDecl | None) -> int:
    if stmt is None:
        return 0
    if isinstance(stmt, VarDecl):
        if isinstance(stmt.init, Expr):
            return _expr_spill_need(stmt.init)
        return 0
    if isinstance(stmt, BlockStmt):
        return max((_stmt_spill_need(item) for item in stmt.items), default=0)
    if isinstance(stmt, ExprStmt):
        return _expr_spill_need(stmt.expr)
    if isinstance(stmt, IfStmt):
        return max(
            _expr_spill_need(stmt.cond),
            _stmt_spill_need(stmt.then_branch),
            _stmt_spill_need(stmt.else_branch),
        )
    if isinstance(stmt, WhileStmt):
        return max(_expr_spill_need(stmt.cond), _stmt_spill_need(stmt.body))
    if isinstance(stmt, DoWhileStmt):
        return max(_stmt_spill_need(stmt.body), _expr_spill_need(stmt.cond))
    if isinstance(stmt, ForStmt):
        return max(
            _stmt_spill_need(stmt.init),
            _expr_spill_need(stmt.cond) if stmt.cond else 0,
            _expr_spill_need(stmt.post) if stmt.post else 0,
            _stmt_spill_need(stmt.body),
        )
    if isinstance(stmt, SwitchStmt):
        best = _expr_spill_need(stmt.expr)
        for c in stmt.cases:
            for s in c.stmts:
                best = max(best, _stmt_spill_need(s))
        return best
    if isinstance(stmt, ReturnStmt):
        return _expr_spill_need(stmt.value) if stmt.value else 0
    return 0


def allocate_ram(program: AnalyzedProgram, main_scratch_count: int = 4) -> RamLayout:
    target = program.target
    cursor = target.ram_start
    sym_addrs: dict[int, int] = {}
    spill_bases: dict[str, int] = {}
    spill_counts: dict[str, int] = {}

    for fn, af in program.functions.items():
        spill_counts[fn] = _stmt_spill_need(af.decl.body)

    # 1. Main scratch temporaries (leaf-level only)
    main_scratch_base = cursor
    cursor += main_scratch_count

    has_isr = len(program.isr_vectors) > 0
    has_isr2 = any(vec < 0x18 for vec in program.isr_vectors)

    isr_scratch_base: int | None = None
    isr_scratch_count = 0
    isr2_save_base: int | None = None
    if has_isr:
        isr_scratch_count = 4
        isr_scratch_base = cursor
        cursor += isr_scratch_count
    if has_isr2:
        isr2_save_base = cursor
        cursor += 5  # AL, AH, BL, BH, X

    # 2. Globals & static locals
    for g in program.globals:
        sz = g.ctype.size_bytes()
        sym_addrs[g.sym_id] = cursor
        cursor += sz

    # 3. Functions reachable from BOTH main and ISR get non-overlaid static slots
    both_funcs = [
        af for af in program.functions.values()
        if af.reachable_from_main and af.reachable_from_isr
    ]
    for af in both_funcs:
        for sym in af.params + af.locals:
            sym_addrs[sym.sym_id] = cursor
            cursor += sym.ctype.size_bytes()
        spill_bases[af.decl.name] = cursor
        cursor += spill_counts[af.decl.name]

    def frame_syms(af: AnalyzedFunction) -> list[Symbol]:
        if af.reachable_from_main and af.reachable_from_isr:
            return []
        return af.params + af.locals

    def frame_size(af: AnalyzedFunction) -> int:
        if af.reachable_from_main and af.reachable_from_isr:
            return 0
        return sum(s.ctype.size_bytes() for s in frame_syms(af)) + spill_counts[af.decl.name]

    # Build caller map
    callers: dict[str, set[str]] = {fn: set() for fn in program.functions}
    for fn, af in program.functions.items():
        for callee in af.callees:
            callers[callee].add(fn)

    # Topological sort
    indegree = {fn: len(cs) for fn, cs in callers.items()}
    queue = [fn for fn, deg in indegree.items() if deg == 0]
    topo: list[str] = []
    while queue:
        cur = queue.pop(0)
        topo.append(cur)
        for callee in program.functions[cur].callees:
            indegree[callee] -= 1
            if indegree[callee] == 0:
                queue.append(callee)

    # 4. Overlay main-only reachable functions starting at cursor
    main_frame_offset: dict[str, int] = {}
    main_peak = cursor
    for fn in topo:
        af = program.functions[fn]
        if not af.reachable_from_main or af.reachable_from_isr:
            continue
        if fn == "main":
            off = cursor
        else:
            parent_ends = [
                main_frame_offset[c] + frame_size(program.functions[c])
                for c in callers[fn]
                if c in main_frame_offset
            ]
            off = max(parent_ends) if parent_ends else cursor
        main_frame_offset[fn] = off
        end = off + frame_size(af)
        if end > main_peak:
            main_peak = end
        cur_sym_off = off
        for sym in frame_syms(af):
            sym_addrs[sym.sym_id] = cur_sym_off
            cur_sym_off += sym.ctype.size_bytes()
        spill_bases[fn] = cur_sym_off

    # 5. Overlay ISR-only reachable functions above main_peak
    isr2_roots = [fn for vec, fn in program.isr_vectors.items() if vec < 0x18]
    isr1_roots = [fn for vec, fn in program.isr_vectors.items() if vec >= 0x18]

    def collect_reach(roots: list[str]) -> set[str]:
        res: set[str] = set()
        stk = list(roots)
        while stk:
            f = stk.pop()
            if f in res:
                continue
            res.add(f)
            stk.extend(program.functions[f].callees)
        return res

    isr2_set = collect_reach(isr2_roots)
    isr1_set = collect_reach(isr1_roots)

    isr_peak = main_peak
    isr2_frame_offset: dict[str, int] = {}
    for fn in topo:
        if fn not in isr2_set or fn in isr1_set:
            continue
        af = program.functions[fn]
        if af.reachable_from_main:
            continue
        if fn in isr2_roots:
            off = main_peak
        else:
            parent_ends = [
                isr2_frame_offset[c] + frame_size(program.functions[c])
                for c in callers[fn]
                if c in isr2_frame_offset
            ]
            off = max(parent_ends) if parent_ends else main_peak
        isr2_frame_offset[fn] = off
        end = off + frame_size(af)
        if end > isr_peak:
            isr_peak = end
        cur_sym_off = off
        for sym in frame_syms(af):
            sym_addrs[sym.sym_id] = cur_sym_off
            cur_sym_off += sym.ctype.size_bytes()
        spill_bases[fn] = cur_sym_off

    isr1_base = isr_peak
    isr1_frame_offset: dict[str, int] = {}
    for fn in topo:
        if fn not in isr1_set:
            continue
        af = program.functions[fn]
        if af.reachable_from_main:
            continue
        if fn in isr1_roots:
            off = isr1_base
        else:
            parent_ends = [
                isr1_frame_offset[c] + frame_size(program.functions[c])
                for c in callers[fn]
                if c in isr1_frame_offset
            ]
            off = max(parent_ends) if parent_ends else isr1_base
        isr1_frame_offset[fn] = off
        end = off + frame_size(af)
        if end > isr_peak:
            isr_peak = end
        cur_sym_off = off
        for sym in frame_syms(af):
            sym_addrs[sym.sym_id] = cur_sym_off
            cur_sym_off += sym.ctype.size_bytes()
        spill_bases[fn] = cur_sym_off

    total_used = isr_peak - target.ram_start
    if isr_peak - 1 > target.ram_end:
        raise RamAllocationError(
            f"RAM overflow on {target.name}: program requires {total_used} bytes "
            f"(0x{target.ram_start:02X}..0x{isr_peak - 1:02X}), "
            f"available GP RAM is {target.gp_ram_size} bytes "
            f"(0x{target.ram_start:02X}..0x{target.ram_end:02X})"
        )

    return RamLayout(
        symbol_addrs=sym_addrs,
        spill_bases=spill_bases,
        spill_counts=spill_counts,
        main_scratch_base=main_scratch_base,
        main_scratch_count=main_scratch_count,
        isr_scratch_base=isr_scratch_base,
        isr_scratch_count=isr_scratch_count,
        isr2_save_base=isr2_save_base,
        total_bytes_used=total_used,
        ram_start=target.ram_start,
        ram_end=target.ram_end,
    )
