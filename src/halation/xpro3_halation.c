/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * X-Pro3 v2.00 Physical Red Halation Filter (v3: 16-bit LUT + Area-Conserving Multi-Bounce)
 *
 * Operates in-place on X-Pro3's packed YCbCr 4:2:2 buffer ([Y0, Y1, Cb, Cr] per u32)
 * right before hardware JPEG encoding (HOOK_JPEG_ENCODE = 0x02023AA8).
 *
 * Design highlights:
 * 1. 16-bit linear hal_lut (u16[3*512], 0..65535) with 4-bit fractional lerp + smooth quadratic toe:
 *    eliminates shadow stair-step contour rings and outer falloff cliffs.
 * 2. True area-conserving average (avg only, zero max inflation) on both narrow (<=640) & wide (<=144)
 *    grids: prevents small stopped-down pinpoint LEDs from saturating into oversized red discs.
 * 3. Compact APS-C multi-bounce radii (r=1 1-pass mid + 3-pass tail):
 *    ~14px tight amber core / ~36px main scarlet ring / ~62px soft crimson tail (~132px cutoff).
 * 4. Background luminance contrast gate (atten = 256 - ((max(R_s, G_s) * bg_k) >> 8)) + DIR blue inhibition:
 *    preserves crisp crimson glow against night shadows while avoiding muddy sprawl over bright walls/skin.
 */

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long long u64;
typedef int s32;

#define HAL_E_MAX      16384u
#define HAL_LUT_N      512u
#define HAL_WIDE_MAX_W 144u
#define HAL_WIDE_MAX_H 96u
#define HAL_NARR_MAX_W 640u

typedef struct __attribute__((packed, aligned(4))) {
    u32 magic;             /* 0x48414C39 'HAL9' */
    u32 lut_addr;          /* u16 lut[3 * 512]: [0..511]=R, [512..1023]=G, [1024..1535]=B (0..65535) */
    u32 light_addr;        /* u16 light[256] (0..16384) */
    u32 srgb2lin_addr;     /* u16 srgb2lin[256] (0..65535) */
    u32 lin2srgb_fine;     /* u8[257] for 0..4096 step 16 */
    u32 lin2srgb_coarse;   /* u8[961] for 4096..65536 step 64 */
    u32 scratch_addr;      /* <= 77,824 B (HAL_SCRATCH_BASE = 0x00D8A000..0x00D9D000) */
    u16 wide_mid_passes;   /* passes of r=1 box blur on wide mid grid (default 1) */
    u16 wide_tail_passes;  /* total passes of r=1 box blur on wide tail grid (default 3 -> +2 extra) */
    u16 gain;              /* 16-bit Q8 LUT gain (e.g. 704 = ~5.5x full-scale normalization) */
    u16 dir_k;             /* Q8 packed: low byte=DIR blue inhibit (67), high byte=bg_atten_k (110) */
} HalCtx;

static inline s32 clamp8(s32 v) {
    return v < 0 ? 0 : (v > 255 ? 255 : v);
}

static inline u32 clamp_e(u32 v) {
    return v > HAL_E_MAX ? HAL_E_MAX : v;
}

static u32 udiv_u32(u32 n, u32 d) {
    u32 q = 0u, r = 0u;
    s32 i;
    if (d == 0u) return 0u;
    for (i = 31; i >= 0; i--) {
        r = (r << 1) | ((n >> (u32)i) & 1u);
        if (r >= d) {
            r -= d;
            q |= 1u << (u32)i;
        }
    }
    return q;
}

static inline s32 grid_coord_q8(u32 pos, u32 f, u32 recip_q16) {
    if (f <= 1u) return (s32)(pos << 8);
    u32 num = (pos << 8) + 128u;
    s32 v = (s32)(((u64)num * (u64)recip_q16) >> 16) - 128;
    return v < 0 ? 0 : v;
}

