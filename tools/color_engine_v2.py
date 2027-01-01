#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""Xp3 EROS Color Engine v2 -- Perceptual 12-bit 16x16x16 3D LUT Calibration & Conditioning.

Pure-NumPy clean-room color pipeline (zero SciPy / third-party binary LUT dependencies):
  1. Perceptual Oklab / OkLCh gamut mapping, high-saturation Color Chrome luminance deepening,
     sector-aware red/orange knee compression, and neutral-spine luma-chroma conservation.
  2. Decoupled global prior fitting (16-knot monotone 1D tone shaper + 3x3 matrix via ALS)
     paired with pure-NumPy Jacobi-preconditioned Conjugate Gradient 3D Tikhonov-Laplacian
     residual smoothing and bidirectional isotonic per-axis monotonicity enforcement (zero folds).
  3. Calibrated clean-room generators for the 7 built-in trademark-free Xp3 EROS looks.
"""

from __future__ import annotations

import numpy as np

N = 16
N3 = N ** 3
GRID_1D = np.linspace(0.0, 1.0, N, dtype=np.float64)
_R, _G, _B = np.meshgrid(GRID_1D, GRID_1D, GRID_1D, indexing="ij")
GRID = np.stack([_R, _G, _B], axis=-1)
GRID_FLAT = GRID.reshape(-1, 3)


def _build_laplacian_degree() -> np.ndarray:
    """Exact diagonal degree of the 3D 6-neighbor Neumann grid Laplacian (N x N x N)."""
    deg_1d = np.full(N, 2.0, dtype=np.float64)
    deg_1d[0] = 1.0
    deg_1d[-1] = 1.0
    dx, dy, dz = np.meshgrid(deg_1d, deg_1d, deg_1d, indexing="ij")
    return (dx + dy + dz).ravel()


_LAP_DEG = _build_laplacian_degree()


def _laplacian_3d_flat(x_flat: np.ndarray) -> np.ndarray:
    """Compute exact (S^T S) @ x_flat on the 16x16x16 lattice in pure NumPy."""
    vol = x_flat.reshape(N, N, N, -1)
    out = np.zeros_like(vol)
    d0 = np.diff(vol, axis=0)
    out[:-1, :, :, :] -= d0
    out[1:, :, :, :] += d0
    d1 = np.diff(vol, axis=1)
    out[:, :-1, :, :] -= d1
    out[:, 1:, :, :] += d1
    d2 = np.diff(vol, axis=2)
    out[:, :, :-1, :] -= d2
    out[:, :, 1:, :] += d2
    return out.reshape(N3, -1)


def _solve_spd_cg(
    diag_w: np.ndarray,
    lam_sq: float,
    rhs: np.ndarray,
    x_init: np.ndarray,
    max_iters: int = 60,
    tol: float = 1e-12,
) -> np.ndarray:
    """Solve (diag(diag_w) + lam_sq * S^T S) X = rhs via Jacobi-preconditioned Conjugate Gradient."""
    x = x_init.copy()
    inv_m = 1.0 / np.maximum(diag_w + lam_sq * _LAP_DEG, 1e-12)

    def matvec(v: np.ndarray) -> np.ndarray:
        return diag_w[:, None] * v + lam_sq * _laplacian_3d_flat(v)

    r = rhs - matvec(x)
    z = inv_m[:, None] * r
    p = z.copy()
    rz = np.sum(r * z, axis=0)
    rhs_norm = np.maximum(np.linalg.norm(rhs, axis=0), 1e-12)

    for _ in range(max_iters):
        if float(np.max(np.linalg.norm(r, axis=0) / rhs_norm)) <= tol:
            break
        ap = matvec(p)
        denom = np.maximum(np.sum(p * ap, axis=0), 1e-30)
        alpha = rz / denom
        x = x + p * alpha[None, :]
        r = r - ap * alpha[None, :]
        z = inv_m[:, None] * r
        rz_new = np.sum(r * z, axis=0)
        beta = rz_new / np.maximum(rz, 1e-30)
        p = z + p * beta[None, :]
        rz = rz_new
    return x


# ---------------------------------------------------------------------------
# Color space conversions: sRGB <-> Linear <-> Oklab <-> OkLCh <-> CIELAB
# ---------------------------------------------------------------------------
def srgb_to_linear(rgb: np.ndarray) -> np.ndarray:
    c = np.clip(rgb, 0.0, 1.0)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(lin: np.ndarray) -> np.ndarray:
    c = np.clip(lin, 0.0, 1.0)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * (np.maximum(c, 0.0) ** (1.0 / 2.4)) - 0.055)


def linear_to_oklab(lin: np.ndarray) -> np.ndarray:
    r, g, b = lin[..., 0], lin[..., 1], lin[..., 2]
    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_ = np.cbrt(np.maximum(l, 0.0))
    m_ = np.cbrt(np.maximum(m, 0.0))
    s_ = np.cbrt(np.maximum(s, 0.0))
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, a, bb], axis=-1)


def oklab_to_linear(lab: np.ndarray) -> np.ndarray:
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b
    l = l_ ** 3
    m = m_ ** 3
    s = s_ ** 3
    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    bb = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return np.stack([r, g, bb], axis=-1)


def srgb_to_oklch(rgb: np.ndarray) -> np.ndarray:
    lab = linear_to_oklab(srgb_to_linear(rgb))
    C = np.hypot(lab[..., 1], lab[..., 2])
    h = np.arctan2(lab[..., 2], lab[..., 1])
    return np.stack([lab[..., 0], C, h], axis=-1)


def oklch_to_srgb_gamut_mapped(lch: np.ndarray, knee: float = 0.82) -> np.ndarray:
    """Convert OkLCh -> sRGB with hue-preserving soft gamut compression (zero hard clipping jumps)."""
    L = np.clip(lch[..., 0], 0.0, 1.0)
    C = np.maximum(lch[..., 1], 0.0)
    h = lch[..., 2]
    cos_h = np.cos(h)
    sin_h = np.sin(h)

    lab_full = np.stack([L, C * cos_h, C * sin_h], axis=-1)
    lin_raw = oklab_to_linear(lab_full)
    oob = (lin_raw.min(-1) < 0.0) | (lin_raw.max(-1) > 1.0)
    if np.any(oob):
        lo = np.zeros(int(oob.sum()), dtype=np.float64)
        hi = C[oob].copy()
        L_o, c_o, s_o = L[oob], cos_h[oob], sin_h[oob]
        for _ in range(10):
            mid = 0.5 * (lo + hi)
            test = oklab_to_linear(np.stack([L_o, mid * c_o, mid * s_o], axis=-1))
            inside = (test.min(-1) >= -1e-6) & (test.max(-1) <= 1.0 + 1e-6)
            lo = np.where(inside, mid, lo)
            hi = np.where(inside, hi, mid)
        c_max = np.maximum(lo, 1e-6)
        c_orig = C[oob]
        t = knee * c_max
        excess = np.maximum(c_orig - t, 0.0)
        span = np.maximum(c_max - t, 1e-6)
        c_mapped = np.where(c_orig <= t, c_orig, t + span * np.tanh(excess / span))
        lab_full[oob, 1] = c_mapped * c_o
        lab_full[oob, 2] = c_mapped * s_o
        lin_raw = oklab_to_linear(lab_full)
    return linear_to_srgb(np.clip(lin_raw, 0.0, 1.0))


def srgb_to_cielab(rgb: np.ndarray) -> np.ndarray:
    lin = srgb_to_linear(rgb)
    M = np.array(
        [
            [0.4124564, 0.3575761, 0.1804375],
            [0.2126729, 0.7151522, 0.0721750],
            [0.0193339, 0.1191920, 0.9503041],
        ]
    )
    xyz = (lin @ M.T) / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(np.maximum(xyz, 0.0)), 7.787 * xyz + 16.0 / 116.0)
    return np.stack(
        [116.0 * f[..., 1] - 16.0, 500.0 * (f[..., 0] - f[..., 1]), 200.0 * (f[..., 1] - f[..., 2])],
        axis=-1,
    )


# ---------------------------------------------------------------------------
# Decoupled global prior (monotone 1D shaper + 3x3 matrix) + 3D Laplacian smooth
# ---------------------------------------------------------------------------
def _hats(x: np.ndarray, K: int = 15) -> np.ndarray:
    t = np.clip(x, 0.0, 1.0) * K
    i = np.minimum(np.floor(t).astype(int), K - 1)
    f = t - i
    H = np.zeros((len(x), K + 1), dtype=np.float64)
    r = np.arange(len(x))
    H[r, i] = 1.0 - f
    H[r, i + 1] = f
    return H


def fit_global_prior(src_lut: np.ndarray, iters: int = 10) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Fit dst ~ T(src) @ M.T with monotone 16-knot shared 1D shaper via alternating least squares."""
    src = GRID_FLAT
    dst = src_lut.reshape(-1, 3)
    ok = (src.max(-1) < 0.99) & (dst.max(-1) < 0.995) & (dst.min(-1) > 0.005)
    if int(ok.sum()) < 16:
        ok = (src.max(-1) < 0.99) & (src.min(-1) > 0.01)
    if int(ok.sum()) < 16:
        ok = np.ones(len(src), dtype=bool)
    s_fit, d_fit = src[ok], dst[ok]
    knots = np.linspace(0.0, 1.0, N)
    M = np.eye(3)
    Hs = [_hats(s_fit[:, c], N - 1) for c in range(3)]
    for _ in range(iters):
        Tc = np.stack([H @ knots for H in Hs], axis=-1)
        M = np.linalg.lstsq(Tc, d_fit, rcond=None)[0].T
        A = np.concatenate([sum(M[j, c] * Hs[c] for c in range(3)) for j in range(3)])
        knots = np.linalg.lstsq(A, d_fit.T.ravel(), rcond=None)[0]
        knots[0] = 0.0
        knots = np.maximum.accumulate(np.clip(knots, 0.0, 1.0))
        if knots[-1] > 1e-4:
            knots = knots / knots[-1]
    Tc = np.stack([H @ knots for H in Hs], axis=-1)
    M = np.linalg.lstsq(Tc, d_fit, rcond=None)[0].T
    prior = np.clip(np.stack([_hats(src[:, c], N - 1) @ knots for c in range(3)], axis=-1) @ M.T, 0.0, 1.0)
    return knots, M, prior.reshape(N, N, N, 3)


