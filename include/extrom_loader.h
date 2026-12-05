#ifndef _TSP50C_EXTROM_LOADER_H_
#define _TSP50C_EXTROM_LOADER_H_

#ifndef _TSP50C_H_
#include <tsp50c.h>
#endif

/*
 * External ROM Bytecode Loader / VM for TSP50C0x/1x + TSP60C18/TSP60C81.
 *
 * Allows a TSP50C chip with a fixed internal mask ROM (running extrom_loader_run())
 * to load and execute full programs, const data tables, GPIO/LCD/synth operations,
 * and PCM8/DPCM4 audio streams directly from a swappable/simulated external ROM.
 *
 * Image header (8 bytes at base address):
 *   [0..3] Magic: 'T', '5', 'E', 'L' (0x54, 0x35, 0x45, 0x4C)
 *   [4]    Format version: 0x01
 *   [5]    Flags: 0x00
 *   [6..7] Entry offset relative to base (big-endian: entry_hi, entry_lo)
 */

#define EXTLDR_MAGIC0 0x54 /* 'T' */
#define EXTLDR_MAGIC1 0x35 /* '5' */
#define EXTLDR_MAGIC2 0x45 /* 'E' */
#define EXTLDR_MAGIC3 0x4C /* 'L' */
#define EXTLDR_VERSION 0x01

#define EXTLDR_OK         0
#define EXTLDR_ERR_MAGIC  1
#define EXTLDR_ERR_OPCODE 2
#define EXTLDR_ERR_STACK  3

#ifndef EXTLDR_RAM_SIZE
#if defined(__TSP50C04__) || defined(__TSP50C06__) || defined(__TSP50C13__) || defined(__TSP50C14__) || defined(__TSP50C19__) || defined(EXTLDR_COMPACT)
#define EXTLDR_RAM_SIZE 6
#else
#define EXTLDR_RAM_SIZE 48
#endif
#endif

#ifndef EXTLDR_STACK_SIZE
#if defined(__TSP50C04__) || defined(__TSP50C06__) || defined(__TSP50C13__) || defined(__TSP50C14__) || defined(__TSP50C19__) || defined(EXTLDR_COMPACT)
#define EXTLDR_STACK_SIZE 4
#else
#define EXTLDR_STACK_SIZE 14
#endif
#endif

#ifndef EXTLDR_CALL_DEPTH
#if defined(__TSP50C04__) || defined(__TSP50C06__) || defined(__TSP50C13__) || defined(__TSP50C14__) || defined(__TSP50C19__) || defined(EXTLDR_COMPACT)
#define EXTLDR_CALL_DEPTH 1
#else
#define EXTLDR_CALL_DEPTH 5
#endif
#endif

/* VM Opcodes */
#define EXTLDR_OP_HALT        0x00
#define EXTLDR_OP_NOP         0x01
#define EXTLDR_OP_PUSHC       0x02
#define EXTLDR_OP_POP         0x03
#define EXTLDR_OP_DUP         0x04
#define EXTLDR_OP_SWAP        0x05
#define EXTLDR_OP_OVER        0x06

#define EXTLDR_OP_LD          0x10
#define EXTLDR_OP_ST          0x11
#define EXTLDR_OP_LDI         0x12
#define EXTLDR_OP_STI         0x13
#define EXTLDR_OP_HW_RD       0x18
#define EXTLDR_OP_HW_WR       0x19

#define EXTLDR_OP_ADD         0x20
#define EXTLDR_OP_SUB         0x21
#define EXTLDR_OP_MUL         0x22
#define EXTLDR_OP_UDIV        0x23
#define EXTLDR_OP_UMOD        0x24
#define EXTLDR_OP_SDIV        0x25
#define EXTLDR_OP_SMOD        0x26
#define EXTLDR_OP_NEG         0x27
#define EXTLDR_OP_AND         0x28
#define EXTLDR_OP_OR          0x29
#define EXTLDR_OP_XOR         0x2A
#define EXTLDR_OP_NOT         0x2B
#define EXTLDR_OP_LNOT        0x2C
#define EXTLDR_OP_BOOL        0x2D
#define EXTLDR_OP_SHL         0x2E
#define EXTLDR_OP_USHR        0x2F
#define EXTLDR_OP_SSHR        0x30

