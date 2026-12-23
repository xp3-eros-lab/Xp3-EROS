/*
 * Clean-room stackless ARMv7 early-LED MMIO initializer for XP4 FFINIT.
 *
 * SPDX-License-Identifier: GPL-2.0-only
 *
 * Installed into FFINIT's unused zero gap (0x3600..0x4000) and entered from
 * the single branch to ffinit_prepare before DDR/stack setup:
 *   1. Saves r0-r4, ip, and APSR into PC-relative scratch words (stackless).
 *   2. Applies `count` (mmio_addr, clear_mask, set_value) register writes:
 *        - clear_mask != 0: *(u32*)addr = (*(u32*)addr & ~clear_mask) | set_value
 *        - clear_mask == 0: *(u32*)addr = set_value
 *   3. Issues ARMv7 Data Synchronization Barrier (dsb sy).
 *   4. Restores APSR and r0-r4, ip, then jumps to `early_led_resume_target`.
 */

.syntax unified
.arm
.section .text,"ax",%progbits
.global early_led_entry
.global early_led_resume_target
.global early_led_config

early_led_entry:
    str     r0,  save_r0
    str     r1,  save_r1
    str     r2,  save_r2
    str     r3,  save_r3
    str     r4,  save_r4
    str     ip,  save_ip
    mrs     r0,  apsr
    str     r0,  save_apsr

    adr     r0,  early_led_config
    ldr     r3,  [r0], #4          /* r3 = write count */
    cmp     r3,  #0
    beq     done_writes

write_loop:
    ldr     r1,  [r0], #4          /* r1 = MMIO register address */
    ldr     ip,  [r0], #4          /* ip = bit clear mask */
    ldr     r2,  [r0], #4          /* r2 = bit set / direct value */
    cmp     ip,  #0
    beq     direct_store
    ldr     r4,  [r1]
    bic     r4,  r4, ip
    orr     r2,  r2, r4
direct_store:
    str     r2,  [r1]
    subs    r3,  r3, #1
    bne     write_loop

done_writes:
    dsb     sy

    ldr     r0,  save_apsr
    msr     apsr_nzcvq, r0
    ldr     r0,  save_r0
    ldr     r1,  save_r1
    ldr     r2,  save_r2
    ldr     r3,  save_r3
    ldr     r4,  save_r4
    ldr     ip,  save_ip
    ldr     pc,  early_led_resume_target

.balign 4
save_r0:   .word 0
save_r1:   .word 0
save_r2:   .word 0
save_r3:   .word 0
save_r4:   .word 0
save_ip:   .word 0
save_apsr: .word 0

early_led_resume_target:
    .word 0

early_led_config:
    .word 0                        /* count (capacity: 24 triples) */
    .space 24 * 12
