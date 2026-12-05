"""Cycle-accurate hardware simulator for the Texas Instruments TSP50C0x/1x family."""

from __future__ import annotations

from dataclasses import dataclass, field

from .targets import TargetSpec


class SimulatorError(Exception):
    pass


def _s14(v: int) -> int:
    v &= 0x3FFF
    return v - 0x4000 if (v & 0x2000) else v


def _s8(v: int) -> int:
    v &= 0xFF
    return v - 0x100 if (v & 0x80) else v


@dataclass
class SimState:
    a: int = 0
    b: int = 0
    x: int = 0
    pc: int = 0
    sf: bool = False
    if_mode: bool = False  # True = INTGR, False = EXTSG
    mode: int = 0
    timer: int = 0
    prescale: int = 0
    sar: int = 0
    ps: int = 0
    ps_bits_left: int = 0
    pitch_reg: int = 0
    dac_reg: int = 0
    excitation_reg: int = 0
    rand_lfsr: int = 0
    halted: bool = False
    cycles: int = 0
    instructions: int = 0
    pa_ddr: int = 0
    pa_dor: int = 0
    pa_per: int = 0
    pb_ddr: int = 0
    pb_dor: int = 0
    pb_per: int = 0


class Simulator:
    """Simulates TSP50C0x/1x CPU, RAM, I/O ports, timer, LFSR, GET stream, and interrupts."""

    def __init__(self, rom: bytes | bytearray, target: TargetSpec):
        self.rom = bytes(rom)
        self.target = target
        self.ram = [0] * 256
        self.stack: list[int] = []

        self.state = SimState()
        # TSP50C19 initializes PB2 & PB3 to output 0
        if target.banked_rom:
            self.state.pb_ddr = 0x0C
            self.state.pb_dor = 0x00

        self.port_a_in = 0xFF
        self.port_b_in = 0xFF

        self._prescale_cnt = 0
        self._in_level1 = False
        self._in_level2 = False
        self._lvl1_save: tuple[int, int, int, bool, bool] = (0, 0, 0, False, False)
        self._lvl2_save: tuple[bool, bool] = (False, False)

        # Pending interrupt flags
        self._pending_int1_vec: int | None = None
        self._pending_int2_vec: int | None = None

        # Interrupt nesting stack for distinguishing active ISR level on RETI
        self._isr_level_stack: list[int] = []

        # Observed DAC/synth outputs for testing
        self.dac_log: list[int] = []
        self.synth_log: list[int] = []

    def reset(self) -> None:
        pb_ddr = 0x0C if self.target.banked_rom else 0
        self.state = SimState(pb_ddr=pb_ddr)
        self.ram = [0] * 256
        self.stack.clear()
        self._prescale_cnt = 0
        self._in_level1 = False
        self._in_level2 = False
        self._pending_int1_vec = None
        self._pending_int2_vec = None
        self._isr_level_stack.clear()

    def set_port_a_in(self, val: int) -> None:
        self.port_a_in = val & 0xFF

    def set_port_b_in(self, val: int) -> None:
        new_val = val & 0xFF
        old_pb1 = (self.port_b_in >> 1) & 1
        new_pb1 = (new_val >> 1) & 1
        self.port_b_in = new_val
        if old_pb1 == 1 and new_pb1 == 0 and (self.state.pb_ddr & 0x02) == 0:
            self._pending_int1_vec = 0x1A

    def trigger_int1(self, vec: int = 0x1A) -> None:
        self._pending_int1_vec = vec

    def trigger_int2(self, vec: int = 0x12) -> None:
        self._pending_int2_vec = vec

    @property
    def pa_pins(self) -> int:
        return ((self.state.pa_dor & self.state.pa_ddr) | (self.port_a_in & ~self.state.pa_ddr)) & 0xFF

    @property
    def pb_pins(self) -> int:
        return ((self.state.pb_dor & self.state.pb_ddr) | (self.port_b_in & ~self.state.pb_ddr)) & 0xFF

    def read_rom(self, addr: int) -> int:
        addr &= 0x3FFF
        if self.target.banked_rom:
            if (addr & 0x2000) == 0:
                phys = addr & 0x1FFF
            else:
                b2 = (self.state.pb_dor >> 2) & 1
                b3 = (self.state.pb_dor >> 3) & 1
                bank = (b3 << 1) | b2
                if bank == 3:
                    return 0xFF
                phys = (bank + 1) * 0x2000 + (addr & 0x1FFF)
        else:
            phys = addr
        if phys < len(self.rom):
            return self.rom[phys]
        return 0xFF

    def read_ram(self, addr: int) -> tuple[int, int]:
        """Returns (bit_width, raw_value)."""
        addr &= 0xFF
        io = self.target.io_base
        if io <= addr <= io + 7:
            off = addr - io
            if off == 0:
                return 8, self.pa_pins
            if off == 1:
                return 8, self.state.pa_per
            if off == 2:
                return 8, self.state.pa_ddr
            if off == 3:
                return 8, self.state.pa_dor
            if off == 4:
                return 8, self.pb_pins
            if off == 5:
                return 8, self.state.pb_per
            if off == 6:
                return 8, self.state.pb_ddr
            if off == 7:
                return 8, self.state.pb_dor
        if 0x00 <= addr <= 0x0F:
            return 12, self.ram[addr] & 0xFFF
        return 8, self.ram[addr] & 0xFF

    def write_ram(self, addr: int, val: int, allow_12: bool = False) -> None:
        addr &= 0xFF
        io = self.target.io_base
        if io <= addr <= io + 7:
            off = addr - io
            v8 = val & 0xFF
            if off == 1:
                self.state.pa_per = v8
            elif off == 2:
                self.state.pa_ddr = v8
            elif off == 3:
                self.state.pa_dor = v8
            elif off == 5:
                self.state.pb_per = v8
            elif off == 6:
                self.state.pb_ddr = v8
            elif off == 7:
                self.state.pb_dor = v8
            return
        if 0x00 <= addr <= 0x0F:
            self.ram[addr] = val & (0xFFF if allow_12 else 0xFFF)
        else:
            self.ram[addr] = val & 0xFF

    def _extend(self, val: int, width: int) -> int:
        mask = (1 << width) - 1
        v = val & mask
        if self.state.if_mode:
            return v
        sign_bit = 1 << (width - 1)
        if v & sign_bit:
            return v | (0x3FFF & ~mask)
        return v

    def _push_stack(self, addr: int) -> None:
        if len(self.stack) >= 3:
            self.stack.pop(0)
        self.stack.append(addr & 0x3FFF)

    def _pop_stack(self) -> int | None:
        if not self.stack:
            return None
        return self.stack.pop()

    def _advance_cycle_hardware(self, cyc: int) -> None:
        for _ in range(cyc):
            self.state.cycles += 1
            # Advance LFSR: shift left 1, bit 0 = XNOR(bit 13, bit 14)
            lfsr = self.state.rand_lfsr
            b13 = (lfsr >> 13) & 1
            b14 = (lfsr >> 14) & 1
            xnor_bit = 1 if (b13 == b14) else 0
            self.state.rand_lfsr = ((lfsr << 1) | xnor_bit) & 0x7FFF

            # Advance prescaler and timer
            if self._prescale_cnt <= 0:
                self._prescale_cnt = self.state.prescale
                old_tm = self.state.timer
                self.state.timer = (old_tm - 1) & 0xFF
                if old_tm == 0:
                    # Timer underflow -> Level 2 interrupt vector per (PCM, LPC) mode bits
                    # Table 2-6: 00->0x12, 01->0x10, 10->0x16, 11->0x14
                    pcm = (self.state.mode >> 2) & 1
                    lpc = (self.state.mode >> 1) & 1
                    vec_map = {(0, 0): 0x12, (0, 1): 0x10, (1, 0): 0x16, (1, 1): 0x14}
                    self._pending_int2_vec = vec_map[(pcm, lpc)]
            else:
                self._prescale_cnt -= 1

    def _service_interrupts(self) -> bool:
        ena1 = bool(self.state.mode & 0x01)
        ena2 = bool(self.state.mode & 0x08)

        if ena1 and not self._in_level1 and self._pending_int1_vec is not None:
            vec = self._pending_int1_vec
            self._pending_int1_vec = None
            self._in_level1 = True
            self._isr_level_stack.append(1)
            self._lvl1_save = (
                self.state.a,
                self.state.b,
                self.state.x,
                self.state.sf,
                self.state.if_mode,
            )
            self._push_stack(self.state.pc)
            self.state.pc = vec
            return True

        if ena2 and not self._in_level1 and not self._in_level2 and self._pending_int2_vec is not None:
            vec = self._pending_int2_vec
            self._pending_int2_vec = None
            self._in_level2 = True
            self._isr_level_stack.append(2)
            self._lvl2_save = (self.state.sf, self.state.if_mode)
            self._push_stack(self.state.pc)
            self.state.pc = vec
            return True

        return False

    def _fetch(self) -> int:
        b = self.read_rom(self.state.pc)
        self.state.pc = (self.state.pc + 1) & 0x3FFF
        return b

    def step(self) -> bool:
        """Execute one instruction (or take a pending interrupt). Returns False if halted."""
        if self.state.halted:
            return False

        if self._service_interrupts():
            self._advance_cycle_hardware(1)
            return True

        start_pc = self.state.pc
        op = self._fetch()
        st = self.state
        cyc = 1

        if (op & 0xF0) == 0x00:
            # CALL addr12
            lo = self._fetch()
            cyc = 2
            addr12 = ((op & 0x0F) << 8) | lo
            if st.sf:
                self._push_stack(st.pc)
                st.pc = addr12
            st.sf = True

        elif op == 0x10:  # TXA
            st.a = self._extend(st.x, 8)
            st.sf = True
        elif op == 0x11:  # TMA
            w, val = self.read_ram(st.x)
            st.a = self._extend(val, w)
            st.sf = True
        elif op == 0x12:  # XBA
            st.a, st.b = st.b, st.a
            st.sf = True
        elif op == 0x13:  # TAMIX
            self.write_ram(st.x, st.a, allow_12=True)
            st.x = (st.x + 1) & 0xFF
            st.sf = True
        elif op == 0x14:  # TMAIX
            w, val = self.read_ram(st.x)
            st.a = self._extend(val, w)
            st.x = (st.x + 1) & 0xFF
            st.sf = True
        elif op == 0x15:  # SARA
            st.a = (st.a >> 1) | (st.a & 0x2000)
            st.sf = True
        elif op == 0x16:  # TAM
            self.write_ram(st.x, st.a, allow_12=True)
            st.sf = True
        elif op == 0x17:  # TTMA
            st.a = self._extend(st.timer, 8)
            st.sf = True
        elif op == 0x18:  # TAX
            st.x = st.a & 0xFF
            st.sf = True
        elif op == 0x19:  # TAPSC
            st.prescale = st.a & 0xFF
            self._prescale_cnt = st.prescale
            st.sf = True
        elif op == 0x1A:  # TAB
            st.b = st.a
            st.sf = True
        elif op == 0x1B:  # SALA4
            st.a = (st.a << 4) & 0x3FFF
            st.sf = True
        elif op == 0x1C:  # TASYN
            pcm = (st.mode >> 2) & 1
            lpc = (st.mode >> 1) & 1
            if pcm == 1 and lpc == 0:
                st.dac_reg = st.a & 0xFFF
                self.dac_log.append(st.dac_reg)
            elif pcm == 1 and lpc == 1:
                st.excitation_reg = st.a & 0x3FFF
                self.synth_log.append(st.excitation_reg)
            else:
                st.pitch_reg = st.a & 0x3FFF
                self.synth_log.append(st.pitch_reg)
            st.sf = True
        elif op == 0x1D:  # TAMODE
            st.mode = st.a & 0xFF
            st.sf = True
        elif op == 0x1E:  # TATM
            st.timer = st.a & 0xFF
            st.sf = True
        elif op == 0x1F:  # BRA
            st.pc = st.a & 0x3FFF
            st.sf = True

        elif op == 0x20:  # CLX
            st.x = 0
            st.sf = True
        elif op == 0x21:  # IXC
            st.sf = st.x == 0xFF
            st.x = (st.x + 1) & 0xFF
        elif op == 0x22:  # DECXN
            st.sf = st.x == 0x00
            st.x = (st.x - 1) & 0xFF
        elif op == 0x23:  # XBX
            old_b = st.b
            st.b = self._extend(st.x, 8)
            st.x = old_b & 0xFF
            st.sf = True
        elif op == 0x24:  # CLB
            st.b = 0
            st.sf = True
        elif op == 0x25:  # IBC
            st.sf = (st.b & 0xFF) == 0xFF
            st.b = (st.b + 1) & 0x3FFF
        elif op == 0x26:  # INCMC
            w, val = self.read_ram(st.x)
            st.sf = (val & 0xFF) == 0xFF
            self.write_ram(st.x, (val + 1) & ((1 << w) - 1), allow_12=True)
        elif op == 0x27:  # DECMN
            w, val = self.read_ram(st.x)
            st.sf = (val & 0xFF) == 0x00
            self.write_ram(st.x, (val - 1) & ((1 << w) - 1), allow_12=True)
        elif op == 0x28:  # AMAAC
            w, val = self.read_ram(st.x)
            ext = self._extend(val, w)
            st.sf = ((st.a & 0xFF) + (ext & 0xFF)) >= 0x100
            st.a = (st.a + ext) & 0x3FFF
        elif op == 0x29:  # SMAAN
            w, val = self.read_ram(st.x)
            ext = self._extend(val, w)
            st.sf = (st.a & 0xFF) < (ext & 0xFF)
            st.a = (st.a - ext) & 0x3FFF
        elif op == 0x2A:  # TBM
            self.write_ram(st.x, st.b, allow_12=True)
            st.sf = True
        elif op == 0x2B:  # TRNDA
            st.a = st.rand_lfsr & 0xFF
            st.sf = True
        elif op == 0x2C:  # ABAAC
            st.sf = ((st.a & 0xFF) + (st.b & 0xFF)) >= 0x100
            st.a = (st.a + st.b) & 0x3FFF
        elif op == 0x2D:  # SBAAN
            st.sf = (st.a & 0xFF) < (st.b & 0xFF)
            st.a = (st.a - st.b) & 0x3FFF
        elif op == 0x2E:  # SALA
            st.sf = bool((st.a >> 7) & 1)
            st.a = (st.a << 1) & 0x3FFF
        elif op == 0x2F:  # CLA
            st.a = 0
            st.sf = True

        elif 0x30 <= op <= 0x37:  # GET N
            cyc = 2
            n = (op & 0x07) + 1
            for _ in range(n):
                if st.ps_bits_left == 0:
                    if st.mode & 0x20:  # RAMROM
                        _, v = self.read_ram(st.x)
                        st.ps = v & 0xFF
                    else:
                        st.ps = self.read_rom(st.sar)
                        st.sar = (st.sar + 1) & 0x3FFF
                    st.ps_bits_left = 8
                bit = st.ps & 1
                st.ps >>= 1
                st.ps_bits_left -= 1
                st.a = ((st.a << 1) | bit) & 0x3FFF
            st.sf = st.ps_bits_left == 0

        elif op == 0x38:  # AXTM
            st.a = ((_s14(st.a) * _s8(st.timer)) >> 7) & 0x3FFF
            st.sf = True
        elif op == 0x39:  # AXMA
            _, val = self.read_ram(st.x)
            st.a = ((_s14(st.a) * _s8(val)) >> 7) & 0x3FFF
            st.sf = True
        elif op == 0x3A:  # IAC
            st.sf = (st.a & 0xFF) == 0xFF
            st.a = (st.a + 1) & 0x3FFF
        elif op == 0x3B:  # INTGR
            st.if_mode = True
            st.sf = True
        elif op == 0x3C:  # EXTSG
            st.if_mode = False
            st.sf = True
        elif op == 0x3D:  # RETN
            ret = self._pop_stack()
            if ret is not None:
                st.pc = ret
            st.sf = True
        elif op == 0x3E:  # RETI
            if self._isr_level_stack:
                lvl = self._isr_level_stack.pop()
                ret = self._pop_stack()
                if ret is not None:
                    st.pc = ret
                if lvl == 1:
                    a, b, x, sf, ifm = self._lvl1_save
                    st.a, st.b, st.x, st.sf, st.if_mode = a, b, x, sf, ifm
                    self._in_level1 = False
                else:
                    sf, ifm = self._lvl2_save
                    st.sf, st.if_mode = sf, ifm
                    self._in_level2 = False
            else:
                # RETI without active interrupt clears pending flags (if disabled) and acts as NOP
                if not (st.mode & 0x01):
                    self._pending_int1_vec = None
                if not (st.mode & 0x08):
                    self._pending_int2_vec = None
        elif op == 0x3F:  # SETOFF
            st.halted = True

        elif 0x40 <= op <= 0x5F:  # BR addr13
            lo = self._fetch()
            cyc = 2
            addr13 = ((op & 0x1F) << 8) | lo
            if st.sf:
                st.pc = addr13
            st.sf = True

        elif op == 0x60:  # ANEC c8
            c8 = self._fetch()
            cyc = 2
            st.sf = (st.a & 0xFF) != c8
        elif op == 0x61:  # XGEC c8
            c8 = self._fetch()
            cyc = 2
            st.sf = (st.x & 0xFF) >= c8
        elif op == 0x62:  # TCX c8
            c8 = self._fetch()
            cyc = 2
            st.x = c8
            st.sf = True
        elif op == 0x63:  # AGEC c8
            c8 = self._fetch()
            cyc = 2
            st.sf = (st.a & 0xFF) >= c8
        elif op == 0x64:  # ORCM c8
            c8 = self._fetch()
            cyc = 2
            w, val = self.read_ram(st.x)
            self.write_ram(st.x, val | c8, allow_12=(w == 12))
            st.sf = True
        elif op == 0x65:  # ANDCM c8
            c8 = self._fetch()
            cyc = 2
            w, val = self.read_ram(st.x)
            lo = (val & c8) & 0xFF
            if w == 12:
                hi = (val & 0xF00)
                if lo != 0:
                    hi = (hi + 0x100) & 0xF00
                self.write_ram(st.x, hi | lo, allow_12=True)
            else:
                self.write_ram(st.x, lo)
            st.sf = True
        elif op == 0x66:  # TSTCM c8
            c8 = self._fetch()
            cyc = 2
            _, val = self.read_ram(st.x)
            st.sf = (val & c8) == c8
        elif op == 0x67:  # TSTCA c8
            c8 = self._fetch()
            cyc = 2
            st.sf = ((st.a & 0xFF) & c8) == c8
        elif op == 0x68:  # AXCA c8
            c8 = self._fetch()
            cyc = 2
            st.a = ((_s14(st.a) * _s8(c8)) >> 7) & 0x3FFF
            st.sf = True
        elif op == 0x69:  # TMAD c8
            c8 = self._fetch()
            cyc = 2
            w, val = self.read_ram(c8)
            st.a = self._extend(val, w)
            st.sf = True
        elif op == 0x6A:  # TAMD c8
            c8 = self._fetch()
            cyc = 2
            self.write_ram(c8, st.a, allow_12=True)
            st.sf = True
        elif op == 0x6B:  # LUAA
            cyc = 2
            val = self.read_rom(st.a)
            st.a = self._extend(val, 8)
            st.sf = True
        elif op == 0x6C:  # LUAPS
            cyc = 2
            st.sar = st.a & 0x3FFF
            st.ps = self.read_rom(st.sar)
            st.sar = (st.sar + 1) & 0x3FFF
            st.ps_bits_left = 8
            st.sf = True
        elif op == 0x6D:  # LUAB
            cyc = 2
            val = self.read_rom(st.a)
            st.b = self._extend(val, 8)
            st.sf = True
        elif op == 0x6E:  # TCA c8
            c8 = self._fetch()
            cyc = 2
            st.a = self._extend(c8, 8)
            st.sf = True
        elif op == 0x6F:  # TMXD c8
            c8 = self._fetch()
            cyc = 2
            _, val = self.read_ram(c8)
            st.x = val & 0xFF
            st.sf = True

        elif 0x70 <= op <= 0x7F:  # ACAAC const12
            lo = self._fetch()
            cyc = 2
            c12 = ((op & 0x0F) << 8) | lo
            ext = self._extend(c12, 12)
            st.sf = ((st.a & 0xFF) + (ext & 0xFF)) >= 0x100
            st.a = (st.a + ext) & 0x3FFF

        elif 0x80 <= op <= 0xFF:  # SBR addr7
            addr7 = op & 0x7F
            if st.sf:
                st.pc = (st.pc & ~0x7F) | addr7
            else:
                # Hardware 7-bit page counter wrap if SBR executed at xx7F or xxFF
                st.pc = (start_pc & ~0x7F) | ((start_pc + 1) & 0x7F)
            st.sf = True

        else:
            raise SimulatorError(f"Illegal opcode 0x{op:02X} at PC=0x{start_pc:04X}")

        st.instructions += 1
        self._advance_cycle_hardware(cyc)
        return not st.halted

    def run(self, max_cycles: int = 100_000) -> SimState:
        while not self.state.halted and self.state.cycles < max_cycles:
            self.step()
        return self.state
