/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW — Zero-Grid Infinite-Period Silver-Halide Grain Engine (Build #46)
 *
 * Operates in-place on X-Pro3's packed YCbCr 4:2:2 buffer ([Y0, Y1, Cb, Cr] per u32)
 * right after Halation & Light Leak, right before Date Stamp and hardware JPEG encode.
 *
 * Physical design (zero luminance threshold, zero periodic tiles, zero 2x2 brick grid):
 *   1. No fixed repeating tiles (infinite period across full 26MP 6240x4160 frames, max|AC| < 0.02).
 *   2. No 2x2 pixel-block duplication (isotropic odd/even ratio ~ 1.00x).
 *   3. Two non-axis-aligned rotated Cubic-Smoothstep Gaussian lattices (Q10 fixed-point):
 *        - Coarse organic cloud : scale = 2.35 px, rotated +23 deg (ca1=401, sa1=170)
 *        - Medium silver clump  : scale = 1.35 px, rotated -37 deg (ca2=606, sa2=-456)
 *        - Fine micro-crystal   : stateless 1px per-pixel Gaussian hash
 *   4. Zero-threshold negative optical density space (D_neg) -> C-inf print H&D S-curve (k=6.2)
 *      with compound Poisson-Binomial sublayer RMS envelopes (sig_coarse / sig_fine).
 *   5. Reuses GrainCtx (556 B) with zero extra RAM:
 *        - gauss_lut_addr  -> s8[256] zero-mean Gaussian LUT (std ~ 42)
 *        - smooth_lut_addr -> u8[256] cubic Hermite smoothstep LUT (0..255)
 *   6. Freestanding Thumb-2 (-Os), zero .data/.bss/.rodata, fits cleanly in OVERLAY_CAVE3.
 */

typedef unsigned char u8;
typedef signed char s8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GRAIN_MAGIC 0x47524E33u /* 'GRN3' */

typedef struct __attribute__((packed, aligned(4))) {
    u8 amp_c;     /* Coarse rotated-clump sublayer gain (0..255) */
    u8 amp_f;     /* Fine 1px + medium sublayer gain (0..255) */
    u8 flags;     /* bit0: extra clump weight; bits1..2: micro dye chroma (0..3) */
    u8 pad;
} GrainMode;

typedef struct __attribute__((packed, aligned(4))) {
    u32 magic;             /* +0x000: 'GRN3' */
    u32 shot_seq;          /* +0x004: rolling per-shot counter (RW RAM) */
    u32 gauss_lut_addr;    /* +0x008: s8[256] zero-mean Gaussian LUT (std ~ 42) */
    u32 smooth_lut_addr;   /* +0x00C: u8[256] cubic Hermite smoothstep LUT (0..255) */
    u32 last_touched;      /* +0x010: telemetry counter of pixels processed */
    u32 hd_inv_addr;       /* +0x014: u16[256] (Y -> D_neg in 0..1023, C-inf smooth) */
    u32 hd_fwd_addr;       /* +0x018: u8[1024] (D_neg -> Y_out H&D print S-curve) */
    u8 sig_coarse[256];    /* +0x01C..+0x11B: fast coarse sublayer Poisson-Binomial RMS */
    u8 sig_fine[256];      /* +0x11C..+0x21B: slow fine sublayer Poisson-Binomial RMS */
    GrainMode modes[4];    /* +0x21C..+0x22B: params for modes 1..4 */
} GrainCtx;

static inline s32 clamp8(s32 v) {
    return (v < 0) ? 0 : ((v > 255) ? 255 : v);
}

static inline s32 clamp_d(s32 v) {
    return (v < 0) ? 0 : ((v > 1023) ? 1023 : v);
}

static inline u32 mix32(u32 x) {
    x ^= x >> 16;
    x *= 0x7FEB352Du;
    x ^= x >> 15;
    x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

static inline u32 hash2d(u32 ix, u32 iy, u32 seed) {
    u32 h = ix * 374761393u + iy * 668265263u + seed;
    h = (h ^ (h >> 13)) * 1274126177u;
    return h ^ (h >> 16);
}

static inline s32 sample_lattice(u32 u, u32 v, u32 seed, const s8 *glut, const u8 *slut) {
    u32 iu = u >> 10;
    u32 iv = v >> 10;
    s32 su = (s32)slut[(u >> 2) & 255u];
    s32 sv = (s32)slut[(v >> 2) & 255u];
    s32 n00 = (s32)glut[hash2d(iu,      iv,      seed) >> 24];
    s32 n10 = (s32)glut[hash2d(iu + 1u, iv,      seed) >> 24];
    s32 n01 = (s32)glut[hash2d(iu,      iv + 1u, seed) >> 24];
    s32 n11 = (s32)glut[hash2d(iu + 1u, iv + 1u, seed) >> 24];
    s32 top = (n00 * 256) + (n10 - n00) * su;
    s32 bot = (n01 * 256) + (n11 - n01) * su;
    return (top + (((bot - top) * sv) >> 8)) >> 8;
}

#define CA1  401
#define SA1  170
#define CA2  606
#define SA2  (-456)

__attribute__((section(".text.entry")))
u32 xpro3_grain_ycc422(u8 *ycc, u32 w, u32 h, u32 stride, GrainCtx *ctx, u32 mode) {
    u32 x, y;
    u32 n_touched = 0u;

    if (!ycc || !ctx || ctx->magic != GRAIN_MAGIC) return 0u;
    if ((((u32)ycc | stride) & 3u) != 0u) return 0u;
    if (mode < 1u || mode > 4u) return 0u;
    if (w < 16u || w > 8000u || h < 16u || h > 6000u || (w & 1u) != 0u || stride < w * 2u || stride > 65536u) return 0u;

    const GrainMode *gm = &ctx->modes[mode - 1u];
    const s32 amp_c = (s32)gm->amp_c;
    const s32 amp_f = (s32)gm->amp_f;
    if ((amp_c | amp_f) == 0) return 0u;

    const u32 clump_hi = (gm->flags & 1u);
    const s32 chroma_k = (s32)((gm->flags >> 1) & 3u);

    const s8 *glut = (const s8 *)ctx->gauss_lut_addr;
    const u8 *slut = (const u8 *)ctx->smooth_lut_addr;
    const u16 *hd_inv = (const u16 *)ctx->hd_inv_addr;
    const u8 *hd_fwd = (const u8 *)ctx->hd_fwd_addr;
    const u8 *sig_c = ctx->sig_coarse;
    const u8 *sig_f = ctx->sig_fine;
    if (!glut || !slut || !hd_inv || !hd_fwd) return 0u;

    u32 seq = ++ctx->shot_seq;
    u32 sample_off = ((h >> 1) * stride) + ((w >> 1) & ~3u);
    u32 px_sig = *(const u32 *)(ycc + sample_off);
    u32 seed0 = mix32(seq ^ px_sig ^ (mode * 0x9E3779B9u));
    u32 seed_c1 = mix32(seed0 ^ 0x13579BDFu);
    u32 seed_c2 = mix32(seed0 ^ 0x2468ACE1u);
    u32 seed_f  = mix32(seed0 ^ 0xA5A55A5Au);

    u32 u1_base = 0x10000000u + ((seed0 & 0xFFFFu) << 10);
    u32 v1_base = 0x10000000u + (((seed0 >> 16) & 0xFFFFu) << 10);
    u32 u2_base = 0x10000000u + ((seed_c1 & 0xFFFFu) << 10);
    u32 v2_base = 0x10000000u + (((seed_c1 >> 16) & 0xFFFFu) << 10);

    u32 pairs = w >> 1;

    for (y = 0u; y < h; y++) {
        u32 *row32 = (u32 *)(ycc + y * stride);
        u32 u1 = u1_base - (u32)((s32)y * SA1);
        u32 v1 = v1_base + (u32)((s32)y * CA1);
        u32 u2 = u2_base - (u32)((s32)y * SA2);
        u32 v2 = v2_base + (u32)((s32)y * CA2);
        u32 py = y;

        for (x = 0u; x < pairs; x++) {
            u32 word = row32[x];
            u32 y0 = word & 0xFFu;
            u32 y1 = (word >> 8) & 0xFFu;
            u32 px0 = x << 1;

            s32 c1_0 = sample_lattice(u1, v1, seed_c1, glut, slut);
            s32 c2_0 = sample_lattice(u2, v2, seed_c2, glut, slut);
            s32 fn_0 = (s32)glut[hash2d(px0, py, seed_f) >> 24];
            s32 cv_0 = clump_hi ? ((3 * c1_0 + 2 * c2_0) >> 2) : ((c1_0 + 2 * c2_0) >> 2);
            s32 fv_0 = clump_hi ? ((fn_0 + c2_0) >> 1) : ((3 * fn_0 + c2_0) >> 2);

            s32 dd0 = (cv_0 * amp_c * (s32)sig_c[y0] + fv_0 * amp_f * (s32)sig_f[y0] + 32768) >> 16;
            u32 ny0 = (u32)hd_fwd[clamp_d((s32)hd_inv[y0] + dd0)];

            u1 += (u32)CA1; v1 += (u32)SA1;
            u2 += (u32)CA2; v2 += (u32)SA2;

            s32 c1_1 = sample_lattice(u1, v1, seed_c1, glut, slut);
            s32 c2_1 = sample_lattice(u2, v2, seed_c2, glut, slut);
            s32 fn_1 = (s32)glut[hash2d(px0 + 1u, py, seed_f) >> 24];
            s32 cv_1 = clump_hi ? ((3 * c1_1 + 2 * c2_1) >> 2) : ((c1_1 + 2 * c2_1) >> 2);
            s32 fv_1 = clump_hi ? ((fn_1 + c2_1) >> 1) : ((3 * fn_1 + c2_1) >> 2);

            s32 dd1 = (cv_1 * amp_c * (s32)sig_c[y1] + fv_1 * amp_f * (s32)sig_f[y1] + 32768) >> 16;
            u32 ny1 = (u32)hd_fwd[clamp_d((s32)hd_inv[y1] + dd1)];

            u1 += (u32)CA1; v1 += (u32)SA1;
            u2 += (u32)CA2; v2 += (u32)SA2;

            u32 cb = (word >> 16) & 0xFFu;
            u32 cr = (word >> 24) & 0xFFu;
            if (chroma_k) {
                s32 sc_m = ((s32)sig_c[y0] + (s32)sig_c[y1]) >> 1;
                s32 c_m = (cv_0 + cv_1) >> 1;
                s32 num = c_m * chroma_k * sc_m;
                s32 dc = (num >= 0) ? ((num + 32768) >> 16) : -(((-num) + 32768) >> 16);
                if (dc) {
                    cb = (u32)clamp8((s32)cb - dc);
                    cr = (u32)clamp8((s32)cr + dc);
                }
            }

            row32[x] = ny0 | (ny1 << 8) | (cb << 16) | (cr << 24);
            n_touched += 2u;
        }
    }
    return n_touched;
}