def smooth_residual_against_prior(
    lut: np.ndarray,
    smooth_lambda: float = 0.65,
    prior_lambda: float = 0.04,
    anchor_white: bool = True,
) -> tuple[np.ndarray, dict]:
    """Solve (W + lam^2*StS + p_lam^2*I) x = W*y + lam^2*StS*prior + p_lam^2*prior in pure NumPy."""
    knots, M, prior = fit_global_prior(lut)
    y = lut.reshape(-1, 3)
    p = prior.reshape(-1, 3)
    sat_mask = (GRID_FLAT.max(-1) - GRID_FLAT.min(-1)) < 0.02
    clipped_mask = (y.min(-1) <= 0.001) | (y.max(-1) >= 0.999)
    w = np.ones(N3, dtype=np.float64)
    w[clipped_mask] = 0.35
    w[sat_mask] = 1.6
    w[0] = 400.0
    if anchor_white:
        w[N3 - 1] = 400.0
    lam_sq = smooth_lambda ** 2
    plam_sq = prior_lambda ** 2
    rhs = (w[:, None] * y) + lam_sq * _laplacian_3d_flat(p) + plam_sq * p
    solved = _solve_spd_cg(w + plam_sq, lam_sq, rhs, y)
    solved = np.clip(solved, 0.0, 1.0).reshape(N, N, N, 3)
    info = {
        "tone_knots": [round(float(v), 4) for v in knots],
        "matrix_q10": np.round(M * 1024.0).astype(int).tolist(),
    }
    return solved, info


