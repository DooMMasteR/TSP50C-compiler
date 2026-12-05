# tsp50cc — C Compiler, ASM10 Assembler & Simulator for TI TSP50C0x/1x

A zero-dependency Python 3 C compiler targeting the Texas Instruments **TSP50C0x/1x** 8-bit speech-synthesizer microcontroller family, emitting **TI ASM10-compatible `.asm` assembly** alongside a built-in two-pass ASM10 assembler and cycle-accurate hardware simulator.

## Supported Targets

| Target (`-t`) | ROM | GP RAM | I/O Base | Special Features |
|---|---|---|---|---|
| `tsp50c04` | 4 KB | `0x10..0x3F` (48 B) | `0x80` | — |
| `tsp50c06` | 6 KB | `0x10..0x3F` (48 B) | `0x80` | — |
| `tsp50c10` | 8 KB | `0x10..0x7F` (112 B) | `0x80` | — |
| `tsp50c11` *(default)* | 16 KB | `0x10..0x7F` (112 B) | `0x80` | — |
| `tsp50c12` | 16 KB | `0x10..0x7F` (112 B) | `0xF0` | 24-byte `LCD_RAM` (`0x80..0x97`) + `LCD_CONTRAST` (`0x98`) |
| `tsp50c13` | 8 KB | `0x10..0x3F` (48 B) | `0x80` | — |
| `tsp50c14` | 16 KB | `0x10..0x3F` (48 B) | `0x80` | — |
| `tsp50c19` | 32 KB | `0x10..0x3F` (48 B) | `0x80` | 4-block banked ROM (`PB2`/`PB3`), 4-bit Port B |

## Quick Start

```bash
# Compile C to TI ASM10 assembly (default target: tsp50c11)
.venv/bin/python -m tsp50cc examples/hello_world.c -o build/hello_world.asm

# Compile, assemble to ROM binary + listing, and run in the simulator
.venv/bin/python -m tsp50cc examples/hello_world.c -o build/hello_world.asm --bin --sim -v

# Run in the simulator with an external TSP60C18/81 ROM attached
.venv/bin/python -m tsp50cc my_prog.c -o build/my_prog.asm --sim --ext-rom voice.bin

# Build the fixed mask-ROM external loader firmware once (uses <extrom_loader.h>)
.venv/bin/python -m tsp50cc examples/extrom_bootloader.c -o build/extrom_bootloader.asm --bin -v

# Compile a C application into a T5EL external ROM bytecode image and run via the loader
.venv/bin/python -m tsp50cc examples/extrom_app.c --extrom-app -o build/extrom_app.bin --sim -v

# Wrap a T5EL image behind a TSP60C18/81 indirect pointer table (slot 2) and run via dynamic fallback
.venv/bin/python -m tsp50cc examples/extrom_app.c --extrom-app --extrom-indirect --extrom-slot 2 -o build/extrom_app_ind.bin --sim -v

# Target TSP50C12 with LCD support (192-segment LCD driver + HAL demo)
.venv/bin/python -m tsp50cc examples/c12_lcd_hal.c -t tsp50c12 -o build/c12_lcd_hal.asm --bin --sim -v

# Hardware audio synthesizer demo (LPC-10 + 12-bit PCM DAC waveforms + LFSR noise)
.venv/bin/python -m tsp50cc examples/synth_demo.c -o build/synth_demo.asm --bin --sim -v

# Disassemble a raw ROM dump (.bin) to TI ASM10
.venv/bin/python -m tsp50cc build/hello_world.bin --disasm -o build/hello_world_dis.asm

# Decompile a raw ROM dump (.bin) to C
.venv/bin/python -m tsp50cc build/hello_world.bin --decompile -o build/hello_world_dec.c

# Convert a WAV/MP3/OGG/FLAC audio clip into an internal ROM C header
.venv/bin/python -m tsp50cc --audio chime.wav --audio-codec dpcm4 --rate 8000 -o build/chime.h

# Pack audio clips into a TSP60C18/81 external ROM binary + companion header
.venv/bin/python -m tsp50cc --audio sfx1.wav sfx2.wav --audio-format extrom --audio-codec dpcm4 -o build/voice.bin --header build/voice.h

# List all supported targets
.venv/bin/python -m tsp50cc --list-targets
```