static inline u8 lin_to_srgb_u8(u32 lv, const u8 *fine, const u8 *coarse) {
    if (lv >= 65535u) return 255u;
    if (lv < 4096u) {
        u32 idx = lv >> 4;
        u32 f = lv & 15u;
        u32 a = fine[idx], b = fine[idx + 1u];
        return (u8)(((a * (16u - f) + b * f + 8u) >> 4));
    } else {
        u32 off = lv - 4096u;
        u32 idx = off >> 6;
        u32 f = off & 63u;
        u32 a = coarse[idx], b = coarse[idx + 1u];
        return (u8)(((a * (64u - f) + b * f + 32u) >> 6));
    }
}

static void box1_1d(u16 *v, u32 n, u32 step, u16 *tmp) {
    u32 i;
    if (n < 2u) return;
    for (i = 0u; i < n; i++) tmp[i] = v[i * step];
    /* Exact /3 rounded via * 21846 >> 16 (65538/65536 * 1/3, error 0 for <=16384*3) */
    v[0] = (u16)(((2u * (u32)tmp[0] + (u32)tmp[1]) * 21846u + 32768u) >> 16);
    for (i = 1u; i + 1u < n; i++) {
        u32 s = (u32)tmp[i - 1u] + (u32)tmp[i] + (u32)tmp[i + 1u];
        v[i * step] = (u16)((s * 21846u + 32768u) >> 16);
    }
    v[(n - 1u) * step] = (u16)((((u32)tmp[n - 2u] + 2u * (u32)tmp[n - 1u]) * 21846u + 32768u) >> 16);
}

static void spread_r1_passes(u16 *v, u32 sw, u32 sh, u32 passes, u16 *tmp) {
    for (u32 p = 0u; p < passes; p++) {
        for (u32 y = 0u; y < sh; y++) box1_1d(v + y * sw, sw, 1u, tmp);
        for (u32 x = 0u; x < sw; x++) box1_1d(v + x, sh, sw, tmp);
    }
}

static inline u32 sample_y_r_light(s32 y, s32 cr_offset, const u16 *light) {
    s32 r = y + cr_offset;
    s32 v = (r > y) ? r : y;
    if (v > 255) v = 255;
    if (v < 0) v = 0;
    return (u32)light[v];
}

static inline u32 eval_lut16(u32 e, u32 gain, const u16 *lut) {
    u32 q4 = (e * gain) >> 8;
    u32 idx = q4 >> 4;
    if (idx >= HAL_LUT_N - 1u) return (u32)lut[HAL_LUT_N - 1u];
    u32 f = q4 & 15u;
    u32 a = (u32)lut[idx];
    u32 b = (u32)lut[idx + 1u];
    return (a * (16u - f) + b * f + 8u) >> 4;
}

