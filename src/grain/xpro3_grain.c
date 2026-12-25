/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW — Threshold-Free Density-Space Silver-Halide Grain Engine
 *
 * Operates in-place on X-Pro3's packed YCbCr 4:2:2 buffer ([Y0, Y1, Cb, Cr] per u32)
 * right after Halation & Light Leak, right before Date Stamp and hardware JPEG encode.
 *
 * Physical design (zero luminance threshold / zero boundary seams):
 *   1. No hard luminance cutoff; perturbation occurs in negative optical density space:
 *        d0 = hd_inv[y0]                         (C-inf smooth print-curve inverse)
 *        dd = (c * sig_c[y0] * amp_c + f * sig_f[y0] * amp_f) >> 16
 *        y_out = hd_fwd[clamp(d0 + dd, 0, 1023)] (C-inf H&D print S-curve)
 *   2. Two overlapping compound Poisson-Binomial sublayers:
 *        - Fast coarse sublayer (47x47 tile, 2x2 step): dominates shadows & lower mids,
 *          dissolves smoothly into midtones via sqrt(p * (1 - u * p)) * sigmoid envelope.
 *        - Slow fine sublayer (64x64 tile, 1px or 2x2): carries fine midtone & upper-mid
 *          texture and melts organically through the H&D shoulder into pure highlights.
 *   3. Incommensurate periods (lcm(128, 94) = 6,016 px) + per-shot rolling seed eliminate
 *      visible tiling across full 26MP (6240x4160) frames with zero row-shearing streaks.
 *   4. Zero-bias symmetric rounding for optional restrained shadow dye-cloud chroma ripple.
 *   5. Freestanding Thumb-2 (-Os), zero .data/.bss/.rodata, fits cleanly in OVERLAY_CAVE3.
 */

typedef unsigned char u8;
typedef signed char s8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef int s32;

#define GRAIN_MAGIC    0x47524E32u /* 'GRN2' */
#define COARSE_PERIOD  47u

typedef struct __attribute__((packed, aligned(4))) {
    u8 amp_c;     /* Fast coarse shadow sublayer gain (0..255) */
    u8 amp_f;     /* Slow fine mid/highlight sublayer gain (0..255) */
    u8 flags;     /* bit0: 2x2 clump step for fine tile; bits1..2: micro dye chroma (0..3) */
    u8 pad;
} GrainMode;

