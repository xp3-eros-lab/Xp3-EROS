/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW -- Real-Time 3D LUT Film Strength (0x05F3 / I.Q. 0x00AF)
 *
 * Modes:
 *   0 =  50% (Q8 = 128) -- convex blend toward identity (zero folds / zero clip)
 *   1 =  75% (Q8 = 192) -- convex blend toward identity (zero folds / zero clip)
 *   2 = 100% (Q8 = 256) -- default stock unpacked LUT (exact original path, 0 overhead)
 *   3 = 125% (Q8 = 320) -- boosted + 3-axis monotone clamp (zero folds!)
 *   4 = 150% (Q8 = 384) -- strong boost + 3-axis monotone clamp (zero folds!)
 *
 * Operates in-place on LUT_STORE_BASE (0x00DDB800, 32 KiB) right after unpacking
 * the lossless 12-bit source LUT. Zero extra 32 KiB RAM, zero NVRAM touch.
 *
 * X-Pro3 native 16x16x16x4 u16 layout:
 *   index = r | (g << 4) | (b << 8), element = (R, G, B, 0) in 0..4095.
 *   R stride = 4 u16 (8 B), G stride = 64 u16 (128 B), B stride = 1024 u16 (2048 B).
 *   Exact identity value = axis_idx * 273 (15 * 273 == 4095).
 */

#include <stdint.h>

typedef struct __attribute__((packed, aligned(4))) {
    uint8_t mode;              /* +0x00: 0..4 (default 2 = 100%) */
    uint8_t applied_mode;      /* +0x01: 0..4 or 0xFF = dirty */
    uint8_t applied_slot;      /* +0x02: 1..16 or 0 */
    uint8_t pad;               /* +0x03 */
    uint32_t applied_full;     /* +0x04: full 8192-word integrity hash */
    uint32_t applied_fast;     /* +0x08: 64-word fast integrity hash */
    uint32_t applied_cnt;      /* +0x0C: telemetry counter */
} StrengthState;

static inline uint32_t ror27(uint32_t v) {
    return (v >> 27) | (v << 5);
}

static uint32_t calc_fast_hash(const uint32_t *w) {
    uint32_t h = 0x5A3C96E1u;
    const uint32_t k = 0x9E3779B9u;
    for (uint32_t off = 0; off < 0x2000u; off += 0x40u) {
        h = ror27((h ^ w[off + 1u]) + k);
        h = ror27((h ^ w[off + 0x21u]) + k);
    }
    return h;
}

static uint32_t calc_full_hash(const uint32_t *w) {
    uint32_t h = 0x5A3C96E1u;
    const uint32_t k = 0x9E3779B9u;
    for (uint32_t i = 0; i < 0x2000u; i++) {
        h = ror27((h ^ w[i]) + k);
    }
    return h;
}

static inline uint16_t clamp12(int32_t v) {
    if (v < 0) return 0u;
    if (v > 4095) return 4095u;
    return (uint16_t)v;
}