def enforce_monotonic_axes(lut: np.ndarray, strength: float = 1.0, min_step: float = 0.0015) -> np.ndarray:
    """Bidirectional isotonic per-axis monotonicity projection so trilinear interpolation never folds."""
    _ = min_step
    out = lut.copy()
    n_grid = out.shape[0]
    for c in range(3):
        sl = np.take(out[..., c], range(n_grid), axis=c)
        fwd = np.maximum.accumulate(sl, axis=c)
        bwd = np.flip(np.minimum.accumulate(np.flip(sl, axis=c), axis=c), axis=c)
        iso = 0.5 * (fwd + bwd)
        blended = sl * (1.0 - strength) + iso * strength
        if c == 0:
            out[..., 0] = blended
        elif c == 1:
            out[..., 1] = blended
        else:
            out[..., 2] = blended
    return np.clip(out, 0.0, 1.0)


def apply_color_chrome_and_toning(
    lut: np.ndarray,
    chrome_strength: float = 0.06,
    blue_chrome: float = 0.0,
    chroma_scale: float = 1.0,
    shadow_tint_oklab: tuple[float, float] = (0.0, 0.0),
    mid_tint_oklab: tuple[float, float] = (0.0, 0.0),
    high_tint_oklab: tuple[float, float] = (0.0, 0.0),
    hue_rotations: list[tuple[float, float, float, float]] | None = None,
    soft_knee: float = 0.80,
    sat_knee: float = 0.62,
    red_knee: float = 0.48,
    red_compress: float = 0.55,
) -> np.ndarray:
    """Perceptual Color Chrome luminance deepening + OkLCh sector sculpting + soft gamut mapping."""
    lch = srgb_to_oklch(lut)
    L, C, h = lch[..., 0], lch[..., 1], lch[..., 2]

    cusp = 0.30 * np.sin(np.pi * np.clip(L, 0.02, 0.98)) ** 0.85 + 0.02
    s_norm = np.clip(C / cusp, 0.0, 1.2)

    if chrome_strength != 0.0:
        cc_w = np.clip((s_norm - 0.32) / 0.68, 0.0, 1.0) ** 1.6
        mid_env = np.clip(L / 0.18, 0.0, 1.0) * np.clip((1.0 - L) / 0.12, 0.0, 1.0)
        L = L - chrome_strength * cc_w * mid_env

    if blue_chrome != 0.0:
        h_deg = np.degrees(h) % 360.0
        d_blue = ((h_deg - 258.0 + 180.0) % 360.0) - 180.0
        b_w = np.exp(-0.5 * (d_blue / 26.0) ** 2) * np.clip((s_norm - 0.20) / 0.70, 0.0, 1.0)
        L = L - blue_chrome * 0.065 * b_w * np.clip(L / 0.20, 0.0, 1.0)
        C = C * (1.0 + blue_chrome * 0.10 * b_w)

    if hue_rotations:
        h_deg = np.degrees(h) % 360.0
        dh_acc = np.zeros_like(h)
        cm_acc = np.ones_like(C)
        for center_deg, width_deg, delta_deg, c_mul in hue_rotations:
            d = ((h_deg - center_deg + 180.0) % 360.0) - 180.0
            hw = np.exp(-0.5 * (d / width_deg) ** 2) * np.clip(s_norm / 0.35, 0.0, 1.0)
            dh_acc += np.radians(delta_deg) * hw
            cm_acc *= 1.0 + (c_mul - 1.0) * hw
        h = h + dh_acc
        C = C * cm_acc

    band_chroma = (
        1.0
        - 0.18 * (np.clip(1.0 - L / 0.20, 0.0, 1.0) ** 1.6)
        - 0.22 * (np.clip((L - 0.78) / 0.22, 0.0, 1.0) ** 1.5)
    )
    C = C * chroma_scale * band_chroma

    cusp_post = 0.30 * np.sin(np.pi * np.clip(L, 0.02, 0.98)) ** 0.85 + 0.02
    s_post = C / cusp_post
    h_post_deg = np.degrees(h) % 360.0
    d_red = ((h_post_deg - 20.0 + 180.0) % 360.0) - 180.0
    red_w = np.exp(-0.5 * (d_red / 22.0) ** 2)
    eff_knee = sat_knee * (1.0 - red_w) + red_knee * red_w
    eff_span = 0.42 * (1.0 - red_compress * red_w)
    over = np.maximum(s_post - eff_knee, 0.0)
    s_comp = np.where(
        s_post <= eff_knee,
        s_post,
        eff_knee + eff_span * np.tanh(over / np.maximum(eff_span, 1e-4)),
    )
    C = s_comp * cusp_post

    a = C * np.cos(h)
    b = C * np.sin(h)
    sh_fade = (1.0 - np.exp(-14.0 * L)) * (np.clip((0.50 - L) / 0.50, 0.0, 1.0) ** 1.5)
    md_fade = np.exp(-((L - 0.48) / 0.24) ** 2) * np.clip(L / 0.12, 0.0, 1.0) * np.clip((1.0 - L) / 0.14, 0.0, 1.0)
    hi_fade = np.clip((L - 0.42) / 0.58, 0.0, 1.0) * (1.0 - np.clip(L, 0.0, 1.0) ** 4)
    a += shadow_tint_oklab[0] * sh_fade + mid_tint_oklab[0] * md_fade + high_tint_oklab[0] * hi_fade
    b += shadow_tint_oklab[1] * sh_fade + mid_tint_oklab[1] * md_fade + high_tint_oklab[1] * hi_fade

    out_lch = np.stack([L, np.hypot(a, b), np.arctan2(b, a)], axis=-1)
    return oklch_to_srgb_gamut_mapped(out_lch, knee=soft_knee)