#define EXTLDR_OP_EQ          0x31
#define EXTLDR_OP_NE          0x32
#define EXTLDR_OP_ULT         0x33
#define EXTLDR_OP_ULE         0x34
#define EXTLDR_OP_SLT         0x35
#define EXTLDR_OP_SLE         0x36

#define EXTLDR_OP_JMP         0x40
#define EXTLDR_OP_JZ          0x41
#define EXTLDR_OP_JNZ         0x42
#define EXTLDR_OP_CALL        0x43
#define EXTLDR_OP_RET         0x44

#define EXTLDR_OP_ROMRD       0x50
#define EXTLDR_OP_ROMRD_OFF   0x51
#define EXTLDR_OP_ADDR_HI     0x52
#define EXTLDR_OP_ADDR_LO     0x53

#define EXTLDR_OP_SET_MODE    0x60
#define EXTLDR_OP_SET_TIMER   0x61
#define EXTLDR_OP_GET_TIMER   0x62
#define EXTLDR_OP_SET_PRESC   0x63
#define EXTLDR_OP_SET_SYNTH   0x64
#define EXTLDR_OP_SET_SYNTH14 0x65
#define EXTLDR_OP_SYNTH_WR12  0x66
#define EXTLDR_OP_RAND        0x67
#define EXTLDR_OP_DAC_PCM8    0x68

#define EXTLDR_OP_PLAY_PCM8   0x70
#define EXTLDR_OP_PLAY_DPCM4  0x71

/*
 * Boot and execute an external ROM bytecode image starting at byte address
 * (base_hi << 8) | base_lo in the attached TSP60C18/81 external ROM.
 * Returns EXTLDR_OK (0) on normal halt, or an EXTLDR_ERR_* status code.
 */