typedef struct __attribute__((packed, aligned(4))) {
    u32 magic;             /* +0x000: 'GRN2' */
    u32 shot_seq;          /* +0x004: rolling per-shot counter (RW RAM) */
    u32 fine_tile_addr;    /* +0x008: s8[4096] (64x64 isotropic micro-crystal tile) */
    u32 coarse_tile_addr;  /* +0x00C: s8[2209] (47x47 isotropic dye-cloud tile) */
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

__attribute__((section(".text.entry")))
u32 xpro3_grain_ycc422(u8 *ycc, u32 w, u32 h, u32 stride, GrainCtx *ctx, u32 mode) {
    u32 x, y;
    u32 n_touched = 0u;

    if (!ycc || !ctx || ctx->magic != GRAIN_MAGIC) return 0u;
    if (mode < 1u || mode > 4u) return 0u;
    if (w < 16u || h < 16u || (w & 1u) != 0u || stride < w * 2u) return 0u;

    const GrainMode *gm = &ctx->modes[mode - 1u];
    const s32 amp_c = (s32)gm->amp_c;
    const s32 amp_f = (s32)gm->amp_f;
    if ((amp_c | amp_f) == 0) return 0u;

    const u32 clump_shift = (gm->flags & 1u) ? 1u : 0u;
    const s32 chroma_k = (s32)((gm->flags >> 1) & 3u);

    const s8 *fine_tile = (const s8 *)ctx->fine_tile_addr;
    const s8 *coarse_tile = (const s8 *)ctx->coarse_tile_addr;
    const u16 *hd_inv = (const u16 *)ctx->hd_inv_addr;
    const u8 *hd_fwd = (const u8 *)ctx->hd_fwd_addr;
    const u8 *sig_c = ctx->sig_coarse;
    const u8 *sig_f = ctx->sig_fine;
    if (!fine_tile || !coarse_tile || !hd_inv || !hd_fwd) return 0u;

    /* Unique per-shot 2D phase + orientation flip seeded from shot counter + frame signature */
    u32 seq = ++ctx->shot_seq;
    u32 sample_off = ((h >> 1) * stride) + ((w >> 1) & ~3u);
    u32 px_sig = *(const u32 *)(ycc + sample_off);
    u32 seed = mix32(seq ^ px_sig ^ (mode * 0x9E3779B9u));

    u32 fox0 = seed & 63u;
    u32 foy0 = (seed >> 6) & 63u;
    u32 cox0 = (seed >> 12) & 63u;
    if (cox0 >= COARSE_PERIOD) cox0 -= COARSE_PERIOD;
    u32 coy0 = (seed >> 18) & 63u;
    if (coy0 >= COARSE_PERIOD) coy0 -= COARSE_PERIOD;
    u32 flip_f = (seed >> 24) & 1u;
    u32 flip_c = (seed >> 25) & 1u;
    u32 pairs = w >> 1;

    u32 cy = coy0;
    for (y = 0u; y < h; y++) {
        u32 *row32 = (u32 *)(ycc + y * stride);
        u32 yf = (y >> clump_shift);
        u32 fy = (yf + foy0) & 63u;
        if (flip_f) fy = 63u - fy;
        const s8 *frow = fine_tile + (fy << 6);

        if ((y & 1u) == 0u && y != 0u) {
            if (++cy >= COARSE_PERIOD) cy = 0u;
        }
        u32 cy_eff = flip_c ? (COARSE_PERIOD - 1u - cy) : cy;
        const s8 *crow = coarse_tile + (cy_eff * COARSE_PERIOD);

        u32 fx = fox0;
        u32 cx = cox0;

        for (x = 0u; x < pairs; x++) {
            u32 word = row32[x];
            u32 y0 = word & 0xFFu;
            u32 y1 = (word >> 8) & 0xFFu;

            s32 c_val = (s32)crow[cx];
            s32 c_drv = c_val * amp_c;

            s32 f0, f1;
            if (clump_shift) {
                f0 = (s32)frow[fx & 63u];
                f1 = f0;
            } else {
                f0 = (s32)frow[fx & 63u];
                f1 = (s32)frow[(fx + 1u) & 63u];
            }

            /* Optical density perturbation -> C-inf print H&D S-curve */
            s32 dd0 = (c_drv * (s32)sig_c[y0] + f0 * amp_f * (s32)sig_f[y0] + 32768) >> 16;
            u32 ny0 = (u32)hd_fwd[clamp_d((s32)hd_inv[y0] + dd0)];

            s32 dd1 = (c_drv * (s32)sig_c[y1] + f1 * amp_f * (s32)sig_f[y1] + 32768) >> 16;
            u32 ny1 = (u32)hd_fwd[clamp_d((s32)hd_inv[y1] + dd1)];

            u32 cb = (word >> 16) & 0xFFu;
            u32 cr = (word >> 24) & 0xFFu;
            if (chroma_k) {
                /* Zero-bias symmetric rounding for subtle shadow dye cloud */
                s32 sc_m = ((s32)sig_c[y0] + (s32)sig_c[y1]) >> 1;
                s32 num = c_val * chroma_k * sc_m;
                s32 dc = (num >= 0) ? ((num + 32768) >> 16) : -(((-num) + 32768) >> 16);
                if (dc) {
                    cb = (u32)clamp8((s32)cb - dc);
                    cr = (u32)clamp8((s32)cr + dc);
                }
            }

            row32[x] = ny0 | (ny1 << 8) | (cb << 16) | (cr << 24);
            n_touched += 2u;

            fx += clump_shift ? 1u : 2u;
            if (++cx >= COARSE_PERIOD) cx = 0u;
        }
    }
    return n_touched;
}
