"""C lexer for tsp50cc."""

from __future__ import annotations

from dataclasses import dataclass


class LexerError(Exception):
    def __init__(self, message: str, filename: str = "<input>", line: int = 1, col: int = 1):
        super().__init__(f"{filename}:{line}:{col}: lexer error: {message}")
        self.filename = filename
        self.line = line
        self.col = col


KEYWORDS = frozenset({
    "void",
    "char",
    "int",
    "signed",
    "unsigned",
    "const",
    "volatile",
    "static",
    "extern",
    "typedef",
    "enum",
    "_Bool",
    "if",
    "else",
    "while",
    "do",
    "for",
    "switch",
    "case",
    "default",
    "break",
    "continue",
    "return",
    "goto",
    "sizeof",
    "__interrupt",
    "__at",
    "__asm",
})

THREE_CHAR_OPS = ("<<=", ">>=")
TWO_CHAR_OPS = (
    "++",
    "--",
    "<<",
    ">>",
    "<=",
    ">=",
    "==",
    "!=",
    "&&",
    "||",
    "+=",
    "-=",
    "*=",
    "/=",
    "%=",
    "&=",
    "|=",
    "^=",
)
ONE_CHAR_TOKENS = frozenset("+-*/%&|^~!=<>?:,;()[]{}")


@dataclass(frozen=True)
class Token:
    kind: str  # IDENT, NUMBER, STRING, CHAR, KEYWORD, OP, EOF
    value: str | int
    line: int
    col: int
    filename: str = "<input>"


_ESCAPE_MAP = {
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "0": "\0",
    "\\": "\\",
    "'": "'",
    '"': '"',
    "a": "\a",
    "b": "\b",
    "f": "\f",
    "v": "\v",
}


def _decode_escape(src: str, pos: int, filename: str, line: int, col: int) -> tuple[str, int]:
    if pos >= len(src):
        raise LexerError("Unterminated escape sequence", filename, line, col)
    ch = src[pos]
    if ch in _ESCAPE_MAP:
        return _ESCAPE_MAP[ch], pos + 1
    if ch == "x":
        j = pos + 1
        while j < len(src) and src[j] in "0123456789abcdefABCDEF" and j - (pos + 1) < 2:
            j += 1
        if j == pos + 1:
            raise LexerError("Invalid hex escape sequence", filename, line, col)
        return chr(int(src[pos + 1 : j], 16)), j
    if ch in "01234567":
        j = pos
        while j < len(src) and src[j] in "01234567" and j - pos < 3:
            j += 1
        return chr(int(src[pos:j], 8) & 0xFF), j
    return ch, pos + 1


def tokenize(source: str, filename: str = "<input>") -> list[Token]:
    tokens: list[Token] = []
    n = len(source)
    i = 0
    line = 1
    col = 1

    while i < n:
        ch = source[i]
        if ch == "\n":
            line += 1
            col = 1
            i += 1
            continue
        if ch.isspace():
            col += 1
            i += 1
            continue

        # Character literal
        if ch == "'":
            start_col = col
            i += 1
            col += 1
            if i >= n:
                raise LexerError("Unterminated character literal", filename, line, start_col)
            if source[i] == "\\":
                decoded, next_i = _decode_escape(source, i + 1, filename, line, col)
                val = ord(decoded) & 0xFF
                col += next_i - i
                i = next_i
            else:
                val = ord(source[i]) & 0xFF
                i += 1
                col += 1
            if i >= n or source[i] != "'":
                raise LexerError("Unterminated character literal", filename, line, start_col)
            i += 1
            col += 1
            tokens.append(Token("NUMBER", val, line, start_col, filename))
            continue

        # String literal (concatenates adjacent literals in parser)
        if ch == '"':
            start_col = col
            i += 1
            col += 1
            chars: list[str] = []
            while i < n and source[i] != '"':
                if source[i] == "\n":
                    raise LexerError("Unterminated string literal", filename, line, start_col)
                if source[i] == "\\":
                    decoded, next_i = _decode_escape(source, i + 1, filename, line, col)
                    chars.append(decoded)
                    col += next_i - i
                    i = next_i
                else:
                    chars.append(source[i])
                    i += 1
                    col += 1
            if i >= n or source[i] != '"':
                raise LexerError("Unterminated string literal", filename, line, start_col)
            i += 1
            col += 1
            tokens.append(Token("STRING", "".join(chars), line, start_col, filename))
            continue

        # Number literal
        if ch.isdigit():
            start_col = col
            j = i
            if source[j : j + 2].lower() == "0x":
                j += 2
                while j < n and source[j] in "0123456789abcdefABCDEF":
                    j += 1
                if j == i + 2:
                    raise LexerError("Invalid hex literal", filename, line, start_col)
                val = int(source[i:j], 16)
            elif source[j : j + 2].lower() == "0b":
                j += 2
                while j < n and source[j] in "01":
                    j += 1
                if j == i + 2:
                    raise LexerError("Invalid binary literal", filename, line, start_col)
                val = int(source[i:j], 2)
            elif source[j] == "0" and j + 1 < n and source[j + 1].isdigit():
                while j < n and source[j] in "01234567":
                    j += 1
                val = int(source[i:j], 8)
            else:
                while j < n and source[j].isdigit():
                    j += 1
                val = int(source[i:j], 10)
            # Optional integer suffix u/U/l/L
            while j < n and source[j] in "uUlL":
                j += 1
            col += j - i
            i = j
            tokens.append(Token("NUMBER", val, line, start_col, filename))
            continue

        # Identifier or keyword
        if ch.isalpha() or ch == "_":
            start_col = col
            j = i + 1
            while j < n and (source[j].isalnum() or source[j] == "_"):
                j += 1
            ident = source[i:j]
            col += j - i
            i = j
            kind = "KEYWORD" if ident in KEYWORDS else "IDENT"
            tokens.append(Token(kind, ident, line, start_col, filename))
            continue

        # Operators
        three = source[i : i + 3]
        if three in THREE_CHAR_OPS:
            tokens.append(Token("OP", three, line, col, filename))
            i += 3
            col += 3
            continue

        two = source[i : i + 2]
        if two in TWO_CHAR_OPS:
            tokens.append(Token("OP", two, line, col, filename))
            i += 2
            col += 2
            continue

        if ch in ONE_CHAR_TOKENS:
            tokens.append(Token("OP", ch, line, col, filename))
            i += 1
            col += 1
            continue

        raise LexerError(f"Unexpected character {ch!r}", filename, line, col)

    tokens.append(Token("EOF", "", line, col, filename))
    return tokens