static uint8_t extrom_loader_run_at(uint8_t base_hi, uint8_t base_lo) {
    uint8_t vstack[EXTLDR_STACK_SIZE];
    uint8_t cstack_hi[EXTLDR_CALL_DEPTH];
    uint8_t cstack_lo[EXTLDR_CALL_DEPTH];
    uint8_t vram[EXTLDR_RAM_SIZE];

    uint8_t pc_hi;
    uint8_t pc_lo;
    uint8_t user_mode = 0;
    uint8_t sp = 0;
    uint8_t csp = 0;
    uint8_t op;
    uint8_t t0;
    uint8_t t1;
    uint8_t t2;
    uint8_t t3;
    uint8_t t4;

    for (t0 = 0; t0 < EXTLDR_RAM_SIZE; t0++) {
        vram[t0] = 0;
    }

    /* Try direct mode first; if T5EL magic is absent, dynamically fall back to indirect mode */
    extrom_init_mode(0, base_hi, base_lo);
    t0 = extrom_get_byte();
    t1 = extrom_get_byte();
    t2 = extrom_get_byte();
    t3 = extrom_get_byte();
    t4 = extrom_get_byte();

    if (t0 != EXTLDR_MAGIC0 || t1 != EXTLDR_MAGIC1 || t2 != EXTLDR_MAGIC2 || t3 != EXTLDR_MAGIC3 || t4 != EXTLDR_VERSION) {
        /* Direct magic mismatch: treat (base_hi, base_lo) as an indirect pointer slot holding 16-bit word addr (t0:t1) */
        if ((base_lo & 0x01) != 0 || (t0 & 0x80) != 0) {
            goto err_magic;
        }
        cstack_lo[0] = (uint8_t)(t1 << 1);
        cstack_hi[0] = (uint8_t)(t0 << 1);
        if ((t1 & 0x80) != 0) {
            cstack_hi[0]++;
        }

        if (base_hi == 0) {
            extrom_init_indirect8_mode(0, (uint8_t)(base_lo >> 1));
        } else {
            extrom_init_indirect16_mode(0, base_hi, base_lo);
        }

        if (extrom_get_byte() != EXTLDR_MAGIC0) { goto err_magic; }
        if (extrom_get_byte() != EXTLDR_MAGIC1) { goto err_magic; }
        if (extrom_get_byte() != EXTLDR_MAGIC2) { goto err_magic; }
        if (extrom_get_byte() != EXTLDR_MAGIC3) { goto err_magic; }
        if (extrom_get_byte() != EXTLDR_VERSION) { goto err_magic; }

        base_hi = cstack_hi[0];
        base_lo = cstack_lo[0];
    }

    (void)extrom_get_byte(); /* flags */
    pc_hi = extrom_get_byte();
    pc_lo = extrom_get_byte();

    /* Seek to entry point if not immediately following header (offset 0x0008) */
    if (pc_hi != 0 || pc_lo != 8) {
do_seek_pc:
        t3 = (uint8_t)(pc_lo + base_lo);
        t2 = (uint8_t)(pc_hi + base_hi);
        if (t3 < pc_lo) { t2++; }
        extrom_init_mode(user_mode, t2, t3);
    }

    for (;;) {
        op = extrom_get_byte();
        pc_lo++;
        if (pc_lo == 0) { pc_hi++; }

        switch (op) {
            case EXTLDR_OP_HALT:
                extrom_disable(user_mode);
                return EXTLDR_OK;

            case EXTLDR_OP_NOP:
                __nop();
                break;

            case EXTLDR_OP_PUSHC:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                vstack[sp++] = t0;
                break;

            case EXTLDR_OP_POP:
                if (sp == 0) { goto err_stack; }
                sp--;
                break;

            case EXTLDR_OP_DUP:
                if (sp == 0 || sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = vstack[sp - 1];
                vstack[sp++] = t0;
                break;

            case EXTLDR_OP_SWAP:
                if (sp < 2) { goto err_stack; }
                t0 = vstack[sp - 1];
                vstack[sp - 1] = vstack[sp - 2];
                vstack[sp - 2] = t0;
                break;

            case EXTLDR_OP_OVER:
                if (sp < 2 || sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = vstack[sp - 2];
                vstack[sp++] = t0;
                break;

            case EXTLDR_OP_LD:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                vstack[sp++] = vram[t0];
                break;

            case EXTLDR_OP_ST:
                if (sp == 0) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                vram[t0] = vstack[--sp];
                break;

            case EXTLDR_OP_LDI:
                if (sp == 0) { goto err_stack; }
                t0 = vstack[sp - 1];
                vstack[sp - 1] = vram[t0];
                break;

            case EXTLDR_OP_STI:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp]; /* val */
                t0 = vstack[--sp]; /* slot */
                vram[t0] = t1;
                break;

            case EXTLDR_OP_HW_RD:
                if (sp == 0) { goto err_stack; }
                t0 = vstack[sp - 1];
                vstack[sp - 1] = *((volatile uint8_t *)t0);
                break;

            case EXTLDR_OP_HW_WR:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp]; /* val */
                t0 = vstack[--sp]; /* hw addr */
                *((volatile uint8_t *)t0) = t1;
                break;

            case EXTLDR_OP_ADD:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] + t1);
                break;

            case EXTLDR_OP_SUB:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] - t1);
                break;

            case EXTLDR_OP_MUL:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] * t1);
                break;

            case EXTLDR_OP_UDIV:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = (t1 == 0) ? 0 : (uint8_t)(t0 / t1);
                break;

            case EXTLDR_OP_UMOD:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = (t1 == 0) ? 0 : (uint8_t)(t0 % t1);
                break;

            case EXTLDR_OP_SDIV:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = ((int8_t)t1 == 0) ? 0 : (uint8_t)((int8_t)t0 / (int8_t)t1);
                break;

            case EXTLDR_OP_SMOD:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = ((int8_t)t1 == 0) ? 0 : (uint8_t)((int8_t)t0 % (int8_t)t1);
                break;

            case EXTLDR_OP_NEG:
                if (sp == 0) { goto err_stack; }
                vstack[sp - 1] = (uint8_t)(0 - vstack[sp - 1]);
                break;

            case EXTLDR_OP_AND:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] & t1);
                break;

            case EXTLDR_OP_OR:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] | t1);
                break;

            case EXTLDR_OP_XOR:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (uint8_t)(vstack[sp - 1] ^ t1);
                break;

            case EXTLDR_OP_NOT:
                if (sp == 0) { goto err_stack; }
                vstack[sp - 1] = (uint8_t)(~vstack[sp - 1]);
                break;

            case EXTLDR_OP_LNOT:
                if (sp == 0) { goto err_stack; }
                vstack[sp - 1] = (vstack[sp - 1] == 0) ? 1 : 0;
                break;

            case EXTLDR_OP_BOOL:
                if (sp == 0) { goto err_stack; }
                vstack[sp - 1] = (vstack[sp - 1] != 0) ? 1 : 0;
                break;

            case EXTLDR_OP_SHL:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = (uint8_t)(t0 << t1);
                break;

            case EXTLDR_OP_USHR:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = (uint8_t)(t0 >> t1);
                break;

            case EXTLDR_OP_SSHR:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = (uint8_t)((int8_t)t0 >> t1);
                break;

            case EXTLDR_OP_EQ:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (vstack[sp - 1] == t1) ? 1 : 0;
                break;

            case EXTLDR_OP_NE:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (vstack[sp - 1] != t1) ? 1 : 0;
                break;

            case EXTLDR_OP_ULT:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (vstack[sp - 1] < t1) ? 1 : 0;
                break;

            case EXTLDR_OP_ULE:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                vstack[sp - 1] = (vstack[sp - 1] <= t1) ? 1 : 0;
                break;

            case EXTLDR_OP_SLT:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = ((int8_t)t0 < (int8_t)t1) ? 1 : 0;
                break;

            case EXTLDR_OP_SLE:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp];
                t0 = vstack[sp - 1];
                vstack[sp - 1] = ((int8_t)t0 <= (int8_t)t1) ? 1 : 0;
                break;

            case EXTLDR_OP_JMP:
                pc_hi = extrom_get_byte();
                pc_lo = extrom_get_byte();
                goto do_seek_pc;

            case EXTLDR_OP_JZ:
            case EXTLDR_OP_JNZ:
                if (sp == 0) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t1 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t2 = vstack[--sp];
                if ((op == EXTLDR_OP_JZ && t2 == 0) || (op == EXTLDR_OP_JNZ && t2 != 0)) {
                    pc_hi = t0;
                    pc_lo = t1;
                    goto do_seek_pc;
                }
                break;

            case EXTLDR_OP_CALL:
                if (csp >= EXTLDR_CALL_DEPTH) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t1 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                cstack_hi[csp] = pc_hi;
                cstack_lo[csp] = pc_lo;
                csp++;
                pc_hi = t0;
                pc_lo = t1;
                goto do_seek_pc;

            case EXTLDR_OP_RET:
                if (csp == 0) { goto err_stack; }
                csp--;
                pc_hi = cstack_hi[csp];
                pc_lo = cstack_lo[csp];
                goto do_seek_pc;

            case EXTLDR_OP_ROMRD:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp]; /* lo */
                t0 = vstack[--sp]; /* hi */
                t3 = (uint8_t)(t1 + base_lo);
                t2 = (uint8_t)(t0 + base_hi);
                if (t3 < t1) { t2++; }
                extrom_init_mode(user_mode, t2, t3);
                vstack[sp++] = extrom_get_byte();
                goto do_seek_pc;

            case EXTLDR_OP_ROMRD_OFF:
                if (sp == 0) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t1 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t2 = vstack[sp - 1]; /* index */
                t3 = (uint8_t)(t1 + t2);
                if (t3 < t1) { t0++; }
                t1 = (uint8_t)(t3 + base_lo);
                if (t1 < t3) { t0++; }
                t0 = (uint8_t)(t0 + base_hi);
                extrom_init_mode(user_mode, t0, t1);
                vstack[sp - 1] = extrom_get_byte();
                goto do_seek_pc;

            case EXTLDR_OP_ADDR_HI:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t1 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                vstack[sp++] = t0;
                break;

            case EXTLDR_OP_ADDR_LO:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                t0 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                t1 = extrom_get_byte();
                pc_lo++;
                if (pc_lo == 0) { pc_hi++; }
                vstack[sp++] = t1;
                break;

            case EXTLDR_OP_SET_MODE:
                if (sp == 0) { goto err_stack; }
                user_mode = (uint8_t)(vstack[--sp] & 0xEF);
                __set_mode(user_mode | MODE_EXTROM);
                break;

            case EXTLDR_OP_SET_TIMER:
                if (sp == 0) { goto err_stack; }
                __set_timer(vstack[--sp]);
                break;

            case EXTLDR_OP_GET_TIMER:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                vstack[sp++] = __get_timer();
                break;

            case EXTLDR_OP_SET_PRESC:
                if (sp == 0) { goto err_stack; }
                __set_prescale(vstack[--sp]);
                break;

            case EXTLDR_OP_SET_SYNTH:
                if (sp == 0) { goto err_stack; }
                __set_synth(vstack[--sp]);
                break;

            case EXTLDR_OP_SET_SYNTH14:
                if (sp < 2) { goto err_stack; }
                t1 = vstack[--sp]; /* lo */
                t0 = vstack[--sp]; /* hi */
                __set_synth14(t0, t1);
                break;

            case EXTLDR_OP_SYNTH_WR12:
                if (sp < 3) { goto err_stack; }
                t2 = vstack[--sp]; /* lo8 */
                t1 = vstack[--sp]; /* hi4 */
                t0 = vstack[--sp]; /* idx */
                __synth_write12(t0, t1, t2);
                break;

            case EXTLDR_OP_RAND:
                if (sp >= EXTLDR_STACK_SIZE) { goto err_stack; }
                vstack[sp++] = __rand();
                break;

            case EXTLDR_OP_DAC_PCM8:
                if (sp == 0) { goto err_stack; }
                t0 = vstack[--sp];
                t1 = (uint8_t)(t0 >> 4);
                if ((t0 & 0x80) != 0) { t1 |= 0x30; }
                __set_synth14(t1, (uint8_t)(t0 << 4));
                break;

            case EXTLDR_OP_PLAY_PCM8:
                if (sp < 5) { goto err_stack; }
                t2 = vstack[--sp]; /* delay */
                t1 = vstack[--sp]; /* len_lo */
                t0 = vstack[--sp]; /* len_hi */
                t4 = vstack[--sp]; /* addr_lo */
                t3 = vstack[--sp]; /* addr_hi */
                op = (uint8_t)(t4 + base_lo);
                t3 = (uint8_t)(t3 + base_hi);
                if (op < t4) { t3++; }
                extrom_init_mode((uint8_t)(user_mode | MODE_PCM), t3, op);
                while (t0 != 0 || t1 != 0) {
                    t3 = extrom_get_byte();
                    t4 = (uint8_t)(t3 >> 4);
                    if ((t3 & 0x80) != 0) { t4 |= 0x30; }
                    __set_synth14(t4, (uint8_t)(t3 << 4));
                    if (t1 == 0) { t0--; }
                    t1--;
                    for (t3 = 0; t3 < t2; t3++) { __nop(); }
                }
                __set_synth14(0x00, 0x00);
                goto do_seek_pc;

            case EXTLDR_OP_PLAY_DPCM4:
                if (sp < 5) { goto err_stack; }
                t2 = vstack[--sp]; /* delay */
                t1 = vstack[--sp]; /* nsamples_lo */
                t0 = vstack[--sp]; /* nsamples_hi */
                t4 = vstack[--sp]; /* addr_lo */
                t3 = vstack[--sp]; /* addr_hi */
                op = (uint8_t)(t4 + base_lo);
                t3 = (uint8_t)(t3 + base_hi);
                if (op < t4) { t3++; }
                extrom_init_mode((uint8_t)(user_mode | MODE_PCM), t3, op);
                t3 = AUDIO_DPCM4_BIAS;
                while (t0 != 0 || t1 != 0) {
                    t4 = __rom_get_bits(4);
                    t3 = audio_dpcm4_step(t3, t4);
                    t4 = (uint8_t)(t3 + 128);
                    op = (uint8_t)(t4 >> 4);
                    if ((t4 & 0x80) != 0) { op |= 0x30; }
                    __set_synth14(op, (uint8_t)(t4 << 4));
                    if (t1 == 0) { t0--; }
                    t1--;
                    for (t4 = 0; t4 < t2; t4++) { __nop(); }
                }
                __set_synth14(0x00, 0x00);
                goto do_seek_pc;

            default:
                extrom_disable(user_mode);
                return EXTLDR_ERR_OPCODE;
        }
    }

err_magic:
    extrom_disable(0);
    return EXTLDR_ERR_MAGIC;

err_stack:
    extrom_disable(user_mode);
    return EXTLDR_ERR_STACK;
}

#define extrom_loader_run() extrom_loader_run_at(0, 0)
#define extrom_loader_run_indirect8(idx) extrom_loader_run_at(0, (uint8_t)((idx) << 1))

#endif /* _TSP50C_EXTROM_LOADER_H_ */
