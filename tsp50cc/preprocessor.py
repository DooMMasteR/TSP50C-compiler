"""Minimal C preprocessor for tsp50cc."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path


class PreprocessorError(Exception):
    def __init__(self, message: str, filename: str = "<input>", line: int = 1):
        super().__init__(f"{filename}:{line}: preprocessor error: {message}")
        self.filename = filename
        self.line = line


@dataclass
class Macro:
    name: str
    body: str
    params: list[str] | None = None  # None => object-like macro


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_DEFINE_FUNC_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\(([^)]*)\)\s*(.*)$")
_DEFINE_OBJ_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?$")


def default_include_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "include"


class Preprocessor:
    def __init__(
        self,
        include_dirs: list[str | Path] | None = None,
        defines: dict[str, str] | None = None,
    ):
        self.include_dirs: list[Path] = [default_include_dir()]
        if include_dirs:
            self.include_dirs = [Path(d) for d in include_dirs] + self.include_dirs
        self.macros: dict[str, Macro] = {}
        if defines:
            for k, v in defines.items():
                self.macros[k] = Macro(name=k, body=str(v), params=None)

    def preprocess(self, source: str, filename: str = "<input>") -> str:
        return self._process_text(source, filename, depth=0)

    def _strip_comments_and_join_lines(self, text: str) -> str:
        # First join backslash-newline continuations
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        raw_lines = text.split("\n")
        joined_lines: list[str] = []
        i = 0
        while i < len(raw_lines):
            line = raw_lines[i]
            continued = 0
            while line.endswith("\\") and i + 1 < len(raw_lines):
                line = line[:-1] + raw_lines[i + 1]
                i += 1
                continued += 1
            joined_lines.append(line)
            for _ in range(continued):
                joined_lines.append("")
            i += 1
        text = "\n".join(joined_lines)

        # Strip // and /* ... */ outside string/char literals, preserving newlines
        out: list[str] = []
        n = len(text)
        idx = 0
        in_str = False
        in_char = False
        while idx < n:
            ch = text[idx]
            if in_str:
                out.append(ch)
                if ch == "\\" and idx + 1 < n:
                    idx += 1
                    out.append(text[idx])
                elif ch == '"':
                    in_str = False
                idx += 1
            elif in_char:
                out.append(ch)
                if ch == "\\" and idx + 1 < n:
                    idx += 1
                    out.append(text[idx])
                elif ch == "'":
                    in_char = False
                idx += 1
            else:
                if ch == '"':
                    in_str = True
                    out.append(ch)
                    idx += 1
                elif ch == "'":
                    in_char = True
                    out.append(ch)
                    idx += 1
                elif ch == "/" and idx + 1 < n and text[idx + 1] == "/":
                    idx += 2
                    while idx < n and text[idx] != "\n":
                        idx += 1
                elif ch == "/" and idx + 1 < n and text[idx + 1] == "*":
                    idx += 2
                    out.append(" ")
                    while idx + 1 < n and not (text[idx] == "*" and text[idx + 1] == "/"):
                        if text[idx] == "\n":
                            out.append("\n")
                        idx += 1
                    if idx + 1 < n:
                        idx += 2
                    else:
                        idx = n
                else:
                    out.append(ch)
                    idx += 1
        return "".join(out)

    def _process_text(self, source: str, filename: str, depth: int) -> str:
        if depth > 32:
            raise PreprocessorError("Maximum #include nesting depth exceeded", filename, 1)

        cleaned = self._strip_comments_and_join_lines(source)
        lines = cleaned.split("\n")
        out_lines: list[str] = []
        # Stack of (currently_active, any_branch_taken, parent_active)
        cond_stack: list[tuple[bool, bool, bool]] = []

        def is_active() -> bool:
            return all(frame[0] for frame in cond_stack)

        for lineno, line in enumerate(lines, start=1):
            stripped = line.lstrip()
            if stripped.startswith("#"):
                directive_body = stripped[1:].strip()
                parts = directive_body.split(None, 1)
                cmd = parts[0] if parts else ""
                rest = parts[1].strip() if len(parts) > 1 else ""

                if cmd == "ifdef":
                    parent_ok = is_active()
                    sym = rest.split()[0] if rest else ""
                    taken = parent_ok and (sym in self.macros)
                    cond_stack.append((taken, taken, parent_ok))
                    out_lines.append("")
                elif cmd == "ifndef":
                    parent_ok = is_active()
                    sym = rest.split()[0] if rest else ""
                    taken = parent_ok and (sym not in self.macros)
                    cond_stack.append((taken, taken, parent_ok))
                    out_lines.append("")
                elif cmd == "if":
                    parent_ok = is_active()
                    taken = parent_ok and bool(self._eval_if_expr(rest, filename, lineno))
                    cond_stack.append((taken, taken, parent_ok))
                    out_lines.append("")
                elif cmd == "elif":
                    if not cond_stack:
                        raise PreprocessorError("#elif without #if", filename, lineno)
                    _, any_taken, parent_ok = cond_stack.pop()
                    if parent_ok and not any_taken:
                        taken = bool(self._eval_if_expr(rest, filename, lineno))
                        cond_stack.append((taken, taken, parent_ok))
                    else:
                        cond_stack.append((False, any_taken, parent_ok))
                    out_lines.append("")
                elif cmd == "else":
                    if not cond_stack:
                        raise PreprocessorError("#else without #if", filename, lineno)
                    _, any_taken, parent_ok = cond_stack.pop()
                    taken = parent_ok and not any_taken
                    cond_stack.append((taken, True, parent_ok))
                    out_lines.append("")
                elif cmd == "endif":
                    if not cond_stack:
                        raise PreprocessorError("#endif without #if", filename, lineno)
                    cond_stack.pop()
                    out_lines.append("")
                elif not is_active():
                    out_lines.append("")
                elif cmd == "define":
                    self._handle_define(rest, filename, lineno)
                    out_lines.append("")
                elif cmd == "undef":
                    sym = rest.split()[0] if rest else ""
                    self.macros.pop(sym, None)
                    out_lines.append("")
                elif cmd == "include":
                    included = self._handle_include(rest, filename, lineno, depth)
                    out_lines.append(included)
                elif cmd == "error":
                    raise PreprocessorError(rest or "#error", filename, lineno)
                elif cmd in ("pragma", "line", ""):
                    out_lines.append("")
                else:
                    raise PreprocessorError(f"Unknown preprocessor directive #{cmd}", filename, lineno)
            else:
                if is_active():
                    expanded = self._expand_line(line)
                    out_lines.append(expanded)
                else:
                    out_lines.append("")

        if cond_stack:
            raise PreprocessorError("Unterminated #if/#ifdef directive", filename, len(lines))
        return "\n".join(out_lines)

    def _handle_define(self, rest: str, filename: str, lineno: int) -> None:
        m_func = _DEFINE_FUNC_RE.match(rest)
        if m_func:
            name = m_func.group(1)
            raw_params = m_func.group(2).strip()
            params = [p.strip() for p in raw_params.split(",") if p.strip()] if raw_params else []
            body = m_func.group(3).strip()
            self.macros[name] = Macro(name=name, body=body, params=params)
            return
        m_obj = _DEFINE_OBJ_RE.match(rest)
        if m_obj:
            name = m_obj.group(1)
            body = (m_obj.group(2) or "").strip()
            self.macros[name] = Macro(name=name, body=body, params=None)
            return
        raise PreprocessorError("Invalid #define syntax", filename, lineno)

    def _handle_include(self, rest: str, cur_file: str, lineno: int, depth: int) -> str:
        rest = rest.strip()
        if rest.startswith("<") and rest.endswith(">"):
            rel = rest[1:-1].strip()
            search_paths = list(self.include_dirs)
        elif rest.startswith('"') and rest.endswith('"'):
            rel = rest[1:-1].strip()
            base = Path(cur_file).resolve().parent if cur_file != "<input>" else Path.cwd()
            search_paths = [base] + list(self.include_dirs)
        else:
            raise PreprocessorError(f"Invalid #include argument: {rest}", cur_file, lineno)

        for folder in search_paths:
            candidate = folder / rel
            if candidate.is_file():
                text = candidate.read_text(encoding="utf-8")
                return self._process_text(text, str(candidate), depth + 1)
        raise PreprocessorError(f"Include file not found: {rel}", cur_file, lineno)

    def _eval_if_expr(self, expr: str, filename: str, lineno: int) -> int:
        # Handle defined(SYM) and defined SYM
        def repl_defined(m: re.Match[str]) -> str:
            sym = m.group(1) or m.group(2)
            return "1" if sym in self.macros else "0"

        s = re.sub(r"\bdefined\s*\(\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)|\bdefined\s+([A-Za-z_][A-Za-z0-9_]*)", repl_defined, expr)
        s = self._expand_line(s)
        # Replace remaining unknown identifiers with 0 (C99 rule)
        s = _IDENT_RE.sub(lambda m: "0" if m.group(0) not in ("and", "or", "not") else m.group(0), s)
        # Translate C logical operators to Python safely
        s = s.replace("&&", " and ").replace("||", " or ")
        # Replace single '!' (not '!=') with ' not '
        s = re.sub(r"!(?!=)", " not ", s)
        s = re.sub(r"\b([0-9]+)[uUlL]+\b", r"\1", s)
        s = re.sub(r"\b(0[xX][0-9a-fA-F]+)[uUlL]+\b", r"\1", s)
        try:
            val = eval(s, {"__builtins__": {}}, {})
            return int(bool(val)) if isinstance(val, bool) else int(val)
        except Exception as exc:
            raise PreprocessorError(f"Invalid #if expression '{expr}': {exc}", filename, lineno)

    def _expand_line(self, line: str, active: frozenset[str] = frozenset()) -> str:
        out: list[str] = []
        n = len(line)
        i = 0
        while i < n:
            ch = line[i]
            if ch == '"' or ch == "'":
                quote = ch
                out.append(ch)
                i += 1
                while i < n:
                    c = line[i]
                    out.append(c)
                    i += 1
                    if c == "\\" and i < n:
                        out.append(line[i])
                        i += 1
                    elif c == quote:
                        break
                continue
            if ch.isalpha() or ch == "_":
                j = i + 1
                while j < n and (line[j].isalnum() or line[j] == "_"):
                    j += 1
                ident = line[i:j]
                macro = self.macros.get(ident)
                if macro is not None and ident not in active:
                    if macro.params is None:
                        expanded = self._expand_line(macro.body, active | {ident})
                        out.append(expanded)
                        i = j
                        continue
                    else:
                        # Skip optional whitespace before '('
                        k = j
                        while k < n and line[k].isspace():
                            k += 1
                        if k < n and line[k] == "(":
                            args, end_pos = self._parse_macro_args(line, k)
                            if len(args) == len(macro.params) or (len(macro.params) == 0 and args == [""]):
                                substituted = self._subst_macro_params(
                                    macro.body,
                                    macro.params,
                                    [] if len(macro.params) == 0 else args,
                                    active,
                                )
                                expanded = self._expand_line(substituted, active | {ident})
                                out.append(expanded)
                                i = end_pos
                                continue
                out.append(ident)
                i = j
                continue
            out.append(ch)
            i += 1
        return "".join(out)

    def _parse_macro_args(self, line: str, open_paren_idx: int) -> tuple[list[str], int]:
        n = len(line)
        i = open_paren_idx + 1
        depth = 1
        args: list[str] = []
        cur: list[str] = []
        in_str: str | None = None
        while i < n and depth > 0:
            ch = line[i]
            if in_str:
                cur.append(ch)
                if ch == "\\" and i + 1 < n:
                    i += 1
                    cur.append(line[i])
                elif ch == in_str:
                    in_str = None
                i += 1
                continue
            if ch in ('"', "'"):
                in_str = ch
                cur.append(ch)
            elif ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    args.append("".join(cur).strip())
                    i += 1
                    break
                cur.append(ch)
            elif ch == "," and depth == 1:
                args.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
            i += 1
        return args, i

    def _subst_macro_params(
        self,
        body: str,
        params: list[str],
        args: list[str],
        active: frozenset[str],
    ) -> str:
        param_map = {
            p: self._expand_line(a, active) for p, a in zip(params, args)
        }
        out: list[str] = []
        n = len(body)
        i = 0
        while i < n:
            ch = body[i]
            if ch in ('"', "'"):
                quote = ch
                out.append(ch)
                i += 1
                while i < n:
                    c = body[i]
                    out.append(c)
                    i += 1
                    if c == "\\" and i < n:
                        out.append(body[i])
                        i += 1
                    elif c == quote:
                        break
                continue
            if ch.isalpha() or ch == "_":
                j = i + 1
                while j < n and (body[j].isalnum() or body[j] == "_"):
                    j += 1
                ident = body[i:j]
                out.append(param_map.get(ident, ident))
                i = j
                continue
            out.append(ch)
            i += 1
        return "".join(out)
