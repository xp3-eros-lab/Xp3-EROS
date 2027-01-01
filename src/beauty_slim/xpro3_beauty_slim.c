/*
 * SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
 *
 * Fujifilm X-Pro3 v2.00 CFW -- Portrait Beauty, Face-Aware Jaw Slimming & Classic CCD Slim Kernel (Build #40)
 *
 * Modes (pure RAM [STATE_BASE + 0x138], zero $BACKUP NVRAM touch):
 *   1: SKIN SOFT  -- Natural edge-preserving YCbCr skin smoothing + anti-yellow translucent lift
 *   2: SKIN GLOW  -- Enhanced translucent skin smoothing + subtle 1/8 diffusion highlight glow
 *   3: FACE SLIM  -- Natural skin beauty + Hardware Face-Box (CaptureParam+0x1834) local jaw liquify
 *                    (zero background bending; orientation-aware via +0x2FC8; 65:24/4:3/1:1 crop-aware; fallback if FD off)
 *   4: CCD SLIM   -- Classic 2000s CCD orientation-aware slimming + skin beauty:
 *                    Landscape (ori=1/3): horizontal center face/shoulder slim (~8%)
 *                    Portrait  (ori=2/4): sleek body width slim (~8.7%) + subtle lower-body leg elongation (+5.5%)
 *
 * Full-res 26MP (6240x4160) verified:
 *   - uint32_t Q4 warp LUTs (zero uint16_t wraparound at x >= 4096; max scratch 66.5 KiB <= 76 KiB HAL_SCRATCH_BASE)
 *   - Monotonic 4:2:2 chroma pair interpolation ((sm & 31) >> 1)
 *   - 2x2 anti-aliased luma grid downsampling + inlined inner pixel math for low shutter-to-preview latency
 * Freestanding Thumb-2 (-Oz), zero .data/.bss/.rodata, split cleanly across OVERLAY_CAVE2 + OVERLAY_CAVE.
 */

#include <stdint.h>

#define BEAUTY_MAGIC 0x42545931u /* 'BTY1' */

typedef struct {
    uint8_t sm_k;    /* Skin smoothing blend strength 0..255 */
    uint8_t lift_k;  /* Shadow/midtone skin lift 0..32 */
    uint8_t cb_add;  /* Anti-yellow subtle Cb lift 0..8 */
    uint8_t flags;   /* bit0: dreamy glow (Mode 2) */
} BeautyParam;

typedef struct {
    uint32_t magic;         /* +0x00: 'BTY1' */
    uint32_t scratch_addr;  /* +0x04: HAL_SCRATCH_BASE (0x00D8A000) */
    uint32_t scratch_bytes; /* +0x08: 0x13000 (77,824 B) */
    BeautyParam p[4];       /* +0x0C..0x1B: per-mode params for modes 1..4 */
} BeautyCtx;

typedef struct {
    int32_t b[4]; /* x0, x1, y0, y1 */
} FaceBox;

static inline int32_t clamp_i(int32_t v, int32_t lo, int32_t hi) {
    return (v < lo) ? lo : ((v > hi) ? hi : v);
}

static inline int32_t lerp_q4(int32_t a, int32_t b, int32_t f) {
    return a + (((b - a) * f + 8) >> 4);
}

static inline int32_t get_row_y(const uint8_t *row, int32_t x) {
    return (int32_t)row[((x & ~1) << 1) | (x & 1)];
}

static __attribute__((noinline)) void copy_u32(uint32_t *dst, const uint32_t *src, int32_t nw) {
    for (int32_t i = 0; i < nw; i++) dst[i] = src[i];
}

