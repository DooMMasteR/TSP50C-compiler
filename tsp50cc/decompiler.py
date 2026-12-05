"""Disassembler and decompiler for raw TSP50C0x/1x ROM binary dumps."""

from __future__ import annotations

from dataclasses import dataclass, field

from .assembler import _OPCODES_0OP, _OPCODES_8BIT
from .targets import DEFAULT_TARGET, TARGETS, TargetSpec, get_target


_REV_0OP: dict[int, str] = {v: k for k, v in _OPCODES_0OP.items()}
_REV_8BIT: dict[int, str] = {v: k for k, v in _OPCODES_8BIT.items()}

# Instructions that unconditionally set SF = 1
_SF_ALWAYS_ONE: frozenset[str] = frozenset({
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


class DecompileError(Exception):
    pass


@dataclass
class DecodedInsn:
    addr: int
    size: int
    raw: bytes
    mnemonic: str
    operand: str = ""
    imm: int | None = None
    target_addr: int | None = None
    is_call: bool = False
    is_branch: bool = False
    is_return: bool = False
    is_halt: bool = False
    is_indirect_jump: bool = False

    def format_asm(self) -> str:
        if self.operand:
            return f"{self.mnemonic:<7} {self.operand}"
        return self.mnemonic


@dataclass
class RomDataRegion:
    addr: int
    data: bytes
    name: str
    ascii_text: str | None = None


@dataclass
class BasicBlock:
    addr: int
    insns: list[DecodedInsn] = field(default_factory=list)
    fallthrough: int | None = None
    branch_target: int | None = None
    branch_uncond: bool = False


@dataclass
class DecompiledFunction:
    name: str
    entry_addr: int
    is_isr: bool = False
    vector_addr: int | None = None
    blocks: dict[int, BasicBlock] = field(default_factory=dict)
    c_lines: list[str] = field(default_factory=list)


@dataclass
class DisassemblyResult:
    target: TargetSpec
    asm: str
    instructions: dict[int, DecodedInsn]
    data_regions: list[RomDataRegion]
    labels: dict[int, str]
    call_targets: set[int]
    isr_vectors: dict[int, int]  # vector_addr -> handler_addr


@dataclass
class DecompileResult:
    target: TargetSpec
    c_code: str
    asm: str
    disassembly: DisassemblyResult
    functions: list[DecompiledFunction]
    data_regions: list[RomDataRegion]


def infer_target_for_rom(rom_len: int, target: TargetSpec | str | None = None) -> TargetSpec:
    if isinstance(target, TargetSpec):
        return target
    if isinstance(target, str):
        return get_target(target)
    for name in ("tsp50c04", "tsp50c06", "tsp50c10", "tsp50c11", "tsp50c19"):
        spec = TARGETS[name]
        if rom_len == spec.rom_size:
            return spec
    return get_target(DEFAULT_TARGET)


def decode_insn(rom: bytes, addr: int) -> DecodedInsn:
    """Decode one instruction at `addr` from raw ROM bytes."""
    if addr < 0 or addr >= len(rom):
        raise DecompileError(f"Address 0x{addr:04X} out of ROM bounds (size {len(rom)})")
    op = rom[addr]
    b1 = rom[addr + 1] if addr + 1 < len(rom) else 0xFF

    if (op & 0xF0) == 0x00:
        addr12 = ((op & 0x0F) << 8) | b1
        return DecodedInsn(
            addr=addr,
            size=2,
            raw=bytes([op, b1]),
            mnemonic="CALL",
            operand=f"#{addr12:04X}",
            imm=addr12,
            target_addr=addr12,
            is_call=True,
        )

    if op in _REV_0OP:
        mnem = _REV_0OP[op]
        return DecodedInsn(
            addr=addr,
            size=1,
            raw=bytes([op]),
            mnemonic=mnem,
            is_return=mnem in ("RETN", "RETI"),
            is_halt=mnem == "SETOFF",
            is_indirect_jump=mnem == "BRA",
        )

    if 0x30 <= op <= 0x37:
        n = (op & 0x07) + 1
        return DecodedInsn(
            addr=addr,
            size=1,
            raw=bytes([op]),
            mnemonic="GET",
            operand=str(n),
            imm=n,
        )

    if 0x40 <= op <= 0x5F:
        addr13 = ((op & 0x1F) << 8) | b1
        return DecodedInsn(
            addr=addr,
            size=2,
            raw=bytes([op, b1]),
            mnemonic="BR",
            operand=f"#{addr13:04X}",
            imm=addr13,
            target_addr=addr13,
            is_branch=True,
        )

    if op in _REV_8BIT:
        mnem = _REV_8BIT[op]
        return DecodedInsn(
            addr=addr,
            size=2,
            raw=bytes([op, b1]),
            mnemonic=mnem,
            operand=f"#{b1:02X}",
            imm=b1,
        )

    if 0x70 <= op <= 0x7F:
        c12 = ((op & 0x0F) << 8) | b1
        return DecodedInsn(
            addr=addr,
            size=2,
            raw=bytes([op, b1]),
            mnemonic="ACAAC",
            operand=f"#{c12:03X}",
            imm=c12,
        )

    # 0x80..0xFF -> SBR addr7
    addr7 = op & 0x7F
    dest = ((addr + 1) & ~0x7F) | addr7
    return DecodedInsn(
        addr=addr,
        size=1,
        raw=bytes([op]),
        mnemonic="SBR",
        operand=f"#{dest:04X}",
        imm=dest,
        target_addr=dest,
        is_branch=True,
    )


def _extract_ascii_string(data: bytes) -> str | None:
    """Return decoded ASCII string if `data` looks like a NUL-terminated ASCII string."""
    if len(data) < 4 or data[-1] != 0:
        return None
    body = data[:-1]
    if 0 in body:
        return None
    if all(0x20 <= b <= 0x7E or b in (0x09, 0x0A, 0x0D) for b in body):
        return body.decode("ascii")
    return None


def _scan_rom_table_refs(insns: dict[int, DecodedInsn]) -> set[int]:
    """Find ROM addresses synthesized via `TCA hi; SALA4; SALA4; ACAAC lo` (or `CLA` for hi=0)."""
    refs: set[int] = set()
    addrs = sorted(insns)
    for i, a0 in enumerate(addrs):
        i0 = insns[a0]
        hi: int | None = None
        if i0.mnemonic == "TCA" and i0.imm is not None:
            hi = i0.imm
        elif i0.mnemonic == "CLA":
            hi = 0
        if hi is None:
            continue
        if i + 2 >= len(addrs):
            continue
        a1, a2 = addrs[i + 1], addrs[i + 2]
        if a1 != a0 + i0.size or a2 != a1 + insns[a1].size:
            continue
        if insns[a1].mnemonic != "SALA4" or insns[a2].mnemonic != "SALA4":
            continue
        base = (hi << 8) & 0x3FFF
        if i + 3 < len(addrs):
            a3 = addrs[i + 3]
            if a3 == a2 + insns[a2].size and insns[a3].mnemonic == "ACAAC" and insns[a3].imm is not None:
                c12 = insns[a3].imm
                if c12 & 0x800:
                    c12 -= 0x1000
                base = (base + c12) & 0x3FFF
        if base >= 0x20:
            refs.add(base)
    return refs


def disassemble_rom(
    rom: bytes | bytearray,
    target: TargetSpec | str | None = None,
) -> DisassemblyResult:
    """CFG-guided disassembler for raw TSP50C0x/1x ROM dumps -> TI ASM10 assembly."""
    rom_bytes = bytes(rom)
    if not rom_bytes:
        raise DecompileError("ROM dump is empty")
    spec = infer_target_for_rom(len(rom_bytes), target)
    code_limit = min(len(rom_bytes), 0x4000 if spec.banked_rom else spec.rom_size)

    def in_code_bounds(addr: int) -> bool:
        return 0 <= addr < code_limit and not spec.is_reserved_rom(addr)

    # First pass: inspect reset & interrupt vectors to seed CFG worklist
    worklist: list[tuple[int, bool]] = []  # (addr, sf_known_one)
    if in_code_bounds(0x0000):
        worklist.append((0x0000, False))

    isr_vectors: dict[int, int] = {}
    for vec in range(0x0010, 0x0020, 2):
        if vec + 1 >= code_limit:
            continue
        if rom_bytes[vec] == 0xFF and rom_bytes[vec + 1] == 0xFF:
            continue
        d0 = decode_insn(rom_bytes, vec)
        if d0.is_branch and d0.target_addr is not None:
            isr_vectors[vec] = d0.target_addr
            worklist.append((vec, True))
            if in_code_bounds(d0.target_addr):
                worklist.append((d0.target_addr, True))
        else:
            worklist.append((vec, True))
        # Each interrupt vector slot is 2 bytes; if d0 is 1 byte (e.g. SBR; SBR), decode vec+1 too
        if d0.size == 1 and rom_bytes[vec + 1] != 0xFF:
            worklist.append((vec + 1, True))

    insns: dict[int, DecodedInsn] = {}
    visited_states: set[tuple[int, bool]] = set()
    call_targets: set[int] = set()
    branch_targets: set[int] = set()

    while worklist:
        pc, sf_one = worklist.pop()
        if not in_code_bounds(pc):
            continue
        if (pc, sf_one) in visited_states:
            continue
        visited_states.add((pc, sf_one))

        # Avoid overwriting middle of an already-decoded 2-byte instruction
        if (pc - 1) in insns and insns[pc - 1].size == 2:
            continue

        insn = decode_insn(rom_bytes, pc)
        if pc not in insns:
            insns[pc] = insn

        next_pc = pc + insn.size
        next_sf = insn.mnemonic in _SF_ALWAYS_ONE

        if insn.is_halt or insn.is_return or insn.is_indirect_jump:
            continue

        if insn.is_call and insn.target_addr is not None:
            call_targets.add(insn.target_addr)
            if in_code_bounds(insn.target_addr):
                worklist.append((insn.target_addr, True))
            if in_code_bounds(next_pc):
                worklist.append((next_pc, True))
            continue

        if insn.is_branch and insn.target_addr is not None:
            branch_targets.add(insn.target_addr)
            if in_code_bounds(insn.target_addr):
                worklist.append((insn.target_addr, True))
            if not sf_one and in_code_bounds(next_pc):
                worklist.append((next_pc, True))
            continue

        if in_code_bounds(next_pc):
            worklist.append((next_pc, next_sf))

    # Build code byte coverage map
    code_bytes: set[int] = set()
    for addr, insn in insns.items():
        for off in range(insn.size):
            code_bytes.add(addr + off)

    # Identify unused ISR vector stub (e.g. CLA; RETI)
    isr_ret_stubs: set[int] = set()
    for target_addr in isr_vectors.values():
        if target_addr in insns and insns[target_addr].mnemonic == "CLA":
            nxt = target_addr + 1
            if nxt in insns and insns[nxt].mnemonic == "RETI":
                isr_ret_stubs.add(target_addr)

    # Trim trailing 0xFF filler bytes from ROM when locating data regions
    effective_end = code_limit
    while effective_end > 0 and rom_bytes[effective_end - 1] == 0xFF and (effective_end - 1) not in code_bytes:
        effective_end -= 1

    table_refs = _scan_rom_table_refs(insns)

    data_regions: list[RomDataRegion] = []
    addr = 0
    while addr < effective_end:
        if addr in code_bytes or spec.is_reserved_rom(addr):
            addr += 1
            continue
        if 0x0010 <= addr < 0x0020 and rom_bytes[addr] == 0xFF:
            addr += 1
            continue
        if rom_bytes[addr] == 0xFF and addr not in table_refs:
            addr += 1
            continue
        start = addr
        while addr < effective_end and addr not in code_bytes and not spec.is_reserved_rom(addr):
            if 0x0010 <= addr < 0x0020 and rom_bytes[addr] == 0xFF:
                break
            if rom_bytes[addr] == 0xFF:
                run_ff = 0
                while addr + run_ff < effective_end and rom_bytes[addr + run_ff] == 0xFF and (addr + run_ff) not in code_bytes:
                    run_ff += 1
                if run_ff >= 4 or (addr + run_ff) == effective_end:
                    break
            addr += 1
        chunk = rom_bytes[start:addr]
        if chunk:
            inner_refs = sorted(r for r in table_refs if start < r < start + len(chunk))
            splits = [start] + inner_refs + [start + len(chunk)]
            for s0, s1 in zip(splits, splits[1:]):
                sub = rom_bytes[s0:s1]
                if not sub:
                    continue
                txt = _extract_ascii_string(sub)
                name = f"STR_{s0:04X}" if txt is not None else f"DAT_{s0:04X}"
                data_regions.append(RomDataRegion(addr=s0, data=sub, name=name, ascii_text=txt))

    # Build symbolic labels
    labels: dict[int, str] = {0x0000: "_START"}
    for stub in sorted(isr_ret_stubs):
        labels[stub] = "_ISRRET"
    for vec, tgt in sorted(isr_vectors.items()):
        if tgt not in isr_ret_stubs and tgt not in labels:
            labels[tgt] = f"ISR_{vec:02X}"
    for ct in sorted(call_targets):
        if ct not in labels:
            labels[ct] = f"SUB_{ct:04X}"
    for bt in sorted(branch_targets):
        if bt not in labels:
            labels[bt] = f"L_{bt:04X}"
    for dr in data_regions:
        labels[dr.addr] = dr.name

    # Render valid TI ASM10 assembly source
    out_lines: list[str] = [
        f"* Disassembled by tsp50cc for {spec.name} ({len(rom_bytes)} bytes)",
        "           OPTION  BUNLIST,PAGEOF",
    ]
    data_by_addr = {dr.addr: dr for dr in data_regions}

    cur = 0
    prev_emitted_end = -1
    while cur < effective_end:
        if cur in insns:
            if cur != prev_emitted_end:
                out_lines.append(f"           AORG    #{cur:04X}")
            insn = insns[cur]
            lbl = labels.get(cur, "")
            op_str = insn.operand
            if (insn.is_call or insn.is_branch) and insn.target_addr is not None and insn.target_addr in labels:
                op_str = labels[insn.target_addr]
            lbl_col = f"{lbl:<10}" if lbl else " " * 10
            if op_str:
                out_lines.append(f"{lbl_col} {insn.mnemonic:<7} {op_str}")
            else:
                out_lines.append(f"{lbl_col} {insn.mnemonic}")
            prev_emitted_end = cur + insn.size
            cur += insn.size
        elif cur in data_by_addr:
            dr = data_by_addr[cur]
            if cur != prev_emitted_end:
                out_lines.append(f"           AORG    #{cur:04X}")
            for off in range(0, len(dr.data), 8):
                chunk = dr.data[off : off + 8]
                lbl = dr.name if off == 0 else ""
                lbl_col = f"{lbl:<10}" if lbl else " " * 10
                hex_list = ",".join(f"#{b:02X}" for b in chunk)
                comment = f" ; {dr.ascii_text!r}" if off == 0 and dr.ascii_text is not None else ""
                out_lines.append(f"{lbl_col} BYTE    {hex_list}{comment}")
            prev_emitted_end = cur + len(dr.data)
            cur += len(dr.data)
        else:
            cur += 1

    out_lines.append("           END")
    asm_text = "\n".join(out_lines) + "\n"

    return DisassemblyResult(
        target=spec,
        asm=asm_text,
        instructions=insns,
        data_regions=data_regions,
        labels=labels,
        call_targets=call_targets,
        isr_vectors=isr_vectors,
    )


# ---------------------------------------------------------------------------
# High-level C Decompiler
# ---------------------------------------------------------------------------

def _c_var_name(addr: int, target: TargetSpec) -> str:
    addr &= 0xFF
    io = target.io_base
    io_names = {
        io + 0: "PA_DIR",
        io + 1: "PA_PER",
        io + 2: "PA_DDR",
        io + 3: "PA_DOR",
        io + 4: "PB_DIR",
        io + 5: "PB_PER",
        io + 6: "PB_DDR",
        io + 7: "PB_DOR",
    }
    if addr in io_names:
        return io_names[addr]
    if target.has_lcd and target.lcd_ram_start is not None and target.lcd_ram_end is not None:
        if target.lcd_ram_start <= addr <= target.lcd_ram_end:
            return f"LCD_RAM[{addr - target.lcd_ram_start}]"
        if addr == target.lcd_contrast_addr:
            return "LCD_CONTRAST"
    if 0x00 <= addr <= 0x0F:
        return f"SYNTH_RAM[{addr}]"
    return f"ram_{addr:02X}"


def _format_c_string(text: str) -> str:
    escaped = (
        text.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def _strip_outer_parens(expr: str) -> str:
    s = expr.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(s):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(s) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            s = s[1:-1].strip()
        else:
            break
    return s


def _build_function_cfg(
    entry: int,
    dis: DisassemblyResult,
    stop_addrs: set[int],
) -> dict[int, BasicBlock]:
    """Partition reachable instructions from `entry` into basic blocks."""
    insns = dis.instructions
    reachable: set[int] = set()
    leaders: set[int] = {entry}
    work: list[tuple[int, bool]] = [(entry, True)]
    seen: set[tuple[int, bool]] = set()

    while work:
        pc, sf_one = work.pop()
        if (pc, sf_one) in seen or pc not in insns:
            continue
        if pc != entry and pc in stop_addrs:
            continue
        seen.add((pc, sf_one))
        reachable.add(pc)
        insn = insns[pc]
        if insn.is_halt or insn.is_return or insn.is_indirect_jump:
            continue
        nxt = pc + insn.size
        next_sf = insn.mnemonic in _SF_ALWAYS_ONE
        if insn.is_branch and insn.target_addr is not None:
            leaders.add(insn.target_addr)
            if insn.target_addr in insns and (insn.target_addr == entry or insn.target_addr not in stop_addrs):
                work.append((insn.target_addr, True))
            if not sf_one and nxt in insns:
                leaders.add(nxt)
                work.append((nxt, True))
        else:
            if nxt in insns:
                work.append((nxt, next_sf))

    blocks: dict[int, BasicBlock] = {}
    for leader in sorted(a for a in leaders if a in reachable):
        bb = BasicBlock(addr=leader)
        cur = leader
        while cur in reachable:
            insn = insns[cur]
            bb.insns.append(insn)
            nxt = cur + insn.size
            if insn.is_halt or insn.is_return or insn.is_indirect_jump:
                break
            if insn.is_branch and insn.target_addr is not None:
                if len(bb.insns) >= 2:
                    prev_sf_one = bb.insns[-2].mnemonic in _SF_ALWAYS_ONE
                elif cur != leader:
                    prev_sf_one = True
                else:
                    prev_addr = next((a for a, p in insns.items() if a + p.size == cur), None)
                    if prev_addr is not None and prev_addr in reachable:
                        prev_sf_one = insns[prev_addr].mnemonic in _SF_ALWAYS_ONE
                    else:
                        prev_sf_one = True
                bb.branch_target = insn.target_addr
                bb.branch_uncond = prev_sf_one
                if not prev_sf_one and nxt in reachable:
                    bb.fallthrough = nxt
                break
            if nxt in leaders or nxt not in reachable:
                if nxt in reachable:
                    bb.fallthrough = nxt
                break
            cur = nxt
        blocks[leader] = bb

    return blocks


@dataclass
class _LiftedBlock:
    addr: int
    stmts: list[str]
    cond_expr: str | None = None
    true_target: int | None = None
    false_target: int | None = None
    uncond_target: int | None = None
    ends_with_return: bool = False
    ends_with_halt: bool = False


def _lift_block(
    bb: BasicBlock,
    dis: DisassemblyResult,
    data_by_addr: dict[int, RomDataRegion],
    used_ram: set[int],
    func_names: dict[int, str],
) -> _LiftedBlock:
    """Lift a basic block's instructions into concise C statements and a branch condition."""
    target = dis.target
    insns = bb.insns
    stmts: list[str] = []

    reg_a = "A"
    reg_b = "B"
    reg_x = "X"
    x_const_addr: int | None = None
    sf_cond: str | None = None

    def note_ram(addr: int) -> str:
        addr &= 0xFF
        if target.ram_start <= addr <= target.ram_end:
            used_ram.add(addr)
        return _c_var_name(addr, target)

    def _match_rom_table(idx: int) -> tuple[int, str] | None:
        """Match `TCA hi (or CLA); SALA4; SALA4; [ACAAC lo]; [ABAAC]; LUAA` starting at idx."""
        if idx + 3 >= len(insns):
            return None
        i0 = insns[idx]
        if i0.mnemonic == "TCA" and i0.imm is not None:
            hi = i0.imm
        elif i0.mnemonic == "CLA":
            hi = 0
        else:
            return None
        if insns[idx + 1].mnemonic != "SALA4" or insns[idx + 2].mnemonic != "SALA4":
            return None
        base = (hi << 8) & 0x3FFF
        pos = idx + 3
        if pos < len(insns) and insns[pos].mnemonic == "ACAAC" and insns[pos].imm is not None:
            c12 = insns[pos].imm
            if c12 & 0x800:
                c12 -= 0x1000
            base = (base + c12) & 0x3FFF
            pos += 1
        index_expr: str | None = None
        if pos < len(insns) and insns[pos].mnemonic == "ABAAC":
            index_expr = reg_b
            pos += 1
        if pos < len(insns) and insns[pos].mnemonic == "LUAA":
            if base in data_by_addr:
                tbl = data_by_addr[base].name.lower()
                expr = f"{tbl}[{index_expr}]" if index_expr else f"{tbl}[0]"
            else:
                addr_expr = f"0x{base:04X} + {index_expr}" if index_expr else f"0x{base:04X}"
                expr = f"__rom_read(({addr_expr}) >> 8, ({addr_expr}) & 0xFF)"
            return pos + 1, expr
        return None

    i = 0
    while i < len(insns):
        if i == len(insns) - 1 and insns[i].is_branch:
            break

        rom_match = _match_rom_table(i)
        if rom_match is not None:
            new_i, rom_expr = rom_match
            reg_a = rom_expr
            sf_cond = None
            i = new_i
            continue

        insn = insns[i]
        m = insn.mnemonic
        imm = insn.imm

        if m in ("INTGR", "EXTSG"):
            sf_cond = None
        elif m == "CLA":
            reg_a = "0"
            sf_cond = None
        elif m == "CLB":
            reg_b = "0"
            sf_cond = None
        elif m == "CLX":
            reg_x = "0"
            x_const_addr = 0
            sf_cond = None
        elif m == "TCA" and imm is not None:
            reg_a = f"0x{imm:02X}" if imm >= 10 else str(imm)
            sf_cond = None
        elif m == "TCX" and imm is not None:
            x_const_addr = imm & 0xFF
            reg_x = f"0x{x_const_addr:02X}"
            sf_cond = None
        elif m == "TMAD" and imm is not None:
            reg_a = note_ram(imm)
            sf_cond = None
        elif m == "TAMD" and imm is not None:
            dst = note_ram(imm)
            if dst != reg_a:
                stmts.append(f"{dst} = {reg_a};")
            reg_a = dst
            sf_cond = None
        elif m == "TMXD" and imm is not None:
            reg_x = note_ram(imm)
            x_const_addr = None
            sf_cond = None
        elif m == "TAB":
            reg_b = reg_a
            sf_cond = None
        elif m == "TAX":
            reg_x = reg_a
            x_const_addr = None
            sf_cond = None
        elif m == "TXA":
            reg_a = reg_x
            sf_cond = None
        elif m == "XBA":
            reg_a, reg_b = reg_b, reg_a
            sf_cond = None
        elif m == "XBX":
            reg_b, reg_x = reg_x, reg_b
            x_const_addr = None
            sf_cond = None
        elif m == "TMA":
            reg_a = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            sf_cond = None
        elif m == "TAM":
            ptr = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            stmts.append(f"{ptr} = {reg_a};")
            sf_cond = None
        elif m == "TBM":
            ptr = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            stmts.append(f"{ptr} = {reg_b};")
            sf_cond = None
        elif m == "TAMIX":
            stmts.append(f"*((uint8_t *)({reg_x})++) = {reg_a};")
            x_const_addr = ((x_const_addr + 1) & 0xFF) if x_const_addr is not None else None
            reg_x = f"0x{x_const_addr:02X}" if x_const_addr is not None else reg_x
            sf_cond = None
        elif m == "TMAIX":
            reg_a = f"*((uint8_t *)({reg_x})++)"
            x_const_addr = ((x_const_addr + 1) & 0xFF) if x_const_addr is not None else None
            reg_x = f"0x{x_const_addr:02X}" if x_const_addr is not None else reg_x
            sf_cond = None
        elif m == "INCMC":
            if x_const_addr is not None:
                vname = note_ram(x_const_addr)
                stmts.append(f"{vname}++;")
                sf_cond = f"({vname} == 0)"
            else:
                stmts.append(f"(*((uint8_t *){reg_x}))++;")
                sf_cond = f"((*((uint8_t *){reg_x})) == 0)"
        elif m == "DECMN":
            if x_const_addr is not None:
                vname = note_ram(x_const_addr)
                stmts.append(f"{vname}--;")
                sf_cond = f"({vname} == 0xFF)"
            else:
                stmts.append(f"(*((uint8_t *){reg_x}))--;")
                sf_cond = f"((*((uint8_t *){reg_x})) == 0xFF)"
        elif m == "IXC":
            if x_const_addr is not None:
                x_const_addr = (x_const_addr + 1) & 0xFF
                reg_x = f"0x{x_const_addr:02X}"
                sf_cond = f"(0x{x_const_addr:02X} == 0)"
            else:
                stmts.append("X++;")
                sf_cond = "(X == 0)"
        elif m == "DECXN":
            if x_const_addr is not None:
                x_const_addr = (x_const_addr - 1) & 0xFF
                reg_x = f"0x{x_const_addr:02X}"
                sf_cond = f"(0x{x_const_addr:02X} == 0xFF)"
            else:
                stmts.append("X--;")
                sf_cond = "(X == 0xFF)"
        elif m == "IAC":
            reg_a = f"({reg_a} + 1)"
            sf_cond = f"(({reg_a} & 0xFF) == 0)"
        elif m == "IBC":
            reg_b = f"({reg_b} + 1)"
            sf_cond = f"(({reg_b} & 0xFF) == 0)"
        elif m == "ABAAC":
            sf_cond = f"(({reg_a} + {reg_b}) >= 0x100)"
            reg_a = reg_b if reg_a == "0" else f"({reg_a} + {reg_b})"
        elif m == "SBAAN":
            sf_cond = f"({reg_a} < {reg_b})"
            reg_a = f"({reg_a} - {reg_b})"
        elif m == "AMAAC":
            rhs = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            sf_cond = f"(({reg_a} + {rhs}) >= 0x100)"
            reg_a = rhs if reg_a == "0" else f"({reg_a} + {rhs})"
        elif m == "SMAAN":
            rhs = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            sf_cond = f"({reg_a} < {rhs})"
            reg_a = f"({reg_a} - {rhs})"
        elif m == "ACAAC" and imm is not None:
            c12 = imm - 0x1000 if (imm & 0x800) else imm
            reg_a = f"({reg_a} + {c12})" if c12 >= 0 else f"({reg_a} - {-c12})"
            sf_cond = None
        elif m == "SALA":
            sf_cond = f"(({reg_a} >> 7) & 1)"
            reg_a = f"({reg_a} << 1)"
        elif m == "SALA4":
            reg_a = "0" if reg_a == "0" else f"({reg_a} << 4)"
            sf_cond = None
        elif m == "SARA":
            reg_a = f"((int8_t){reg_a} >> 1)"
            sf_cond = None
        elif m == "ORCM" and imm is not None:
            ptr = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            stmts.append(f"{ptr} |= 0x{imm:02X};")
            sf_cond = None
        elif m == "ANDCM" and imm is not None:
            ptr = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            stmts.append(f"{ptr} &= 0x{imm:02X};")
            sf_cond = None
        elif m == "ANEC" and imm is not None:
            lit = f"0x{imm:02X}" if imm >= 10 else str(imm)
            sf_cond = f"({reg_a} != {lit})"
        elif m == "AGEC" and imm is not None:
            lit = f"0x{imm:02X}" if imm >= 10 else str(imm)
            sf_cond = f"({reg_a} >= {lit})"
        elif m == "XGEC" and imm is not None:
            lit = f"0x{imm:02X}" if imm >= 10 else str(imm)
            sf_cond = f"({reg_x} >= {lit})"
        elif m == "TSTCA" and imm is not None:
            sf_cond = f"(({reg_a} & 0x{imm:02X}) == 0x{imm:02X})"
        elif m == "TSTCM" and imm is not None:
            ptr = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            sf_cond = f"(({ptr} & 0x{imm:02X}) == 0x{imm:02X})"
        elif m == "AXCA" and imm is not None:
            s8 = imm - 0x100 if (imm & 0x80) else imm
            reg_a = f"((({reg_a}) * {s8}) >> 7)"
            sf_cond = None
        elif m == "AXMA":
            rhs = note_ram(x_const_addr) if x_const_addr is not None else f"*((uint8_t *){reg_x})"
            reg_a = f"((({reg_a}) * (int8_t){rhs}) >> 7)"
            sf_cond = None
        elif m == "AXTM":
            reg_a = f"((({reg_a}) * (int8_t)__get_timer()) >> 7)"
            sf_cond = None
        elif m == "TAMODE":
            stmts.append(f"__set_mode({reg_a});")
            sf_cond = None
        elif m == "TATM":
            stmts.append(f"__set_timer({reg_a});")
            sf_cond = None
        elif m == "TTMA":
            reg_a = "__get_timer()"
            sf_cond = None
        elif m == "TAPSC":
            stmts.append(f"__set_prescale({reg_a});")
            sf_cond = None
        elif m == "TASYN":
            stmts.append(f"__set_synth14(({reg_a} >> 8) & 0x3F, {reg_a} & 0xFF);")
            sf_cond = None
        elif m == "TRNDA":
            reg_a = "__rand()"
            sf_cond = None
        elif m == "LUAA":
            reg_a = f"__rom_read(({reg_a}) >> 8, ({reg_a}) & 0xFF)"
            sf_cond = None
        elif m == "LUAB":
            reg_b = f"__rom_read(({reg_a}) >> 8, ({reg_a}) & 0xFF)"
            sf_cond = None
        elif m == "LUAPS":
            stmts.append(f"__rom_init_stream(({reg_a}) >> 8, ({reg_a}) & 0xFF);")
            sf_cond = None
        elif m == "GET" and imm is not None:
            reg_a = f"__rom_get_bits({imm})"
            sf_cond = "__rom_stream_byte_done()"
        elif m == "CALL" and insn.target_addr is not None:
            cname = func_names.get(insn.target_addr, f"sub_{insn.target_addr:04X}")
            stmts.append(f"{cname}();")
            sf_cond = None
        elif m == "RETN":
            stmts.append("return;")
            return _LiftedBlock(addr=bb.addr, stmts=stmts, ends_with_return=True)
        elif m == "RETI":
            stmts.append("return; /* RETI */")
            return _LiftedBlock(addr=bb.addr, stmts=stmts, ends_with_return=True)
        elif m == "SETOFF":
            stmts.append("__setoff();")
            return _LiftedBlock(addr=bb.addr, stmts=stmts, ends_with_halt=True)
        elif m == "BRA":
            stmts.append(f"/* indirect jump to {reg_a} */")
            return _LiftedBlock(addr=bb.addr, stmts=stmts, ends_with_return=True)

        i += 1

    if bb.branch_target is not None:
        if bb.branch_uncond:
            return _LiftedBlock(addr=bb.addr, stmts=stmts, uncond_target=bb.branch_target)
        return _LiftedBlock(
            addr=bb.addr,
            stmts=stmts,
            cond_expr=sf_cond or "SF",
            true_target=bb.branch_target,
            false_target=bb.fallthrough,
        )
    if bb.fallthrough is not None:
        return _LiftedBlock(addr=bb.addr, stmts=stmts, uncond_target=bb.fallthrough)
    return _LiftedBlock(addr=bb.addr, stmts=stmts)


def _negate_cond(cond: str) -> str:
    inner = _strip_outer_parens(cond)
    for op, neg in ((" != ", " == "), (" == ", " != "), (" >= ", " < "), (" < ", " >= ")):
        if op in inner and "(" not in inner:
            lhs, rhs = inner.split(op, 1)
            return f"{lhs}{neg}{rhs}"
    return f"!({inner})"


def _is_simple_ramclr_loop(blocks: dict[int, BasicBlock]) -> bool:
    """Detect compiler startup RAM-clear loop (`CLA; TCX #10; TAMIX; XGEC #80; BR ...`)."""
    all_mnems = [i.mnemonic for bb in blocks.values() for i in bb.insns]
    return "CLA" in all_mnems and "TCX" in all_mnems and "TAMIX" in all_mnems and "XGEC" in all_mnems


def _emit_structured_blocks(
    entry: int,
    lifted: dict[int, _LiftedBlock],
) -> list[str]:
    """Structure lifted basic blocks into while-loops, if-statements, and fallback gotos."""
    # Identify empty forwarding trampolines and bypass them
    trampolines: set[int] = set()
    for addr, lb in lifted.items():
        if addr != entry and not lb.stmts and lb.uncond_target is not None and lb.uncond_target != addr:
            trampolines.add(addr)

    def resolve(target: int | None) -> int | None:
        seen_t: set[int] = set()
        cur = target
        while cur is not None and cur in trampolines and cur not in seen_t:
            seen_t.add(cur)
            cur = lifted[cur].uncond_target
        return cur

    for lb in lifted.values():
        lb.uncond_target = resolve(lb.uncond_target)
        lb.true_target = resolve(lb.true_target)
        lb.false_target = resolve(lb.false_target)

    active_nodes = [a for a in sorted(lifted) if a not in trampolines]

    # Identify natural back-edges (src_addr >= dst_addr) to form while loops
    loop_headers: dict[int, set[int]] = {}
    for addr in active_nodes:
        lb = lifted[addr]
        for succ in (lb.uncond_target, lb.true_target, lb.false_target):
            if succ is not None and succ in lifted and succ <= addr:
                loop_headers.setdefault(succ, set()).add(addr)

    emitted: set[int] = set()
    lines: list[str] = []

    def reach_inside_loop(start: int, header: int, exit_node: int | None, limit_max: int) -> set[int]:
        nodes: set[int] = set()
        stack = [start]
        while stack:
            n = stack.pop()
            if n in nodes or n not in lifted or n in trampolines or n == header or n == exit_node or n > limit_max:
                continue
            nodes.add(n)
            lb = lifted[n]
            for s in (lb.uncond_target, lb.true_target, lb.false_target):
                if s is not None:
                    stack.append(s)
        return nodes

    needed_labels: set[int] = set()

    def emit_range(nodes_sorted: list[int], indent: str, loop_header: int | None = None, loop_exit: int | None = None) -> None:
        for idx, addr in enumerate(nodes_sorted):
            if addr in emitted:
                continue
            lb = lifted[addr]

            # Case 1: While-loop headed at `addr`
            if addr in loop_headers and addr != loop_header and lb.cond_expr is not None:
                back_max = max(loop_headers[addr])
                t_in = lb.true_target is not None and lb.true_target <= back_max and lb.true_target != lb.false_target
                f_in = lb.false_target is not None and lb.false_target <= back_max and lb.false_target != lb.true_target
                if t_in and not f_in:
                    cond = _strip_outer_parens(lb.cond_expr)
                    body_start = lb.true_target
                    exit_target = lb.false_target
                elif f_in and not t_in:
                    cond = _negate_cond(lb.cond_expr)
                    body_start = lb.false_target
                    exit_target = lb.true_target
                else:
                    cond = None
                    body_start = None
                    exit_target = None

                if cond is not None and body_start is not None:
                    body_nodes = sorted(reach_inside_loop(body_start, addr, exit_target, back_max))
                    if body_nodes:
                        emitted.add(addr)
                        for s in lb.stmts:
                            lines.append(f"{indent}{s}")
                        lines.append(f"{indent}while ({cond}) {{")
                        emit_range(body_nodes, indent + "    ", loop_header=addr, loop_exit=exit_target)
                        lines.append(f"{indent}}}")
                        next_after = next((n for n in nodes_sorted[idx + 1:] if n not in emitted), None)
                        if exit_target is not None and exit_target != next_after:
                            needed_labels.add(exit_target)
                            lines.append(f"{indent}goto L_{exit_target:04X};")
                        continue

            emitted.add(addr)
            if addr in needed_labels:
                lines.append(f"L_{addr:04X}:;")

            for s in lb.stmts:
                lines.append(f"{indent}{s}")

            next_in_seq = next((n for n in nodes_sorted[idx + 1:] if n not in emitted), None)

            if lb.cond_expr is not None:
                t_tgt = lb.true_target
                f_tgt = lb.false_target
                cond_clean = _strip_outer_parens(lb.cond_expr)
                if f_tgt == next_in_seq and t_tgt is not None:
                    lines.append(f"{indent}if ({cond_clean}) {{")
                    if t_tgt == loop_exit and loop_exit is not None:
                        lines.append(f"{indent}    break;")
                    elif t_tgt == loop_header and loop_header is not None:
                        lines.append(f"{indent}    continue;")
                    else:
                        needed_labels.add(t_tgt)
                        lines.append(f"{indent}    goto L_{t_tgt:04X};")
                    lines.append(f"{indent}}}")
                elif t_tgt == next_in_seq and f_tgt is not None:
                    lines.append(f"{indent}if ({_negate_cond(cond_clean)}) {{")
                    if f_tgt == loop_exit and loop_exit is not None:
                        lines.append(f"{indent}    break;")
                    elif f_tgt == loop_header and loop_header is not None:
                        lines.append(f"{indent}    continue;")
                    else:
                        needed_labels.add(f_tgt)
                        lines.append(f"{indent}    goto L_{f_tgt:04X};")
                    lines.append(f"{indent}}}")
                else:
                    if t_tgt is not None:
                        lines.append(f"{indent}if ({cond_clean}) {{")
                        if t_tgt == loop_exit and loop_exit is not None:
                            lines.append(f"{indent}    break;")
                        elif t_tgt == loop_header and loop_header is not None:
                            lines.append(f"{indent}    continue;")
                        else:
                            needed_labels.add(t_tgt)
                            lines.append(f"{indent}    goto L_{t_tgt:04X};")
                        lines.append(f"{indent}}}")
                    if f_tgt is not None and f_tgt != next_in_seq:
                        if f_tgt == loop_exit and loop_exit is not None:
                            lines.append(f"{indent}break;")
                        elif f_tgt == loop_header and loop_header is not None:
                            lines.append(f"{indent}continue;")
                        else:
                            needed_labels.add(f_tgt)
                            lines.append(f"{indent}goto L_{f_tgt:04X};")
            elif lb.uncond_target is not None:
                tgt = lb.uncond_target
                if tgt == loop_header and loop_header is not None and next_in_seq is None:
                    pass
                elif tgt == loop_exit and loop_exit is not None:
                    lines.append(f"{indent}break;")
                elif tgt == loop_header and loop_header is not None:
                    lines.append(f"{indent}continue;")
                elif tgt != next_in_seq:
                    needed_labels.add(tgt)
                    lines.append(f"{indent}goto L_{tgt:04X};")

    emit_range(active_nodes, "    ")
    if needed_labels:
        saved_labels = set(needed_labels)
        emitted.clear()
        lines.clear()
        needed_labels = saved_labels
        emit_range(active_nodes, "    ")

    return lines


def decompile_rom(
    rom: bytes | bytearray,
    target: TargetSpec | str | None = None,
) -> DecompileResult:
    """Disassemble and decompile a raw TSP50C0x/1x ROM dump into readable C + ASM10."""
    dis = disassemble_rom(rom, target=target)
    spec = dis.target
    data_by_addr = {dr.addr: dr for dr in dis.data_regions}

    isr_stubs: set[int] = set()
    active_isrs: dict[int, int] = {}
    for vec, tgt in sorted(dis.isr_vectors.items()):
        if tgt in dis.instructions and dis.instructions[tgt].mnemonic == "CLA":
            nxt = tgt + 1
            if nxt in dis.instructions and dis.instructions[nxt].mnemonic == "RETI":
                isr_stubs.add(tgt)
                continue
        active_isrs[tgt] = vec

    func_names: dict[int, str] = {}
    start_blocks = _build_function_cfg(0x0000, dis, dis.call_targets | set(active_isrs) | isr_stubs)

    start_calls: list[int] = []
    has_setoff = False
    for bb in start_blocks.values():
        for insn in bb.insns:
            if insn.is_call and insn.target_addr is not None:
                start_calls.append(insn.target_addr)
            if insn.is_halt:
                has_setoff = True
    if has_setoff and len(start_calls) == 1:
        func_names[start_calls[0]] = "main"

    for ct in sorted(dis.call_targets):
        if ct not in func_names:
            func_names[ct] = f"sub_{ct:04X}"
    for h_addr, vec in sorted(active_isrs.items()):
        if h_addr not in func_names:
            func_names[h_addr] = f"isr_{vec:02X}"

    stop_addrs = set(func_names.keys()) | isr_stubs
    used_ram: set[int] = set()
    functions: list[DecompiledFunction] = []

    ordered_entries = sorted(func_names.keys(), key=lambda a: (0 if func_names[a] == "main" else 1, a))
    for entry in ordered_entries:
        name = func_names[entry]
        is_isr = entry in active_isrs
        vec_addr = active_isrs.get(entry)
        blocks = _build_function_cfg(entry, dis, stop_addrs)
        lifted = {
            b_addr: _lift_block(bb, dis, data_by_addr, used_ram, func_names)
            for b_addr, bb in blocks.items()
        }
        body_lines = _emit_structured_blocks(entry, lifted)
        functions.append(
            DecompiledFunction(
                name=name,
                entry_addr=entry,
                is_isr=is_isr,
                vector_addr=vec_addr,
                blocks=blocks,
                c_lines=body_lines,
            )
        )

    trivial_startup = (
        has_setoff
        and len(start_calls) == 1
        and _is_simple_ramclr_loop(start_blocks)
    )
    if not trivial_startup:
        start_lifted = {
            b_addr: _lift_block(bb, dis, data_by_addr, used_ram, func_names)
            for b_addr, bb in start_blocks.items()
        }
        start_lines = _emit_structured_blocks(0x0000, start_lifted)
        functions.insert(
            0,
            DecompiledFunction(
                name="_start",
                entry_addr=0x0000,
                blocks=start_blocks,
                c_lines=start_lines,
            ),
        )

    c_out: list[str] = [
        f"/* Decompiled by tsp50cc from {spec.name} ROM dump ({len(rom)} bytes) */",
        "#include <tsp50c.h>",
        "",
    ]

    if dis.data_regions:
        c_out.append("/* Recovered ROM constant data */")
        for dr in dis.data_regions:
            cname = dr.name.lower()
            if dr.ascii_text is not None:
                c_out.append(f"const uint8_t {cname}[{len(dr.data)}] = {_format_c_string(dr.ascii_text)};")
            else:
                elems = ", ".join(f"0x{b:02X}" for b in dr.data)
                c_out.append(f"const uint8_t {cname}[{len(dr.data)}] = {{{elems}}};")
        c_out.append("")

    if used_ram:
        c_out.append("/* Discovered GP RAM locations */")
        for addr in sorted(used_ram):
            c_out.append(f"__at(0x{addr:02X}) uint8_t ram_{addr:02X};")
        c_out.append("")

    for fn in functions:
        if fn.is_isr and fn.vector_addr is not None:
            sig = f"__interrupt(0x{fn.vector_addr:02X}) void {fn.name}(void) {{"
        else:
            sig = f"void {fn.name}(void) {{  /* @ 0x{fn.entry_addr:04X} */"
        c_out.append(sig)
        c_out.extend(fn.c_lines)
        c_out.append("}")
        c_out.append("")

    c_code = "\n".join(c_out).rstrip() + "\n"
    return DecompileResult(
        target=spec,
        c_code=c_code,
        asm=dis.asm,
        disassembly=dis,
        functions=functions,
        data_regions=dis.data_regions,
    )
