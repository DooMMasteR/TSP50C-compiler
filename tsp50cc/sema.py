"""Semantic analysis, type checking, constant evaluation, and call-graph analysis."""

from __future__ import annotations

from dataclasses import dataclass, field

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
    FuncDecl,
    GotoStmt,
    IdentExpr,
    IfStmt,
    IndexExpr,
    IntLiteral,
    LabelStmt,
    ParamDecl,
    ReturnStmt,
    SizeofExpr,
    SourceLoc,
    Stmt,
    StringLiteral,
    SwitchStmt,
    TernaryExpr,
    TranslationUnit,
    TYPE_BOOL,
    TYPE_INT8,
    TYPE_UINT8,
    TYPE_VOID,
    UnaryExpr,
    VarDecl,
    WhileStmt,
)
from .targets import TargetSpec

VALID_INTERRUPT_VECTORS = frozenset({0x10, 0x12, 0x14, 0x16, 0x18, 0x1A, 0x1C, 0x1E})


class SemanticError(Exception):
    def __init__(self, message: str, loc: SourceLoc):
        super().__init__(f"{loc.filename}:{loc.line}:{loc.col}: semantic error: {message}")
        self.loc = loc


@dataclass
class Symbol:
    sym_id: int
    name: str
    ctype: CType
    scope_kind: str  # "global", "rom_const", "param", "local", "at_addr"
    loc: SourceLoc
    is_static: bool = False
    at_addr: int | None = None
    const_bytes: list[int] | None = None  # for ROM arrays or initializers
    init_scalar: int | None = None  # compile-time initial value for globals/statics
    func_name: str | None = None  # owning function for params/locals


@dataclass
class AnalyzedFunction:
    decl: FuncDecl
    params: list[Symbol]
    locals: list[Symbol]
    callees: set[str]
    stack_depth: int = 1
    reachable_from_main: bool = False
    reachable_from_isr: bool = False


@dataclass
class AnalyzedProgram:
    target: TargetSpec
    globals: list[Symbol]
    rom_consts: list[Symbol]
    functions: dict[str, AnalyzedFunction]
    isr_vectors: dict[int, str]  # vector_addr -> func_name
    expr_symbols: dict[int, Symbol]  # id(IdentExpr) -> Symbol
    decl_symbols: dict[int, Symbol]  # id(VarDecl|ParamDecl) -> Symbol
    rom_strings: dict[str, Symbol]  # string literal text -> Symbol
    enum_consts: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


INTRINSICS: dict[str, tuple[CType, list[CType]]] = {
    "__set_mode": (TYPE_VOID, [TYPE_UINT8]),
    "__set_timer": (TYPE_VOID, [TYPE_UINT8]),
    "__get_timer": (TYPE_UINT8, []),
    "__set_prescale": (TYPE_VOID, [TYPE_UINT8]),
    "__set_synth": (TYPE_VOID, [TYPE_UINT8]),
    "__set_synth14": (TYPE_VOID, [TYPE_UINT8, TYPE_UINT8]),
    "__synth_write12": (TYPE_VOID, [TYPE_UINT8, TYPE_UINT8, TYPE_UINT8]),
    "__rand": (TYPE_UINT8, []),
    "__setoff": (TYPE_VOID, []),
    "__nop": (TYPE_VOID, []),
    "__rom_read": (TYPE_UINT8, [TYPE_UINT8, TYPE_UINT8]),
    "__rom_init_stream": (TYPE_VOID, [TYPE_UINT8, TYPE_UINT8]),
    "__rom_get_bits": (TYPE_UINT8, [TYPE_UINT8]),
    "__rom_addr_hi": (TYPE_UINT8, [TYPE_UINT8]),
    "__rom_addr_lo": (TYPE_UINT8, [TYPE_UINT8]),
}