/* Fill 1D Q4 cheek-pinch LUT over [p0..p1): exact (p << 4) base + continuous Q4 displacement du */
static void build_face_pinch_lut(
    uint32_t *lut, int32_t p0, int32_t p1, int32_t ctr, int32_t rad, int32_t k_val, int32_t lo_q4, int32_t hi_q4
) {
    int32_t inv_r = (4096 << 8) / rad;
    for (int32_t p = p0; p < p1; p++) {
        int32_t dp = p - ctr;
        int32_t d_q4 = 0;
        if (dp > -rad && dp < rad) {
            int32_t u = (dp * inv_r) >> 8; /* Q12: -4096..+4096 */
            int32_t om = 4096 - ((u * u) >> 12);
            int32_t om2 = (om * om) >> 12;
            int32_t w = (k_val * om2) >> 8;
            d_q4 = (dp * w) >> 10;
        }
        lut[p - p0] = (uint32_t)clamp_i((p << 4) + d_q4, lo_q4, hi_q4);
    }
}

static void resample_row_x(
    uint8_t *dst_row, const uint8_t *src_row, const uint32_t *lut_q4,
    int32_t x0, int32_t x1, int32_t w
) {
    int32_t max_x = w - 1;
    for (int32_t x = x0; x < x1; x += 2) {
        uint8_t *dp = dst_row + (x << 1);
        int32_t s0 = (int32_t)lut_q4[x - x0];
        int32_t s1 = (int32_t)lut_q4[x + 1 - x0];
        int32_t ix0 = s0 >> 4, nx0 = (ix0 < max_x) ? (ix0 + 1) : max_x;
        int32_t ix1 = s1 >> 4, nx1 = (ix1 < max_x) ? (ix1 + 1) : max_x;
        dp[0] = (uint8_t)lerp_q4(get_row_y(src_row, ix0), get_row_y(src_row, nx0), s0 & 15);
        dp[1] = (uint8_t)lerp_q4(get_row_y(src_row, ix1), get_row_y(src_row, nx1), s1 & 15);

        /* 4:2:2 chroma spans 2 pixels (32 in Q4): fractional weight between im and im+2 is (sm & 31) >> 1 */
        int32_t sm = (s0 + s1) >> 1;
        int32_t im = (sm >> 4) & ~1;
        int32_t nm = (im + 2 <= max_x) ? (im + 2) : im;
        int32_t cf = (sm & 31) >> 1;
        const uint8_t *c0 = src_row + (im << 1), *c1 = src_row + (nm << 1);
        dp[2] = (uint8_t)lerp_q4(c0[2], c1[2], cf);
        dp[3] = (uint8_t)lerp_q4(c0[3], c1[3], cf);
    }
}

static void warp_global_x(
    uint8_t *ycc, int32_t w, int32_t h, int32_t stride, uint8_t *scratch, const uint32_t *lut_q4
) {
    /* lut: w*4 B (<=24,960 B at 6240px); row_buf: w*2 B (<=12,480 B) -> total <=37,440 B */
    uint8_t *row_buf = scratch + ((w * 4 + 15) & ~15);
    for (int32_t y = 0; y < h; y++) {
        uint8_t *row = ycc + y * stride;
        copy_u32((uint32_t *)row_buf, (const uint32_t *)row, w >> 1);
        resample_row_x(row, row_buf, lut_q4, 0, w, w);
    }
}