__attribute__((section(".text.xpro3_fs_apply_and_hash")))
uint32_t xpro3_fs_apply_and_hash(uint16_t *lut, uint32_t slot, StrengthState *st) {
    if (!lut || !st) return 1u;
    uint32_t mode = st->mode;
    if (mode > 4u) {
        mode = 2u;
        st->mode = 2u;
    }

    if (mode != 2u) {
        /* Detect monochrome LUTs (R == G == B across all 4,096 nodes) so strength never injects chroma */
        uint32_t is_mono = 1u;
        for (uint32_t i = 0; i < 4096u; i++) {
            const uint16_t *p = lut + (i << 2);
            if (p[0] != p[1] || p[1] != p[2]) {
                is_mono = 0u;
                break;
            }
        }

        /* 0->128 (50%), 1->192 (75%), 2->256 (100%), 3->320 (125%), 4->384 (150%) -- zero .rodata! */
        int32_t k_q8 = (int32_t)(128u + mode * 64u);
        for (uint32_t b = 0; b < 16u; b++) {
            int32_t id_b = (int32_t)(b * 273u);
            for (uint32_t g = 0; g < 16u; g++) {
                int32_t id_g = (int32_t)(g * 273u);
                uint32_t row_base = ((b << 8) | (g << 4)) << 2;
                for (uint32_t r = 0; r < 16u; r++) {
                    int32_t id_r = (int32_t)(r * 273u);
                    uint16_t *p = lut + row_base + (r << 2);
                    if (is_mono) {
                        int32_t id_y = (77 * id_r + 150 * id_g + 29 * id_b + 128) >> 8;
                        uint16_t v = clamp12(id_y + ((((int32_t)p[0] - id_y) * k_q8 + 128) >> 8));
                        p[0] = v;
                        p[1] = v;
                        p[2] = v;
                    } else {
                        p[0] = clamp12(id_r + ((((int32_t)p[0] - id_r) * k_q8 + 128) >> 8));
                        p[1] = clamp12(id_g + ((((int32_t)p[1] - id_g) * k_q8 + 128) >> 8));
                        p[2] = clamp12(id_b + ((((int32_t)p[2] - id_b) * k_q8 + 128) >> 8));
                    }
                    p[3] = 0u;
                }
            }
        }

        /* Forward monotone clamp along own axis for >100% boost (guarantees zero folds!) */
        if (mode > 2u) {
            if (is_mono) {
                for (uint32_t b = 0; b < 16u; b++) {
                    for (uint32_t g = 0; g < 16u; g++) {
                        for (uint32_t r = 0; r < 16u; r++) {
                            uint32_t off = ((b << 8) | (g << 4) | r) << 2;
                            uint16_t v = lut[off];
                            if (r > 0u && lut[off - 4u] > v) v = lut[off - 4u];
                            if (g > 0u && lut[off - 64u] > v) v = lut[off - 64u];
                            if (b > 0u && lut[off - 1024u] > v) v = lut[off - 1024u];
                            lut[off] = v;
                            lut[off + 1u] = v;
                            lut[off + 2u] = v;
                        }
                    }
                }
            } else {
                for (uint32_t a = 0; a < 16u; a++) {
                    for (uint32_t b = 0; b < 16u; b++) {
                        uint16_t prev_r = 0u, prev_g = 0u, prev_b = 0u;
                        for (uint32_t k = 0; k < 16u; k++) {
                            uint16_t *pr = lut + (((a << 8) | (b << 4) | k) << 2);
                            if (pr[0] < prev_r) pr[0] = prev_r; else prev_r = pr[0];

                            uint16_t *pg = lut + (((a << 8) | (k << 4) | b) << 2) + 1u;
                            if (*pg < prev_g) *pg = prev_g; else prev_g = *pg;

                            uint16_t *pb = lut + (((k << 8) | (a << 4) | b) << 2) + 2u;
                            if (*pb < prev_b) *pb = prev_b; else prev_b = *pb;
                        }
                    }
                }
            }
        }
        st->applied_cnt++;
    }

    const uint32_t *w = (const uint32_t *)lut;
    st->applied_full = calc_full_hash(w);
    st->applied_fast = calc_fast_hash(w);
    st->applied_mode = (uint8_t)mode;
    st->applied_slot = (uint8_t)slot;
    return (mode == 2u) ? 1u : 0u;
}

__attribute__((section(".text.xpro3_fs_fast_check")))
int32_t xpro3_fs_fast_check(const uint16_t *lut, uint32_t slot, const StrengthState *st) {
    if (!lut || !st) return 0;
    uint32_t mode = st->mode;
    if (mode > 4u) mode = 2u;
    if (st->applied_mode != mode) return 1;
    if (mode == 2u) return 0;
    if (st->applied_slot != slot) return 1;
    if (lut[2] >= 0x1000u) return 1;
    return (calc_fast_hash((const uint32_t *)lut) == st->applied_fast) ? -1 : 1;
}
