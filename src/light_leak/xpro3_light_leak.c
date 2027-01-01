/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * X-Pro3 v2.00 Multi-Morphology 35mm Photochemical Light Leak Engine
 *
 * Operates in-place on X-Pro3's packed YCbCr 4:2:2 buffer ([Y0, Y1, Cb, Cr] per u32)
 * right before hardware JPEG encoding (HOOK_JPEG_ENCODE = 0x02023AA8).
 * Works across ALL aspect ratios (3:2 / 16:9 / 1:1 / 4:3 / 65:24) and ALL
 * film simulations (stock + custom 7 slots + physical halation), leaving .RAF untouched.
 *
 * 6 genuinely distinct physical 35mm camera light-leak morphologies x 4 palettes:
 *   Morph 0: Hinge Curtain + Meandering Caustic Filament (back-door hinge gap leak)
 *   Morph 1: Organic Corner Soft Bloom (zero harsh edges, soft lens/seal corner glow)
 *   Morph 2: First-of-the-Roll Edge Fire Burn (incandescent frame-edge fire tongue)
 *   Morph 3: Top/Bottom 35mm Sprocket Bleed (2..4 undulating edge flame lobes)
 *   Morph 4: Oblique Diagonal Sun Streak (20..42 deg dual-layer cinematic flare veil)
 *   Morph 5: Subtle Dual-Edge Darkbox Whisper (ultra-restrained low-key framing fog)
 *
 * 4 Menu Styles (0 = default RANDOM MIX):
 *   0 = RANDOM MIX  (all 6 morphologies x 4 palettes)
 *   1 = HINGE SLIT  (Morph 0 Hinge Curtain + Caustic)
 *   2 = SOFT FLARE  (Morph 1 Corner Bloom / Morph 4 Diagonal / Morph 5 Whisper)
 *   3 = BURN SPROCK (Morph 2 Roll-Head Burn / Morph 3 Sprocket Bleed)
 */

typedef unsigned char u8;
typedef unsigned short u16;
typedef short s16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef int s32;

#ifdef HOST_PREVIEW
typedef unsigned long long uaddr;
#define NOINLINE
#else
typedef unsigned int uaddr;
#define NOINLINE __attribute__((noinline))
#endif

#define LEAK_MAGIC 0x4C45414Bu /* 'LEAK' */

typedef struct __attribute__((packed, aligned(4))) {
    u32 magic;             /* 0x4C45414B 'LEAK' */
    uaddr srgb2lin_addr;   /* u16[256] shared from HalCtx */
    uaddr lin2srgb_fine;   /* u8[257]  shared from HalCtx */
    uaddr lin2srgb_coarse; /* u8[961]  shared from HalCtx */
    uaddr sin_tbl_addr;    /* s16[256] Q14 sin(2*pi*i/256) */
    uaddr exp_tbl_addr;    /* u16[256] Q16 exp(-5.5 * i / 255) */
    uaddr ramp_tbl_addr;   /* u16[4 * 3 * 64]: 4 palettes (Ruby-Red, Warm-Amber, Expired-Mag, Dusk-Rose) */
    u32 reserved;
} LeakCtx;

typedef struct {
    const LeakCtx *ctx;
    const s16 *sin_t;
    const u16 *exp_t;
    const u16 *ramp_b0;
    u32 rng;
    u32 morph;
    u32 blue_absorb;
    u32 w_a[4];
    u32 inv[4];
    u32 ph[5];
    s32 p0, p1, p2, p3;
    u32 f1, f2, curl_a;
    s32 xe, xc;
} LeakState;

static NOINLINE s32 clamp8(s32 v) {
    return v < 0 ? 0 : (v > 255 ? 255 : v);
}

static NOINLINE u32 xorshift32(u32 *s) {
    u32 x = *s;
    if (x == 0u) x = 0x6D2B79F5u;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *s = x;
    return x;
}