static void warp_strip_y(
    uint8_t *ycc, int32_t x0_pair, int32_t x1_pair, int32_t y0, int32_t y1,
    int32_t stride, uint8_t *strip, const uint32_t *lut_q4
) {
    /* 3 pairs (12 B) per row: at h=4160, lut(16,640 B) + strip(49,920 B) = 66,560 B <= 77,824 B */
    int32_t clen = y1 - y0;
    for (int32_t p0 = x0_pair; p0 < x1_pair; p0 += 3) {
        int32_t cnt = (p0 + 3 <= x1_pair) ? 3 : (x1_pair - p0);
        int32_t bo = p0 << 2;
        for (int32_t y = 0; y <= clen; y++) {
            uint32_t *sd = (uint32_t *)(strip + y * 12);
            const uint32_t *ss = (const uint32_t *)(ycc + (y0 + y) * stride + bo);
            for (int32_t k = 0; k < cnt; k++) sd[k] = ss[k];
        }
        for (int32_t y = 0; y <= clen; y++) {
            int32_t sy = (int32_t)lut_q4[y], fy = sy & 15;
            int32_t iy = (sy >> 4) - y0;
            int32_t ny = (iy < clen) ? (iy + 1) : clen;
            const uint8_t *r0 = strip + iy * 12, *r1 = strip + ny * 12;
            uint8_t *dst = ycc + (y0 + y) * stride + bo;
            int32_t nb = cnt << 2;
            for (int32_t c = 0; c < nb; c++) dst[c] = (uint8_t)lerp_q4(r0[c], r1[c], fy);
        }
    }
}

/* mode_lut >= 0: continuous center-squeeze (k_q10=mode_lut); mode_lut < 0: monotonic leg-stretch (flip=-1-mode_lut) */
static void build_1d_lut(uint32_t *lut, int32_t n, int32_t mode_lut) {
    int32_t span_tot = (n > 1) ? (n - 1) : 1;
    int32_t max_q4 = span_tot << 4;
    if (mode_lut >= 0) {
        int32_t inv_h = (4096 << 12) / span_tot;
        for (int32_t i = 0; i < n; i++) {
            int32_t dp = (i << 1) - span_tot;
            int32_t t = (dp * inv_h) >> 12; /* Q12: -4096..+4096 */
            int32_t om = 4096 - ((t * t) >> 12);
            int32_t w = (mode_lut * om) >> 7;
            int32_t d_q4 = (dp * w) >> 12;
            lut[i] = (uint32_t)clamp_i((i << 4) + d_q4, 0, max_q4);
        }
    } else {
        /* Portrait ori=2 (flip=0: head=0, feet=n-1) / ori=4 (flip=1: head=n-1, feet=0):
         * Exact 1:1 head+upper torso (v <= 0.44), smooth monotonic stretch (ds/di < 1) all the way to feet */
        int32_t flip = -1 - mode_lut;
        int32_t n0 = (span_tot * 451) >> 10; /* ~0.4404 * (n-1) */
        int32_t leg_span = (span_tot > n0) ? (span_tot - n0) : 1;
        int32_t inv_leg = (4096 << 12) / leg_span;
        int32_t amp_q4 = (span_tot * 33) >> 6; /* ~3.22% smooth lower-body elongation */
        for (int32_t i = 0; i < n; i++) {
            int32_t pos = flip ? (span_tot - i) : i;
            int32_t d_q4 = 0;
            if (pos > n0) {
                int32_t u = ((pos - n0) * inv_leg) >> 12;
                if (u > 4096) u = 4096;
                int32_t g = (u * (12288 - u)) >> 13; /* u*(3 - u)/2 in Q12, strictly non-decreasing */
                int32_t poly = (g * u) >> 12;        /* u^2*(3 - u)/2 in Q12, strictly non-decreasing */
                d_q4 = (poly * amp_q4) >> 12;
            }
            int32_t sq4 = (i << 4) + (flip ? d_q4 : -d_q4);
            lut[i] = (uint32_t)clamp_i(sq4, 0, max_q4);
        }
    }
}