## Running the Hello World Example in the Simulator

[`examples/hello_world.c`](examples/hello_world.c) stores `"Hello, World!"` in ROM, configures Port A as an 8-bit output port (`PA_DDR = 0xFF`), streams each character onto `PA_DOR`, and counts the transmitted bytes in `chars_sent`:

```bash
.venv/bin/python -m tsp50cc examples/hello_world.c -o build/hello_world.asm --bin --sim -v
```

- `--bin` writes `build/hello_world.bin` (raw 16 KB ROM image) and `build/hello_world.lst` (ASM10 listing) alongside `build/hello_world.asm`.
- `-v` prints ROM and GP RAM usage.
- `--sim` executes the assembled ROM from reset (`0x0000`) until `main()` returns and `SETOFF` halts the CPU (or `--max-cycles N`, default `100000`), printing final machine state:

```text
[tsp50c11] wrote build/hello_world.asm | ROM: 99/16384 bytes | GP RAM: 8/112 bytes
SIM[tsp50c11] halted=True cycles=1328 A=0x0000 (A8=0) B=0x000D X=0x15 PA_DOR=0x21 PB_DOR=0x00
```

Here `halted=True` confirms `main()` completed and hit `SETOFF`, and `PA_DOR=0x21` is ASCII `'!'` (the final byte written to Port A).

### Inspecting Port A Output & RAM via Python

To observe every character written to `PA_DOR` and inspect RAM variables step-by-step, drive [`Simulator`](tsp50cc/simulator.py) directly from Python:

```bash
.venv/bin/python -c '
from pathlib import Path
from tsp50cc.cli import compile_c
from tsp50cc.simulator import Simulator

out = compile_c(Path("examples/hello_world.c").read_text(), do_assemble=True)
chars_sym = next(s for s in out.program.globals if s.name == "chars_sent")
chars_addr = out.ram.symbol_addrs[chars_sym.sym_id]

sim = Simulator(out.assembly.rom, out.target)
prev_count = 0
streamed = bytearray()

while sim.step() and sim.state.cycles < 100_000:
    count = sim.ram[chars_addr]
    if count != prev_count:
        streamed.append(sim.state.pa_dor)
        prev_count = count

print(f"halted={sim.state.halted} cycles={sim.state.cycles} chars_sent={sim.ram[chars_addr]}")
print(f"Port A output: {streamed.decode()}")
'
```

Expected output:

```text
halted=True cycles=1328 chars_sent=13
Port A output: Hello, World!
```

## Supported C Subset & Extensions

- **Types**: `void`, `uint8_t`/`unsigned char`, `int8_t`/`signed char`/`int`, `_Bool`/`bool` (via `<tsp50c.h>`), `const`/`volatile`, 1-D arrays, pointers to RAM, `enum`, `typedef`.
- **Control Flow**: `if`/`else`, `while`, `do`/`while`, `for`, `switch`/`case`/`default`, `break`, `continue`, `goto`/labels, `return`, ternary `?:`, short-circuit `&&`/`||`.
- **Storage & Memory**:
  - `const` arrays & string literals are automatically placed in ROM and read via `LUAA` (including automatic `PB2`/`PB3` bank switching on `tsp50c19`).
  - Function parameters and locals are statically overlaid across disjoint call-tree branches (`main` pool + separate Level-1 and Level-2 ISR pools).
  - Recursion is rejected at compile time, and the 3-level hardware `CALL`/ISR stack limit is statically checked.