static NOINLINE u32 rand_range(LeakState *st, u32 lo, u32 hi) {
    return lo + (u32)(((u64)xorshift32(&st->rng) * (u64)(hi - lo + 1u)) >> 32);
}

static NOINLINE u32 udiv_u32(u32 n, u32 d) {
    u32 q = 0u, r = 0u;
    for (s32 i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> (u32)i) & 1u);
        if (r >= d) {
            r -= d;
            q |= 1u << (u32)i;
        }
    }
    return q;
}

static NOINLINE s32 sin_q14(u32 phase_q16, const LeakState *st) {
    u32 p = phase_q16 & 0xFFFFu;
    u32 idx = p >> 8;
    s32 a = (s32)st->sin_t[idx];
    return a + ((((s32)st->sin_t[(idx + 1u) & 0xFFu] - a) * (s32)(p & 0xFFu)) >> 8);
}

static NOINLINE s32 eval_wave(u32 t_q16, u32 phase, u32 freq, s32 amp, const LeakState *st) {
    return (sin_q14(phase + ((t_q16 * freq) >> 8), st) * amp) >> 14;
}

static NOINLINE u32 exp_decay_q16(u32 u_q12, const LeakState *st) {
    if (u_q12 >= 4096u) return 0u;
    u32 scaled = u_q12 * 255u;
    u32 idx = scaled >> 12;
    if (idx >= 255u) return 0u;
    u32 a = (u32)st->exp_t[idx];
    return a - (((a - (u32)st->exp_t[idx + 1u]) * (scaled & 4095u)) >> 12);
}

static NOINLINE u32 exp_inv(u32 x, u32 inv, const LeakState *st) {
    return exp_decay_q16((x * inv) >> 4, st);
}

static NOINLINE u32 gauss_q16(s32 d, u32 inv_w_q16, const LeakState *st) {
    u32 ad = (d < 0) ? (u32)(-d) : (u32)d;
    u32 t_q12 = (ad * inv_w_q16) >> 4;
    if (t_q12 >= 4096u) return 0u;
    return exp_decay_q16((t_q12 * t_q12) >> 12, st);
}

static NOINLINE s32 screen_chan_srgb(u32 base_lin, u32 leak_lin, const LeakCtx *ctx) {
    u32 lv = base_lin + ((((65535u - base_lin) * (leak_lin >> 1)) + 16384u) >> 15);
    if (lv >= 65535u) return 255;
    const u8 *t;
    u32 idx, f, sh;
    if (lv < 4096u) {
        t = (const u8 *)ctx->lin2srgb_fine;
        idx = lv >> 4; f = lv & 15u; sh = 4u;
    } else {
        u32 off = lv - 4096u;
        t = (const u8 *)ctx->lin2srgb_coarse;
        idx = off >> 6; f = off & 63u; sh = 6u;
    }
    u32 m = 1u << sh;
    return (s32)((t[idx] * (m - f) + t[idx + 1u] * f + (m >> 1)) >> sh);
}