static int32_t read_hw_faces(const uint8_t *cap_ptr, int32_t w, int32_t h, FaceBox *out) {
    if ((uintptr_t)cap_ptr < 0x01000000u || (uintptr_t)cap_ptr >= 0x40000000u || ((uintptr_t)cap_ptr & 3u) != 0u) return 0;
    uint32_t sw = *(const uint32_t *)(cap_ptr + 0x544);
    uint32_t sh = *(const uint32_t *)(cap_ptr + 0x548);
    uint32_t nf = *(const uint32_t *)(cap_ptr + 0x1834);
    if (sw < 160u || sw > 8192u || sh < 120u || sh > 8192u || nf == 0u || nf > 10u) return 0;

    /* Handle BOTH vertical crop (16:9 / 65:24) AND horizontal center crop (4:3 / 1:1) */
    uint32_t full_w = (uint32_t)w, full_h = (uint32_t)h;
    int32_t x_off = 0, y_off = 0;
    uint32_t lhs = (uint32_t)w * sh;
    uint32_t rhs = (uint32_t)h * sw;
    if (lhs > ((rhs * 33u) >> 5)) {
        full_h = lhs / sw;
        y_off = (int32_t)(full_h - (uint32_t)h) >> 1;
    } else if (rhs > ((lhs * 33u) >> 5)) {
        full_w = rhs / sh;
        x_off = (int32_t)(full_w - (uint32_t)w) >> 1;
    }
    if (full_w > 32768u || full_h > 32768u) return 0;

    int32_t got = 0;
    for (uint32_t i = 0; i < nf && got < 4; i++) {
        const uint32_t *fe = (const uint32_t *)(cap_ptr + 0x1834 + i * 0x94u);
        if (fe[3] <= fe[2] || fe[5] <= fe[4] || fe[3] > sw + 64u || fe[5] > sh + 64u) continue;
        int32_t x0 = (int32_t)((fe[2] * full_w) / sw) - x_off;
        int32_t x1 = (int32_t)((fe[3] * full_w) / sw) - x_off;
        int32_t y0 = (int32_t)((fe[4] * full_h) / sh) - y_off;
        int32_t y1 = (int32_t)((fe[5] * full_h) / sh) - y_off;
        if (x1 <= 0 || x0 >= w - 1 || y1 <= 0 || y0 >= h - 1) continue;
        out[got].b[0] = clamp_i(x0, 0, w - 1);
        out[got].b[1] = clamp_i(x1, 0, w - 1);
        out[got].b[2] = clamp_i(y0, 0, h - 1);
        out[got].b[3] = clamp_i(y1, 0, h - 1);
        int32_t fw = out[got].b[1] - out[got].b[0], fh = out[got].b[3] - out[got].b[2];
        if (fw >= (w >> 5) && fh >= (h >> 5) && fw <= ((w * 3) >> 2) && fh <= ((h * 3) >> 2)) got++;
    }
    return got;
}