class SemanticAnalyzer:
    def __init__(self, tu: TranslationUnit, target: TargetSpec):
        self.tu = tu
        self.target = target
        self.next_sym_id = 1
        self.globals_map: dict[str, Symbol] = {}
        self.globals_list: list[Symbol] = []
        self.rom_consts: list[Symbol] = []
        self.rom_strings: dict[str, Symbol] = {}
        self.func_sigs: dict[str, FuncDecl] = {}
        self.func_defs: dict[str, FuncDecl] = {}
        self.analyzed_funcs: dict[str, AnalyzedFunction] = {}
        self.isr_vectors: dict[int, str] = {}
        self.expr_symbols: dict[int, Symbol] = {}
        self.decl_symbols: dict[int, Symbol] = {}
        self.warnings: list[str] = []

        self._scopes: list[dict[str, Symbol]] = []
        self._cur_func: AnalyzedFunction | None = None
        self._loop_depth = 0
        self._switch_depth = 0
        self._labels_defined: set[str] = set()
        self._labels_used: list[tuple[str, SourceLoc]] = []

    def _new_sym(
        self,
        name: str,
        ctype: CType,
        scope_kind: str,
        loc: SourceLoc,
        **kwargs,
    ) -> Symbol:
        sym = Symbol(
            sym_id=self.next_sym_id,
            name=name,
            ctype=ctype,
            scope_kind=scope_kind,
            loc=loc,
            **kwargs,
        )
        self.next_sym_id += 1
        return sym

    def analyze(self) -> AnalyzedProgram:
        # 1. Process global variables and ROM consts
        for g in self.tu.globals:
            self._analyze_global(g)

        # 2. Register all function declarations & definitions
        for f in self.tu.functions:
            if f.name in INTRINSICS:
                raise SemanticError(f"Cannot redefine built-in intrinsic '{f.name}'", f.loc)
            prev = self.func_sigs.get(f.name)
            if prev is not None:
                if prev.return_type.kind != f.return_type.kind or len(prev.params) != len(f.params):
                    raise SemanticError(f"Conflicting declaration for function '{f.name}'", f.loc)
            else:
                self.func_sigs[f.name] = f

            if f.body is not None:
                if f.name in self.func_defs:
                    raise SemanticError(f"Redefinition of function '{f.name}'", f.loc)
                self.func_defs[f.name] = f
                if f.interrupt_vector is not None:
                    if f.interrupt_vector not in VALID_INTERRUPT_VECTORS:
                        raise SemanticError(
                            f"Invalid interrupt vector 0x{f.interrupt_vector:02X}. "
                            f"Valid vectors: 0x10, 0x12, 0x14, 0x16, 0x18, 0x1A, 0x1C, 0x1E",
                            f.loc,
                        )
                    if f.return_type.kind != "void" or len(f.params) != 0:
                        raise SemanticError(
                            f"Interrupt handler '{f.name}' must have signature void {f.name}(void)",
                            f.loc,
                        )
                    if f.interrupt_vector in self.isr_vectors:
                        raise SemanticError(
                            f"Duplicate interrupt handler for vector 0x{f.interrupt_vector:02X}",
                            f.loc,
                        )
                    self.isr_vectors[f.interrupt_vector] = f.name

        if "main" not in self.func_defs:
            loc = self.tu.functions[0].loc if self.tu.functions else SourceLoc()
            raise SemanticError("Program must define a 'main' function", loc)
        main_fn = self.func_defs["main"]
        if len(main_fn.params) != 0:
            raise SemanticError("'main' must take no parameters", main_fn.loc)

        # 3. Analyze function bodies
        for fname, fdecl in self.func_defs.items():
            self._analyze_function(fdecl)

        # 4. Call-graph reachability, recursion detection, and stack-depth checks
        self._analyze_call_graph()

        return AnalyzedProgram(
            target=self.target,
            globals=self.globals_list,
            rom_consts=self.rom_consts,
            functions=self.analyzed_funcs,
            isr_vectors=self.isr_vectors,
            expr_symbols=self.expr_symbols,
            decl_symbols=self.decl_symbols,
            rom_strings=self.rom_strings,
            enum_consts=dict(self.tu.enum_consts),
            warnings=self.warnings,
        )

    def _analyze_global(self, g: VarDecl) -> None:
        if g.name in self.globals_map:
            raise SemanticError(f"Redefinition of global '{g.name}'", g.loc)
        if g.at_addr is not None:
            if not self.target.is_valid_ram(g.at_addr):
                raise SemanticError(
                    f"Address 0x{g.at_addr:02X} is out of valid RAM/IO range for {self.target.name}",
                    g.loc,
                )
            sym = self._new_sym(g.name, g.var_type, "at_addr", g.loc, is_static=g.is_static, at_addr=g.at_addr)
            self.globals_map[g.name] = sym
            self.decl_symbols[id(g)] = sym
            return

        # Const arrays or const scalars with constant initializers go in ROM if array
        if g.var_type.kind == "array":
            if g.var_type.is_const or (g.var_type.base is not None and g.var_type.base.is_const):
                bytes_val = self._eval_array_init(g.var_type, g.init, g.loc)
                arr_type = CType(
                    "array",
                    base=g.var_type.base,
                    array_len=len(bytes_val),
                    is_const=True,
                )
                sym = self._new_sym(
                    g.name,
                    arr_type,
                    "rom_const",
                    g.loc,
                    is_static=g.is_static,
                    const_bytes=bytes_val,
                )
                self.globals_map[g.name] = sym
                self.rom_consts.append(sym)
                self.decl_symbols[id(g)] = sym
                return
            else:
                if g.var_type.array_len is None:
                    if g.init is None:
                        raise SemanticError(f"Array '{g.name}' has incomplete size", g.loc)
                    bytes_val = self._eval_array_init(g.var_type, g.init, g.loc)
                    arr_type = CType("array", base=g.var_type.base, array_len=len(bytes_val))
                else:
                    bytes_val = self._eval_array_init(g.var_type, g.init, g.loc) if g.init is not None else None
                    arr_type = g.var_type
                sym = self._new_sym(
                    g.name,
                    arr_type,
                    "global",
                    g.loc,
                    is_static=g.is_static,
                    const_bytes=bytes_val,
                )
                self.globals_map[g.name] = sym
                self.globals_list.append(sym)
                self.decl_symbols[id(g)] = sym
                return

        if g.var_type.kind == "void":
            raise SemanticError(f"Variable '{g.name}' cannot have type void", g.loc)

        init_val: int | None = None
        if g.init is not None:
            if isinstance(g.init, list):
                raise SemanticError(f"Scalar '{g.name}' cannot have brace initializer", g.loc)
            init_val = self._eval_const_expr(g.init) & 0xFF
        sym = self._new_sym(
            g.name,
            g.var_type,
            "global",
            g.loc,
            is_static=g.is_static,
            init_scalar=init_val,
        )
        self.globals_map[g.name] = sym
        self.globals_list.append(sym)
        self.decl_symbols[id(g)] = sym

    def _eval_array_init(
        self, vtype: CType, init: Expr | list[Expr] | None, loc: SourceLoc
    ) -> list[int]:
        assert vtype.base is not None
        if isinstance(init, StringLiteral):
            raw = [ord(c) & 0xFF for c in init.value] + [0]
            if vtype.array_len is not None:
                if len(raw) > vtype.array_len:
                    # C allows omitting null terminator if exact fit
                    if len(raw) - 1 == vtype.array_len:
                        raw = raw[:-1]
                    else:
                        raise SemanticError("String initializer exceeds array bounds", init.loc)
                while len(raw) < vtype.array_len:
                    raw.append(0)
            return raw
        if isinstance(init, list):
            vals = [self._eval_const_expr(e) & 0xFF for e in init]
            if vtype.array_len is not None:
                if len(vals) > vtype.array_len:
                    raise SemanticError("Too many initializers for array", loc)
                while len(vals) < vtype.array_len:
                    vals.append(0)
            return vals
        if init is None:
            assert vtype.array_len is not None
            return [0] * vtype.array_len
        raise SemanticError("Invalid array initializer", loc)

    def _analyze_function(self, fdecl: FuncDecl) -> None:
        assert fdecl.body is not None
        af = AnalyzedFunction(decl=fdecl, params=[], locals=[], callees=set())
        self.analyzed_funcs[fdecl.name] = af
        self._cur_func = af
        self._scopes = [{}]
        self._labels_defined = set()
        self._labels_used = []

        for p in fdecl.params:
            if p.param_type.kind == "void":
                raise SemanticError(f"Parameter '{p.name}' cannot have type void", p.loc)
            if p.name in self._scopes[0]:
                raise SemanticError(f"Duplicate parameter '{p.name}'", p.loc)
            sym = self._new_sym(p.name, p.param_type, "param", p.loc, func_name=fdecl.name)
            self._scopes[0][p.name] = sym
            af.params.append(sym)
            self.decl_symbols[id(p)] = sym

        self._analyze_block(fdecl.body, push_scope=False)

        for lbl, lloc in self._labels_used:
            if lbl not in self._labels_defined:
                raise SemanticError(f"Undefined label '{lbl}'", lloc)

        self._scopes = []
        self._cur_func = None

    def _lookup_var(self, name: str) -> Symbol | None:
        for scope in reversed(self._scopes):
            if name in scope:
                return scope[name]
        return self.globals_map.get(name)

    def _analyze_block(self, block: BlockStmt, push_scope: bool = True) -> None:
        if push_scope:
            self._scopes.append({})
        for item in block.items:
            if isinstance(item, VarDecl):
                self._analyze_local_var(item)
            else:
                self._analyze_stmt(item)
        if push_scope:
            self._scopes.pop()

    def _analyze_local_var(self, v: VarDecl) -> None:
        assert self._cur_func is not None
        if v.name in self._scopes[-1]:
            raise SemanticError(f"Redeclaration of local variable '{v.name}'", v.loc)
        if v.var_type.kind == "void":
            raise SemanticError(f"Variable '{v.name}' cannot have type void", v.loc)

        if v.is_static:
            if v.var_type.kind == "array":
                if v.var_type.is_const or (v.var_type.base is not None and v.var_type.base.is_const):
                    bytes_val = self._eval_array_init(v.var_type, v.init, v.loc)
                    arr_type = CType("array", base=v.var_type.base, array_len=len(bytes_val), is_const=True)
                    sym = self._new_sym(
                        f"{self._cur_func.decl.name}.{v.name}",
                        arr_type,
                        "rom_const",
                        v.loc,
                        is_static=True,
                        const_bytes=bytes_val,
                    )
                    self.rom_consts.append(sym)
                else:
                    bytes_val = self._eval_array_init(v.var_type, v.init, v.loc) if v.init is not None else None
                    arr_len = len(bytes_val) if bytes_val is not None else v.var_type.array_len
                    if arr_len is None:
                        raise SemanticError(f"Array '{v.name}' has incomplete size", v.loc)
                    arr_type = CType("array", base=v.var_type.base, array_len=arr_len)
                    sym = self._new_sym(
                        f"{self._cur_func.decl.name}.{v.name}",
                        arr_type,
                        "global",
                        v.loc,
                        is_static=True,
                        const_bytes=bytes_val,
                    )
                    self.globals_list.append(sym)
            else:
                init_val = self._eval_const_expr(v.init) & 0xFF if isinstance(v.init, Expr) else None
                sym = self._new_sym(
                    f"{self._cur_func.decl.name}.{v.name}",
                    v.var_type,
                    "global",
                    v.loc,
                    is_static=True,
                    init_scalar=init_val,
                )
                self.globals_list.append(sym)
            self._scopes[-1][v.name] = sym
            self.decl_symbols[id(v)] = sym
            return

        if v.var_type.kind == "array":
            if v.var_type.array_len is None and v.init is None:
                raise SemanticError(f"Local array '{v.name}' must specify a size", v.loc)
            if v.init is not None:
                bytes_val = self._eval_array_init(v.var_type, v.init, v.loc)
                vtype = CType("array", base=v.var_type.base, array_len=len(bytes_val), is_const=v.var_type.is_const)
                sym = self._new_sym(
                    v.name,
                    vtype,
                    "local",
                    v.loc,
                    const_bytes=bytes_val,
                    func_name=self._cur_func.decl.name,
                )
            else:
                sym = self._new_sym(
                    v.name,
                    v.var_type,
                    "local",
                    v.loc,
                    func_name=self._cur_func.decl.name,
                )
        else:
            if v.init is not None:
                if isinstance(v.init, list):
                    raise SemanticError(f"Scalar '{v.name}' cannot have brace initializer", v.loc)
                self._analyze_expr(v.init)
            sym = self._new_sym(
                v.name,
                v.var_type,
                "local",
                v.loc,
                func_name=self._cur_func.decl.name,
            )

        self._scopes[-1][v.name] = sym
        self._cur_func.locals.append(sym)
        self.decl_symbols[id(v)] = sym

    def _analyze_stmt(self, stmt: Stmt) -> None:
        if isinstance(stmt, EmptyStmt) or isinstance(stmt, AsmStmt):
            return
        if isinstance(stmt, ExprStmt):
            self._analyze_expr(stmt.expr)
            return
        if isinstance(stmt, BlockStmt):
            self._analyze_block(stmt, push_scope=True)
            return
        if isinstance(stmt, IfStmt):
            self._analyze_expr(stmt.cond)
            self._analyze_stmt(stmt.then_branch)
            if stmt.else_branch is not None:
                self._analyze_stmt(stmt.else_branch)
            return
        if isinstance(stmt, WhileStmt):
            self._analyze_expr(stmt.cond)
            self._loop_depth += 1
            self._analyze_stmt(stmt.body)
            self._loop_depth -= 1
            return
        if isinstance(stmt, DoWhileStmt):
            self._loop_depth += 1
            self._analyze_stmt(stmt.body)
            self._loop_depth -= 1
            self._analyze_expr(stmt.cond)
            return
        if isinstance(stmt, ForStmt):
            self._scopes.append({})
            if isinstance(stmt.init, VarDecl):
                self._analyze_local_var(stmt.init)
            elif isinstance(stmt.init, BlockStmt):
                for item in stmt.init.items:
                    if isinstance(item, VarDecl):
                        self._analyze_local_var(item)
            elif isinstance(stmt.init, Stmt):
                self._analyze_stmt(stmt.init)
            if stmt.cond is not None:
                self._analyze_expr(stmt.cond)
            if stmt.post is not None:
                self._analyze_expr(stmt.post)
            self._loop_depth += 1
            self._analyze_stmt(stmt.body)
            self._loop_depth -= 1
            self._scopes.pop()
            return
        if isinstance(stmt, SwitchStmt):
            self._analyze_expr(stmt.expr)
            seen_vals: set[int] = set()
            has_default = False
            self._switch_depth += 1
            for case in stmt.cases:
                if case.value is None:
                    if has_default:
                        raise SemanticError("Duplicate default label in switch", case.loc)
                    has_default = True
                else:
                    v = case.value & 0xFF
                    if v in seen_vals:
                        raise SemanticError(f"Duplicate case value {case.value}", case.loc)
                    seen_vals.add(v)
                for s in case.stmts:
                    self._analyze_stmt(s)
            self._switch_depth -= 1
            return
        if isinstance(stmt, BreakStmt):
            if self._loop_depth == 0 and self._switch_depth == 0:
                raise SemanticError("'break' statement not within loop or switch", stmt.loc)
            return
        if isinstance(stmt, ContinueStmt):
            if self._loop_depth == 0:
                raise SemanticError("'continue' statement not within loop", stmt.loc)
            return
        if isinstance(stmt, ReturnStmt):
            assert self._cur_func is not None
            ret_t = self._cur_func.decl.return_type
            if stmt.value is None:
                if ret_t.kind != "void":
                    self.warnings.append(
                        f"{stmt.loc.filename}:{stmt.loc.line}: warning: 'return' with no value in non-void function"
                    )
            else:
                if ret_t.kind == "void":
                    raise SemanticError("Void function cannot return a value", stmt.loc)
                self._analyze_expr(stmt.value)
            return
        if isinstance(stmt, LabelStmt):
            if stmt.name in self._labels_defined:
                raise SemanticError(f"Duplicate label '{stmt.name}'", stmt.loc)
            self._labels_defined.add(stmt.name)
            self._analyze_stmt(stmt.stmt)
            return
        if isinstance(stmt, GotoStmt):
            self._labels_used.append((stmt.label, stmt.loc))
            return

    def _analyze_expr(self, expr: Expr) -> CType:
        if isinstance(expr, IntLiteral):
            t = TYPE_INT8 if -128 <= expr.value <= 127 else TYPE_UINT8
            expr.inferred_type = t
            return t

        if isinstance(expr, StringLiteral):
            if expr.value not in self.rom_strings:
                raw = [ord(c) & 0xFF for c in expr.value] + [0]
                sym = self._new_sym(
                    f"__str_{len(self.rom_strings)}",
                    CType("array", base=CType("uint8", is_const=True), array_len=len(raw), is_const=True),
                    "rom_const",
                    expr.loc,
                    const_bytes=raw,
                )
                self.rom_strings[expr.value] = sym
                self.rom_consts.append(sym)
            expr.inferred_type = CType("ptr", base=CType("uint8", is_const=True))
            return expr.inferred_type

        if isinstance(expr, IdentExpr):
            if expr.name in self.tu.enum_consts:
                expr.inferred_type = TYPE_INT8
                return TYPE_INT8
            sym = self._lookup_var(expr.name)
            if sym is None:
                raise SemanticError(f"Undeclared identifier '{expr.name}'", expr.loc)
            self.expr_symbols[id(expr)] = sym
            expr.inferred_type = sym.ctype.decayed()
            return expr.inferred_type

        if isinstance(expr, SizeofExpr):
            if expr.expr is not None:
                self._analyze_expr(expr.expr)
            expr.inferred_type = TYPE_UINT8
            return TYPE_UINT8

        if isinstance(expr, CastExpr):
            self._analyze_expr(expr.expr)
            expr.inferred_type = expr.target_type
            return expr.target_type

        if isinstance(expr, UnaryExpr):
            if expr.op == "&":
                if isinstance(expr.operand, IdentExpr):
                    sym = self._lookup_var(expr.operand.name)
                    if sym is None:
                        raise SemanticError(f"Undeclared identifier '{expr.operand.name}'", expr.loc)
                    if sym.scope_kind == "rom_const":
                        raise SemanticError("Cannot take address of ROM const object as RAM pointer", expr.loc)
                    self.expr_symbols[id(expr.operand)] = sym
                    expr.operand.inferred_type = sym.ctype
                    pt = CType("ptr", base=sym.ctype)
                    expr.inferred_type = pt
                    return pt
                elif isinstance(expr.operand, IndexExpr):
                    self._analyze_expr(expr.operand)
                    pt = CType("ptr", base=expr.operand.inferred_type)
                    expr.inferred_type = pt
                    return pt
                else:
                    raise SemanticError("Operand of '&' must be an lvalue", expr.loc)
            if expr.op == "*":
                op_t = self._analyze_expr(expr.operand)
                if op_t.kind != "ptr" or op_t.base is None:
                    raise SemanticError("Cannot dereference non-pointer type", expr.loc)
                expr.inferred_type = op_t.base
                return op_t.base
            if expr.op in ("pre++", "pre--", "post++", "post--"):
                self._require_lvalue(expr.operand)
                op_t = self._analyze_expr(expr.operand)
                expr.inferred_type = op_t
                return op_t
            op_t = self._analyze_expr(expr.operand)
            if expr.op == "!":
                expr.inferred_type = TYPE_BOOL
                return TYPE_BOOL
            if expr.op == "-" and isinstance(expr.operand, IntLiteral) and expr.operand.value == 128:
                expr.inferred_type = TYPE_INT8
                return TYPE_INT8
            expr.inferred_type = op_t
            return op_t

        if isinstance(expr, IndexExpr):
            base_t = self._analyze_expr(expr.base)
            self._analyze_expr(expr.index)
            if base_t.kind not in ("ptr", "array") or base_t.base is None:
                raise SemanticError("Subscripted value is neither array nor pointer", expr.loc)
            expr.inferred_type = base_t.base
            return base_t.base

        if isinstance(expr, BinaryExpr):
            lt = self._analyze_expr(expr.left)
            rt = self._analyze_expr(expr.right)
            if expr.op == ",":
                expr.inferred_type = rt
                return rt
            if expr.op in ("==", "!=", "<", "<=", ">", ">=", "&&", "||"):
                expr.inferred_type = TYPE_BOOL
                return TYPE_BOOL
            if expr.op in ("+", "-") and lt.is_pointer():
                expr.inferred_type = lt
                return lt
            if expr.op == "+" and rt.is_pointer():
                expr.inferred_type = rt
                return rt
            # C shift operator result type comes from the left operand; other ops promote to unsigned if either is unsigned
            if expr.op in ("<<", ">>"):
                res_t = TYPE_INT8 if lt.is_signed() else TYPE_UINT8
            elif lt.is_signed() and rt.is_signed():
                res_t = TYPE_INT8
            else:
                res_t = TYPE_UINT8
            expr.inferred_type = res_t
            return res_t

        if isinstance(expr, AssignExpr):
            self._require_lvalue(expr.target)
            tt = self._analyze_expr(expr.target)
            self._analyze_expr(expr.value)
            if tt.is_const:
                raise SemanticError("Cannot assign to const-qualified lvalue", expr.loc)
            expr.inferred_type = tt
            return tt

        if isinstance(expr, TernaryExpr):
            self._analyze_expr(expr.cond)
            tt = self._analyze_expr(expr.then_expr)
            et = self._analyze_expr(expr.else_expr)
            res_t = TYPE_UINT8 if (not tt.is_signed() or not et.is_signed()) else TYPE_INT8
            if tt.is_pointer():
                res_t = tt
            expr.inferred_type = res_t
            return res_t

        if isinstance(expr, CallExpr):
            assert self._cur_func is not None
            if expr.callee in INTRINSICS:
                ret_t, param_ts = INTRINSICS[expr.callee]
                if len(expr.args) != len(param_ts):
                    raise SemanticError(
                        f"Intrinsic '{expr.callee}' expects {len(param_ts)} arguments, got {len(expr.args)}",
                        expr.loc,
                    )
                for a in expr.args:
                    self._analyze_expr(a)
                if expr.callee == "__rom_get_bits":
                    n = self._eval_const_expr(expr.args[0])
                    if not (1 <= n <= 8):
                        raise SemanticError("__rom_get_bits(n) requires constant n in 1..8", expr.args[0].loc)
                elif expr.callee in ("__rom_addr_hi", "__rom_addr_lo"):
                    arg = expr.args[0]
                    if not isinstance(arg, IdentExpr):
                        raise SemanticError(f"{expr.callee}() requires a ROM const array identifier", arg.loc)
                    sym = self.expr_symbols.get(id(arg))
                    if sym is None or sym.scope_kind != "rom_const":
                        raise SemanticError(f"{expr.callee}() requires a ROM const array identifier", arg.loc)
                expr.inferred_type = ret_t
                return ret_t

            sig = self.func_sigs.get(expr.callee)
            if sig is None:
                raise SemanticError(f"Call to undeclared function '{expr.callee}'", expr.loc)
            if sig.interrupt_vector is not None:
                raise SemanticError(f"Cannot directly call interrupt handler '{expr.callee}'", expr.loc)
            if len(expr.args) != len(sig.params):
                raise SemanticError(
                    f"Function '{expr.callee}' expects {len(sig.params)} arguments, got {len(expr.args)}",
                    expr.loc,
                )
            for a in expr.args:
                self._analyze_expr(a)
            self._cur_func.callees.add(expr.callee)
            expr.inferred_type = sig.return_type
            return sig.return_type

        raise SemanticError(f"Unsupported expression {type(expr).__name__}", expr.loc)

    def _require_lvalue(self, expr: Expr) -> None:
        if isinstance(expr, IdentExpr):
            sym = self._lookup_var(expr.name)
            if sym is not None and (sym.ctype.is_array() or sym.scope_kind == "rom_const"):
                raise SemanticError(f"'{expr.name}' is not a modifiable lvalue", expr.loc)
            return
        if isinstance(expr, UnaryExpr) and expr.op == "*":
            return
        if isinstance(expr, IndexExpr):
            if isinstance(expr.base, IdentExpr):
                sym = self._lookup_var(expr.base.name)
                if sym is not None and sym.scope_kind == "rom_const":
                    raise SemanticError(f"Cannot modify ROM const array '{expr.base.name}'", expr.loc)
            return
        raise SemanticError("Expression is not assignable", expr.loc)

    def _eval_const_expr(self, expr: Expr) -> int:
        if isinstance(expr, IntLiteral):
            return expr.value
        if isinstance(expr, IdentExpr) and expr.name in self.tu.enum_consts:
            return self.tu.enum_consts[expr.name]
        if isinstance(expr, SizeofExpr):
            if expr.target_type is not None:
                return expr.target_type.size_bytes()
            if isinstance(expr.expr, StringLiteral):
                return len(expr.expr.value) + 1
            if isinstance(expr.expr, IdentExpr):
                sym = self._lookup_var(expr.expr.name)
                if sym is not None:
                    return sym.ctype.size_bytes()
                return 1
            if expr.expr is not None:
                return self._analyze_expr(expr.expr).size_bytes()
            return 1
        if isinstance(expr, CastExpr):
            v = self._eval_const_expr(expr.expr)
            if expr.target_type.kind == "uint8":
                return v & 0xFF
            if expr.target_type.kind == "int8":
                v &= 0xFF
                return v - 256 if v >= 128 else v
            if expr.target_type.kind == "bool":
                return 1 if v else 0
            return v
        if isinstance(expr, UnaryExpr):
            v = self._eval_const_expr(expr.operand)
            if expr.op == "+":
                return v
            if expr.op == "-":
                return -v
            if expr.op == "~":
                return ~v
            if expr.op == "!":
                return 0 if v else 1
        if isinstance(expr, BinaryExpr):
            l = self._eval_const_expr(expr.left)
            r = self._eval_const_expr(expr.right)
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
        raise SemanticError("Expected constant expression", expr.loc)

    def _analyze_call_graph(self) -> None:
        # Check undefined functions called
        for fname, af in self.analyzed_funcs.items():
            for callee in af.callees:
                if callee not in self.analyzed_funcs:
                    raise SemanticError(f"Function '{callee}' is called but not defined", af.decl.loc)

        # Detect cycles (recursion) and compute call-stack depths
        visiting: set[str] = set()
        memo_depth: dict[str, int] = {}

        def dfs_depth(fname: str) -> int:
            if fname in visiting:
                raise SemanticError(
                    f"Recursion detected involving '{fname}' (TSP50C has a 3-level hardware stack)",
                    self.analyzed_funcs[fname].decl.loc,
                )
            if fname in memo_depth:
                return memo_depth[fname]
            visiting.add(fname)
            af = self.analyzed_funcs[fname]
            max_child = 0
            for c in af.callees:
                d = dfs_depth(c)
                if d > max_child:
                    max_child = d
            visiting.remove(fname)
            depth = 1 + max_child
            af.stack_depth = depth
            memo_depth[fname] = depth
            return depth

        for fname in self.analyzed_funcs:
            dfs_depth(fname)

        # Mark reachability from main and from ISRs
        def mark_reach(start: str, is_isr: bool) -> None:
            stack = [start]
            seen: set[str] = set()
            while stack:
                cur = stack.pop()
                if cur in seen:
                    continue
                seen.add(cur)
                af = self.analyzed_funcs[cur]
                if is_isr:
                    af.reachable_from_isr = True
                else:
                    af.reachable_from_main = True
                for c in af.callees:
                    stack.append(c)

        mark_reach("main", is_isr=False)
        for isr_fn in self.isr_vectors.values():
            mark_reach(isr_fn, is_isr=True)

        # Hardware stack is 3 levels:
        # main itself is at level 0 (reset), each CALL pushes 1 level!
        # So main calling A calling B calling C uses 3 stack entries (depth = 4 functions including main -> 3 CALLs).
        main_calls = self.analyzed_funcs["main"].stack_depth - 1
        isr_calls = max((self.analyzed_funcs[fn].stack_depth for fn in self.isr_vectors.values()), default=0)
        if main_calls > 3:
            raise SemanticError(
                f"Call depth from main ({main_calls} nested CALLs) exceeds TSP50C 3-level hardware stack",
                self.analyzed_funcs["main"].decl.loc,
            )
        if main_calls + isr_calls > 3:
            self.warnings.append(
                f"warning: combined main call depth ({main_calls}) + ISR stack depth ({isr_calls}) "
                f"exceeds 3-level hardware stack if an interrupt fires at maximum call depth"
            )
