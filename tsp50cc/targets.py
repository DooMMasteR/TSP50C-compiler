"""Target device specifications for the Texas Instruments TSP50C0x/1x family."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TargetSpec:
    name: str
    rom_size: int
    ram_start: int
    ram_end: int  # inclusive
    io_base: int
    reserved_rom_ranges: tuple[tuple[int, int], ...]  # inclusive (start, end)
    has_lcd: bool = False
    lcd_ram_start: int | None = None
    lcd_ram_end: int | None = None
    lcd_contrast_addr: int | None = None
    banked_rom: bool = False
    port_b_width: int = 2
    macro_name: str = ""

    @property
    def gp_ram_size(self) -> int:
        return self.ram_end - self.ram_start + 1

    @property
    def pa_dir(self) -> int:
        return self.io_base + 0

    @property
    def pa_per(self) -> int:
        return self.io_base + 1

    @property
    def pa_ddr(self) -> int:
        return self.io_base + 2

    @property
    def pa_dor(self) -> int:
        return self.io_base + 3

    @property
    def pb_dir(self) -> int:
        return self.io_base + 4

    @property
    def pb_per(self) -> int:
        return self.io_base + 5

    @property
    def pb_ddr(self) -> int:
        return self.io_base + 6

    @property
    def pb_dor(self) -> int:
        return self.io_base + 7

    def is_reserved_rom(self, addr: int) -> bool:
        for start, end in self.reserved_rom_ranges:
            if start <= addr <= end:
                return True
        return False

    def is_valid_ram(self, addr: int) -> bool:
        if 0x00 <= addr <= 0x0F:
            return True  # 16x12-bit synthesis RAM
        if self.ram_start <= addr <= self.ram_end:
            return True
        if self.has_lcd and self.lcd_ram_start is not None and self.lcd_ram_end is not None:
            if self.lcd_ram_start <= addr <= self.lcd_ram_end:
                return True
            if addr == self.lcd_contrast_addr:
                return True
        if self.io_base <= addr <= self.io_base + 7:
            return True
        return False


TARGETS: dict[str, TargetSpec] = {
    "tsp50c04": TargetSpec(
        name="tsp50c04",
        rom_size=4096,
        ram_start=0x10,
        ram_end=0x3F,
        io_base=0x80,
        reserved_rom_ranges=((0x0FE0, 0x0FFF),),
        macro_name="__TSP50C04__",
    ),
    "tsp50c06": TargetSpec(
        name="tsp50c06",
        rom_size=6144,
        ram_start=0x10,
        ram_end=0x3F,
        io_base=0x80,
        reserved_rom_ranges=((0x17E0, 0x17FF),),
        macro_name="__TSP50C06__",
    ),
    "tsp50c10": TargetSpec(
        name="tsp50c10",
        rom_size=8192,
        ram_start=0x10,
        ram_end=0x7F,
        io_base=0x80,
        reserved_rom_ranges=((0x1FE0, 0x1FFF),),
        macro_name="__TSP50C10__",
    ),
    "tsp50c11": TargetSpec(
        name="tsp50c11",
        rom_size=16384,
        ram_start=0x10,
        ram_end=0x7F,
        io_base=0x80,
        reserved_rom_ranges=((0x3FE0, 0x3FFF),),
        macro_name="__TSP50C11__",
    ),
    "tsp50c12": TargetSpec(
        name="tsp50c12",
        rom_size=16384,
        ram_start=0x10,
        ram_end=0x7F,
        io_base=0xF0,
        reserved_rom_ranges=((0x3FE0, 0x3FFF),),
        has_lcd=True,
        lcd_ram_start=0x80,
        lcd_ram_end=0x97,
        lcd_contrast_addr=0x98,
        macro_name="__TSP50C12__",
    ),
    "tsp50c13": TargetSpec(
        name="tsp50c13",
        rom_size=8192,
        ram_start=0x10,
        ram_end=0x3F,
        io_base=0x80,
        reserved_rom_ranges=((0x1FE0, 0x1FFF),),
        macro_name="__TSP50C13__",
    ),
    "tsp50c14": TargetSpec(
        name="tsp50c14",
        rom_size=16384,
        ram_start=0x10,
        ram_end=0x3F,
        io_base=0x80,
        reserved_rom_ranges=((0x3FE0, 0x3FFF),),
        macro_name="__TSP50C14__",
    ),
    "tsp50c19": TargetSpec(
        name="tsp50c19",
        rom_size=32768,
        ram_start=0x10,
        ram_end=0x3F,
        io_base=0x80,
        reserved_rom_ranges=((0x3FE0, 0x3FFF), (0x5FFD, 0x5FFF), (0x7FFD, 0x7FFF)),
        banked_rom=True,
        port_b_width=4,
        macro_name="__TSP50C19__",
    ),
}

DEFAULT_TARGET = "tsp50c11"


def get_target(name: str) -> TargetSpec:
    key = name.strip().lower()
    if key not in TARGETS:
        valid = ", ".join(sorted(TARGETS))
        raise ValueError(f"Unknown TSP50C target '{name}'. Valid targets: {valid}")
    return TARGETS[key]