- **Hardware Extensions**:
  - `__interrupt(vec)` (`INT2_TIMER`, `INT1_PB1`, `INT1_LPC`, `INT1_PCM`, or raw vector address `0x10..0x1E` step 2). Level-2 ISRs automatically save/restore `A`, `B`, and `X` in software.
  - `__at(addr)` fixed RAM/synth-RAM placement.
  - `__asm("...")` inline ASM10 instructions.
  - Intrinsics: `__set_mode(v)`, `__set_timer(v)`, `__get_timer()`, `__set_prescale(v)`, `__set_synth(lo)`, `__set_synth14(hi, lo)`, `__synth_write12(idx, hi4, lo8)`, `__rand()`, `__setoff()`, `__nop()`, `__rom_read(hi, lo)`, `__rom_init_stream(hi, lo)`, `__rom_get_bits(n)`, `__rom_addr_hi(arr)`, `__rom_addr_lo(arr)`.
  - **TSP50C12 192-Segment LCD Driver**: [`<lcd.h>`](include/lcd.h) (included automatically via [`<tsp50c.h>`](include/tsp50c.h) when targeting `tsp50c12`) wraps `LCD_RAM[0..23]` (`0x80..0x97`) and `LCD_CONTRAST` (`0x98`) with `lcd_init(contrast)`, `lcd_clear()`, `lcd_fill(pattern)`, `lcd_set_contrast()`/`lcd_get_contrast()`, byte/nibble helpers (`lcd_write_byte`, `lcd_write_nibble`), 192-segment bit helpers (`lcd_set_seg`, `lcd_get_seg`, `lcd_toggle_seg` for `0..191`), 4-COM × 48-SEG matrix helpers (`lcd_set_com_seg`, `lcd_get_com_seg`), and 7-segment encoders (`lcd_7seg_digit`, `lcd_7seg_char`, `lcd_write_7seg`, `lcd_print_hex`, `lcd_print_dec`) (see [`examples/c12_lcd_hal.c`](examples/c12_lcd_hal.c)).
  - **Peripheral HAL**: [`<hal.h>`](include/hal.h) (included automatically via [`<tsp50c.h>`](include/tsp50c.h)) provides zero-overhead `static` helpers for Port A/B GPIO (`hal_gpio_pa_*`, `hal_gpio_pb_*`, pin direction/pull-up/read/write/toggle), timer & prescaler (`hal_timer_start`, `hal_timer_set`, `hal_timer_get`, `hal_timer_wait_underflow`), mode & interrupt control (`hal_mode_set`, `hal_irq_enable`, `hal_irq_disable`, `hal_halt`, `hal_delay_nops`), hardware LFSR PRNG (`hal_rand`, `hal_rand_range`), speech synthesizer / LPC / 12-bit DAC (`hal_synth_write12`, `hal_synth_set_pitch`, `hal_synth_set_excitation`, `hal_synth_set_dac12`, `hal_lpc_enable`, `hal_lpc_disable`), internal ROM byte reads (`hal_rom_read`), and TSP50C19 ROM bank switching (`hal_c19_set_rom_bank`).
  - **Hardware Audio Synthesizer**: [`<synth.h>`](include/synth.h) (included automatically via [`<tsp50c.h>`](include/tsp50c.h)) drives the on-chip speech synthesizer and 12-bit PCM DAC with zero ROM/RAM overhead when unused: 16×12-bit Synthesis RAM / LPC-10 helpers (`synth_init`, `synth_ram_clear`, `synth_ram_write`, `synth_ram_read_lo8`, `synth_load_params`, `synth_set_pitch14`, `synth_set_excitation14`, `SYNTH_PLAY_ROM_LPC`), raw/8-bit DAC helpers (`synth_dac_write12`, `synth_dac_write_s8`, `synth_dac_silence`, `synth_stop`), real-time DAC waveform & SFX generators (`synth_tone_square`, `synth_tone_tri`, `synth_tone_saw`, `synth_tone_decay`, `synth_sweep`), hardware 15-bit LFSR noise/percussion (`synth_noise`), and a 2-octave chromatic musical sequencer (`SYNTH_NOTE_REST`/`SYNTH_NOTE_C4..C6`, `synth_note_half_period`, `synth_play_note`, `SYNTH_PLAY_MELODY_ROM`) (see [`examples/synth_demo.c`](examples/synth_demo.c)).
  - **External ROM (`TSP60C18` / `TSP60C81`)**: [`<extrom.h>`](include/extrom.h) (included automatically via [`<tsp50c.h>`](include/tsp50c.h)) provides 16-bit direct addressing (`extrom_init(addr_hi, addr_lo)`, `extrom_init_mode(mode_flags, addr_hi, addr_lo)`), 8-bit indirect addressing (`extrom_init_indirect8(idx)`, `extrom_init_indirect8_mode(mode_flags, idx)`), 16-bit indirect addressing (`extrom_init_indirect16(ptr_hi, ptr_lo)`, `extrom_init_indirect16_mode(mode_flags, ptr_hi, ptr_lo)`), `extrom_get_byte()`, and `extrom_disable(mode_flags)` using the standard `PB0` (`STR`), `PB1` (`R/W`), `PA0..PA3` (`C0..C3`), `PA4` (`A0`), and `PA7` (`SRCK`) wiring and `MODE_EXTROM` 4-bit `GET` protocol. Attach an external ROM image in the simulator via `--ext-rom <file.bin>` or `Simulator(..., ext_rom=...)`.
  - **External ROM Bootloader / Loader VM**: [`<extrom_loader.h>`](include/extrom_loader.h) (included via [`<tsp50c.h>`](include/tsp50c.h)) provides `extrom_loader_run()`, `extrom_loader_run_at(base_hi, base_lo)`, and `extrom_loader_run_indirect8(idx)`, a mask-ROM bytecode VM so a fixed-mask TSP50C chip can execute swappable programs directly from external ROM (see [`examples/extrom_bootloader.c`](examples/extrom_bootloader.c)). `extrom_loader_run_at(base_hi, base_lo)` probes direct mode first for the `T5EL\x01` header and, if absent, dynamically switches to indirect mode (`extrom_init_indirect8_mode` when `base_hi == 0` or `extrom_init_indirect16_mode` when `base_hi != 0`), re-validating `T5EL\x01` at the resolved target address and relocating jumps/calls/const-reads/audio seeks relative to that target. Compile C applications straight to a `T5EL` external ROM `.bin` with `--extrom-app` (optionally `--extrom-indirect` / `--extrom-slot N` to pack behind an indirect pointer table, `--sim` to test on the bootloader, or `--extrom-ram N` to match custom `EXTLDR_RAM_SIZE` builds); supports globals/locals/pointers/arrays, control flow, `const` tables, I/O/LCD/synth/timer intrinsics, and `AUDIO_PLAY_ROM_PCM8` / `AUDIO_PLAY_ROM_DPCM4` audio playback (see [`examples/extrom_app.c`](examples/extrom_app.c)).
  - **Sample Audio Playback & Converter**: [`<audio.h>`](include/audio.h) (included via [`<tsp50c.h>`](include/tsp50c.h)) provides `audio_dac_write_pcm8(s)`, `audio_dac_silence()`, `audio_pcm_start(mode)`, `audio_pcm_stop(mode)`, `audio_dpcm4_step(pred, nib)`, internal ROM players `AUDIO_PLAY_ROM_PCM8(arr, len, delay)` / `AUDIO_PLAY_ROM_DPCM4(arr, nsamples, delay)`, and external ROM players `audio_play_extrom_pcm8(...)` / `audio_play_extrom_dpcm4(...)` (see [`examples/audio_sample.c`](examples/audio_sample.c)). Convert WAV files natively (or MP3/OGG/FLAC/etc. via `ffmpeg`) with `--audio` or `python -m tsp50cc.audio_tool` into `c` (`.h`), `extrom` (`.bin` + `--header`), `asm` (`BYTE`/`RBYTE`), or `raw` formats using `pcm8` or 2x-compact `dpcm4` encoding.

## Architecture Notes Handled Automatically

- **Conditional Branches**: `BR`, `SBR`, and `CALL` execute only when `SF == 1` (`tsp50cc` tracks `SF` across instructions and inserts `INTGR` when needed).
- **RETI Erratum**: Unused interrupt vectors jump to `_ISRRET` (`CLA; RETI`), never placing `RETI` directly at a vector slot.
- **Reserved TI Test ROM**: Assembler validates that emitted code/data never overlaps device-specific reserved test ROM addresses.

## Running Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```