/* Horizontal 7-tap [1,3,6,7,6,3,1]/27 filtered narrow row with exact area-conserving average. */
static u16 build_narrow_hrow(
    const u8 *ycc_base, u32 w_px, u32 h_px, u32 stride,
    u32 ny, u32 fn, u32 nw, u32 y_step,
    const u16 *light, const u32 *recip_cnt, u32 *acc_b, u16 *cnt_b, u16 *raw_n, u16 *ring_row
) {
    u32 y0 = ny * fn;
    u32 y1 = y0 + fn;
    u32 x, bx, any = 0u;
    u16 row_max = 0u;
    if (y1 > h_px) y1 = h_px;

    for (bx = 0u; bx < nw; bx++) {
        acc_b[bx] = 0u;
        cnt_b[bx] = 0u;
    }

    u32 lim_u32 = w_px >> 1;
    if (fn == 1u) {
        for (u32 yy = y0; yy < y1; yy += y_step) {
            const u32 *row_w = (const u32 *)(ycc_base + yy * stride);
            for (u32 xw = 0u; xw < lim_u32; xw++) {
                u32 word = row_w[xw];
                s32 cr = (s32)((word >> 24) & 0xFFu) - 128;
                s32 cr_off = (91881 * cr + 32768) >> 16;
                u32 l0 = sample_y_r_light((s32)(word & 0xFFu), cr_off, light);
                u32 l1 = sample_y_r_light((s32)((word >> 8) & 0xFFu), cr_off, light);
                u32 px = xw << 1;
                acc_b[px] += l0; cnt_b[px]++;
                acc_b[px + 1u] += l1; cnt_b[px + 1u]++;
                if ((l0 | l1) != 0u) any = 1u;
            }
        }
    } else {
        /* Contiguous sequential u32 scan across every pixel pair (never skips narrow vertical hairlines) */
        for (u32 yy = y0; yy < y1; yy += y_step) {
            const u32 *row_w = (const u32 *)(ycc_base + yy * stride);
            u32 bin = 0u, next_px = fn;
            for (u32 xw = 0u; xw < lim_u32; xw++) {
                u32 px = xw << 1;
                while (px >= next_px) { bin++; next_px += fn; }
                if (bin >= nw) break;
                u32 word = row_w[xw];
                s32 cr = (s32)((word >> 24) & 0xFFu) - 128;
                s32 cr_off = (91881 * cr + 32768) >> 16;
                u32 l0 = sample_y_r_light((s32)(word & 0xFFu), cr_off, light);
                u32 l1 = sample_y_r_light((s32)((word >> 8) & 0xFFu), cr_off, light);
                u32 lv = (l0 + l1) >> 1;
                cnt_b[bin]++;
                if (lv != 0u) {
                    any = 1u;
                    acc_b[bin] += lv;
                }
            }
        }
    }

    if (!any) {
        for (x = 0u; x < nw; x++) ring_row[x] = 0u;
        return 0u;
    }

    for (bx = 0u; bx < nw; bx++) {
        u32 a = acc_b[bx];
        if (a == 0u) {
            raw_n[bx] = 0u;
            continue;
        }
        u32 c = cnt_b[bx];
        u32 avg = (c == 1u) ? a : ((c <= 64u) ? ((u32)(((u64)a * (u64)recip_cnt[c]) >> 16)) : udiv_u32(a, c));
        raw_n[bx] = (u16)clamp_e(avg);
    }

    /* Exact 3-pass r=1 horizontal box = [1, 3, 6, 7, 6, 3, 1] * 1214 >> 15 */
    for (x = 0u; x < nw; x++) {
        s32 ix = (s32)x;
        u32 i_m3 = (ix - 3 < 0) ? 0u : (u32)(ix - 3);
        u32 i_m2 = (ix - 2 < 0) ? 0u : (u32)(ix - 2);
        u32 i_m1 = (ix - 1 < 0) ? 0u : (u32)(ix - 1);
        u32 i_p1 = (x + 1u >= nw) ? (nw - 1u) : (x + 1u);
        u32 i_p2 = (x + 2u >= nw) ? (nw - 1u) : (x + 2u);
        u32 i_p3 = (x + 3u >= nw) ? (nw - 1u) : (x + 3u);
        u32 acc = (u32)raw_n[i_m3]
                + 3u * (u32)raw_n[i_m2]
                + 6u * (u32)raw_n[i_m1]
                + 7u * (u32)raw_n[x]
                + 6u * (u32)raw_n[i_p1]
                + 3u * (u32)raw_n[i_p2]
                + (u32)raw_n[i_p3];
        u32 v = (acc * 1214u) >> 15;
        if (v > HAL_E_MAX) v = HAL_E_MAX;
        ring_row[x] = (u16)v;
        if ((u16)v > row_max) row_max = (u16)v;
    }
    return row_max;
}

