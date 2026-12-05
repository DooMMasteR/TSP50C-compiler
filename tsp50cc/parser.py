"""Recursive-descent C parser for tsp50cc."""

from __future__ import annotations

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
    SwitchCase,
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
from .lexer import Token


class ParseError(Exception):
    def __init__(self, message: str, loc: SourceLoc):
        super().__init__(f"{loc.filename}:{loc.line}:{loc.col}: parse error: {message}")
        self.loc = loc


_TYPE_KEYWORDS = frozenset({
    "void",
    "char",
    "int",
    "signed",
    "unsigned",
    "_Bool",
    "const",
    "volatile",
    "static",
    "extern",
})

_ASSIGN_OPS = frozenset({
    "=",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "|=",
    "^=",
    "<<=",
    ">>=",
})


class Parser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.pos = 0
        self.typedefs: dict[str, CType] = {}
        self.enum_consts: dict[str, int] = {}

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        if idx >= len(self.tokens):
            return self.tokens[-1]
        return self.tokens[idx]

    def loc(self, tok: Token | None = None) -> SourceLoc:
        t = tok or self.peek()
        return SourceLoc(t.filename, t.line, t.col)

    def advance(self) -> Token:
        t = self.peek()
        if self.pos < len(self.tokens) - 1:
            self.pos += 1
        return t

    def match(self, kind: str, value: str | None = None) -> bool:
        t = self.peek()
        if t.kind != kind:
            return False
        if value is not None and t.value != value:
            return False
        return True

    def expect(self, kind: str, value: str | None = None) -> Token:
        t = self.peek()
        if not self.match(kind, value):
            expected = f"{value!r}" if value is not None else kind
            raise ParseError(f"Expected {expected}, got {t.kind} ({t.value!r})", self.loc(t))
        return self.advance()

    def _is_type_start(self, offset: int = 0) -> bool:
        t = self.peek(offset)
        if t.kind == "KEYWORD" and t.value in _TYPE_KEYWORDS:
            return True
        if t.kind == "KEYWORD" and t.value in ("typedef", "enum", "__interrupt", "__at"):
            return True
        if t.kind == "IDENT" and str(t.value) in self.typedefs:
            return True
        return False

    def _is_type_name_start(self, offset: int = 0) -> bool:
        t = self.peek(offset)
        if t.kind == "KEYWORD" and t.value in (
            "void",
            "char",
            "int",
            "signed",
            "unsigned",
            "_Bool",
            "const",
            "volatile",
        ):
            return True
        if t.kind == "IDENT" and str(t.value) in self.typedefs:
            return True
        return False

    # --- Top Level ---

    def parse(self) -> TranslationUnit:
        globals_list: list[VarDecl] = []
        functions_list: list[FuncDecl] = []

        while not self.match("EOF"):
            if self.match("OP", ";"):
                self.advance()
                continue
            if self.match("KEYWORD", "typedef"):
                self._parse_typedef()
                continue
            if self.match("KEYWORD", "enum") and not self._looks_like_var_or_func_after_enum():
                self._parse_enum_def()
                self.expect("OP", ";")
                continue

            decls = self._parse_top_level_decl()
            for d in decls:
                if isinstance(d, FuncDecl):
                    functions_list.append(d)
                else:
                    globals_list.append(d)

        return TranslationUnit(
            globals=globals_list,
            functions=functions_list,
            enum_consts=dict(self.enum_consts),
        )

    def _looks_like_var_or_func_after_enum(self) -> bool:
        # Check if `enum Foo x;` or `enum { ... } x;`
        return False

    def _parse_typedef(self) -> None:
        self.expect("KEYWORD", "typedef")
        base_type, _, _, _, _ = self._parse_decl_specs(allow_storage=False)
        while True:
            ptr_type = self._parse_pointer_prefix(base_type)
            name_tok = self.expect("IDENT")
            name = str(name_tok.value)
            final_type = self._parse_array_suffix(ptr_type)
            self.typedefs[name] = final_type
            if self.match("OP", ","):
                self.advance()
                continue
            break
        self.expect("OP", ";")

    def _parse_enum_def(self) -> CType:
        self.expect("KEYWORD", "enum")
        if self.match("IDENT"):
            self.advance()
        if self.match("OP", "{"):
            self.advance()
            next_val = 0
            while not self.match("OP", "}"):
                ident_tok = self.expect("IDENT")
                name = str(ident_tok.value)
                if self.match("OP", "="):
                    self.advance()
                    val_expr = self._parse_assign()
                    next_val = self._eval_const_int_expr(val_expr)
                self.enum_consts[name] = next_val
                next_val += 1
                if self.match("OP", ","):
                    self.advance()
                    if self.match("OP", "}"):
                        break
                else:
                    break
            self.expect("OP", "}")
        return TYPE_INT8

    def _eval_const_int_expr(self, expr: Expr) -> int:
        if isinstance(expr, IntLiteral):
            return expr.value
        if isinstance(expr, IdentExpr) and expr.name in self.enum_consts:
            return self.enum_consts[expr.name]
        if isinstance(expr, UnaryExpr):
            v = self._eval_const_int_expr(expr.operand)
            if expr.op == "+":
                return v
            if expr.op == "-":
                return -v
            if expr.op == "~":
                return ~v
            if expr.op == "!":
                return 0 if v else 1
        if isinstance(expr, BinaryExpr):
            l = self._eval_const_int_expr(expr.left)
            r = self._eval_const_int_expr(expr.right)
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
        if isinstance(expr, CastExpr):
            return self._eval_const_int_expr(expr.expr)
        raise ParseError("Expected integer constant expression", expr.loc)

    def _parse_decl_specs(
        self, allow_storage: bool = True
    ) -> tuple[CType, bool, bool, int | None, int | None]:
        is_const = False
        is_volatile = False
        is_static = False
        is_extern = False
        interrupt_vec: int | None = None
        at_addr: int | None = None

        signed_kw = False
        unsigned_kw = False
        base_kw: str | None = None
        typedef_type: CType | None = None

        while True:
            t = self.peek()
            if t.kind == "KEYWORD" and t.value in ("const", "volatile"):
                if t.value == "const":
                    is_const = True
                else:
                    is_volatile = True
                self.advance()
            elif allow_storage and t.kind == "KEYWORD" and t.value in ("static", "extern"):
                if t.value == "static":
                    is_static = True
                else:
                    is_extern = True
                self.advance()
            elif t.kind == "KEYWORD" and t.value == "__interrupt":
                self.advance()
                self.expect("OP", "(")
                vec_expr = self._parse_assign()
                interrupt_vec = self._eval_const_int_expr(vec_expr)
                self.expect("OP", ")")
            elif t.kind == "KEYWORD" and t.value == "__at":
                self.advance()
                self.expect("OP", "(")
                addr_expr = self._parse_assign()
                at_addr = self._eval_const_int_expr(addr_expr)
                self.expect("OP", ")")
            elif t.kind == "KEYWORD" and t.value == "signed":
                signed_kw = True
                self.advance()
            elif t.kind == "KEYWORD" and t.value == "unsigned":
                unsigned_kw = True
                self.advance()
            elif t.kind == "KEYWORD" and t.value in ("void", "char", "int", "_Bool"):
                base_kw = str(t.value)
                self.advance()
            elif t.kind == "KEYWORD" and t.value == "enum":
                self._parse_enum_def()
                base_kw = "int"
            elif (
                t.kind == "IDENT"
                and str(t.value) in self.typedefs
                and base_kw is None
                and typedef_type is None
                and not signed_kw
                and not unsigned_kw
            ):
                typedef_type = self.typedefs[str(t.value)]
                self.advance()
            else:
                break

        if signed_kw and unsigned_kw:
            raise ParseError("Cannot specify both signed and unsigned", self.loc())

        if typedef_type is not None:
            ctype = CType(
                kind=typedef_type.kind,
                base=typedef_type.base,
                array_len=typedef_type.array_len,
                is_const=typedef_type.is_const or is_const,
                is_volatile=typedef_type.is_volatile or is_volatile,
            )
        elif base_kw == "void":
            if signed_kw or unsigned_kw:
                raise ParseError("void cannot be signed or unsigned", self.loc())
            ctype = CType("void", is_const=is_const, is_volatile=is_volatile)
        elif base_kw == "_Bool":
            ctype = CType("bool", is_const=is_const, is_volatile=is_volatile)
        elif base_kw == "char":
            kind = "uint8" if unsigned_kw else ("int8" if signed_kw else "uint8")
            ctype = CType(kind, is_const=is_const, is_volatile=is_volatile)
        elif base_kw == "int" or signed_kw or unsigned_kw:
            # 8-bit native ints on TSP50C0x/1x
            kind = "uint8" if unsigned_kw else "int8"
            ctype = CType(kind, is_const=is_const, is_volatile=is_volatile)
        else:
            raise ParseError(f"Expected type specifier, got {self.peek().value!r}", self.loc())

        return ctype, is_static, is_extern, interrupt_vec, at_addr

    def _parse_pointer_prefix(self, base_type: CType) -> CType:
        cur = base_type
        while self.match("OP", "*"):
            self.advance()
            is_const = False
            is_volatile = False
            while self.match("KEYWORD", "const") or self.match("KEYWORD", "volatile"):
                if self.peek().value == "const":
                    is_const = True
                else:
                    is_volatile = True
                self.advance()
            cur = CType("ptr", base=cur, is_const=is_const, is_volatile=is_volatile)
        return cur

    def _parse_array_suffix(self, elem_type: CType) -> CType:
        if not self.match("OP", "["):
            return elem_type
        self.advance()
        if self.match("OP", "]"):
            self.advance()
            return CType("array", base=elem_type, array_len=None, is_const=elem_type.is_const)
        len_expr = self._parse_assign()
        arr_len = self._eval_const_int_expr(len_expr)
        if arr_len < 0:
            raise ParseError("Array length must be non-negative", len_expr.loc)
        self.expect("OP", "]")
        return CType("array", base=elem_type, array_len=arr_len, is_const=elem_type.is_const)

    def _parse_top_level_decl(self) -> list[FuncDecl | VarDecl]:
        decl_loc = self.loc()
        base_type, is_static, is_extern, interrupt_vec, at_addr = self._parse_decl_specs()
        first_ptr = self._parse_pointer_prefix(base_type)
        name_tok = self.expect("IDENT")
        name = str(name_tok.value)

        # Function declaration or definition?
        if self.match("OP", "("):
            params = self._parse_param_list()
            if self.match("OP", "{"):
                body = self._parse_block()
            else:
                self.expect("OP", ";")
                body = None
            return [
                FuncDecl(
                    name=name,
                    return_type=first_ptr,
                    params=params,
                    body=body,
                    loc=decl_loc,
                    interrupt_vector=interrupt_vec,
                    is_static=is_static,
                )
            ]

        if interrupt_vec is not None:
            raise ParseError("__interrupt can only be applied to functions", decl_loc)

        # Global variable declarations
        results: list[FuncDecl | VarDecl] = []
        cur_type = self._parse_array_suffix(first_ptr)
        cur_name = name
        cur_loc = self.loc(name_tok)
        cur_at = at_addr
        while True:
            if self.match("KEYWORD", "__at"):
                self.advance()
                self.expect("OP", "(")
                cur_at = self._eval_const_int_expr(self._parse_assign())
                self.expect("OP", ")")
            init_val = self._parse_optional_initializer(cur_type)
            results.append(
                VarDecl(
                    name=cur_name,
                    var_type=cur_type,
                    loc=cur_loc,
                    init=init_val,
                    is_static=is_static,
                    is_extern=is_extern,
                    at_addr=cur_at,
                )
            )
            if not self.match("OP", ","):
                break
            self.advance()
            next_ptr = self._parse_pointer_prefix(base_type)
            ntok = self.expect("IDENT")
            cur_name = str(ntok.value)
            cur_loc = self.loc(ntok)
            cur_type = self._parse_array_suffix(next_ptr)
            cur_at = None
        self.expect("OP", ";")
        return results

    def _parse_param_list(self) -> list[ParamDecl]:
        self.expect("OP", "(")
        params: list[ParamDecl] = []
        if self.match("OP", ")"):
            self.advance()
            return params
        if self.match("KEYWORD", "void") and self.peek(1).kind == "OP" and self.peek(1).value == ")":
            self.advance()
            self.advance()
            return params

        while True:
            ploc = self.loc()
            pbase, _, _, _, _ = self._parse_decl_specs(allow_storage=False)
            ptype = self._parse_pointer_prefix(pbase)
            if self.match("IDENT"):
                pname = str(self.advance().value)
            else:
                pname = f"__arg{len(params)}"
            ptype = self._parse_array_suffix(ptype)
            if ptype.kind == "array":
                ptype = ptype.decayed()
            params.append(ParamDecl(name=pname, param_type=ptype, loc=ploc))
            if self.match("OP", ","):
                self.advance()
            else:
                break
        self.expect("OP", ")")
        return params

    def _parse_optional_initializer(self, vtype: CType) -> Expr | list[Expr] | None:
        if not self.match("OP", "="):
            return None
        self.advance()
        if self.match("OP", "{"):
            self.advance()
            items: list[Expr] = []
            while not self.match("OP", "}"):
                items.append(self._parse_assign())
                if self.match("OP", ","):
                    self.advance()
                    if self.match("OP", "}"):
                        break
                else:
                    break
            self.expect("OP", "}")
            return items
        return self._parse_assign()

    # --- Statements ---

    def _parse_block(self) -> BlockStmt:
        bloc = self.loc()
        self.expect("OP", "{")
        items: list[Stmt | VarDecl] = []
        while not self.match("OP", "}"):
            if self.match("EOF"):
                raise ParseError("Unterminated block '{'", bloc)
            if self.match("KEYWORD", "typedef"):
                self._parse_typedef()
                continue
            if self._is_type_start():
                items.extend(self._parse_local_var_decls())
            else:
                items.append(self._parse_stmt())
        self.expect("OP", "}")
        return BlockStmt(loc=bloc, items=items)

    def _parse_local_var_decls(self) -> list[VarDecl]:
        decl_loc = self.loc()
        base_type, is_static, is_extern, _, at_addr = self._parse_decl_specs()
        decls: list[VarDecl] = []
        while True:
            ptr_t = self._parse_pointer_prefix(base_type)
            ntok = self.expect("IDENT")
            vname = str(ntok.value)
            vtype = self._parse_array_suffix(ptr_t)
            vat = at_addr if len(decls) == 0 else None
            if self.match("KEYWORD", "__at"):
                self.advance()
                self.expect("OP", "(")
                vat = self._eval_const_int_expr(self._parse_assign())
                self.expect("OP", ")")
            init_val = self._parse_optional_initializer(vtype)
            decls.append(
                VarDecl(
                    name=vname,
                    var_type=vtype,
                    loc=self.loc(ntok),
                    init=init_val,
                    is_static=is_static,
                    is_extern=is_extern,
                    at_addr=vat,
                )
            )
            if not self.match("OP", ","):
                break
            self.advance()
        self.expect("OP", ";")
        return decls

    def _parse_stmt(self) -> Stmt:
        t = self.peek()
        sloc = self.loc(t)
        if self.match("OP", ";"):
            self.advance()
            return EmptyStmt(loc=sloc)
        if self.match("OP", "{"):
            return self._parse_block()
        if self.match("KEYWORD", "if"):
            return self._parse_if()
        if self.match("KEYWORD", "while"):
            return self._parse_while()
        if self.match("KEYWORD", "do"):
            return self._parse_do_while()
        if self.match("KEYWORD", "for"):
            return self._parse_for()
        if self.match("KEYWORD", "switch"):
            return self._parse_switch()
        if self.match("KEYWORD", "break"):
            self.advance()
            self.expect("OP", ";")
            return BreakStmt(loc=sloc)
        if self.match("KEYWORD", "continue"):
            self.advance()
            self.expect("OP", ";")
            return ContinueStmt(loc=sloc)
        if self.match("KEYWORD", "return"):
            self.advance()
            if self.match("OP", ";"):
                self.advance()
                return ReturnStmt(loc=sloc, value=None)
            val = self._parse_expr()
            self.expect("OP", ";")
            return ReturnStmt(loc=sloc, value=val)
        if self.match("KEYWORD", "goto"):
            self.advance()
            lbl = str(self.expect("IDENT").value)
            self.expect("OP", ";")
            return GotoStmt(loc=sloc, label=lbl)
        if self.match("KEYWORD", "__asm"):
            return self._parse_asm_stmt()
        if t.kind == "IDENT" and self.peek(1).kind == "OP" and self.peek(1).value == ":":
            lbl = str(self.advance().value)
            self.advance()  # ':'
            inner = self._parse_stmt()
            return LabelStmt(loc=sloc, name=lbl, stmt=inner)
        expr = self._parse_expr()
        self.expect("OP", ";")
        return ExprStmt(loc=sloc, expr=expr)

    def _parse_if(self) -> IfStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "if")
        self.expect("OP", "(")
        cond = self._parse_expr()
        self.expect("OP", ")")
        then_b = self._parse_stmt()
        else_b = None
        if self.match("KEYWORD", "else"):
            self.advance()
            else_b = self._parse_stmt()
        return IfStmt(loc=sloc, cond=cond, then_branch=then_b, else_branch=else_b)

    def _parse_while(self) -> WhileStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "while")
        self.expect("OP", "(")
        cond = self._parse_expr()
        self.expect("OP", ")")
        body = self._parse_stmt()
        return WhileStmt(loc=sloc, cond=cond, body=body)

    def _parse_do_while(self) -> DoWhileStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "do")
        body = self._parse_stmt()
        self.expect("KEYWORD", "while")
        self.expect("OP", "(")
        cond = self._parse_expr()
        self.expect("OP", ")")
        self.expect("OP", ";")
        return DoWhileStmt(loc=sloc, body=body, cond=cond)

    def _parse_for(self) -> ForStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "for")
        self.expect("OP", "(")
        init: Stmt | VarDecl | None = None
        if self.match("OP", ";"):
            self.advance()
        elif self._is_type_start():
            decls = self._parse_local_var_decls()
            init = BlockStmt(loc=sloc, items=list(decls)) if len(decls) > 1 else decls[0]
        else:
            init = ExprStmt(loc=self.loc(), expr=self._parse_expr())
            self.expect("OP", ";")

        cond: Expr | None = None
        if not self.match("OP", ";"):
            cond = self._parse_expr()
        self.expect("OP", ";")

        post: Expr | None = None
        if not self.match("OP", ")"):
            post = self._parse_expr()
        self.expect("OP", ")")

        body = self._parse_stmt()
        return ForStmt(loc=sloc, init=init, cond=cond, post=post, body=body)

    def _parse_switch(self) -> SwitchStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "switch")
        self.expect("OP", "(")
        expr = self._parse_expr()
        self.expect("OP", ")")
        self.expect("OP", "{")
        cases: list[SwitchCase] = []
        current_case: SwitchCase | None = None

        while not self.match("OP", "}"):
            if self.match("EOF"):
                raise ParseError("Unterminated switch statement", sloc)
            if self.match("KEYWORD", "case"):
                cloc = self.loc()
                self.advance()
                val_expr = self._parse_assign()
                val = self._eval_const_int_expr(val_expr)
                self.expect("OP", ":")
                current_case = SwitchCase(value=val, stmts=[], loc=cloc)
                cases.append(current_case)
            elif self.match("KEYWORD", "default"):
                cloc = self.loc()
                self.advance()
                self.expect("OP", ":")
                current_case = SwitchCase(value=None, stmts=[], loc=cloc)
                cases.append(current_case)
            else:
                stmt = self._parse_stmt()
                if current_case is None:
                    raise ParseError("Statement before first case/default in switch", stmt.loc)
                current_case.stmts.append(stmt)
        self.expect("OP", "}")
        return SwitchStmt(loc=sloc, expr=expr, cases=cases)

    def _parse_asm_stmt(self) -> AsmStmt:
        sloc = self.loc()
        self.expect("KEYWORD", "__asm")
        self.expect("OP", "(")
        lines: list[str] = []
        while not self.match("OP", ")"):
            tok = self.expect("STRING")
            for raw in str(tok.value).split("\n"):
                if raw.strip():
                    lines.append(raw)
            if self.match("OP", ","):
                self.advance()
            else:
                break
        self.expect("OP", ")")
        self.expect("OP", ";")
        return AsmStmt(loc=sloc, lines=lines)

    # --- Expressions ---

    def _parse_expr(self) -> Expr:
        expr = self._parse_assign()
        while self.match("OP", ","):
            loc = self.loc()
            self.advance()
            right = self._parse_assign()
            expr = BinaryExpr(loc=loc, op=",", left=expr, right=right)
        return expr

    def _parse_assign(self) -> Expr:
        left = self._parse_ternary()
        t = self.peek()
        if t.kind == "OP" and str(t.value) in _ASSIGN_OPS:
            op = str(self.advance().value)
            right = self._parse_assign()
            return AssignExpr(loc=self.loc(t), op=op, target=left, value=right)
        return left

    def _parse_ternary(self) -> Expr:
        cond = self._parse_logical_or()
        if self.match("OP", "?"):
            tloc = self.loc()
            self.advance()
            then_e = self._parse_expr()
            self.expect("OP", ":")
            else_e = self._parse_ternary()
            return TernaryExpr(loc=tloc, cond=cond, then_expr=then_e, else_expr=else_e)
        return cond

    def _parse_logical_or(self) -> Expr:
        left = self._parse_logical_and()
        while self.match("OP", "||"):
            t = self.advance()
            right = self._parse_logical_and()
            left = BinaryExpr(loc=self.loc(t), op="||", left=left, right=right)
        return left

    def _parse_logical_and(self) -> Expr:
        left = self._parse_bit_or()
        while self.match("OP", "&&"):
            t = self.advance()
            right = self._parse_bit_or()
            left = BinaryExpr(loc=self.loc(t), op="&&", left=left, right=right)
        return left

    def _parse_bit_or(self) -> Expr:
        left = self._parse_bit_xor()
        while self.match("OP", "|"):
            t = self.advance()
            right = self._parse_bit_xor()
            left = BinaryExpr(loc=self.loc(t), op="|", left=left, right=right)
        return left

    def _parse_bit_xor(self) -> Expr:
        left = self._parse_bit_and()
        while self.match("OP", "^"):
            t = self.advance()
            right = self._parse_bit_and()
            left = BinaryExpr(loc=self.loc(t), op="^", left=left, right=right)
        return left

    def _parse_bit_and(self) -> Expr:
        left = self._parse_equality()
        while self.match("OP", "&"):
            t = self.advance()
            right = self._parse_equality()
            left = BinaryExpr(loc=self.loc(t), op="&", left=left, right=right)
        return left

    def _parse_equality(self) -> Expr:
        left = self._parse_relational()
        while self.match("OP", "==") or self.match("OP", "!="):
            t = self.advance()
            right = self._parse_relational()
            left = BinaryExpr(loc=self.loc(t), op=str(t.value), left=left, right=right)
        return left

    def _parse_relational(self) -> Expr:
        left = self._parse_shift()
        while self.peek().kind == "OP" and self.peek().value in ("<", "<=", ">", ">="):
            t = self.advance()
            right = self._parse_shift()
            left = BinaryExpr(loc=self.loc(t), op=str(t.value), left=left, right=right)
        return left

    def _parse_shift(self) -> Expr:
        left = self._parse_additive()
        while self.match("OP", "<<") or self.match("OP", ">>"):
            t = self.advance()
            right = self._parse_additive()
            left = BinaryExpr(loc=self.loc(t), op=str(t.value), left=left, right=right)
        return left

    def _parse_additive(self) -> Expr:
        left = self._parse_multiplicative()
        while self.match("OP", "+") or self.match("OP", "-"):
            t = self.advance()
            right = self._parse_multiplicative()
            left = BinaryExpr(loc=self.loc(t), op=str(t.value), left=left, right=right)
        return left

    def _parse_multiplicative(self) -> Expr:
        left = self._parse_cast()
        while self.peek().kind == "OP" and self.peek().value in ("*", "/", "%"):
            t = self.advance()
            right = self._parse_cast()
            left = BinaryExpr(loc=self.loc(t), op=str(t.value), left=left, right=right)
        return left

    def _parse_cast(self) -> Expr:
        if self.match("OP", "(") and self._is_type_name_start(1):
            cloc = self.loc()
            self.advance()  # '('
            ctype = self._parse_type_name()
            self.expect("OP", ")")
            inner = self._parse_cast()
            return CastExpr(loc=cloc, target_type=ctype, expr=inner)
        return self._parse_unary()

    def _parse_type_name(self) -> CType:
        base, _, _, _, _ = self._parse_decl_specs(allow_storage=False)
        return self._parse_pointer_prefix(base)

    def _parse_unary(self) -> Expr:
        t = self.peek()
        uloc = self.loc(t)
        if t.kind == "KEYWORD" and t.value == "sizeof":
            self.advance()
            if self.match("OP", "(") and self._is_type_name_start(1):
                self.advance()
                tname = self._parse_type_name()
                self.expect("OP", ")")
                return SizeofExpr(loc=uloc, target_type=tname)
            return SizeofExpr(loc=uloc, expr=self._parse_unary())
        if t.kind == "OP" and t.value in ("++", "--"):
            self.advance()
            op = "pre++" if t.value == "++" else "pre--"
            return UnaryExpr(loc=uloc, op=op, operand=self._parse_unary())
        if t.kind == "OP" and t.value in ("+", "-", "~", "!", "&", "*"):
            self.advance()
            return UnaryExpr(loc=uloc, op=str(t.value), operand=self._parse_cast())
        return self._parse_postfix()

    def _parse_postfix(self) -> Expr:
        expr = self._parse_primary()
        while True:
            t = self.peek()
            ploc = self.loc(t)
            if self.match("OP", "["):
                self.advance()
                idx = self._parse_expr()
                self.expect("OP", "]")
                expr = IndexExpr(loc=ploc, base=expr, index=idx)
            elif self.match("OP", "("):
                if not isinstance(expr, IdentExpr):
                    raise ParseError("Indirect function calls are not supported", ploc)
                self.advance()
                args: list[Expr] = []
                while not self.match("OP", ")"):
                    args.append(self._parse_assign())
                    if self.match("OP", ","):
                        self.advance()
                    else:
                        break
                self.expect("OP", ")")
                expr = CallExpr(loc=ploc, callee=expr.name, args=args)
            elif self.match("OP", "++"):
                self.advance()
                expr = UnaryExpr(loc=ploc, op="post++", operand=expr)
            elif self.match("OP", "--"):
                self.advance()
                expr = UnaryExpr(loc=ploc, op="post--", operand=expr)
            else:
                break
        return expr

    def _parse_primary(self) -> Expr:
        t = self.peek()
        ploc = self.loc(t)
        if t.kind == "NUMBER":
            self.advance()
            return IntLiteral(loc=ploc, value=int(t.value))
        if t.kind == "STRING":
            parts = [str(self.advance().value)]
            while self.match("STRING"):
                parts.append(str(self.advance().value))
            return StringLiteral(loc=ploc, value="".join(parts))
        if t.kind == "IDENT":
            self.advance()
            return IdentExpr(loc=ploc, name=str(t.value))
        if self.match("OP", "("):
            self.advance()
            inner = self._parse_expr()
            self.expect("OP", ")")
            return inner
        raise ParseError(f"Unexpected token {t.kind} ({t.value!r}) in expression", ploc)
