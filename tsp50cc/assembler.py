"""Two-pass TI ASM10-compatible assembler for TSP50C0x/1x."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .targets import TargetSpec


class AssemblerError(Exception):
    def __init__(self, message: str, filename: str = "<asm>", line: int = 0):
        loc = f"{filename}:{line}: " if line > 0 else ""
        super().__init__(f"{loc}assembler error: {message}")
        self.filename = filename
        self.line = line


# 43 single-byte no-operand instructions
_OPCODES_0OP: dict[str, int] = {
    "TXA": 0x10,
    "TMA": 0x11,
    "XBA": 0x12,
    "TAMIX": 0x13,
    "TMAIX": 0x14,
    "SARA": 0x15,
    "TAM": 0x16,
    "TTMA": 0x17,
    "TAX": 0x18,
    "TAPSC": 0x19,
    "TAB": 0x1A,
    "SALA4": 0x1B,
    "TASYN": 0x1C,
    "TAMODE": 0x1D,
    "TATM": 0x1E,
    "BRA": 0x1F,
    "CLX": 0x20,
    "IXC": 0x21,
    "DECXN": 0x22,
    "XBX": 0x23,
    "CLB": 0x24,
    "IBC": 0x25,
    "INCMC": 0x26,
    "DECMN": 0x27,
    "AMAAC": 0x28,
    "SMAAN": 0x29,
    "TBM": 0x2A,
    "TRNDA": 0x2B,
    "ABAAC": 0x2C,
    "SBAAN": 0x2D,
    "SALA": 0x2E,
    "CLA": 0x2F,
    "AXTM": 0x38,
    "AXMA": 0x39,
    "IAC": 0x3A,
    "INTGR": 0x3B,
    "EXTSG": 0x3C,
    "RETN": 0x3D,
    "RETI": 0x3E,
    "SETOFF": 0x3F,
    "LUAA": 0x6B,
    "LUAPS": 0x6C,
    "LUAB": 0x6D,
}

# 13 two-byte instructions with an 8-bit constant operand
_OPCODES_8BIT: dict[str, int] = {
    "ANEC": 0x60,
    "XGEC": 0x61,
    "TCX": 0x62,
    "AGEC": 0x63,
    "ORCM": 0x64,
    "ANDCM": 0x65,
    "TSTCM": 0x66,
    "TSTCA": 0x67,
    "AXCA": 0x68,
    "TMAD": 0x69,
    "TAMD": 0x6A,
    "TCA": 0x6E,
    "TMXD": 0x6F,
}

_DIRECTIVES = frozenset({
    "AORG", "BYTE", "RBYTE", "DATA", "RDATA", "EQU", "END",
    "IDT", "LIST", "NARROW", "OPTION", "PAGE", "TEXT", "RTEXT",
    "TITL", "UNL", "WIDE", "COPY",
})


def _bit_reverse8(val: int) -> int:
    b = val & 0xFF
    res = 0
    for _ in range(8):
        res = (res << 1) | (b & 1)
        b >>= 1
    return res


def _is_sym_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_@$"


@dataclass
class ParsedAsmLine:
    filename: str
    lineno: int
    raw: str
    label: str = ""
    op: str = ""
    operand: str = ""
    is_comment: bool = False


@dataclass
class AssemblyResult:
    rom: bytearray
    written_mask: bytearray
    symbols: dict[str, int]
    listing: str
    warnings: list[str] = field(default_factory=list)
    byte_count: int = 0
    max_addr: int = 0


def _split_quoted_string(text: str, filename: str, lineno: int) -> tuple[str, str]:
    """Parse an ASM10 single-quoted string starting at text[0] == '\''."""
    if not text.startswith("'"):
        raise AssemblerError("Expected single-quoted string", filename, lineno)
    i = 1
    out: list[str] = []
    while i < len(text):
        ch = text[i]
        if ch == "'":
            if i + 1 < len(text) and text[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            return "".join(out), text[i + 1 :]
        out.append(ch)
        i += 1
    raise AssemblerError("Unterminated string literal", filename, lineno)


def _extract_operand(rest: str, op_upper: str, filename: str, lineno: int) -> str:
    """Extract the operand field according to ASM10 syntax (stops at unquoted whitespace or ';')."""
    rest = rest.lstrip()
    if not rest or rest.startswith(";"):
        return ""
    if op_upper in ("TEXT", "RTEXT", "IDT", "TITL"):
        i = 0
        prefix = ""
        if rest[0] == "-":
            prefix = "-"
            i = 1
        if i >= len(rest) or rest[i] != "'":
            raise AssemblerError(f"{op_upper} requires a quoted string operand", filename, lineno)
        # Keep the raw quoted substring intact
        j = i + 1
        while j < len(rest):
            if rest[j] == "'":
                if j + 1 < len(rest) and rest[j + 1] == "'":
                    j += 2
                    continue
                return prefix + rest[i : j + 1]
            j += 1
        raise AssemblerError("Unterminated string operand", filename, lineno)

    in_quote = False
    i = 0
    while i < len(rest):
        ch = rest[i]
        if in_quote:
            if ch == "'":
                if i + 1 < len(rest) and rest[i + 1] == "'":
                    i += 2
                    continue
                in_quote = False
            i += 1
        else:
            if ch == "'":
                in_quote = True
                i += 1
            elif ch.isspace() or ch == ";":
                break
            else:
                i += 1
    return rest[:i]


def _parse_line(raw: str, filename: str, lineno: int) -> ParsedAsmLine:
    stripped = raw.rstrip("\r\n")
    if not stripped.strip() or stripped.startswith("*"):
        return ParsedAsmLine(filename, lineno, stripped, is_comment=True)

    # Check if line starts with ';' (comment-only line)
    if stripped.lstrip().startswith(";"):
        return ParsedAsmLine(filename, lineno, stripped, is_comment=True)

    pos = 0
    label = ""
    if not stripped[0].isspace():
        start = 0
        while pos < len(stripped) and not stripped[pos].isspace() and stripped[pos] != ";":
            if stripped[pos] == ":":
                break
            pos += 1
        label = stripped[start:pos]
        if pos < len(stripped) and stripped[pos] == ":":
            pos += 1

    while pos < len(stripped) and stripped[pos].isspace():
        pos += 1

    if pos >= len(stripped) or stripped[pos] == ";":
        return ParsedAsmLine(filename, lineno, stripped, label=label)

    op_start = pos
    while pos < len(stripped) and not stripped[pos].isspace() and stripped[pos] != ";":
        pos += 1
    op = stripped[op_start:pos].upper()

    rest = stripped[pos:]
    operand = _extract_operand(rest, op, filename, lineno)
    return ParsedAsmLine(filename, lineno, stripped, label=label, op=op, operand=operand)


def _split_csv_exprs(operand: str) -> list[str]:
    """Split comma-separated ASM10 expressions respecting single quotes and parentheses."""
    parts: list[str] = []
    cur: list[str] = []
    depth = 0
    in_quote = False
    i = 0
    while i < len(operand):
        ch = operand[i]
        if in_quote:
            cur.append(ch)
            if ch == "'":
                if i + 1 < len(operand) and operand[i + 1] == "'":
                    cur.append("'")
                    i += 2
                    continue
                in_quote = False
        else:
            if ch == "'":
                in_quote = True
                cur.append(ch)
            elif ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                parts.append("".join(cur))
                cur = []
                i += 1
                continue
            else:
                cur.append(ch)
        i += 1
    parts.append("".join(cur))
    return parts


class _ExprParser:
    """ASM10 left-to-right expression evaluator with unary +, -, ~ and parentheses."""

    def __init__(self, expr: str, symbols: dict[str, int], cur_pc: int, filename: str, lineno: int):
        self.s = expr
        self.pos = 0
        self.symbols = symbols
        self.cur_pc = cur_pc
        self.filename = filename
        self.lineno = lineno

    def _err(self, msg: str) -> AssemblerError:
        return AssemblerError(f"{msg} in expression {self.s!r}", self.filename, self.lineno)

    def eval_all(self, depth: int = 0) -> int:
        if depth > 16:
            raise self._err("Parentheses nested too deeply")
        val = self._parse_atom(depth)
        while self.pos < len(self.s):
            ch = self.s[self.pos]
            if ch == ")":
                break
            if self.s.startswith("++", self.pos):
                op = "++"
                self.pos += 2
            elif self.s.startswith("&&", self.pos):
                op = "&&"
                self.pos += 2
            elif ch in "+-*/%&":
                op = ch
                self.pos += 1
            else:
                raise self._err(f"Unexpected character {ch!r}")
            rhs = self._parse_atom(depth)
            if op == "+":
                val = val + rhs
            elif op == "-":
                val = val - rhs
            elif op == "*":
                val = val * rhs
            elif op == "/":
                if rhs == 0:
                    raise self._err("Division by zero")
                val = int(val / rhs)
            elif op == "%":
                if rhs == 0:
                    raise self._err("Modulo by zero")
                val = val - int(val / rhs) * rhs
            elif op == "&":
                val = val & rhs
            elif op == "++":
                val = val | rhs
            elif op == "&&":
                val = val ^ rhs
        return val

    def _parse_atom(self, depth: int) -> int:
        if self.pos >= len(self.s):
            raise self._err("Unexpected end of expression")
        ch = self.s[self.pos]
        if ch == "+":
            self.pos += 1
            return self._parse_atom(depth)
        if ch == "-":
            self.pos += 1
            return -self._parse_atom(depth)
        if ch == "~":
            self.pos += 1
            return ~self._parse_atom(depth)
        if ch == "(":
            self.pos += 1
            val = self.eval_all(depth + 1)
            if self.pos >= len(self.s) or self.s[self.pos] != ")":
                raise self._err("Missing closing ')'")
            self.pos += 1
            return val
        if ch in ("#", ">"):
            self.pos += 1
            start = self.pos
            while self.pos < len(self.s) and self.s[self.pos] in "0123456789abcdefABCDEF":
                self.pos += 1
            if self.pos == start:
                raise self._err("Expected hex digits")
            return int(self.s[start:self.pos], 16)
        if ch == "?":
            self.pos += 1
            start = self.pos
            while self.pos < len(self.s) and self.s[self.pos] in "01":
                self.pos += 1
            if self.pos == start:
                raise self._err("Expected binary digits")
            return int(self.s[start:self.pos], 2)
        if ch == "'":
            txt, _ = _split_quoted_string(self.s[self.pos :], self.filename, self.lineno)
            # Advance self.pos past closing quote
            i = self.pos + 1
            while i < len(self.s):
                if self.s[i] == "'":
                    if i + 1 < len(self.s) and self.s[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            self.pos = i
            if len(txt) == 0 or len(txt) > 2:
                raise self._err("Character constant must be 1 or 2 characters")
            val = 0
            for c in txt:
                val = (val << 8) | (ord(c) & 0xFF)
            return val
        if ch.isdigit():
            start = self.pos
            while self.pos < len(self.s) and self.s[self.pos].isdigit():
                self.pos += 1
            return int(self.s[start:self.pos], 10)
        if ch == "$":
            # Bare '$' is current PC unless followed by symbol characters (e.g. $FOO)
            if self.pos + 1 >= len(self.s) or not _is_sym_char(self.s[self.pos + 1]):
                self.pos += 1
                return self.cur_pc
        if _is_sym_char(ch):
            start = self.pos
            while self.pos < len(self.s) and _is_sym_char(self.s[self.pos]):
                # Stop before '&&' XOR operator even though '&' isn't sym char
                self.pos += 1
            sym_name = self.s[start:self.pos].upper()[:10]
            if sym_name not in self.symbols:
                raise self._err(f"Undefined symbol '{sym_name}'")
            return self.symbols[sym_name]
        raise self._err(f"Unexpected token {ch!r}")


def _eval_expr(
    expr: str,
    symbols: dict[str, int],
    cur_pc: int,
    filename: str,
    lineno: int,
) -> int:
    if not expr:
        raise AssemblerError("Missing operand expression", filename, lineno)
    parser = _ExprParser(expr, symbols, cur_pc, filename, lineno)
    val = parser.eval_all()
    if parser.pos != len(expr):
        raise AssemblerError(f"Trailing characters in expression {expr!r}", filename, lineno)
    return val


def assemble(
    source: str,
    target: TargetSpec | None = None,
    base_dir: Path | None = None,
    filename: str = "<input>.asm",
) -> AssemblyResult:
    """Assemble TI ASM10 source text into a ROM image and listing."""
    warnings: list[str] = []
    symbols: dict[str, int] = {}

    def normalize_label(raw_lbl: str, fn: str, ln: int) -> str:
        up = raw_lbl.upper()
        if len(up) > 10:
            warnings.append(f"{fn}:{ln}: warning: symbol '{raw_lbl}' truncated to 10 characters")
            up = up[:10]
        return up

    def expand_lines(text: str, fname: str, is_copy: bool = False) -> list[ParsedAsmLine]:
        out: list[ParsedAsmLine] = []
        for idx, raw in enumerate(text.splitlines(), start=1):
            pl = _parse_line(raw, fname, idx)
            if pl.op == "END":
                out.append(pl)
                break
            if pl.op == "COPY":
                if is_copy:
                    raise AssemblerError("Nested COPY directive is not allowed", fname, idx)
                if not pl.operand:
                    raise AssemblerError("COPY directive requires a filename", fname, idx)
                copy_path = Path(pl.operand)
                if not copy_path.is_absolute() and base_dir is not None:
                    copy_path = base_dir / copy_path
                if not copy_path.exists():
                    raise AssemblerError(f"COPY file not found: {copy_path}", fname, idx)
                out.extend(expand_lines(copy_path.read_text(encoding="utf-8"), str(copy_path), is_copy=True))
                continue
            out.append(pl)
        return out

    parsed = expand_lines(source, filename)

    # --- Pass 1: Assign addresses & EQU symbols ---
    pc = 0
    line_pcs: list[int] = []
    for pl in parsed:
        line_pcs.append(pc)
        if pl.is_comment or (not pl.label and not pl.op):
            continue

        if pl.op == "EQU":
            if not pl.label:
                raise AssemblerError("EQU directive requires a label", pl.filename, pl.lineno)
            lbl = normalize_label(pl.label, pl.filename, pl.lineno)
            val = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if lbl in symbols:
                raise AssemblerError(f"Duplicate symbol '{lbl}'", pl.filename, pl.lineno)
            symbols[lbl] = val
            continue

        if pl.op == "AORG":
            val = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if val < 0 or val > 0xFFFF:
                raise AssemblerError(f"AORG address 0x{val:X} out of range", pl.filename, pl.lineno)
            pc = val
            if pl.label:
                lbl = normalize_label(pl.label, pl.filename, pl.lineno)
                if lbl in symbols:
                    raise AssemblerError(f"Duplicate symbol '{lbl}'", pl.filename, pl.lineno)
                symbols[lbl] = pc
            continue

        if pl.label:
            lbl = normalize_label(pl.label, pl.filename, pl.lineno)
            if lbl in symbols:
                raise AssemblerError(f"Duplicate symbol '{lbl}'", pl.filename, pl.lineno)
            symbols[lbl] = pc

        if not pl.op:
            continue

        if pl.op in _OPCODES_0OP or pl.op in ("GET", "SBR"):
            pc += 1
        elif pl.op in _OPCODES_8BIT or pl.op in ("BR", "CALL", "ACAAC"):
            pc += 2
        elif pl.op in ("BYTE", "RBYTE"):
            items = _split_csv_exprs(pl.operand)
            pc += len(items)
        elif pl.op in ("DATA", "RDATA"):
            items = _split_csv_exprs(pl.operand)
            pc += 2 * len(items)
        elif pl.op in ("TEXT", "RTEXT"):
            op_s = pl.operand[1:] if pl.operand.startswith("-") else pl.operand
            txt, _ = _split_quoted_string(op_s, pl.filename, pl.lineno)
            pc += len(txt)
        elif pl.op in _DIRECTIVES:
            pass
        else:
            raise AssemblerError(f"Unknown instruction or directive '{pl.op}'", pl.filename, pl.lineno)

    # --- Pass 2: Emit bytes, validate ranges & reserved ROM ---
    rom_size = target.rom_size if target is not None else max(pc, 1)
    rom = bytearray([0xFF] * rom_size)
    written_mask = bytearray(rom_size)

    list_lines: list[str] = []
    byte_unlist = False
    data_unlist = False
    text_unlist = False
    listing_enabled = True
    list_unlist = False
    byte_count = 0
    max_addr = 0

    def emit_byte(addr: int, b: int, pl: ParsedAsmLine) -> None:
        nonlocal byte_count, max_addr
        b &= 0xFF
        if addr < 0 or addr >= rom_size:
            raise AssemblerError(
                f"ROM address 0x{addr:04X} exceeds target ROM size 0x{rom_size:04X}",
                pl.filename,
                pl.lineno,
            )
        if target is not None and target.is_reserved_rom(addr):
            raise AssemblerError(
                f"Code/data at 0x{addr:04X} falls in reserved TI test ROM on {target.name}",
                pl.filename,
                pl.lineno,
            )
        if written_mask[addr]:
            warnings.append(f"{pl.filename}:{pl.lineno}: warning: overwriting ROM address 0x{addr:04X}")
        rom[addr] = b
        written_mask[addr] = 1
        byte_count += 1
        if addr > max_addr:
            max_addr = addr

    pc = 0
    for seq, pl in enumerate(parsed, start=1):
        if pl.is_comment or (not pl.label and not pl.op):
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}                  {pl.raw}")
            continue

        if pl.op == "OPTION":
            for opt in _split_csv_exprs(pl.operand):
                if not opt:
                    continue
                ch = opt[0].upper()
                if ch == "B":
                    byte_unlist = True
                elif ch == "D":
                    data_unlist = True
                elif ch == "T":
                    text_unlist = True
                elif ch == "F":
                    byte_unlist = data_unlist = text_unlist = True
                elif ch == "L":
                    list_unlist = True
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}                  {pl.raw}")
            continue

        if pl.op == "UNL":
            listing_enabled = False
            continue
        if pl.op == "LIST":
            listing_enabled = True
            continue
        if pl.op in ("PAGE", "TITL", "NARROW", "WIDE", "IDT"):
            if pl.op == "IDT" and listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}                  {pl.raw}")
            continue
        if pl.op == "END":
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}                  {pl.raw}")
            break

        if pl.op == "EQU":
            val = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}      {val & 0xFFFF:04X}        {pl.raw}")
            continue

        if pl.op == "AORG":
            pc = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d} {pc:04X}             {pl.raw}")
            continue

        if not pl.op:
            if listing_enabled and not list_unlist:
                list_lines.append(f"{seq:04d}      {pc:04X}        {pl.raw}")
            continue

        start_pc = pc
        emitted: list[int] = []

        if pl.op in _OPCODES_0OP:
            if pl.operand:
                raise AssemblerError(f"{pl.op} takes no operands", pl.filename, pl.lineno)
            emitted = [_OPCODES_0OP[pl.op]]
        elif pl.op == "GET":
            n = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if not (1 <= n <= 8):
                raise AssemblerError(f"GET operand {n} must be in 1..8", pl.filename, pl.lineno)
            emitted = [0x30 | (n - 1)]
        elif pl.op == "SBR":
            target_addr = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            next_pc = pc + 1
            if (pc & 0x7F) == 0x7F:
                warnings.append(
                    f"{pl.filename}:{pl.lineno}: warning: SBR at 0x{pc:04X} crosses 128-byte boundary if not taken"
                )
            if (target_addr & ~0x7F) != (next_pc & ~0x7F):
                raise AssemblerError(
                    f"SBR target 0x{target_addr:04X} is not in 128-byte page 0x{next_pc & ~0x7F:04X}",
                    pl.filename,
                    pl.lineno,
                )
            emitted = [0x80 | (target_addr & 0x7F)]
        elif pl.op in _OPCODES_8BIT:
            val = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if val < -32768 or val > 0xFFFF:
                raise AssemblerError(f"8-bit constant {val} out of range", pl.filename, pl.lineno)
            emitted = [_OPCODES_8BIT[pl.op], val & 0xFF]
        elif pl.op == "BR":
            addr = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if addr < 0 or addr > 0x1FFF:
                raise AssemblerError(f"BR address 0x{addr:X} exceeds 13-bit range (0000h..1FFFh)", pl.filename, pl.lineno)
            emitted = [0x40 | ((addr >> 8) & 0x1F), addr & 0xFF]
        elif pl.op == "CALL":
            addr = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if addr < 0 or addr > 0x0FFF:
                raise AssemblerError(f"CALL address 0x{addr:X} exceeds 12-bit range (0000h..0FFFh)", pl.filename, pl.lineno)
            emitted = [0x00 | ((addr >> 8) & 0x0F), addr & 0xFF]
        elif pl.op == "ACAAC":
            val = _eval_expr(pl.operand, symbols, pc, pl.filename, pl.lineno)
            if val < -2048 or val > 0xFFFF:
                raise AssemblerError(f"ACAAC constant {val} out of range", pl.filename, pl.lineno)
            val12 = val & 0x0FFF
            emitted = [0x70 | ((val12 >> 8) & 0x0F), val12 & 0xFF]
        elif pl.op in ("BYTE", "RBYTE"):
            rev = pl.op == "RBYTE"
            for item in _split_csv_exprs(pl.operand):
                val = _eval_expr(item, symbols, pc, pl.filename, pl.lineno)
                if val < -128 or val > 255:
                    raise AssemblerError(f"{pl.op} value {val} out of range (0..255)", pl.filename, pl.lineno)
                b = val & 0xFF
                emitted.append(_bit_reverse8(b) if rev else b)
        elif pl.op in ("DATA", "RDATA"):
            rev = pl.op == "RDATA"
            for item in _split_csv_exprs(pl.operand):
                val = _eval_expr(item, symbols, pc, pl.filename, pl.lineno)
                if val < -32768 or val > 0xFFFF:
                    raise AssemblerError(f"{pl.op} value {val} out of 16-bit range", pl.filename, pl.lineno)
                w = val & 0xFFFF
                if rev:
                    w = (_bit_reverse8(w & 0xFF) << 8) | _bit_reverse8((w >> 8) & 0xFF)
                emitted.extend([(w >> 8) & 0xFF, w & 0xFF])
        elif pl.op in ("TEXT", "RTEXT"):
            neg = pl.operand.startswith("-")
            op_s = pl.operand[1:] if neg else pl.operand
            txt, _ = _split_quoted_string(op_s, pl.filename, pl.lineno)
            bs = [ord(c) & 0xFF for c in txt]
            if pl.op == "RTEXT":
                bs.reverse()
            if neg and bs:
                bs[-1] |= 0x80
            emitted = bs

        for b in emitted:
            emit_byte(pc, b, pl)
            pc += 1

        if listing_enabled and not list_unlist and emitted:
            list_lines.append(f"{seq:04d} {start_pc:04X} {emitted[0]:02X}   {pl.raw}")
            skip_extra = (
                (pl.op in ("BYTE", "RBYTE") and byte_unlist)
                or (pl.op in ("DATA", "RDATA") and data_unlist)
                or (pl.op in ("TEXT", "RTEXT") and text_unlist)
            )
            if not skip_extra:
                for off, b in enumerate(emitted[1:], start=1):
                    list_lines.append(f"     {start_pc + off:04X} {b:02X}")

    return AssemblyResult(
        rom=rom,
        written_mask=written_mask,
        symbols=symbols,
        listing="\n".join(list_lines) + "\n",
        warnings=warnings,
        byte_count=byte_count,
        max_addr=max_addr,
    )