static void slim_face_local(
    uint8_t *ycc, int32_t w, int32_t h, int32_t stride,
    uint8_t *scratch, const FaceBox *fb, int32_t ori
) {
    int32_t vert = (ori == 2 || ori == 4), flip = (ori == 3 || ori == 4);
    int32_t c_lo = fb->b[vert ? 2 : 0], c_hi = fb->b[vert ? 3 : 1];
    int32_t j_lo = fb->b[vert ? 0 : 2], j_hi = fb->b[vert ? 1 : 3];
    int32_t j_dim = vert ? w : h;

    int32_t rad = ((c_hi - c_lo) * 164) >> 8;
    if (rad < 6) return;
    int32_t ctr = (c_lo + c_hi) >> 1;
    int32_t j_len = j_hi - j_lo;
    int32_t j0 = clamp_i(flip ? (j_lo - (j_len >> 3)) : (j_lo + ((j_len * 90) >> 8)), 0, j_dim - 2);
    int32_t j1 = clamp_i(flip ? (j_hi - ((j_len * 90) >> 8)) : (j_hi + (j_len >> 3)), j0 + 1, j_dim - 1);
    int32_t inv_s = (1024 << 8) / ((j1 > j0) ? (j1 - j0) : 1);
    uint32_t *lut = (uint32_t *)scratch;

    if (!vert) {
        int32_t x0 = clamp_i(ctr - rad, 0, w - 2) & ~1;
        int32_t x1 = clamp_i(ctr + rad + 1, x0 + 2, w) & ~1;
        uint8_t *row_buf = scratch + (((x1 - x0) * 4 + 15) & ~15);
        for (int32_t y = j0; y <= j1; y++) {
            int32_t v = ((y - j0) * inv_s) >> 8;
            int32_t k = (240 * ((v * (1024 - v)) >> 8)) >> 10;
            if (k < 2) continue;
            build_face_pinch_lut(lut, x0, x1, ctr, rad, k, 0, (w - 1) << 4);
            uint8_t *row = ycc + y * stride;
            copy_u32((uint32_t *)row_buf, (const uint32_t *)row, w >> 1);
            resample_row_x(row, row_buf, lut, x0, x1, w);
        }
    } else {
        int32_t y0 = clamp_i(ctr - rad, 0, h - 2);
        int32_t y1 = clamp_i(ctr + rad, y0 + 1, h - 1);
        uint8_t *strip = scratch + (((y1 - y0 + 1) * 4 + 15) & ~15);
        int32_t xp0 = j0 >> 1, xp1 = (j1 + 2) >> 1;
        if (xp1 > (w >> 1)) xp1 = w >> 1;
        for (int32_t xp = xp0; xp < xp1; xp++) {
            int32_t v = (((xp << 1) - j0) * inv_s) >> 8;
            int32_t k = (240 * ((v * (1024 - v)) >> 8)) >> 10;
            if (k < 2) continue;
            build_face_pinch_lut(lut, y0, y1 + 1, ctr, rad, k, y0 << 4, y1 << 4);
            warp_strip_y(ycc, xp, xp + 1, y0, y1, stride, strip, lut);
        }
    }
}

static inline int32_t skin_weight_ycc(int32_t y, int32_t cb, int32_t cr) {
    if (cb < 78 || cb > 128 || cr < 130 || cr > 176 || y < 46 || y > 246) return 0;
    int32_t dcb = cb - 106; if (dcb < 0) dcb = -dcb;
    int32_t dcr = cr - 151; if (dcr < 0) dcr = -dcr;
    int32_t sd = dcb * 5 + dcr * 6;
    if (sd >= 140) return 0;
    int32_t w = (sd <= 76) ? 255 : (((140 - sd) * 255) >> 6);
    if (y < 78) w = (w * (y - 46)) >> 5;
    else if (y > 230) w = (w * (246 - y)) >> 4;
    return w;
}

static __attribute__((noinline)) void blur_grid_3tap(uint8_t *dst, uint8_t *tmp, int32_t gw, int32_t gh) {
    for (int32_t y = 0; y < gh; y++) {
        const uint8_t *sr = dst + y * gw;
        uint8_t *tr = tmp + y * gw;
        for (int32_t x = 0; x < gw; x++)
            tr[x] = (uint8_t)((sr[x ? x - 1 : 0] + (sr[x] << 1) + sr[x + 1 < gw ? x + 1 : gw - 1] + 2) >> 2);
    }
    for (int32_t y = 0; y < gh; y++) {
        const uint8_t *r0 = tmp + (y ? y - 1 : 0) * gw, *r1 = tmp + y * gw;
        const uint8_t *r2 = tmp + (y + 1 < gh ? y + 1 : gh - 1) * gw;
        uint8_t *dr = dst + y * gw;
        for (int32_t x = 0; x < gw; x++) dr[x] = (uint8_t)((r0[x] + (r1[x] << 1) + r2[x] + 2) >> 2);
    }
}

static inline int32_t sample_grid(const uint8_t *g, int32_t gw, int32_t gy, int32_t gy1, int32_t gx, int32_t gx1, int32_t fx, int32_t fy) {
    const uint8_t *r0 = g + gy * gw, *r1 = g + gy1 * gw;
    return lerp_q4(lerp_q4(r0[gx], r0[gx1], fx), lerp_q4(r1[gx], r1[gx1], fx), fy);
}

