#ifndef _TSP50C_H_
#define _TSP50C_H_

typedef unsigned char uint8_t;
typedef signed char   int8_t;
typedef unsigned char bool;

#define true  1
#define false 0
#define NULL  ((uint8_t *)0)

/* Memory-mapped Port A and Port B registers */
#define PA_DIR (*(volatile uint8_t *)(__IO_BASE__ + 0))
#define PA_PER (*(volatile uint8_t *)(__IO_BASE__ + 1))
#define PA_DDR (*(volatile uint8_t *)(__IO_BASE__ + 2))
#define PA_DOR (*(volatile uint8_t *)(__IO_BASE__ + 3))

#define PB_DIR (*(volatile uint8_t *)(__IO_BASE__ + 4))
#define PB_PER (*(volatile uint8_t *)(__IO_BASE__ + 5))
#define PB_DDR (*(volatile uint8_t *)(__IO_BASE__ + 6))
#define PB_DOR (*(volatile uint8_t *)(__IO_BASE__ + 7))

#ifdef __TSP50C12__
/* TSP50C12 LCD display RAM (24 bytes: 0x80..0x97) and contrast register (0x98) */
#define LCD_RAM      ((volatile uint8_t *)0x80)
#define LCD_CONTRAST (*(volatile uint8_t *)0x98)
#endif

/* Mode Register (write-only via __set_mode) bit definitions */
#define MODE_ENA1   0x01
#define MODE_LPC    0x02
#define MODE_PCM    0x04
#define MODE_ENA2   0x08
#define MODE_EXTROM 0x10
#define MODE_RAMROM 0x20
#define MODE_MASTER 0x40
#define MODE_UNV    0x80

/* Interrupt vector addresses (Table 2-5 and Table 2-6) */
#define VEC_INT2_LPC     0x10
#define VEC_INT2_OFF     0x12
#define VEC_INT2_PCMLPC  0x14
#define VEC_INT2_PCM     0x16
#define VEC_INT1_LPC     0x18
#define VEC_INT1_PB1     0x1A
#define VEC_INT1_PCMLPC  0x1C
#define VEC_INT1_PCM     0x1E

/* Friendly aliases */
#define INT2_TIMER       VEC_INT2_OFF
#define INT1_PB1         VEC_INT1_PB1
#define INT1_LPC         VEC_INT1_LPC
#define INT1_PCM         VEC_INT1_PCM

#include <hal.h>
#include <lcd.h>
#include <extrom.h>
#include <audio.h>
#include <synth.h>
#include <extrom_loader.h>

#endif /* _TSP50C_H_ */