static NOINLINE u32 blend_leak_cell(u32 *cell, u32 etot, u32 ph_g, const LeakState *st) {
    ph_g ^= ph_g >> 15;
    ph_g *= 0x85EBCA6Bu;
    s32 eg = (s32)etot + (((s32)etot * ((s32)(ph_g & 31u) - 16)) >> 8);
    if (eg <= 96) return 0u;
    u32 ec = (eg > 65535) ? 65535u : (u32)eg;

    /* Evaluate all 3 RGB linear ramp channels sharing a single index/fraction */
    u32 lrgb[3];
    u32 pos = ec * 63u;
    u32 idx = (ec >= 65535u) ? 63u : (pos >> 16);
    u32 frac = (ec >= 65535u) ? 0u : ((pos >> 8) & 255u);
    const u16 *rp = st->ramp_b0;
#ifdef __clang__
#pragma clang loop unroll(disable)
#endif
    for (u32 c = 0u; c < 3u; c++, rp += 64u) {
        u32 a = (u32)rp[idx];
        lrgb[c] = (idx >= 63u) ? a : (a + ((((u32)rp[idx + 1u] - a) * frac + 128u) >> 8));
    }
    if ((lrgb[0] | lrgb[1] | lrgb[2]) == 0u) return 0u;

    u32 b_keep = 256u - (((ec >> 8) * st->blue_absorb) >> 8);
    if (b_keep < 96u) b_keep = 96u;

    const LeakCtx *ctx = st->ctx;
    const u16 *srgb2l = (const u16 *)ctx->srgb2lin_addr;
    u32 word = *cell;
    s32 cb = (s32)((word >> 16) & 0xFFu) - 128;
    s32 cr = (s32)((word >> 24) & 0xFFu) - 128;
    s32 dR = (359 * cr + 128) >> 8;
    s32 dG = (88 * cb + 183 * cr - 128) >> 8;
    s32 dB = (454 * cb + 128) >> 8;

    s32 sR = 0, sG = 0, sB = 0;
    u32 out = 0u;
#ifdef __clang__
#pragma clang loop unroll(disable)
#endif
    for (u32 i = 0u; i < 2u; i++) {
        s32 yv = (s32)((word >> (i << 3)) & 0xFFu);
        s32 r = screen_chan_srgb(srgb2l[(u32)clamp8(yv + dR)], lrgb[0], ctx);
        s32 g = screen_chan_srgb(srgb2l[(u32)clamp8(yv - dG)], lrgb[1], ctx);
        s32 b = screen_chan_srgb(((u32)srgb2l[(u32)clamp8(yv + dB)] * b_keep) >> 8, lrgb[2], ctx);
        sR += r; sG += g; sB += b;
        out |= (u32)clamp8((77 * r + 150 * g + 29 * b + 128) >> 8) << (i << 3);
    }
    s32 ncb = clamp8(128 + ((-43 * sR - 85 * sG + 128 * sB + 256) >> 9));
    s32 ncr = clamp8(128 + ((128 * sR - 107 * sG - 21 * sB + 256) >> 9));
    *cell = out | ((u32)ncb << 16) | ((u32)ncr << 24);
    return 1u;
}

static NOINLINE u32 pick4(u32 r, u32 thr, u32 vals) {
    for (u32 i = 0u; i < 3u; i++) {
        if (r < ((thr >> (i << 3)) & 0xFFu)) return (vals >> (i << 2)) & 0xFu;
    }
    return (vals >> 12) & 0xFu;
}

static NOINLINE void init_morph(LeakState *c, u32 w_sc) {
    u32 morph = c->morph;
    for (u32 i = 0u; i < 5u; i++) c->ph[i] = xorshift32(&c->rng) & 0xFFFFu;
    for (u32 i = 0u; i < 4u; i++) c->w_a[i] = 1000u;
    u32 sc_mask = 1u;

    if (morph == 0u) {
        c->w_a[0] = rand_range(c, 88u, 160u) << 3;
        c->w_a[1] = rand_range(c, 76u, 140u);
        c->w_a[2] = rand_range(c, 28u, 48u);
        c->w_a[3] = rand_range(c, 130u, 220u);
        sc_mask = 0xFu;
        c->p0 = (s32)(rand_range(c, 28u, 110u) << 3);
        c->p1 = (s32)(((rand_range(c, 60u, 102u) << 3) * w_sc) >> 8);
        c->p2 = (s32)rand_range(c, 0u, 120u) - 60;
        c->p3 = (s32)((rand_range(c, 85u, 175u) * w_sc) >> 8);
        c->f1 = rand_range(c, 130u, 245u);
        c->f2 = rand_range(c, 88u, 155u) << 2;
        c->curl_a = (rand_range(c, 90u, 215u) * w_sc) >> 8;
    } else if (morph == 1u || morph == 5u) {
        c->w_a[0] = rand_range(c, (morph == 1u) ? 81u : 44u, (morph == 1u) ? 138u : 80u) << 4;
        c->w_a[1] = rand_range(c, 88u, 156u) << 4;
    } else if (morph == 2u) {
        c->w_a[0] = rand_range(c, 85u, 156u) << 3;
    } else if (morph == 3u) {
        c->w_a[0] = rand_range(c, 80u, 155u) << 3;
        sc_mask = 0u;
        c->p0 = (s32)rand_range(c, 2u, 4u);
    } else {
        c->w_a[0] = rand_range(c, 58u, 118u) << 3;
        u32 ang = rand_range(c, 10u, 44u);
        c->p0 = sin_q14((ang + 64u) << 8, c) >> 6;
        c->p1 = sin_q14(ang << 8, c) >> 6;
        c->p2 = (s32)(rand_range(c, 28u, 240u) << 3);
    }
    for (u32 i = 0u; i < 4u; i++) {
        if ((sc_mask >> i) & 1u) c->w_a[i] = (c->w_a[i] * w_sc) >> 8;
        c->inv[i] = udiv_u32(65536u, c->w_a[i]);
    }
}