def soft_shoulder_tone(
    lut: np.ndarray,
    target_diag: np.ndarray,
    blend: float = 0.65,
    chroma_damp: float = 0.35,
) -> np.ndarray:
    """Remap neutral luminance smoothly onto target_diag with perceptual luma-chroma conservation."""
    ok = linear_to_oklab(srgb_to_linear(lut))
    L_in = np.clip(ok[..., 0], 0.0, 1.0)
    C = np.hypot(ok[..., 1], ok[..., 2])
    h = np.arctan2(ok[..., 2], ok[..., 1])
    diag_srgb = np.stack([target_diag, target_diag, target_diag], axis=-1)
    L_tgt_1d = linear_to_oklab(srgb_to_linear(diag_srgb))[..., 0]
    spine = np.array([ok[k, k, k, 0] for k in range(N)])
    for k in range(1, N):
        if spine[k] <= spine[k - 1] + 1e-4:
            spine[k] = spine[k - 1] + 1e-4
    spine = (spine - spine[0]) / max(spine[-1] - spine[0], 1e-5)
    spine[0], spine[-1] = 0.0, 1.0
    L_new = np.interp(L_in, spine, L_tgt_1d)
    L_blend = L_in * (1.0 - blend) + L_new * blend

    if chroma_damp > 0.0:
        cusp = 0.30 * np.sin(np.pi * np.clip(L_in, 0.02, 0.98)) ** 0.85 + 0.02
        s_norm = np.clip(C / cusp, 0.0, 1.2)
        sat_w = np.clip((s_norm - 0.25) / 0.55, 0.0, 1.0)
        luma_fade = np.clip((L_in - 0.04) / 0.14, 0.0, 1.0)
        ratio = np.where(L_blend > L_in, np.maximum(L_in, 1e-4) / np.maximum(L_blend, 1e-4), 1.0)
        C = C * (ratio ** (chroma_damp * sat_w * luma_fade))

    out_lch = np.stack([L_blend, C, h], axis=-1)
    return oklch_to_srgb_gamut_mapped(out_lch, knee=0.82)