static u16 eval_vertical_fir(const u16 *ring, u32 nw, u32 nh, u32 ny, u16 *dst) {
    u32 cm3 = (ny < 3u) ? 0u : (ny - 3u);
    u32 cm2 = (ny < 2u) ? 0u : (ny - 2u);
    u32 cm1 = (ny < 1u) ? 0u : (ny - 1u);
    u32 cp1 = (ny + 1u >= nh) ? (nh - 1u) : (ny + 1u);
    u32 cp2 = (ny + 2u >= nh) ? (nh - 1u) : (ny + 2u);
    u32 cp3 = (ny + 3u >= nh) ? (nh - 1u) : (ny + 3u);
    const u16 *pm3 = &ring[(cm3 & 7u) * nw], *pm2 = &ring[(cm2 & 7u) * nw], *pm1 = &ring[(cm1 & 7u) * nw];
    const u16 *pz  = &ring[(ny  & 7u) * nw];
    const u16 *pp1 = &ring[(cp1 & 7u) * nw], *pp2 = &ring[(cp2 & 7u) * nw], *pp3 = &ring[(cp3 & 7u) * nw];
    u16 mx = 0u;
    for (u32 i = 0u; i < nw; i++) {
        u32 v = (((u32)pm3[i] + 3u * (u32)pm2[i] + 6u * (u32)pm1[i] + 7u * (u32)pz[i]
                + 6u * (u32)pp1[i] + 3u * (u32)pp2[i] + (u32)pp3[i]) * 1214u) >> 15;
        if (v > HAL_E_MAX) v = HAL_E_MAX;
        dst[i] = (u16)v;
        if ((u16)v > mx) mx = (u16)v;
    }
    return mx;
}

