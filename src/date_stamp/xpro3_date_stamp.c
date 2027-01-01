/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW -- Optical Date & Film Stamp Kernel (Build #40)
 *
 * 7 classic optical data-back styles (modes 1..7, table-driven via ModeSpec):
 *   1: QUARTZ SLANT -- Slender 4.5 deg slanted 7-seg LED ('26 12 18), red-orange + crimson bloom
 *   2: MICRO DOT    -- Fine 5x7 micro-dot matrix ('26 12 18), warm tungsten amber-gold glow
 *   3: SLIM QUARTZ  -- Upright 0 deg ultra-slim 7-seg ('26 12 18), crisp persimmon-orange
 *   4: DATE + TIME  -- 4.5 deg slanted 7-seg with 24h time ('26 12 18 00:45), night-flash orange
 *   5: DATE + FILM  -- Unified-emitter 0 deg upright lockup: BIG '26 12 18 on top, SMALL film underneath
 *   6: RETRO CCD    -- Classic early-2000s crisp connected bitmap (2026/12/18), CCD gold + dark drop-shadow
 *   7: DARKROOM     -- Unified 5x7 matrix lockup: BIG 2026.12.18 on top, SMALL film underneath, deep red
 *
 * Freestanding Thumb-2 (-Oz), zero .data/.bss/.rodata, zero inner-loop divides, fits cleanly in OVERLAY_CAVE.
 */

#include <stdint.h>

#define STAMP_MAGIC 0x53544D50u /* 'STMP' */

#define ST_7SEG       0x01u
#define ST_SLANT      0x02u
#define ST_CCD_SHADOW 0x08u
#define ST_HAS_LINE2  0x10u

typedef struct {
    uint8_t fmt;      /* 0: 'YY MM DD | 1: 'YY MM DD HH:MM | 2: YYYY/MM/DD | 3: YYYY.MM.DD */
    uint8_t style;    /* bit0: 7seg, bit1: slant, bit3: ccd_shadow, bit4: has_line2 */
    uint8_t h_k;      /* height scale /1024 of ref_side */
    uint8_t pal_idx;  /* 0..6 index into 6-byte RGB palette table */
    uint8_t r_core;   /* SDF core radius (Q8 cell height) */
    uint8_t r_edge;   /* SDF AA outer radius */
    uint8_t r_bloom;  /* SDF bloom/shadow pad radius */
    uint8_t bloom_k;  /* bloom intensity 0..255 (0 = crisp CCD) */
} ModeSpec;

typedef struct {
    uint32_t magic;            /* +0x00: 'STMP' */
    uint32_t font5x7_addr;     /* +0x04: 44 x 5 bytes packed 5x7 dot-matrix glyphs */
    uint32_t tables_addr;      /* +0x08: seg7_masks[10] + seg7_coords[28] + palettes[7*6] */
    uint32_t custom_names;     /* +0x0C: 17 x 12-byte NUL-terminated custom slot names (0..16) */
    uint32_t stock_names;      /* +0x10: 20 x 12-byte NUL-terminated stock col2 film names (0..19) */
    uint32_t user_txt_addr;    /* +0x14: optional 16-byte NUL-terminated user message */
    uint32_t modes_addr;       /* +0x18: ModeSpec[7] for modes 1..7 */
    uint32_t reserved;         /* +0x1C */
} StampCtx;

typedef struct {
    uint8_t *ycc;
    int32_t w;
    int32_t h;
    int32_t stride;
    int32_t ori;
    int32_t dw;
    int32_t dh;
    const uint8_t *font5x7;
    const uint8_t *tbl;
} RenderEnv;

typedef struct {
    uint8_t style;
    uint8_t pal_idx;
    uint8_t r_core;
    uint8_t r_edge;
    uint8_t r_bloom;
    uint8_t bloom_k;
    uint8_t alpha_k;
    uint8_t pitch;
} LineStyle;

static inline int32_t clamp255(int32_t v) {
    return (v < 0) ? 0 : ((v > 255) ? 255 : v);
}

static __attribute__((noinline)) int32_t oct_dist(int32_t dx, int32_t dy) {
    if (dx < 0) dx = -dx;
    if (dy < 0) dy = -dy;
    return (dx >= dy) ? (dx + ((dy * 3) >> 3)) : (dy + ((dx * 3) >> 3));
}

static __attribute__((noinline)) int32_t dist_seg(int32_t px, int32_t py, int32_t x0, int32_t y0, int32_t x1, int32_t y1) {
    int32_t cx = (px < x0) ? x0 : ((px > x1) ? x1 : px);
    int32_t cy = (py < y0) ? y0 : ((py > y1) ? y1 : py);
    return oct_dist(px - cx, py - cy);
}

/* Balanced quartz & dot-matrix kerning */
static int32_t char_adv_q8(uint8_t ch, int32_t is_7seg) {
    if (ch == '\'') return is_7seg ? 64 : 92;
    if (ch == '.' || ch == ':') return is_7seg ? 68 : 78;
    if (ch == ' ') return is_7seg ? 76 : 112;
    if (ch == '/') return 148;
    return is_7seg ? 148 : 186;
}

static __attribute__((noinline)) int32_t eval_7seg_dist(const uint8_t *tbl, uint8_t ch, int32_t u, int32_t v, int32_t slant) {
    int32_t us = slant ? (u - (((256 - v) * 20) >> 8)) : u;
    if (ch == '\'') return dist_seg(us, v, 32, 18, 32, 56);
    if (ch == '.')  return dist_seg(us, v, 34, 224, 34, 234);
    if (ch == ':') {
        int32_t d1 = dist_seg(us, v, 34, 80, 34, 90);
        int32_t d2 = dist_seg(us, v, 34, 166, 34, 176);
        return (d1 < d2) ? d1 : d2;
    }
    if ((uint32_t)(ch - '0') > 9u) return 400;
    uint8_t m = tbl[ch - '0'];
    const uint8_t *sc = tbl + 10;
    int32_t dmin = 400;
    for (int32_t s = 0; s < 7; s++, sc += 4) {
        if (m & (1u << s)) {
            int32_t d = dist_seg(us, v, sc[0], sc[1], sc[2], sc[3]);
            if (d < dmin) dmin = d;
        }
    }
    return dmin;
}

static __attribute__((noinline)) int32_t eval_dot5x7_dist(const uint8_t *font5x7, uint8_t ch, int32_t u, int32_t v, int32_t pitch) {
    if (ch >= 'a' && ch <= 'z') ch = (uint8_t)(ch - 32);
    int32_t idx;
    if ((uint32_t)(ch - 'A') <= 25u) idx = 17 + (int32_t)(ch - 'A');
    else if ((uint32_t)(ch - '0') <= 9u) idx = 6 + (int32_t)(ch - '0');
    else if (ch == '\'') idx = 1;
    else if (ch == '+') idx = 2;
    else if (ch == '-') idx = 3;
    else if (ch == '.') idx = 4;
    else if (ch == '/') idx = 5;
    else if (ch == ':') idx = 16;
    else if (ch == '*' || ch == '_') idx = 43;
    else return 400;

    const uint8_t *cols = font5x7 + idx * 5;
    int32_t u0 = u - 22;
    int32_t v0 = v - 22;
    /* Approximate divide by pitch (33..34) using *124 >> 12 (~1/33.03) */
    int32_t c0 = (u0 >= 0) ? ((u0 * 124) >> 12) : -1;
    int32_t r0 = (v0 >= 0) ? ((v0 * 124) >> 12) : -1;
    int32_t dmin = 400;

    for (int32_t c = c0 - 1; c <= c0 + 1; c++) {
        if ((uint32_t)c > 4u || !cols[c]) continue;
        int32_t dx = u - (22 + c * pitch);
        for (int32_t r = r0 - 1; r <= r0 + 1; r++) {
            if ((uint32_t)r > 6u || !((cols[c] >> r) & 1u)) continue;
            int32_t d = oct_dist(dx, v - (22 + r * pitch));
            if (d < dmin) dmin = d;
        }
    }
    return dmin;
}

static __attribute__((noinline)) void blend_ycc422_px(
    uint8_t *ycc, int32_t stride, int32_t x, int32_t y,
    int32_t core, int32_t bloom, int32_t shadow, int32_t alpha_k, const uint8_t *pal
) {
    /* X-Pro3 hardware YCbCr 4:2:2 packed u32 layout: [0]=Y0, [1]=Y1, [2]=Cb, [3]=Cr */
    uint8_t *pair = ycc + y * stride + ((x & ~1) << 1);
    int32_t y_off = x & 1;

    /* Pure CCD dark drop-shadow pixel (no core, no bloom): darken Y only so 4:2:2 chroma stays clean */
    if (core == 0 && bloom == 0 && shadow > 0) {
        int32_t mul = 256 - ((shadow * 144) >> 8);
        pair[y_off] = (uint8_t)(((int32_t)pair[y_off] * mul) >> 8);
        return;
    }

    int32_t cb = (int32_t)pair[2] - 128;
    int32_t cr = (int32_t)pair[3] - 128;
    int32_t luma = (int32_t)pair[y_off];

    int32_t r = clamp255(luma + ((359 * cr) >> 8));
    int32_t g = clamp255(luma - ((88 * cb + 183 * cr) >> 8));
    int32_t b = clamp255(luma + ((454 * cb) >> 8));

    if (shadow > 0) {
        int32_t mul = 256 - ((shadow * 144) >> 8);
        r = (r * mul) >> 8;
        g = (g * mul) >> 8;
        b = (b * mul) >> 8;
    }
    if (bloom > 0) {
        r += ((255 - r) * ((bloom * (int32_t)pal[3]) >> 8)) >> 8;
        g = ((g * (256 - (bloom >> 2))) >> 8) + (((255 - g) * ((bloom * (int32_t)pal[4]) >> 8)) >> 8);
        b = ((b * (256 - (bloom >> 1))) >> 8) + (((255 - b) * ((bloom * (int32_t)pal[5]) >> 8)) >> 8);
    }
    if (core > 0) {
        int32_t a = (core * alpha_k) >> 8;
        int32_t ia = 256 - a;
        int32_t nr = (r * ia + (int32_t)pal[0] * a) >> 8;
        int32_t sr = r + (((255 - r) * ((a * (int32_t)pal[0]) >> 8)) >> 8);
        r = (nr > sr) ? nr : sr;
        g = (g * ia + (int32_t)pal[1] * a) >> 8;
        b = (b * ia + (int32_t)pal[2] * a) >> 8;
    }

    r = clamp255(r);
    g = clamp255(g);
    b = clamp255(b);
    pair[y_off] = (uint8_t)clamp255((77 * r + 150 * g + 29 * b + 128) >> 8);
    int32_t ncb = clamp255(((-43 * r - 85 * g + 128 * b + 128) >> 8) + 128);
    int32_t ncr = clamp255(((128 * r - 107 * g - 21 * b + 128) >> 8) + 128);
    if (core >= 40 || ncr > (int32_t)pair[3] || ncb < (int32_t)pair[2]) {
        pair[2] = (uint8_t)ncb;
        pair[3] = (uint8_t)ncr;
    }
}

static __attribute__((noinline)) uint32_t render_right_aligned(
    const RenderEnv *env,
    const uint8_t *txt,
    int32_t len,
    int32_t rx_right,
    int32_t dy_bot,
    int32_t ch_h,
    const LineStyle *ls
) {
    if (len <= 0 || ch_h < 5) return 0;
    int32_t is_7seg = (ls->style & ST_7SEG) != 0;
    int32_t slant = (ls->style & ST_SLANT) != 0;
    int32_t has_sh = (ls->style & ST_CCD_SHADOW) != 0;

    int32_t tot_q8 = 0;
    for (int32_t i = 0; i < len; i++) tot_q8 += char_adv_q8(txt[i], is_7seg);
    int32_t max_w = (env->dw * 150) >> 8; /* 58.6% max display width */
    int32_t str_w = (ch_h * tot_q8 + 128) >> 8;
    if (str_w > max_w && str_w > 0) {
        ch_h = (ch_h * max_w) / str_w;
        if (ch_h < 5) ch_h = 5;
        str_w = (ch_h * tot_q8 + 128) >> 8;
    }

    int32_t dx0 = rx_right - str_w;
    int32_t dy0 = dy_bot - ch_h;

    int32_t r_core = ls->r_core;
    int32_t r_edge = ls->r_edge;
    int32_t r_bloom = ls->r_bloom;
    int32_t bloom_k = ls->bloom_k;
    int32_t pitch = ls->pitch;
    if (is_7seg && ch_h < 14) { r_core += 5; r_edge += 7; }

    int32_t inv_h = 65536 / ch_h;
    int32_t inv_edge = 65280 / ((r_edge > r_core) ? (r_edge - r_core) : 1);
    int32_t inv_bloom = (r_bloom > 0) ? (65280 / r_bloom) : 0;
    int32_t pad_r = (r_bloom > (r_edge + 24)) ? r_bloom : (r_edge + 24);
    int32_t pad = (ch_h * pad_r + 255) >> 8;
    if (pad < 2) pad = 2;

    const uint8_t *pal = env->tbl + 38 + (int32_t)ls->pal_idx * 6;
    int32_t ori = env->ori;
    int32_t w = env->w, h = env->h;
    int32_t cur_q8 = 0;
    uint32_t painted = 0;

    for (int32_t ci = 0; ci < len; ci++) {
        uint8_t ch = txt[ci];
        int32_t adv_q8 = char_adv_q8(ch, is_7seg);
        int32_t cx0 = dx0 + ((ch_h * cur_q8 + 128) >> 8);
        cur_q8 += adv_q8;
        if (ch == ' ') continue;

        int32_t bx0 = cx0 - pad;
        int32_t bx1 = cx0 + ((ch_h * adv_q8 + 128) >> 8) + pad;
        int32_t by0 = dy0 - pad;
        int32_t by1 = dy0 + ch_h + pad;
        if (bx0 < 0) bx0 = 0;
        if (by0 < 0) by0 = 0;
        if (bx1 >= env->dw) bx1 = env->dw - 1;
        if (by1 >= env->dh) by1 = env->dh - 1;

        for (int32_t py = by0; py <= by1; py++) {
            int32_t v_q8 = ((py - dy0) * inv_h) >> 8;
            for (int32_t px = bx0; px <= bx1; px++) {
                int32_t u_q8 = ((px - cx0) * inv_h) >> 8;
                int32_t d = is_7seg
                    ? eval_7seg_dist(env->tbl, ch, u_q8, v_q8, slant)
                    : eval_dot5x7_dist(env->font5x7, ch, u_q8, v_q8, pitch);

                int32_t core = (d <= r_core) ? 255 : ((d < r_edge) ? (((r_edge - d) * inv_edge) >> 8) : 0);
                int32_t bloom = 0;
                if (bloom_k > 0 && d < r_bloom) {
                    int32_t t = ((r_bloom - d) * inv_bloom) >> 8;
                    bloom = (t * t * bloom_k) >> 16;
                }
                int32_t shadow = 0;
                if (has_sh && core < 255) {
                    int32_t dsh = eval_dot5x7_dist(env->font5x7, ch, u_q8 - 22, v_q8 - 22, pitch);
                    if (dsh < r_edge) {
                        shadow = (dsh <= r_core) ? 255 : (((r_edge - dsh) * inv_edge) >> 8);
                    }
                }
                if (core == 0 && bloom < 4 && shadow == 0) continue;

                int32_t rx = px, ry = py;
                if (ori == 2)      { rx = py;           ry = (h - 1) - px; }
                else if (ori == 3) { rx = (w - 1) - px; ry = (h - 1) - py; }
                else if (ori == 4) { rx = (w - 1) - py; ry = px;           }

                if ((uint32_t)rx < (uint32_t)w && (uint32_t)ry < (uint32_t)h) {
                    blend_ycc422_px(env->ycc, env->stride, rx, ry, core, bloom, shadow, ls->alpha_k, pal);
                    painted++;
                }
            }
        }
    }
    return painted;
}

__attribute__((section(".text.entry")))
uint32_t xpro3_date_stamp_ycc422(
    uint8_t *ycc,
    uint32_t w_u,
    uint32_t h_u,
    uint32_t stride_u,
    const StampCtx *ctx,
    uint32_t mode,
    const uint8_t *cap_ptr,
    uint32_t active_slot
) {
    if (!ycc || !ctx || ctx->magic != STAMP_MAGIC || mode == 0 || mode > 7) return 0;
    if (!ctx->font5x7_addr || !ctx->tables_addr || !ctx->modes_addr || !ctx->custom_names || !ctx->stock_names) return 0;
    if ((w_u & 1u) != 0u || w_u < 120u || w_u > 8000u || h_u < 48u || h_u > 6000u || stride_u < (w_u << 1) || stride_u > 65536u) return 0;
    if ((uintptr_t)cap_ptr < 0x01000000u || (uintptr_t)cap_ptr >= 0x40000000u) return 0;

    const uint8_t *raw_ts = cap_ptr + 0x3044;
    if ((raw_ts[0] != '1' && raw_ts[0] != '2') || raw_ts[4] != ':' || raw_ts[7] != ':' || raw_ts[10] != ' ' || raw_ts[13] != ':') {
        return 0;
    }

    int32_t ori = (int32_t)cap_ptr[0x2FC8];
    if (ori < 1 || ori > 4) ori = 1;

    RenderEnv env;
    env.ycc = ycc;
    env.w = (int32_t)w_u;
    env.h = (int32_t)h_u;
    env.stride = (int32_t)stride_u;
    env.ori = ori;
    env.dw = (ori == 2 || ori == 4) ? env.h : env.w;
    env.dh = (ori == 2 || ori == 4) ? env.w : env.h;
    env.font5x7 = (const uint8_t *)(uintptr_t)ctx->font5x7_addr;
    env.tbl = (const uint8_t *)(uintptr_t)ctx->tables_addr;

    const ModeSpec *ms = (const ModeSpec *)(uintptr_t)ctx->modes_addr + (mode - 1);

    int32_t short_side = (env.dw < env.dh) ? env.dw : env.dh;
    int32_t ref_side = short_side;
    if (env.dw > (env.dh << 1)) {
        ref_side = (env.dh * 3 + env.dw) >> 2;
    }

    uint8_t line1[16];
    int32_t len1;
    if (ms->fmt >= 2) {
        uint8_t sep = (ms->fmt == 2) ? '/' : '.';
        line1[0] = raw_ts[0]; line1[1] = raw_ts[1]; line1[2] = raw_ts[2]; line1[3] = raw_ts[3];
        line1[4] = sep;       line1[5] = raw_ts[5]; line1[6] = raw_ts[6];
        line1[7] = sep;       line1[8] = raw_ts[8]; line1[9] = raw_ts[9];
        len1 = 10;
    } else {
        line1[0] = '\'';
        line1[1] = raw_ts[2]; line1[2] = raw_ts[3]; line1[3] = ' ';
        line1[4] = raw_ts[5]; line1[5] = raw_ts[6]; line1[6] = ' ';
        line1[7] = raw_ts[8]; line1[8] = raw_ts[9];
        len1 = 9;
        if (ms->fmt == 1) {
            line1[9] = ' ';
            line1[10] = ' ';
            line1[11] = raw_ts[11]; line1[12] = raw_ts[12];
            line1[13] = ':';
            line1[14] = raw_ts[14]; line1[15] = raw_ts[15];
            len1 = 16;
        }
    }

    int32_t ch_h = (ref_side * (int32_t)ms->h_k + 512) >> 10;
    if (ch_h < 7) ch_h = 7;
    int32_t margin = (short_side * 45 + 512) >> 10;
    if (margin < 4) margin = 4;

    int32_t rx_right = env.dw - margin;
    int32_t dy_bot = env.dh - margin;

    LineStyle ls1;
    ls1.style = ms->style;
    ls1.pal_idx = (ms->pal_idx < 7u) ? ms->pal_idx : 0u;
    ls1.r_core = ms->r_core;
    ls1.r_edge = ms->r_edge;
    ls1.r_bloom = ms->r_bloom;
    ls1.bloom_k = ms->bloom_k;
    ls1.alpha_k = (ms->style & ST_CCD_SHADOW) ? 242 : 234;
    ls1.pitch = (ms->style & ST_CCD_SHADOW) ? 34 : 33;

    if (!(ms->style & ST_HAS_LINE2)) {
        return render_right_aligned(&env, line1, len1, rx_right, dy_bot, ch_h, &ls1);
    }

    /* Two-line unified-emitter lockup: BIG date on top, SMALL film/tag cleanly underneath */
    const uint8_t *src = (const uint8_t *)(uintptr_t)ctx->user_txt_addr;
    int32_t maxlen = 15;
    if (!src || src[0] < 0x20 || src[0] >= 0x7F) {
        uint8_t exif_film = cap_ptr[0x5C4];
        if (active_slot >= 1 && active_slot <= 16 && exif_film == 11u) {
            src = (const uint8_t *)(uintptr_t)ctx->custom_names + active_slot * 12;
        } else {
            uint32_t fi = (exif_film < 20u) ? exif_film : 0u;
            src = (const uint8_t *)(uintptr_t)ctx->stock_names + fi * 12;
        }
        maxlen = 11;
    }
    int32_t llen = 0;
    while (llen < maxlen && src[llen] != 0) llen++;

    int32_t ch_h2 = (ch_h * 136) >> 8; /* ~53% of big date height */
    if (ch_h2 < 5) ch_h2 = 5;
    int32_t gap = (ch_h * 56) >> 8;    /* tight ~22% cohesive lockup gap */
    if (gap < 2) gap = 2;

    uint32_t total = render_right_aligned(&env, line1, len1, rx_right, dy_bot - ch_h2 - gap, ch_h, &ls1);

    LineStyle ls2;
    ls2.style = 0;              /* 0 deg upright unified 5x7 micro-dot */
    ls2.pal_idx = ms->pal_idx;  /* Exact same optical emitter palette as top line */
    ls2.r_core = 14;
    ls2.r_edge = 19;
    ls2.r_bloom = 38;
    ls2.bloom_k = (uint8_t)((ms->bloom_k * 176) >> 8);
    ls2.alpha_k = 196;          /* refined 76% secondary visual hierarchy */
    ls2.pitch = 33;

    total += render_right_aligned(&env, src, llen, rx_right, dy_bot, ch_h2, &ls2);
    return total;
}