def decast_raw_lut(raw_lut: np.ndarray, neutral_keep: float = 0.35, chroma_taper: float = 0.55) -> np.ndarray:
    """Attenuate unintended neutral-spine color cast without inflating saturated primaries."""
    ok = linear_to_oklab(srgb_to_linear(raw_lut))
    spine_L = np.array([ok[k, k, k, 0] for k in range(N)])
    spine_a = np.array([ok[k, k, k, 1] for k in range(N)])
    spine_b = np.array([ok[k, k, k, 2] for k in range(N)])
    order = np.argsort(spine_L)
    sL, sa, sb = spine_L[order], spine_a[order], spine_b[order]
    C = np.hypot(ok[..., 1], ok[..., 2])
    cusp = 0.30 * np.sin(np.pi * np.clip(ok[..., 0], 0.02, 0.98)) ** 0.85 + 0.02
    s_norm = np.clip(C / cusp, 0.0, 1.2)
    taper = 1.0 - chroma_taper * (np.clip((s_norm - 0.12) / 0.55, 0.0, 1.0) ** 1.3)
    rm_a = np.interp(ok[..., 0], sL, sa) * (1.0 - neutral_keep) * taper
    rm_b = np.interp(ok[..., 0], sL, sb) * (1.0 - neutral_keep) * taper
    ok[..., 1] -= rm_a
    ok[..., 2] -= rm_b
    return oklch_to_srgb_gamut_mapped(
        np.stack([ok[..., 0], np.hypot(ok[..., 1], ok[..., 2]), np.arctan2(ok[..., 2], ok[..., 1])], axis=-1),
        knee=0.82,
    )


def _analytical_film_base(
    matrix_3x3: list[list[float]],
    tone_diag: np.ndarray,
    sat_boost: float = 1.0,
) -> np.ndarray:
    """Clean-room analytical 3D LUT base (linear matrix + Oklab neutral tone curve)."""
    M = np.asarray(matrix_3x3, dtype=np.float64)
    lin = srgb_to_linear(GRID)
    lin_m = np.clip(lin @ M.T, 0.0, 1.0)
    srgb_m = linear_to_srgb(lin_m)
    lch = srgb_to_oklch(srgb_m)
    lch[..., 1] = lch[..., 1] * sat_boost
    base = oklch_to_srgb_gamut_mapped(lch, knee=0.82)
    base = soft_shoulder_tone(base, tone_diag, blend=0.85, chroma_damp=0.45)
    base[0, 0, 0] = [0.0, 0.0, 0.0]
    base[15, 15, 15] = [1.0, 1.0, 1.0]
    return base