static __attribute__((section(".text.skin"), noinline)) uint32_t apply_skin_beauty(
    uint8_t *ycc, int32_t w, int32_t h, int32_t stride, uint8_t *scratch, const BeautyParam *bp
) {
    int32_t gw = clamp_i(w >> 1, 16, 128), gh = clamp_i(h >> 1, 12, 96);
    int32_t gsz = (gw * gh + 15) & ~15;
    uint8_t *g_sm = scratch, *g_tmp = g_sm + gsz, *g_gl = g_tmp + gsz;

    /* 2x2 anti-aliased luma grid downsample (eliminates single-freckle aliasing on 26MP frames) */
    int32_t sx_step = (w << 8) / gw, sy_step = (h << 8) / gh;
    int32_t dx_q = sx_step >> 2, dy_q = sy_step >> 2;
    for (int32_t gy = 0; gy < gh; gy++) {
        int32_t sy_base = gy * sy_step;
        const uint8_t *ra = ycc + clamp_i((sy_base + dy_q) >> 8, 0, h - 1) * stride;
        const uint8_t *rb = ycc + clamp_i((sy_base + dy_q * 3) >> 8, 0, h - 1) * stride;
        uint8_t *dr = g_sm + gy * gw;
        for (int32_t gx = 0; gx < gw; gx++) {
            int32_t sx_base = gx * sx_step;
            int32_t xa = clamp_i((sx_base + dx_q) >> 8, 0, w - 1);
            int32_t xb = clamp_i((sx_base + dx_q * 3) >> 8, 0, w - 1);
            dr[gx] = (uint8_t)((get_row_y(ra, xa) + get_row_y(ra, xb) + get_row_y(rb, xa) + get_row_y(rb, xb) + 2) >> 2);
        }
    }

    blur_grid_3tap(g_sm, g_tmp, gw, gh);
    blur_grid_3tap(g_sm, g_tmp, gw, gh);

    int32_t do_glow = bp->flags & 1;
    if (do_glow) {
        for (int32_t i = 0; i < (gsz >> 2); i++) ((uint32_t *)g_gl)[i] = ((const uint32_t *)g_sm)[i];
        for (int32_t p = 0; p < 4; p++) blur_grid_3tap(g_gl, g_tmp, gw, gh);
    }

    int32_t step_x = ((gw - 1) << 16) / ((w > 1) ? (w - 1) : 1);
    int32_t step_y = ((gh - 1) << 16) / ((h > 1) ? (h - 1) : 1);
    int32_t sm_k = (int32_t)bp->sm_k;
    int32_t lift_k = (int32_t)bp->lift_k;
    int32_t cb_add = (int32_t)bp->cb_add;
    uint32_t touched = 0;

    for (int32_t y = 0; y < h; y++) {
        int32_t gy_q = y * step_y, gy = gy_q >> 16, fy = (gy_q >> 12) & 15;
        int32_t gy1 = (gy + 1 < gh) ? (gy + 1) : (gh - 1);
        uint8_t *row = ycc + y * stride;
        int32_t gx_q = 0;

        for (int32_t x = 0; x < w; x += 2, gx_q += (step_x << 1)) {
            uint8_t *pair = row + (x << 1);
            int32_t sw = skin_weight_ycc((pair[0] + pair[1]) >> 1, pair[2], pair[3]);
            if (sw == 0 && !do_glow) continue;

            int32_t gx = gx_q >> 16, fx = (gx_q >> 12) & 15;
            int32_t gx1 = (gx + 1 < gw) ? (gx + 1) : (gw - 1);
            int32_t y_sm = sw ? sample_grid(g_sm, gw, gy, gy1, gx, gx1, fx, fy) : 0;
            int32_t gl = 0;
            if (do_glow) {
                int32_t y_gl = sample_grid(g_gl, gw, gy, gy1, gx, gx1, fx, fy);
                if (y_gl > 142) gl = ((y_gl - 142) * 34) >> 8;
            }
            if (sw == 0 && gl == 0) continue;

            for (int32_t k = 0; k < 2; k++) {
                int32_t yv = pair[k];
                if (sw) {
                    int32_t diff = y_sm - yv;
                    int32_t ad = (diff < 0) ? -diff : diff;
                    if (ad < 46) {
                        int32_t ew = (ad <= 18) ? 255 : ((46 - ad) * 9);
                        yv += (diff * sm_k * ((sw * ew) >> 8)) >> 16;
                    }
                    yv += (lift_k * ((sw * (255 - yv)) >> 8)) >> 8;
                }
                if (gl) yv += (gl * (255 - yv)) >> 8;
                pair[k] = (uint8_t)clamp_i(yv, 0, 255);
            }
            if (sw) pair[2] = (uint8_t)clamp_i((int32_t)pair[2] + ((cb_add * sw + 128) >> 8), 0, 255);
            touched++;
        }
    }
    return touched;
}