static NOINLINE u32 eval_morph_energy(u32 u, u32 v, const LeakState *c) {
    u32 m = c->morph;
    if (m == 0u) {
        s32 de = (s32)u - c->xe;
        s32 dc = (s32)u - c->xc;
        u32 body;
        if (de < 0) {
            body = gauss_q16(de, c->inv[1], c);
        } else {
            u32 mdec = exp_inv((u32)de, (c->inv[0] * 155u) >> 8, c);
            s32 st_amp = (de < 128) ? ((de * 18) >> 7) : 18;
            s32 st = sin_q14(c->ph[4] + ((u32)de * 84u), c) * st_amp;
            body = (mdec * (u32)(256 + (st >> 14))) >> 8;
        }
        u32 curt = (body * 184u) >> 8;
        u32 caus = (((gauss_q16(dc, c->inv[2], c) * 162u
                    + gauss_q16(dc, c->inv[3], c) * 116u) >> 8) * 204u) >> 8;
        return curt + caus - (((curt >> 1) * (caus >> 1)) >> 15);
    }
    if (m == 1u) {
        u32 nx = (u * c->inv[0]) >> 4;
        u32 ny = (v * c->inv[1]) >> 4;
        if (nx >= 8192u || ny >= 8192u) return 0u;
        u32 r2 = ((nx * nx) + (ny * ny)) >> 12;
        s32 wob = sin_q14(c->ph[0] + ((u + v) * 9u), c) * 18
                + sin_q14(c->ph[1] + (u * 17u) - (v * 11u), c) * 10;
        s32 r2w = (s32)r2 + (wob >> 7);
        if (r2w < 0) r2w = 0;
        return (exp_decay_q16((u32)r2w, c) * 104u
              + exp_decay_q16((u32)((r2w * 115u) >> 8), c) * 78u) >> 8;
    }
    if (m == 2u) {
        s32 db = (s32)u - c->xe;
        if (db <= 0) {
            u32 g = gauss_q16(db, c->inv[0], c);
            return 56319u + (((65535u - g) * 9216u) >> 16);
        }
        return (gauss_q16(db, (c->inv[0] * 3u) >> 1, c) * 145u
              + gauss_q16(db, (c->inv[0] * 3u) >> 2, c) * 75u) >> 8;
    }
    if (m == 3u) {
        s32 ls = sin_q14(c->ph[0] + ((u * ((u32)c->p0 << 8)) >> 4), c);
        s32 es = sin_q14(c->ph[1] + (u * 12u), c);
        s32 ai = 152 + ((ls * 88 + es * 24) >> 14);
        if (ai <= 24) return 0u;
        u32 ax = (u32)ai;
        u32 sd = (ax < 340u) ? (360u - ax) : 20u;
        return (exp_decay_q16((((v * c->inv[0]) >> 4) * sd) >> 7, c) * ax) >> 8;
    }
    if (m == 4u) {
        s32 dd = ((((s32)u * c->p0) + ((s32)v * c->p1)) >> 8)
               - c->p2 + (sin_q14(c->ph[2] + (v << 4) + (u << 3), c) >> 8);
        u32 gm = gauss_q16(dd, c->inv[0], c);
        u32 gs = gauss_q16(dd - (s32)(c->w_a[0] >> 1), c->inv[0] >> 1, c);
        u32 yf = (u32)(196 + (sin_q14(c->ph[3] + (v * 14u), c) >> 8));
        return (((gm * 175u + gs * 96u) >> 8) * yf) >> 8;
    }
    /* Morph 5: Subtle Dual-Edge Darkbox Whisper */
    u32 el = exp_inv(u, c->inv[0], c);
    u32 er = exp_inv(4096u - u, c->inv[0], c);
    u32 et = exp_inv(v, c->inv[1], c);
    u32 wb = (u32)(220 + (sin_q14(c->ph[0] + (v * 20u), c) >> 9));
    return (((el * 135u + er * 92u + et * 68u) >> 8) * wb) >> 8;
}