def build_cinf_mono_lut() -> np.ndarray:
    """Slot 6 EROS MONO: True C-inf street monochrome S-curve with centered 18%-gray inflection."""
    R, G, B = GRID[..., 0], GRID[..., 1], GRID[..., 2]
    lin_r, lin_g, lin_b = srgb_to_linear(R), srgb_to_linear(G), srgb_to_linear(B)
    y_lin = np.clip(0.42 * lin_r + 0.44 * lin_g + 0.14 * lin_b, 0.0, 1.0)
    y_srgb = linear_to_srgb(y_lin)

    k = 6.8
    lin_mix = 0.12

    def _logistic_norm(x: np.ndarray | float, x0_val: float) -> np.ndarray | float:
        raw_s = 1.0 / (1.0 + np.exp(-k * (x - x0_val)))
        s_min = 1.0 / (1.0 + np.exp(-k * (0.0 - x0_val)))
        s_max = 1.0 / (1.0 + np.exp(-k * (1.0 - x0_val)))
        return (raw_s - s_min) / (s_max - s_min)

    lo_x0, hi_x0 = 0.40, 0.56
    for _ in range(18):
        mid_x0 = 0.5 * (lo_x0 + hi_x0)
        val = (1.0 - lin_mix) * _logistic_norm(0.473, mid_x0) + lin_mix * 0.473
        if val > 0.473:
            lo_x0 = mid_x0
        else:
            hi_x0 = mid_x0
    x0 = 0.5 * (lo_x0 + hi_x0)

    s_norm = _logistic_norm(y_srgb, x0)
    y_out = np.clip((1.0 - lin_mix) * s_norm + lin_mix * y_srgb, 0.0, 1.0)
    y_out[0, 0, 0] = 0.0
    y_out[15, 15, 15] = 1.0
    return np.stack([y_out, y_out, y_out], axis=-1)