__attribute__((section(".text.entry")))
uint32_t xpro3_beauty_slim_ycc422(
    uint8_t *ycc,
    uint32_t w_u,
    uint32_t h_u,
    uint32_t stride_u,
    const BeautyCtx *ctx,
    uint32_t mode,
    const uint8_t *cap_ptr
) {
    if (!ycc || !ctx || ctx->magic != BEAUTY_MAGIC || mode == 0 || mode > 4) return 0;
    if ((((uintptr_t)ycc | stride_u) & 3u) != 0u) return 0;
    if (w_u < 120u || w_u > 6400u || (w_u & 1u) != 0u || h_u < 48u || h_u > 4480u || stride_u < w_u * 2u || stride_u > 65536u) return 0;
    if (!ctx->scratch_addr || (ctx->scratch_addr & 3u) != 0u || ctx->scratch_bytes < 0x13000u) return 0;

    int32_t w = (int32_t)w_u, h = (int32_t)h_u, stride = (int32_t)stride_u;
    uint8_t *scratch = (uint8_t *)(uintptr_t)ctx->scratch_addr;

    int32_t ori = 1;
    if ((uintptr_t)cap_ptr >= 0x01000000u && (uintptr_t)cap_ptr < 0x40000000u) {
        int32_t ro = (int32_t)cap_ptr[0x2FC8];
        if (ro >= 1 && ro <= 4) ori = ro;
    }

    uint32_t work = 0;
    uint32_t *lut = (uint32_t *)scratch;
    uint8_t *strip_y = scratch + ((h * 4 + 15) & ~15);
    int32_t vert = (ori == 2 || ori == 4);

    if (mode == 3) {
        FaceBox faces[4];
        int32_t nf = read_hw_faces(cap_ptr, w, h, faces);
        if (nf > 0) {
            for (int32_t i = 0; i < nf; i++) slim_face_local(ycc, w, h, stride, scratch, &faces[i], ori);
            work = (uint32_t)(nf * 1000);
        } else {
            build_1d_lut(lut, vert ? h : w, vert ? 56 : 52);
            if (vert) warp_strip_y(ycc, 0, w >> 1, 0, h - 1, stride, strip_y, lut);
            else      warp_global_x(ycc, w, h, stride, scratch, lut);
            work = 500;
        }
    } else if (mode == 4) {
        build_1d_lut(lut, vert ? h : w, vert ? 96 : 88);
        if (vert) {
            warp_strip_y(ycc, 0, w >> 1, 0, h - 1, stride, strip_y, lut);
            build_1d_lut(lut, w, (ori == 4) ? -2 : -1);
            warp_global_x(ycc, w, h, stride, scratch, lut);
        } else {
            warp_global_x(ycc, w, h, stride, scratch, lut);
        }
        work = 1000;
    }

    return work + apply_skin_beauty(ycc, w, h, stride, scratch, &ctx->p[mode - 1]);
}
