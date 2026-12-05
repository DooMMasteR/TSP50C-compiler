"""AST node definitions for tsp50cc."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class SourceLoc:
    filename: str = "<input>"
    line: int = 1
    col: int = 1


@dataclass(frozen=True)
class CType:
    kind: str  # "void", "uint8", "int8", "bool", "ptr", "array"
    base: CType | None = None
    array_len: int | None = None
    is_const: bool = False
    is_volatile: bool = False

    def is_integer(self) -> bool:
        return self.kind in ("uint8", "int8", "bool")

    def is_signed(self) -> bool:
        return self.kind == "int8"

    def is_pointer(self) -> bool:
        return self.kind == "ptr"

    def is_array(self) -> bool:
        return self.kind == "array"

    def is_scalar(self) -> bool:
        return self.kind in ("uint8", "int8", "bool", "ptr")

    def size_bytes(self) -> int:
        if self.kind == "void":
            return 0
        if self.kind in ("uint8", "int8", "bool", "ptr"):
            return 1
        if self.kind == "array":
            assert self.base is not None and self.array_len is not None
            return self.base.size_bytes() * self.array_len
        return 1

    def decayed(self) -> CType:
        if self.kind == "array":
            return CType("ptr", base=self.base)
        return self


TYPE_VOID = CType("void")
TYPE_UINT8 = CType("uint8")
TYPE_INT8 = CType("int8")
TYPE_BOOL = CType("bool")


# --- Expressions ---

@dataclass
class Expr:
    loc: SourceLoc
    inferred_type: CType | None = field(default=None, init=False, repr=False)


@dataclass
class IntLiteral(Expr):
    value: int


@dataclass
class StringLiteral(Expr):
    value: str


@dataclass
class IdentExpr(Expr):
    name: str


@dataclass
class UnaryExpr(Expr):
    op: str  # "+", "-", "~", "!", "&", "*", "pre++", "pre--", "post++", "post--"
    operand: Expr


@dataclass
class BinaryExpr(Expr):
    op: str
    left: Expr
    right: Expr


@dataclass
class AssignExpr(Expr):
    op: str  # "=", "+=", "-=", etc.
    target: Expr
    value: Expr


@dataclass
class TernaryExpr(Expr):
    cond: Expr
    then_expr: Expr
    else_expr: Expr


@dataclass
class CastExpr(Expr):
    target_type: CType
    expr: Expr


@dataclass
class SizeofExpr(Expr):
    target_type: CType | None = None
    expr: Expr | None = None


@dataclass
class IndexExpr(Expr):
    base: Expr
    index: Expr


@dataclass
class CallExpr(Expr):
    callee: str
    args: list[Expr]


# --- Statements ---

@dataclass
class Stmt:
    loc: SourceLoc


@dataclass
class EmptyStmt(Stmt):
    pass


@dataclass
class ExprStmt(Stmt):
    expr: Expr


@dataclass
class BlockStmt(Stmt):
    items: list[Stmt | VarDecl]


@dataclass
class IfStmt(Stmt):
    cond: Expr
    then_branch: Stmt
    else_branch: Stmt | None = None


@dataclass
class WhileStmt(Stmt):
    cond: Expr
    body: Stmt


@dataclass
class DoWhileStmt(Stmt):
    body: Stmt
    cond: Expr


@dataclass
class ForStmt(Stmt):
    init: Stmt | VarDecl | None
    cond: Expr | None
    post: Expr | None
    body: Stmt


@dataclass
class SwitchCase:
    value: int | None  # None for default
    stmts: list[Stmt]
    loc: SourceLoc


@dataclass
class SwitchStmt(Stmt):
    expr: Expr
    cases: list[SwitchCase]


@dataclass
class BreakStmt(Stmt):
    pass


@dataclass
class ContinueStmt(Stmt):
    pass


@dataclass
class ReturnStmt(Stmt):
    value: Expr | None = None


@dataclass
class LabelStmt(Stmt):
    name: str
    stmt: Stmt


@dataclass
class GotoStmt(Stmt):
    label: str


@dataclass
class AsmStmt(Stmt):
    lines: list[str]


# --- Declarations & Top Level ---

@dataclass
class VarDecl:
    name: str
    var_type: CType
    loc: SourceLoc
    init: Expr | list[Expr] | None = None
    is_static: bool = False
    is_extern: bool = False
    at_addr: int | None = None


@dataclass
class ParamDecl:
    name: str
    param_type: CType
    loc: SourceLoc


@dataclass
class FuncDecl:
    name: str
    return_type: CType
    params: list[ParamDecl]
    body: BlockStmt | None
    loc: SourceLoc
    interrupt_vector: int | None = None
    is_static: bool = False


@dataclass
class TranslationUnit:
    globals: list[VarDecl]
    functions: list[FuncDecl]
    enum_consts: dict[str, int]