__attribute__((section(".text.entry")))
u32 xpro3_halate_ycc422(u32 ycc_addr, u32 w_px, u32 h_px, u32 stride, const HalCtx *ctx) {
    if (!ctx || ctx->magic != 0x48414C39u) return 0u;
    if (!ycc_addr || !ctx->scratch_addr || !ctx->lut_addr || !ctx->light_addr || !ctx->srgb2lin_addr || !ctx->lin2srgb_fine || !ctx->lin2srgb_coarse) return 0u;
    if (((ycc_addr | stride | ctx->scratch_addr) & 3u) || (w_px & 1u)) return 0u;
    if (w_px < 64u || h_px < 48u || w_px > 8000u || h_px > 6000u || stride < (w_px << 1) || stride > 65536u) return 0u;

    const u16 *lut_r   = (const u16 *)ctx->lut_addr;
    const u16 *lut_g   = lut_r + HAL_LUT_N;
    const u16 *lut_b   = lut_r + (2u * HAL_LUT_N);
    const u16 *light   = (const u16 *)ctx->light_addr;
    const u16 *srgb2l  = (const u16 *)ctx->srgb2lin_addr;
    const u8  *l2s_f   = (const u8 *)ctx->lin2srgb_fine;
    const u8  *l2s_c   = (const u8 *)ctx->lin2srgb_coarse;

    /* Strict zero-overlap layout inside HAL_SCRATCH_BASE (74,752 B < 77,824 B) */
    u8  *sc       = (u8 *)ctx->scratch_addr;
    u16 *w_tail   = (u16 *)sc;                                   /* 13,824 * 2 = 27,648 B */
    u16 *w_mid    = (u16 *)(sc + 27648u);                        /* 13,824 * 2 = 27,648 B */
    u16 *ring     = (u16 *)(sc + 55296u);                        /* 8 * 640 * 2 = 10,240 B */
    u32 *acc_b    = (u32 *)(sc + 65536u);                        /* 640 * 4 = 2,560 B */
    u16 *cnt_b    = (u16 *)(sc + 68096u);                        /* 640 * 2 = 1,280 B */
    u16 *row_m    = (u16 *)(sc + 69376u);                        /* 144 * 2 = 288 B */
    u16 *row_t    = (u16 *)(sc + 69664u);                        /* 144 * 2 = 288 B */
    u16 *row_n0   = (u16 *)(sc + 69952u);                        /* 640 * 2 = 1,280 B */
    u16 *row_n1   = (u16 *)(sc + 71232u);                        /* 640 * 2 = 1,280 B */
    u16 *tmp_b    = (u16 *)(sc + 72512u);                        /* 640 * 2 = 1,280 B */

    u32 fw = 1u;
    while (udiv_u32(w_px + fw - 1u, fw) > HAL_WIDE_MAX_W ||
           udiv_u32(h_px + fw - 1u, fw) > HAL_WIDE_MAX_H) {
        fw++;
    }
    u32 fn = 1u;
    while (udiv_u32(w_px + fn - 1u, fn) > HAL_NARR_MAX_W) {
        fn++;
    }

    u32 sw = udiv_u32(w_px + fw - 1u, fw);
    u32 sh = udiv_u32(h_px + fw - 1u, fw);
    u32 nw = udiv_u32(w_px + fn - 1u, fn);
    u32 nh = udiv_u32(h_px + fn - 1u, fn);
    if (sw < 2u || sh < 2u || nw < 2u || nh < 2u) return 0u;

    u32 y_step_w = (w_px >= 3000u) ? 6u : ((w_px >= 500u) ? 2u : 1u);
    u32 step_u32_w = (w_px >= 3000u) ? 3u : 1u;
    u32 y_step_n = (w_px >= 3000u) ? 4u : 1u;

    u32 recip_cnt[65];
    recip_cnt[0] = 0u;
    recip_cnt[1] = 65536u;
    for (u32 rc = 2u; rc <= 64u; rc++) recip_cnt[rc] = udiv_u32(65536u, rc);

    /* 1. Build wide base highlight map with pure area-conserving average (zero max_b blowout) */
    u32 any_light = 0u;
    u32 lim_u32 = w_px >> 1;

    for (u32 by = 0u; by < sh; by++) {
        u32 y0 = by * fw;
        u32 y1 = y0 + fw;
        if (y1 > h_px) y1 = h_px;
        for (u32 bx = 0u; bx < sw; bx++) {
            acc_b[bx] = 0u;
            cnt_b[bx] = 0u;
        }
        for (u32 yy = y0; yy < y1; yy += y_step_w) {
            const u32 *row_p = (const u32 *)(ycc_addr + yy * stride);
            u32 bx = 0u, next_px = fw;
            for (u32 xw = 0u; xw < lim_u32; xw += step_u32_w) {
                u32 px = xw << 1;
                while (px >= next_px) { bx++; next_px += fw; }
                if (bx >= sw) break;
                u32 word = row_p[xw];
                s32 cr = (s32)((word >> 24) & 0xFFu) - 128;
                s32 cr_off = (91881 * cr + 32768) >> 16;
                u32 l0 = sample_y_r_light((s32)(word & 0xFFu), cr_off, light);
                u32 l1 = sample_y_r_light((s32)((word >> 8) & 0xFFu), cr_off, light);
                u32 lv = (l0 + l1) >> 1;
                cnt_b[bx]++;
                if (lv != 0u) acc_b[bx] += lv;
            }
        }
        for (u32 bx = 0u; bx < sw; bx++) {
            u32 a = acc_b[bx];
            if (a == 0u) {
                w_mid[by * sw + bx] = 0u;
                continue;
            }
            u32 c = cnt_b[bx];
            u32 avg = (c == 1u) ? a : ((c <= 64u) ? (u32)(((u64)a * (u64)recip_cnt[c]) >> 16) : udiv_u32(a, c));
            u16 cv = (u16)clamp_e(avg);
            w_mid[by * sw + bx] = cv;
            if (cv != 0u) any_light = 1u;
        }
    }

    if (!any_light) return 0u;

    /* 2. Incremental dual-scale wide spread:
     *    w_mid  = wide_mid_passes  of r=1 (~36-50px sigma on 6240)
     *    w_tail = wide_tail_passes of r=1 (~62px sigma, +-132px cutoff; ZERO 396px blocks!)
     */
    u32 n_cells = sw * sh;
    u32 mid_p = (u32)ctx->wide_mid_passes;
    u32 tail_p = (u32)ctx->wide_tail_passes;
    if (mid_p < 1u) mid_p = 1u;
    if (tail_p < mid_p) tail_p = mid_p;
    spread_r1_passes(w_mid, sw, sh, mid_p, tmp_b);
    for (u32 i = 0u; i < n_cells; i++) w_tail[i] = w_mid[i];
    if (tail_p > mid_p) {
        spread_r1_passes(w_tail, sw, sh, tail_p - mid_p, tmp_b);
    }

    /* 3. Stream full-res Linear-RGB Screen blend + bg luminance contrast gate + DIR blue inhibition */
    u32 gain  = (u32)ctx->gain;
    u32 dir_k = (u32)(ctx->dir_k & 0xFFu);
    u32 bg_k  = (u32)((ctx->dir_k >> 8) & 0xFFu);

    u32 recip_fw_q16 = (fw > 1u) ? udiv_u32(65536u + (fw >> 1), fw) : 65536u;
    u32 recip_fn_q16 = (fn > 1u) ? udiv_u32(65536u + (fn >> 1), fn) : 65536u;

    s32 last_loaded_ny = -1;
    for (s32 ny = 0; ny <= 3 && (u32)ny < nh; ny++) {
        build_narrow_hrow(
            (const u8 *)ycc_addr, w_px, h_px, stride,
            (u32)ny, fn, nw, y_step_n, light, recip_cnt, acc_b, cnt_b, tmp_b, &ring[((u32)ny & 7u) * nw]
        );
        last_loaded_ny = ny;
    }

    u32 blended_pairs = 0u;
    s32 c_ny0 = -1, c_ny1 = -1;
    u16 max_n0 = 0u, max_n1 = 0u;

    for (u32 y = 0u; y < h_px; y++) {
        s32 fy_w = grid_coord_q8(y, fw, recip_fw_q16);
        u32 sy0 = (u32)(fy_w >> 8);
        u32 wy_w = (u32)(fy_w & 255);
        u32 sy1 = sy0 + 1u;
        if (sy0 >= sh) sy0 = sh - 1u;
        if (sy1 >= sh) sy1 = sh - 1u;

        s32 fy_n = grid_coord_q8(y, fn, recip_fn_q16);
        u32 ny0 = (u32)(fy_n >> 8);
        u32 wy_n = (u32)(fy_n & 255);
        u32 ny1 = ny0 + 1u;
        if (ny0 >= nh) ny0 = nh - 1u;
        if (ny1 >= nh) ny1 = nh - 1u;

        s32 need_ny = (s32)ny1 + 3;
        if ((u32)need_ny >= nh) need_ny = (s32)nh - 1;
        while (last_loaded_ny < need_ny) {
            last_loaded_ny++;
            build_narrow_hrow(
                (const u8 *)ycc_addr, w_px, h_px, stride,
                (u32)last_loaded_ny, fn, nw, y_step_n, light, recip_cnt, acc_b, cnt_b, tmp_b, &ring[((u32)last_loaded_ny & 7u) * nw]
            );
        }

        if ((s32)ny0 != c_ny0) {
            if ((s32)ny0 == c_ny1) {
                for (u32 i = 0u; i < nw; i++) row_n0[i] = row_n1[i];
                max_n0 = max_n1;
            } else {
                max_n0 = eval_vertical_fir(ring, nw, nh, ny0, row_n0);
            }
            c_ny0 = (s32)ny0;
        }
        if ((s32)ny1 != c_ny1) {
            if (ny1 == ny0) {
                for (u32 i = 0u; i < nw; i++) row_n1[i] = row_n0[i];
                max_n1 = max_n0;
            } else {
                max_n1 = eval_vertical_fir(ring, nw, nh, ny1, row_n1);
            }
            c_ny1 = (s32)ny1;
        }

        u32 max_m = 0u, max_t = 0u;
        const u16 *m_r0 = w_mid + sy0 * sw, *m_r1 = w_mid + sy1 * sw;
        const u16 *t_r0 = w_tail + sy0 * sw, *t_r1 = w_tail + sy1 * sw;
        u32 wy_wi = 256u - wy_w;
        for (u32 i = 0u; i < sw; i++) {
            u32 vm = ((u32)m_r0[i] * wy_wi + (u32)m_r1[i] * wy_w) >> 8;
            u32 vt = ((u32)t_r0[i] * wy_wi + (u32)t_r1[i] * wy_w) >> 8;
            row_m[i] = (u16)vm;
            row_t[i] = (u16)vt;
            if (vm > max_m) max_m = vm;
            if (vt > max_t) max_t = vt;
        }
        u32 max_n = (max_n0 > max_n1) ? max_n0 : max_n1;
        u32 max_er = (77u * max_n + 107u * max_m + 72u * max_t) >> 8;
        if (eval_lut16(max_er, gain, lut_r) == 0u) continue;

        u32 wy_ni = 256u - wy_n;
        u32 *row_u32 = (u32 *)(ycc_addr + y * stride);
        for (u32 x = 0u; x + 1u < w_px; x += 2u) {
            s32 fx_w = grid_coord_q8(x, fw, recip_fw_q16);
            u32 sx0 = (u32)(fx_w >> 8);
            u32 wx_w = (u32)(fx_w & 255);
            u32 sx1 = sx0 + 1u;
            if (sx0 >= sw) sx0 = sw - 1u;
            if (sx1 >= sw) sx1 = sw - 1u;
            u32 wx_wi = 256u - wx_w;
            u32 em = ((u32)row_m[sx0] * wx_wi + (u32)row_m[sx1] * wx_w) >> 8;
            u32 et = ((u32)row_t[sx0] * wx_wi + (u32)row_t[sx1] * wx_w) >> 8;

            s32 fx_n = grid_coord_q8(x, fn, recip_fn_q16);
            u32 nx0 = (u32)(fx_n >> 8);
            u32 wx_n = (u32)(fx_n & 255);
            u32 nx1 = nx0 + 1u;
            if (nx0 >= nw) nx0 = nw - 1u;
            if (nx1 >= nw) nx1 = nw - 1u;
            u32 en0 = ((u32)row_n0[nx0] * (256u - wx_n) + (u32)row_n0[nx1] * wx_n) >> 8;
            u32 en1 = ((u32)row_n1[nx0] * (256u - wx_n) + (u32)row_n1[nx1] * wx_n) >> 8;
            u32 en  = (en0 * wy_ni + en1 * wy_n) >> 8;

            /* 3-scale decoupled optical weights */
            u32 e_r = (77u * en + 107u * em + 72u * et) >> 8;
            u32 hr = eval_lut16(e_r, gain, lut_r);
            if (hr == 0u) continue;

            u32 e_g = (141u * en + 41u * em + 8u * et) >> 8;
            u32 hg = eval_lut16(e_g, gain, lut_g);

            u32 e_b = (72u * en + 8u * em) >> 8;
            u32 hb = eval_lut16(e_b, gain, lut_b);

            u32 word = row_u32[x >> 1];
            s32 y0 = (s32)(word & 0xFFu);
            s32 y1 = (s32)((word >> 8) & 0xFFu);
            s32 cb = (s32)((word >> 16) & 0xFFu) - 128;
            s32 cr = (s32)((word >> 24) & 0xFFu) - 128;

            s32 dR = (91881 * cr + 32768) >> 16;
            s32 dG = (22554 * cb + 46802 * cr - 32768) >> 16;
            s32 dB = (116130 * cb + 32768) >> 16;

            u32 R0_s = (u32)clamp8(y0 + dR), G0_s = (u32)clamp8(y0 - dG), B0_s = (u32)clamp8(y0 + dB);
            u32 R1_s = (u32)clamp8(y1 + dR), G1_s = (u32)clamp8(y1 - dG), B1_s = (u32)clamp8(y1 + dB);

            /* Background contrast gate: suppress outer red sprawl on lit walls/skin */
            u32 bg0_s = (R0_s > G0_s) ? R0_s : G0_s;
            u32 att0  = 256u - ((bg0_s * bg_k) >> 8);
            u32 hr0   = (hr * att0) >> 8;
            u32 hg0   = (hg * att0) >> 8;
            u32 hb0   = (hb * att0) >> 8;

            u32 bg1_s = (R1_s > G1_s) ? R1_s : G1_s;
            u32 att1  = 256u - ((bg1_s * bg_k) >> 8);
            u32 hr1   = (hr * att1) >> 8;
            u32 hg1   = (hg * att1) >> 8;
            u32 hb1   = (hb * att1) >> 8;

            /* Pixel 0: Scene-linear 16-bit Screen lift + DIR blue coupler inhibition */
            u32 rl0 = srgb2l[R0_s], gl0 = srgb2l[G0_s], bl0 = srgb2l[B0_s];
            u32 r0_new = rl0 + (u32)(((u64)(65535u - rl0) * (u64)hr0 + 32768ull) >> 16);
            u32 g0_new = gl0 + (u32)(((u64)(65535u - gl0) * (u64)hg0 + 32768ull) >> 16);
            u32 b0_new = bl0 + (u32)(((u64)(65535u - bl0) * (u64)hb0 + 32768ull) >> 16);
            u32 dr0 = (r0_new > rl0) ? (r0_new - rl0) : 0u;
            u32 dir_b0 = (u32)((((u64)dr0 * (u64)bl0) >> 16) * (u64)dir_k) >> 8;
            b0_new = (b0_new > dir_b0) ? (b0_new - dir_b0) : 0u;

            /* Pixel 1: Scene-linear 16-bit Screen lift + DIR blue coupler inhibition */
            u32 rl1 = srgb2l[R1_s], gl1 = srgb2l[G1_s], bl1 = srgb2l[B1_s];
            u32 r1_new = rl1 + (u32)(((u64)(65535u - rl1) * (u64)hr1 + 32768ull) >> 16);
            u32 g1_new = gl1 + (u32)(((u64)(65535u - gl1) * (u64)hg1 + 32768ull) >> 16);
            u32 b1_new = bl1 + (u32)(((u64)(65535u - bl1) * (u64)hb1 + 32768ull) >> 16);
            u32 dr1 = (r1_new > rl1) ? (r1_new - rl1) : 0u;
            u32 dir_b1 = (u32)((((u64)dr1 * (u64)bl1) >> 16) * (u64)dir_k) >> 8;
            b1_new = (b1_new > dir_b1) ? (b1_new - dir_b1) : 0u;

            s32 R0 = (s32)lin_to_srgb_u8(r0_new, l2s_f, l2s_c);
            s32 G0 = (s32)lin_to_srgb_u8(g0_new, l2s_f, l2s_c);
            s32 B0 = (s32)lin_to_srgb_u8(b0_new, l2s_f, l2s_c);
            s32 R1 = (s32)lin_to_srgb_u8(r1_new, l2s_f, l2s_c);
            s32 G1 = (s32)lin_to_srgb_u8(g1_new, l2s_f, l2s_c);
            s32 B1 = (s32)lin_to_srgb_u8(b1_new, l2s_f, l2s_c);

            s32 ny0_p = clamp8((19595 * R0 + 38470 * G0 + 7471 * B0 + 32768) >> 16);
            s32 ny1_p = clamp8((19595 * R1 + 38470 * G1 + 7471 * B1 + 32768) >> 16);

            s32 sb = -11059 * (R0 + R1) - 21709 * (G0 + G1) + 32768 * (B0 + B1);
            s32 sr = 32768 * (R0 + R1) - 27439 * (G0 + G1) - 5329 * (B0 + B1);
            s32 ncb = clamp8(128 + ((sb + 65536) >> 17));
            s32 ncr = clamp8(128 + ((sr + 65536) >> 17));

            row_u32[x >> 1] = (u32)ny0_p | ((u32)ny1_p << 8) | ((u32)ncb << 16) | ((u32)ncr << 24);
            blended_pairs++;
        }
    }
    return blended_pairs;
}