def build_public_v2_lut_set() -> tuple[dict[str, np.ndarray], dict[str, dict]]:
    """Build all 7 clean-room trademark-free Color Engine v2 (16, 16, 16, 3) float64 LUTs."""
    out: dict[str, np.ndarray] = {}
    meta: dict[str, dict] = {}

    def finalize(
        slug: str,
        stage: np.ndarray,
        smooth_lam: float,
        prior_lam: float,
        white_ceil: tuple[float, float, float] = (1.0, 1.0, 1.0),
        is_bw: bool = False,
    ) -> None:
        if is_bw:
            arr = stage.copy()
            arr[0, 0, 0] = [0.0, 0.0, 0.0]
            arr[15, 15, 15] = [1.0, 1.0, 1.0]
            _, info = smooth_residual_against_prior(arr, smooth_lambda=0.05, prior_lambda=0.0)
            info["engine"] = "color_v2_cinf_mono"
            out[slug] = arr
            meta[slug] = info
            return
        sm, info = smooth_residual_against_prior(
            stage, smooth_lambda=smooth_lam, prior_lambda=prior_lam, anchor_white=True
        )
        for _ in range(3):
            sm = enforce_monotonic_axes(sm, strength=1.0)
        sm = np.clip(sm, 0.0, 1.0)
        sm[0, 0, 0] = [0.0, 0.0, 0.0]
        sm[15, 15, 15] = [1.0, 1.0, 1.0]
        knee_hi = 0.80
        for c in range(3):
            wc = float(white_ceil[c])
            if wc < 1.0:
                ch = sm[..., c]
                sm[..., c] = np.where(
                    ch <= knee_hi,
                    ch,
                    knee_hi + (wc - knee_hi) * (ch - knee_hi) / (1.0 - knee_hi),
                )
        sm[0, 0, 0] = [0.0, 0.0, 0.0]
        sm[15, 15, 15] = [float(white_ceil[0]), float(white_ceil[1]), float(white_ceil[2])]
        info["engine"] = "color_v2_clean_room"
        out[slug] = np.clip(sm, 0.0, 1.0)
        meta[slug] = info

    # 1. EROS T800 ("tungsten-hal"): open night toe, emerald-cyan shadows, clean mid-gray, warm tungsten highs
    night_diag = np.array(
        [0.000, 0.056, 0.122, 0.190, 0.262, 0.336, 0.412, 0.488, 0.564, 0.640, 0.714, 0.786, 0.852, 0.912, 0.962, 1.000]
    )
    base_n = _analytical_film_base([[0.94, 0.04, 0.02], [-0.02, 1.02, 0.00], [0.00, 0.04, 0.96]], night_diag, sat_boost=1.02)
    base_n = apply_color_chrome_and_toning(
        base_n,
        chrome_strength=0.036,
        blue_chrome=0.38,
        chroma_scale=1.04,
        shadow_tint_oklab=(-0.022, -0.006),
        mid_tint_oklab=(-0.004, -0.001),
        high_tint_oklab=(0.001, 0.003),
        hue_rotations=[(22.0, 18.0, -4.5, 0.96)],
        soft_knee=0.80,
        sat_knee=0.62,
        red_knee=0.46,
        red_compress=0.60,
    )
    finalize("tungsten-hal", base_n, smooth_lam=0.62, prior_lam=0.05)

    # 2. SOLAR 800 ("daylight-hal"): warm daylight clarity, de-yellowed clean midtones, soft creamy ceiling
    day_diag = np.array(
        [0.000, 0.058, 0.126, 0.196, 0.268, 0.340, 0.414, 0.488, 0.562, 0.638, 0.712, 0.784, 0.852, 0.912, 0.962, 1.000]
    )
    base_d = _analytical_film_base([[1.02, 0.00, -0.02], [0.00, 1.00, 0.00], [-0.02, 0.02, 1.00]], day_diag, sat_boost=1.02)
    base_d = apply_color_chrome_and_toning(
        base_d,
        chrome_strength=0.034,
        blue_chrome=0.28,
        chroma_scale=1.03,
        shadow_tint_oklab=(-0.006, -0.003),
        mid_tint_oklab=(0.002, 0.005),
        high_tint_oklab=(0.001, 0.003),
        hue_rotations=[(22.0, 18.0, -3.5, 0.95), (52.0, 18.0, -2.5, 0.98)],
        soft_knee=0.80,
        sat_knee=0.62,
        red_knee=0.46,
        red_compress=0.60,
    )
    finalize("daylight-hal", base_d, smooth_lam=0.68, prior_lam=0.05, white_ceil=(1.0, 0.992, 0.965))

    # 3. TOKYO 88 ("cyber-teal"): deep neon teal shadows & bold crimson-warm highlights, zero blown-white clip
    cyber_diag = np.array(
        [0.000, 0.050, 0.110, 0.172, 0.240, 0.312, 0.388, 0.468, 0.548, 0.628, 0.706, 0.780, 0.848, 0.908, 0.958, 1.000]
    )
    base_c = _analytical_film_base([[1.12, -0.06, -0.06], [-0.04, 1.08, -0.04], [-0.04, -0.04, 1.08]], cyber_diag, sat_boost=1.22)
    base_c = apply_color_chrome_and_toning(
        base_c,
        chrome_strength=0.055,
        blue_chrome=0.50,
        chroma_scale=1.05,
        shadow_tint_oklab=(-0.014, -0.010),
        high_tint_oklab=(0.006, 0.002),
        hue_rotations=[(26.0, 24.0, -4.5, 1.00), (255.0, 32.0, -6.0, 1.10)],
        soft_knee=0.74,
        sat_knee=0.68,
        red_knee=0.52,
        red_compress=0.52,
    )
    finalize("cyber-teal", base_c, smooth_lam=0.70, prior_lam=0.06)

    # 4. SKIN 400 ("warm-portrait"): airy open shadows, luminous warm peach skin, smooth highlight roll-off
    skin_diag = np.array(
        [0.000, 0.058, 0.128, 0.200, 0.272, 0.342, 0.412, 0.478, 0.546, 0.616, 0.686, 0.756, 0.822, 0.886, 0.946, 1.000]
    )
    base_p = _analytical_film_base([[1.03, 0.01, -0.04], [0.00, 1.01, -0.01], [-0.03, 0.02, 1.01]], skin_diag, sat_boost=0.98)
    base_p = apply_color_chrome_and_toning(
        base_p,
        chrome_strength=0.025,
        blue_chrome=0.15,
        chroma_scale=0.98,
        shadow_tint_oklab=(0.001, 0.003),
        mid_tint_oklab=(0.002, 0.005),
        high_tint_oklab=(0.001, 0.004),
        hue_rotations=[
            (22.0, 16.0, -7.0, 0.88),
            (48.0, 15.0, +1.5, 1.02),
            (255.0, 24.0, +3.5, 1.00),
        ],
        soft_knee=0.80,
        sat_knee=0.56,
        red_knee=0.42,
        red_compress=0.68,
    )
    finalize("warm-portrait", base_p, smooth_lam=0.68, prior_lam=0.06)

    # 5. SLIDE 64 ("slide-vivid"): documentary reversal positive -- cobalt skies, jewel reds, rich shadow density
    slide_diag = np.array(
        [0.000, 0.064, 0.130, 0.194, 0.262, 0.332, 0.402, 0.474, 0.548, 0.624, 0.700, 0.774, 0.844, 0.906, 0.958, 1.000]
    )
    base_s = _analytical_film_base([[1.08, -0.05, -0.03], [-0.02, 1.02, 0.00], [-0.03, -0.03, 1.06]], slide_diag, sat_boost=1.05)
    base_s = apply_color_chrome_and_toning(
        base_s,
        chrome_strength=0.050,
        blue_chrome=0.60,
        chroma_scale=1.10,
        shadow_tint_oklab=(-0.002, -0.004),
        mid_tint_oklab=(0.001, 0.004),
        high_tint_oklab=(0.001, 0.003),
        hue_rotations=[
            (256.0, 28.0, +4.0, 1.14),
            (24.0, 20.0, -5.5, 0.96),
            (138.0, 24.0, -4.0, 0.92),
        ],
        soft_knee=0.76,
        sat_knee=0.62,
        red_knee=0.48,
        red_compress=0.60,
    )
    finalize("slide-vivid", base_s, smooth_lam=0.70, prior_lam=0.06)

    # 6. EROS MONO ("mono-contrast"): true C-inf street monochrome
    finalize("mono-contrast", build_cinf_mono_lut(), smooth_lam=0.0, prior_lam=0.0, is_bw=True)

    # 7. CHROMA+ ("vivid-chrome"): vivid landscape slide positive with Color-Chrome gamut & white-cloud guard
    vivid_diag = np.array(
        [0.000, 0.068, 0.138, 0.206, 0.274, 0.342, 0.408, 0.476, 0.544, 0.614, 0.684, 0.754, 0.824, 0.890, 0.948, 1.000]
    )
    base_v = _analytical_film_base([[1.12, -0.07, -0.05], [-0.05, 1.10, -0.05], [-0.04, -0.06, 1.10]], vivid_diag, sat_boost=1.18)
    base_v = apply_color_chrome_and_toning(
        base_v,
        chrome_strength=0.070,
        blue_chrome=0.55,
        chroma_scale=1.08,
        hue_rotations=[(256.0, 26.0, -0.5, 1.12), (16.0, 24.0, -5.0, 1.04)],
        soft_knee=0.70,
        sat_knee=0.65,
        red_knee=0.50,
        red_compress=0.55,
    )
    ok_v = linear_to_oklab(srgb_to_linear(base_v))
    sat_v = np.hypot(ok_v[..., 1], ok_v[..., 2])
    ng_w = 0.72 * (np.clip(1.0 - sat_v / 0.055, 0.0, 1.0) ** 1.5) * np.clip((ok_v[..., 0] - 0.14) / 0.25, 0.0, 1.0)
    ok_v[..., 1] *= 1.0 - ng_w
    ok_v[..., 2] *= 1.0 - ng_w
    base_v = oklch_to_srgb_gamut_mapped(
        np.stack([ok_v[..., 0], np.hypot(ok_v[..., 1], ok_v[..., 2]), np.arctan2(ok_v[..., 2], ok_v[..., 1])], axis=-1),
        knee=0.70,
    )
    finalize("vivid-chrome", base_v, smooth_lam=0.80, prior_lam=0.08)

    return out, meta