#ifndef HOST_PREVIEW
__attribute__((section(".text.entry")))
#endif
u32 xpro3_light_leak_ycc422(
    uaddr ycc_addr, u32 w_px, u32 h_px, u32 stride,
    const LeakCtx *ctx, u32 mode, u32 style, u32 seed
) {
    if (!ctx || ctx->magic != LEAK_MAGIC || !ycc_addr || mode == 0u || mode > 4u) return 0u;
    if (((ycc_addr | stride) & 3u) || (w_px & 1u)) return 0u;
    if (w_px < 64u || h_px < 48u || w_px > 8000u || h_px > 6000u || stride < (w_px << 1)) return 0u;

    /* Pure seed-driven RNG (100% identical hit/miss, morphology, palette, flip across 160/640/Main) */
    LeakState st;
    st.ctx = ctx;
    st.sin_t = (const s16 *)ctx->sin_tbl_addr;
    st.exp_t = (const u16 *)ctx->exp_tbl_addr;

    st.rng = seed ^ 0xA511E9B3u;
    xorshift32(&st.rng);
    xorshift32(&st.rng);

    u32 prob = (mode == 4u) ? 100u : ((mode == 2u) ? 70u : 35u);
    if (rand_range(&st, 0u, 99u) >= prob) return 0u;

    u32 master_gain = (rand_range(&st, 232u, 276u) * ((mode == 1u) ? 155u : ((mode == 2u) ? 176u : 256u))) >> 8;

    u32 morph, pal;
    u32 rp = rand_range(&st, 0u, 99u);
    u32 r2 = rand_range(&st, 0u, 99u);
#ifdef HOST_PREVIEW
    if (style >= 16u) {
        morph = style & 7u;
        pal = (style >> 4) & 3u;
    } else
#endif
    {
        u32 sm = style & 3u;
        if (sm == 0u) {
            morph = (rp < 60u) ? pick4(rp, 0x003C2A16u, 0x0401u) : pick4(rp, 0x0064594Cu, 0x0523u);
            pal   = pick4(r2, 0x0058482Cu, 0x2310u);
        } else if (sm == 1u) {
            morph = 0u;
            pal   = pick4(rp, 0x00645846u, 0x0210u);
        } else if (sm == 2u) {
            morph = pick4(rp, 0x00644E2Au, 0x0541u);
            pal   = pick4(r2, 0x0064502Du, 0x0301u);
        } else {
            morph = (rp < 52u) ? 2u : 3u;
            pal   = pick4(r2, 0x00644E32u, 0x0120u);
        }
    }

    st.morph = morph;
    st.ramp_b0 = (const u16 *)ctx->ramp_tbl_addr + (pal & 3u) * 192u;
    st.blue_absorb = (0x481C7084u >> ((pal & 3u) << 3)) & 0xFFu;
    u32 flip_x = xorshift32(&st.rng) & 1u;
    u32 flip_y = xorshift32(&st.rng) & 1u;
    init_morph(&st, (w_px > (h_px << 1)) ? 192u : 256u);

    u32 inv_w_q24 = udiv_u32(16777216u + (w_px >> 1), w_px);
    u32 inv_h_q16 = udiv_u32(65536u + (h_px >> 1), h_px);
    u32 blended_pairs = 0u;

    for (u32 y = 0u; y < h_px; y++) {
        u32 y_q16 = y * inv_h_q16;
        if (y_q16 > 65535u) y_q16 = 65535u;
        u32 v = flip_y ? (4096u - (y_q16 >> 4)) : (y_q16 >> 4);
        u32 v_q16 = v << 4;
        s32 v_ctr = (s32)v - 2048;

        if ((morph == 3u && v > st.w_a[0] * 3u) || (morph == 1u && v > st.w_a[1] * 3u)) continue;

        u32 row_gain = master_gain;
        s32 u_lo = 0, u_hi = 4096;
        if (morph == 0u) {
            st.xe = st.p0 + ((st.p2 * v_ctr) >> 11) + eval_wave(v_q16, st.ph[1], 240u, 12, &st);
            u32 t3 = (((v * v) >> 12) * v) >> 12;
            st.xc = st.xe + st.p1
                  + eval_wave(v_q16, st.ph[0], st.f1, st.p3, &st)
                  + eval_wave(v_q16, st.ph[1], st.f2, st.p3 >> 2, &st)
                  + (s32)((t3 * st.curl_a) >> 12);
            s32 ym = eval_wave(v_q16, st.ph[3], 190u, 28, &st);
            u32 ep = (v_ctr < 0) ? (u32)(-v_ctr) : (u32)v_ctr;
            row_gain = (master_gain * (u32)(206 + ym + (s32)((ep * 50u) >> 11))) >> 8;
            u_lo = st.xe - (s32)(st.w_a[1] * 3u);
            u_hi = st.xe + (s32)(st.w_a[0] * 3u);
            s32 u_hc = st.xc + (s32)(st.w_a[3] * 3u);
            if (u_hc > u_hi) u_hi = u_hc;
        } else if (morph == 1u) {
            u_hi = (s32)(st.w_a[0] * 3u);
        } else if (morph == 2u) {
            u32 bw = st.w_a[0];
            st.xe = (s32)(bw >> 1)
                  + eval_wave(v_q16, st.ph[0], 180u, (s32)(bw >> 2), &st)
                  + eval_wave(v_q16, st.ph[1], 480u, (s32)(bw >> 4), &st);
            if (st.xe < 120) st.xe = 120;
            u_hi = st.xe + (s32)(bw << 1);
        }
        if (u_lo < 0) u_lo = 0;
        if (u_hi > 4096) u_hi = 4096;
        if (flip_x) {
            s32 t = 4096 - u_hi;
            u_hi = 4096 - u_lo;
            u_lo = t;
        }

        u32 x0_px = (((u32)u_lo * w_px) >> 12) & ~1u;
        u32 x1_px = ((((u32)u_hi * w_px + 4095u) >> 12) + 1u) & ~1u;
        if (x1_px > w_px) x1_px = w_px;

        u32 *row_u32 = (u32 *)(ycc_addr + y * stride);
        u32 y_hash = (y * 0x45D9F3Bu) ^ st.rng;

        for (u32 x = x0_px; x + 1u < x1_px; x += 2u) {
            u32 x_q12 = (x * inv_w_q24) >> 12;
            if (x_q12 > 4096u) x_q12 = 4096u;
            u32 u = flip_x ? (4096u - x_q12) : x_q12;
            u32 etot = eval_morph_energy(u, v, &st);
            if (etot < 112u) continue;
            etot = (etot * row_gain) >> 8;
            if (etot < 112u) continue;
            blended_pairs += blend_leak_cell(&row_u32[x >> 1], etot, y_hash ^ (x * 0x27D4EB2Du), &st);
        }
    }
    return blended_pairs;
}