def audit_lut(lut: np.ndarray) -> dict:
    """Compute quantitative neutrality, monotonicity, fold, and clipping metrics on a 16^3 LUT."""
    diag = lut[np.arange(N), np.arange(N), np.arange(N)]
    dlab = srgb_to_cielab(diag)
    dL = np.diff(dlab[:, 0])
    C = np.hypot(dlab[:, 1], dlab[:, 2])
    d2 = float(
        np.diff(lut, n=2, axis=0).std()
        + np.diff(lut, n=2, axis=1).std()
        + np.diff(lut, n=2, axis=2).std()
    )
    folds = int(
        (np.diff(lut[..., 0], axis=0) < -0.002).sum()
        + (np.diff(lut[..., 1], axis=1) < -0.002).sum()
        + (np.diff(lut[..., 2], axis=2) < -0.002).sum()
    )
    clip_lo = int((lut <= 1e-4).any(-1).sum())
    clip_hi = int((lut >= 1.0 - 1e-4).any(-1).sum())
    return {
        "mono": bool((dL > 0).all()),
        "min_dL": round(float(dL.min()), 2),
        "C_max": round(float(C.max()), 1),
        "C_mid": round(float(C[8]), 1),
        "d2": round(d2, 4),
        "folds": folds,
        "clip_lo": clip_lo,
        "clip_hi": clip_hi,
        "blk": np.round(diag[0] * 255).astype(int).tolist(),
        "wht": np.round(diag[15] * 255).astype(int).tolist(),
        "skin": np.round(lut[12, 9, 7] * 255).astype(int).tolist(),
    }


if __name__ == "__main__":
    luts, _ = build_public_v2_lut_set()
    for slug, arr in luts.items():
        rep = audit_lut(arr)
        print(
            f"[{slug:<14}] mono={str(rep['mono']):<5} min_dL={rep['min_dL']:+5.2f} "
            f"folds={rep['folds']} clip={rep['clip_lo']}/{rep['clip_hi']} "
            f"wht={rep['wht']} skin={rep['skin']}"
        )
        assert rep["mono"] and rep["folds"] == 0, f"{slug} failed audit: {rep}"
