#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
r"""Xp3 EROS Companion LUT Converter, Validator & Dynamic XP3LOOK Packager.

Converts external .cube (including non-[0,1] DOMAIN_MIN/DOMAIN_MAX), HaldCLUT .png,
X-Pro3 .bin (32,768 B raw12 / 18,432 B packed12), and 28,672 B XLK1 dynamic SD look
packages (A:\XP3LOOK\LOOK_01..16.BIN) into X-Pro3 v2.00 CFW native tables, conditioned
.cube files, 7-slot --extra-luts-json bundles, or zero-rebuild XLK1 SD look packages,
and runs bit-exact + CIEDE2000 validation gates.
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import struct
import subprocess
import sys
import unicodedata
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from color_engine_v2 import (  # noqa: E402
    audit_lut,
    decast_raw_lut,
    enforce_monotonic_axes,
    linear_to_srgb,
    oklch_to_srgb_gamut_mapped,
    smooth_residual_against_prior,
    srgb_to_linear,
    srgb_to_oklch,
)

LUT_GRID_N = 16
LUT_SIZE_BYTES = 32_768
LUT_PACKED_SLOT_BYTES = 18_432
MAX_BUILTIN_SLOTS = 7
MAX_SLOTS = 16

XLK_FILE_MAGIC = 0x314B4C58  # "XLK1"
XLK_FILE_VERSION = 1
XLK_FILE_BYTES = 0x7000  # 28,672 B
XLK_META_BYTES = 0x0600  # 1,536 B
XLK_DIAL_MAX = 0x0800    # 2,048 B
XLK_RLE_MAX = 0x11A0     # 4,512 B (0x1660..0x2800)
GVFF_MAGIC = 0x46465647  # "GVFF"
DEFAULT_STOCK_FFBOOT = ROOT / "build" / "stock_ffboot.bin"
DEFAULT_DAT_PATH = ROOT / "inputs" / "FWUP0021.DAT"

# Verified X-Pro3 v2.00 HW subsampling index table @ 0x023FA918 (used by 0x01F28C88)
D3SM_ROW_INDICES_64: tuple[int, ...] = tuple(2 * g + 32 * b for b in range(8) for g in range(8))

# Canonical ColorChecker 24 reference D50 L*a*b* patches
_FALLBACK_CC24_LAB_D50 = np.array(
    [
        [37.54, 14.37, 14.92],
        [64.66, 19.27, 17.50],
        [49.32, -3.82, -22.54],
        [43.46, -12.74, 22.72],
        [54.94, 9.61, -24.79],
        [70.48, -32.26, -0.37],
        [62.73, 35.83, 56.50],
        [39.43, 10.75, -45.17],
        [50.57, 48.64, 16.67],
        [30.10, 22.54, -20.87],
        [71.77, -24.13, 58.19],
        [71.51, 18.24, 67.37],
        [28.37, 15.42, -49.80],
        [54.38, -39.72, 32.27],
        [42.43, 51.05, 28.62],
        [81.80, 2.67, 80.41],
        [50.63, 51.28, -14.12],
        [49.57, -29.71, -28.32],
        [95.19, -1.03, 2.93],
        [81.29, -0.57, 0.44],
        [66.89, -0.75, -0.06],
        [50.76, -0.13, 0.14],
        [35.63, -0.46, -0.48],
        [20.64, 0.07, -0.46],
    ],
    dtype=np.float64,
)

_M_BRADFORD = np.array(
    [
        [0.8951, 0.2664, -0.1614],
        [-0.7502, 1.7135, 0.0367],
        [0.0389, -0.0685, 1.0296],
    ]
)
_WP_D50 = np.array([0.96422, 1.0, 0.82521])
_WP_D65 = np.array([0.95047, 1.0, 1.08883])
_M_D50_TO_D65 = np.linalg.inv(_M_BRADFORD) @ np.diag((_M_BRADFORD @ _WP_D65) / (_M_BRADFORD @ _WP_D50)) @ _M_BRADFORD
_M_D65_TO_D50 = np.linalg.inv(_M_D50_TO_D65)
_M_XYZ_D65_TO_LIN_SRGB = np.array(
    [
        [3.2404542, -1.5371385, -0.4985314],
        [-0.9692660, 1.8760108, 0.0415560],
        [0.0556434, -0.2040259, 1.0572252],
    ]
)
_M_LIN_SRGB_TO_XYZ_D65 = np.linalg.inv(_M_XYZ_D65_TO_LIN_SRGB)


def linear_to_flog(lin: np.ndarray) -> np.ndarray:
    """Fujifilm F-Log Data Sheet v1.0 linear [0..1] -> F-Log [0..1]."""
    x = np.maximum(lin, 0.0)
    cut1 = 0.00089
    a, b, c, d, e, f = 0.555556, 0.009468, 0.344676, 0.790453, 8.735631, 0.092864
    return np.clip(np.where(x >= cut1, c * np.log10(np.maximum(a * x + b, 1e-12)) + d, e * x + f), 0.0, 1.0)


def linear_to_vlog(lin: np.ndarray) -> np.ndarray:
    """Panasonic V-Log linear [0..1] -> V-Log [0..1]."""
    x = np.maximum(lin, 0.0)
    cut1 = 0.01
    b, c, d = 0.00873, 0.241514, 0.598206
    return np.clip(np.where(x >= cut1, c * np.log10(np.maximum(x + b, 1e-12)) + d, 5.6 * x + 0.125), 0.0, 1.0)


def convert_srgb_to_input_space(srgb: np.ndarray, input_space: str) -> np.ndarray:
    space = input_space.lower()
    if space == "srgb":
        return np.clip(srgb, 0.0, 1.0)
    lin = srgb_to_linear(srgb)
    if space == "linear":
        return lin
    if space == "flog":
        return linear_to_flog(lin)
    if space == "vlog":
        return linear_to_vlog(lin)
    raise ValueError(f"Unsupported input_space: {input_space!r}")


def lab_d50_to_srgb(lab: np.ndarray) -> np.ndarray:
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    fy = (L + 16.0) / 116.0
    fx = fy + a / 500.0
    fz = fy - b / 200.0
    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0

    def f_inv(t: np.ndarray) -> np.ndarray:
        return np.where(t ** 3 > eps, t ** 3, (116.0 * t - 16.0) / kap)

    xyz_d50 = np.stack([f_inv(fx), np.where(L > kap * eps, fy ** 3, L / kap), f_inv(fz)], axis=-1) * _WP_D50
    lin = (xyz_d50 @ _M_D50_TO_D65.T) @ _M_XYZ_D65_TO_LIN_SRGB.T
    return linear_to_srgb(np.clip(lin, 0.0, 1.0))


def srgb_to_lab_d50(rgb: np.ndarray) -> np.ndarray:
    lin = srgb_to_linear(rgb)
    xyz_d50 = (lin @ _M_LIN_SRGB_TO_XYZ_D65.T) @ _M_D65_TO_D50.T
    t = np.clip(xyz_d50 / _WP_D50, 0.0, None)
    eps = 216.0 / 24389.0
    kap = 24389.0 / 27.0
    f = np.where(t > eps, np.cbrt(t), (kap * t + 16.0) / 116.0)
    return np.stack(
        [116.0 * f[..., 1] - 16.0, 500.0 * (f[..., 0] - f[..., 1]), 200.0 * (f[..., 1] - f[..., 2])],
        axis=-1,
    )


def ciede2000(lab1: np.ndarray, lab2: np.ndarray) -> np.ndarray:
    """Exact CIEDE2000 (Sharma, Wu, Dalal 2005)."""
    L1, a1, b1 = lab1[..., 0], lab1[..., 1], lab1[..., 2]
    L2, a2, b2 = lab2[..., 0], lab2[..., 1], lab2[..., 2]
    C1 = np.hypot(a1, b1)
    C2 = np.hypot(a2, b2)
    C_bar7 = (0.5 * (C1 + C2)) ** 7
    G = 0.5 * (1.0 - np.sqrt(C_bar7 / (C_bar7 + 25.0 ** 7)))
    a1p, a2p = (1.0 + G) * a1, (1.0 + G) * a2
    C1p, C2p = np.hypot(a1p, b1), np.hypot(a2p, b2)
    h1p = np.degrees(np.arctan2(b1, a1p)) % 360.0
    h2p = np.degrees(np.arctan2(b2, a2p)) % 360.0
    zero_c = (C1p * C2p) == 0.0
    dLp, dCp = L2 - L1, C2p - C1p
    dh = h2p - h1p
    dhp = np.where(
        zero_c, 0.0, np.where(np.abs(dh) <= 180.0, dh, np.where(dh > 180.0, dh - 360.0, dh + 360.0))
    )
    dHp = 2.0 * np.sqrt(C1p * C2p) * np.sin(np.radians(0.5 * dhp))
    Lp_bar, Cp_bar = 0.5 * (L1 + L2), 0.5 * (C1p + C2p)
    hsum = h1p + h2p
    hp_bar = np.where(
        zero_c,
        hsum,
        np.where(np.abs(dh) <= 180.0, 0.5 * hsum, np.where(hsum < 360.0, 0.5 * (hsum + 360.0), 0.5 * (hsum - 360.0))),
    )
    T = (
        1.0
        - 0.17 * np.cos(np.radians(hp_bar - 30.0))
        + 0.24 * np.cos(np.radians(2.0 * hp_bar))
        + 0.32 * np.cos(np.radians(3.0 * hp_bar + 6.0))
        - 0.20 * np.cos(np.radians(4.0 * hp_bar - 63.0))
    )
    dTheta = 30.0 * np.exp(-(((hp_bar - 275.0) / 25.0) ** 2))
    Cp_bar7 = Cp_bar ** 7
    RC = 2.0 * np.sqrt(Cp_bar7 / (Cp_bar7 + 25.0 ** 7))
    SL = 1.0 + (0.015 * (Lp_bar - 50.0) ** 2) / np.sqrt(20.0 + (Lp_bar - 50.0) ** 2)
    SC = 1.0 + 0.045 * Cp_bar
    SH = 1.0 + 0.015 * Cp_bar * T
    RT = -np.sin(np.radians(2.0 * dTheta)) * RC
    return np.sqrt((dLp / SL) ** 2 + (dCp / SC) ** 2 + (dHp / SH) ** 2 + RT * (dCp / SC) * (dHp / SH))


def eval_lut_n(
    lut: np.ndarray,
    coords: np.ndarray,
    domain_min: np.ndarray | None = None,
    domain_max: np.ndarray | None = None,
) -> np.ndarray:
    """Evaluate an arbitrary (N, N, N, 3) [R, G, B, 3] LUT with optional DOMAIN_MIN/DOMAIN_MAX rescaling."""
    n = lut.shape[0]
    if domain_min is not None and domain_max is not None:
        span = np.maximum(domain_max - domain_min, 1e-9)
        u = (coords - domain_min) / span
    else:
        u = coords
    x = np.clip(u, 0.0, 1.0) * (n - 1)
    i0 = np.minimum(np.floor(x).astype(np.int32), n - 2)
    f = x - i0
    r0, g0, b0 = i0[..., 0], i0[..., 1], i0[..., 2]
    fr, fg, fb = f[..., 0:1], f[..., 1:2], f[..., 2:3]
    c00 = lut[r0, g0, b0] * (1.0 - fr) + lut[r0 + 1, g0, b0] * fr
    c10 = lut[r0, g0 + 1, b0] * (1.0 - fr) + lut[r0 + 1, g0 + 1, b0] * fr
    c01 = lut[r0, g0, b0 + 1] * (1.0 - fr) + lut[r0 + 1, g0, b0 + 1] * fr
    c11 = lut[r0, g0 + 1, b0 + 1] * (1.0 - fr) + lut[r0 + 1, g0 + 1, b0 + 1] * fr
    c0 = c00 * (1.0 - fg) + c10 * fg
    c1 = c01 * (1.0 - fg) + c11 * fg
    return np.clip(c0 * (1.0 - fb) + c1 * fb, 0.0, 1.0)


def parse_cube_file(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """Parse .cube 3D LUT strictly, rejecting 1D LUTs and malformed/mismatched entry counts."""
    grid_n: int | None = None
    domain_min = np.array([0.0, 0.0, 0.0], dtype=np.float64)
    domain_max = np.array([1.0, 1.0, 1.0], dtype=np.float64)
    title = path.stem
    vals: list[list[float]] = []
    attr_comments: list[str] = []
    seen_min = False
    seen_max = False

    for lineno, raw in enumerate(path.read_text("utf-8", errors="replace").splitlines(), start=1):
        raw_s = raw.strip()
        if not raw_s:
            continue
        if raw_s.startswith("#"):
            c_text = raw_s[1:].strip()
            c_low = c_text.lower()
            if c_text and any(tok in c_low for tok in ("cc by", "attribution:", "license:", "author:")):
                attr_comments.append(c_text)
            continue
        if raw_s.upper() == "TITLE" or raw_s.upper().startswith(("TITLE ", "TITLE\t")):
            rest = raw_s[5:].strip()
            if rest.startswith('"') and '"' in rest[1:]:
                end_q = rest.find('"', 1)
                title = rest[1:end_q].strip() or title
            else:
                title = rest.split("#", 1)[0].strip().strip('"') or title
            continue
        line = raw_s.split("#", 1)[0].strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith(("LUT_1D_SIZE", "LUT_1D_INPUT_RANGE")):
            raise ValueError(f"{path}:{lineno}: 1D LUTs are not supported; expected LUT_3D_SIZE.")
        if upper.startswith("LUT_3D_SIZE"):
            parts = line.split()
            if len(parts) != 2:
                raise ValueError(f"{path}:{lineno}: malformed LUT_3D_SIZE line: {line!r}")
            if grid_n is not None:
                raise ValueError(f"{path}:{lineno}: duplicate LUT_3D_SIZE declaration.")
            grid_n = int(parts[1])
            if grid_n < 2 or grid_n > 256:
                raise ValueError(f"{path}:{lineno}: unsupported LUT_3D_SIZE {grid_n} (expected 2..256)")
            continue
        if upper.startswith("DOMAIN_MIN"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"{path}:{lineno}: malformed DOMAIN_MIN line: {line!r}")
            vals_min = [float(parts[1]), float(parts[2]), float(parts[3])]
            if not all(math.isfinite(v) for v in vals_min):
                raise ValueError(f"{path}:{lineno}: non-finite DOMAIN_MIN: {line!r}")
            domain_min = np.array(vals_min, dtype=np.float64)
            seen_min = True
            continue
        if upper.startswith("DOMAIN_MAX"):
            parts = line.split()
            if len(parts) != 4:
                raise ValueError(f"{path}:{lineno}: malformed DOMAIN_MAX line: {line!r}")
            vals_max = [float(parts[1]), float(parts[2]), float(parts[3])]
            if not all(math.isfinite(v) for v in vals_max):
                raise ValueError(f"{path}:{lineno}: non-finite DOMAIN_MAX: {line!r}")
            domain_max = np.array(vals_max, dtype=np.float64)
            seen_max = True
            continue
        if upper.startswith("LUT_3D_INPUT_RANGE"):
            parts = line.split()
            if len(parts) != 3:
                raise ValueError(f"{path}:{lineno}: malformed LUT_3D_INPUT_RANGE line: {line!r}")
            lo, hi = float(parts[1]), float(parts[2])
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ValueError(f"{path}:{lineno}: non-finite LUT_3D_INPUT_RANGE: {line!r}")
            domain_min = np.array([lo, lo, lo], dtype=np.float64)
            domain_max = np.array([hi, hi, hi], dtype=np.float64)
            seen_min = seen_max = True
            continue
        parts = line.split()
        if len(parts) != 3:
            raise ValueError(f"{path}:{lineno}: malformed LUT data entry (expected 3 floats): {line!r}")
        rgb_entry = [float(parts[0]), float(parts[1]), float(parts[2])]
        if not all(math.isfinite(v) for v in rgb_entry):
            raise ValueError(f"{path}:{lineno}: non-finite LUT data entry: {line!r}")
        vals.append(rgb_entry)

    if grid_n is None:
        raise ValueError(f"{path}: missing required LUT_3D_SIZE header.")
    expected = grid_n ** 3
    if len(vals) != expected:
        raise ValueError(f"{path}: expected {expected} ({grid_n}^3) entries, got {len(vals)}.")
    if np.any(domain_max <= domain_min):
        raise ValueError(f"{path}: invalid domain bounds DOMAIN_MIN >= DOMAIN_MAX.")

    arr = np.asarray(vals, dtype=np.float64).reshape((grid_n, grid_n, grid_n, 3)).transpose(2, 1, 0, 3)
    meta = {
        "source_format": "cube",
        "grid_n": grid_n,
        "title": title,
        "domain_min": domain_min.tolist(),
        "domain_max": domain_max.tolist(),
        "non_unit_domain": bool(seen_min or seen_max)
        and bool(not np.allclose(domain_min, 0.0) or not np.allclose(domain_max, 1.0)),
        "attribution_comments": attr_comments,
    }
    return arr, domain_min, domain_max, meta


def parse_hald_png(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """Parse a standard HaldCLUT PNG (W*H == N^3, scanline R-fastest, G-middle, B-slowest)."""
    with Image.open(path) as im:
        mode = im.mode
        if mode.startswith("I;16"):
            arr_raw = np.asarray(im, dtype=np.uint16).astype(np.float64) / 65535.0
            if arr_raw.ndim == 2:
                raise ValueError(f"{path}: grayscale 16-bit PNG is not a valid RGB HaldCLUT.")
        else:
            rgb_im = im.convert("RGB")
            arr_raw = np.asarray(rgb_im, dtype=np.uint8).astype(np.float64) / 255.0

    h, w, c = arr_raw.shape
    if c < 3:
        raise ValueError(f"{path}: expected RGB image, got shape {arr_raw.shape}.")
    total = w * h
    grid_n = round(total ** (1.0 / 3.0))
    if grid_n < 2 or grid_n ** 3 != total:
        raise ValueError(f"{path}: image pixel count {w}x{h}={total} is not a cubic HaldCLUT N^3.")
    flat = arr_raw[..., :3].reshape(total, 3)
    lut = flat.reshape((grid_n, grid_n, grid_n, 3)).transpose(2, 1, 0, 3)
    return lut, np.zeros(3, dtype=np.float64), np.ones(3, dtype=np.float64), {
        "source_format": "hald_png",
        "grid_n": grid_n,
        "dimensions": [w, h],
    }


def lut_integrity_hash_u32(native_bytes: bytes) -> int:
    words = np.frombuffer(native_bytes, dtype="<u4")
    h = 0x5A3C96E1
    for w in words:
        h = ((h ^ int(w)) + 0x9E3779B9) & 0xFFFFFFFF
        h = ((h << 5) | (h >> 27)) & 0xFFFFFFFF
    return h


def lut_fast_integrity_hash_u32(native_bytes: bytes) -> int:
    words = np.frombuffer(native_bytes, dtype="<u4")
    h = 0x5A3C96E1
    for off in range(1, 8192, 32):
        w = int(words[off])
        h = ((h ^ w) + 0x9E3779B9) & 0xFFFFFFFF
        h = ((h << 5) | (h >> 27)) & 0xFFFFFFFF
    return h


def xlk_payload_crc_fnv(payload: bytes) -> int:
    if len(payload) != XLK_FILE_BYTES - 0x40:
        raise ValueError(f"Expected {XLK_FILE_BYTES - 0x40} B XLK1 payload, got {len(payload)} B.")
    words = np.frombuffer(payload, dtype="<u4")
    h = 0x5A3C96E1
    for w in words:
        h = ((h ^ int(w)) + 0x9E3779B9) & 0xFFFFFFFF
        h = ((h << 5) | (h >> 27)) & 0xFFFFFFFF
    return h


def float16_to_xpro3_native(lut_float: np.ndarray) -> bytes:
    arr = np.asarray(lut_float, dtype=np.float64)
    if arr.shape != (16, 16, 16, 3):
        raise ValueError(f"Expected (16, 16, 16, 3) LUT, got {arr.shape}")
    i = np.arange(4096)
    reordered = np.clip(arr[i & 15, (i >> 4) & 15, i >> 8], 0.0, 1.0)
    scaled = np.round(reordered * 4095.0).astype("<u2")
    out = np.zeros((4096, 4), dtype="<u2")
    out[:, :3] = scaled
    return out.tobytes()


def pack_xpro3_12bit(native_bytes: bytes) -> bytes:
    if len(native_bytes) != LUT_SIZE_BYTES:
        raise ValueError(f"Expected {LUT_SIZE_BYTES} B LUT, got {len(native_bytes)}")
    arr = np.frombuffer(native_bytes, dtype="<u2").reshape(4096, 4)
    if np.any(arr[:, :3] > 0xFFF) or np.any(arr[:, 3] != 0):
        raise ValueError("LUT contains non-12-bit channel or non-zero padding word")
    rgb = arr[:, :3].reshape(2048, 6).astype(np.uint32)
    out = np.empty((2048, 9), dtype=np.uint8)
    for k in range(3):
        a, b = rgb[:, 2 * k], rgb[:, 2 * k + 1]
        out[:, 3 * k + 0] = a & 0xFF
        out[:, 3 * k + 1] = ((a >> 8) & 0x0F) | ((b & 0x0F) << 4)
        out[:, 3 * k + 2] = (b >> 4) & 0xFF
    return out.tobytes()


def unpack_xpro3_packed12(packed_bytes: bytes) -> np.ndarray:
    if len(packed_bytes) != LUT_PACKED_SLOT_BYTES:
        raise ValueError(f"Expected {LUT_PACKED_SLOT_BYTES} B packed12 LUT, got {len(packed_bytes)}")
    a = np.frombuffer(packed_bytes, dtype=np.uint8).reshape(2048, 9).astype(np.uint16)
    out = np.zeros((4096, 3), dtype=np.float64)
    out[0::2, 0] = a[:, 0] | ((a[:, 1] & 0xF) << 8)
    out[0::2, 1] = (a[:, 1] >> 4) | (a[:, 2] << 4)
    out[0::2, 2] = a[:, 3] | ((a[:, 4] & 0xF) << 8)
    out[1::2, 0] = (a[:, 4] >> 4) | (a[:, 5] << 4)
    out[1::2, 1] = a[:, 6] | ((a[:, 7] & 0xF) << 8)
    out[1::2, 2] = (a[:, 7] >> 4) | (a[:, 8] << 4)
    return (out / 4095.0).reshape(16, 16, 16, 3).transpose(2, 1, 0, 3)


def parse_xp3look_bin(raw: bytes, path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    """Strictly parse and verify a 28,672 B XLK1 dynamic SD look package (LOOK_01..16.BIN)."""
    if len(raw) != XLK_FILE_BYTES:
        raise ValueError(f"{path}: expected {XLK_FILE_BYTES} B XLK1 package, got {len(raw)} B.")
    (
        magic,
        ver,
        tot_bytes,
        crc_fnv,
        lut_hash,
        lut_fast_hash,
        sublcd_rle_len,
        dial_sel_len,
        dial_unsel_len,
        flags,
        stamp_raw,
        _res,
    ) = struct.unpack_from("<6I4H12s20s", raw, 0)
    if magic != XLK_FILE_MAGIC or ver != XLK_FILE_VERSION or tot_bytes != XLK_FILE_BYTES:
        raise ValueError(
            f"{path}: invalid XLK1 header (magic={magic:#010x}, ver={ver}, total_bytes={tot_bytes})."
        )
    if not (16 <= sublcd_rle_len <= XLK_RLE_MAX):
        raise ValueError(f"{path}: invalid sublcd_rle_len={sublcd_rle_len} (expected 16..{XLK_RLE_MAX}).")
    if not (64 <= dial_sel_len <= XLK_DIAL_MAX) or not (64 <= dial_unsel_len <= XLK_DIAL_MAX):
        raise ValueError(f"{path}: invalid dial GVFF lengths ({dial_sel_len}, {dial_unsel_len}).")
    calc_crc = xlk_payload_crc_fnv(raw[0x0040:])
    if calc_crc != crc_fnv:
        raise ValueError(f"{path}: XLK1 payload_crc_fnv mismatch (header={crc_fnv:#010x}, calc={calc_crc:#010x}).")
    for gv_off, gv_lbl in ((0x0260, "canister_60x30"), (0x0660, "dial_sel_36x36"), (0x0E60, "dial_unsel_36x36")):
        if struct.unpack_from("<I", raw, gv_off)[0] != GVFF_MAGIC:
            raise ValueError(f"{path}: missing GVFF signature for {gv_lbl} at {gv_off:#x}.")
    packed_lut = raw[0x2800:0x7000]
    lut = unpack_xpro3_packed12(packed_lut)
    native = float16_to_xpro3_native(lut)
    calc_lh = lut_integrity_hash_u32(native)
    calc_fh = lut_fast_integrity_hash_u32(native)
    if calc_lh != lut_hash or calc_fh != lut_fast_hash:
        raise ValueError(
            f"{path}: XLK1 LUT hash mismatch (lh={lut_hash:#010x}/{calc_lh:#010x}, fh={lut_fast_hash:#010x}/{calc_fh:#010x})."
        )
    name = raw[0x0070:0x0090].decode("utf-16-le", errors="replace").split("\x00", 1)[0]
    lines_zh = [
        raw[0x0090 + i * 0x40 : 0x0090 + (i + 1) * 0x40].decode("utf-16-le", errors="replace").split("\x00", 1)[0]
        for i in range(3)
    ]
    lines_en = [
        raw[0x0160 + i * 0x40 : 0x0160 + (i + 1) * 0x40].decode("utf-16-le", errors="replace").split("\x00", 1)[0]
        for i in range(3)
    ]
    stamp_name = stamp_raw.split(b"\x00", 1)[0].decode("ascii", errors="replace")
    meta = {
        "source_format": "xp3look_xlk1",
        "grid_n": 16,
        "name": name,
        "stamp_name": stamp_name,
        "lines": lines_zh,
        "lines_en": lines_en,
        "has_recipe": bool(flags & 1),
        "sublcd_rle_len": sublcd_rle_len,
        "dial_sel_len": dial_sel_len,
        "dial_unsel_len": dial_unsel_len,
        "payload_crc_fnv": f"{crc_fnv:#010x}",
        "lut_hash": f"{lut_hash:#010x}",
    }
    return lut, np.zeros(3, dtype=np.float64), np.ones(3, dtype=np.float64), meta


def parse_xpro3_bin(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    raw = path.read_bytes()
    if len(raw) == XLK_FILE_BYTES or raw[:4] == b"XLK1":
        return parse_xp3look_bin(raw, path)
    if len(raw) == LUT_SIZE_BYTES:
        u16 = np.frombuffer(raw, dtype="<u2").reshape(4096, 4)
        if np.any(u16[:, :3] > 0xFFF) or np.any(u16[:, 3] != 0):
            raise ValueError(f"{path}: 32 KiB raw12 LUT has out-of-range (>4095) channel or non-zero padding.")
        lut = (u16[:, :3].astype(np.float64) / 4095.0).reshape(16, 16, 16, 3).transpose(2, 1, 0, 3)
        fmt = "xpro3_bin32"
    elif len(raw) == LUT_PACKED_SLOT_BYTES:
        lut = unpack_xpro3_packed12(raw)
        fmt = "xpro3_packed12"
    else:
        raise ValueError(
            f"{path}: expected 32,768 B (raw12), 18,432 B (packed12), or 28,672 B (XLK1) .bin LUT, got {len(raw)} B."
        )
    return lut, np.zeros(3, dtype=np.float64), np.ones(3, dtype=np.float64), {"source_format": fmt, "grid_n": 16}


def load_any_lut(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, dict[str, Any]]:
    suf = path.suffix.lower()
    if suf == ".cube":
        return parse_cube_file(path)
    if suf == ".png":
        return parse_hald_png(path)
    if suf == ".bin":
        return parse_xpro3_bin(path)
    raise ValueError(f"Unsupported LUT extension {path.suffix!r}; expected .cube, .png, or .bin.")


def build_hw_d3ms_table(native_bytes: bytes) -> bytes:
    """Replicate firmware 0x01F28C88 + 0x023FA918 64-row subsampler -> 4,104 B D3MS..D3ML table."""
    if len(native_bytes) != LUT_SIZE_BYTES:
        raise ValueError(f"Expected {LUT_SIZE_BYTES} B native LUT, got {len(native_bytes)}")
    out = bytearray()
    out.extend(b"D3MS")
    for row_idx in D3SM_ROW_INDICES_64:
        base_off = row_idx * 128
        for r_even in range(8):
            off = base_off + r_even * 16
            out.extend(native_bytes[off : off + 8])
    out.extend(b"D3ML")
    return bytes(out)


def write_cube_file(
    lut: np.ndarray,
    out_path: Path,
    title: str = "Xp3 EROS Standardized 3D LUT",
    comments: list[str] | None = None,
) -> None:
    n = lut.shape[0]
    lines = [f'TITLE "{title}"']
    if comments:
        for c in comments:
            lines.append(f"# {c}")
    lines.append("DOMAIN_MIN 0.0 0.0 0.0")
    lines.append("DOMAIN_MAX 1.0 1.0 1.0")
    lines.append(f"LUT_3D_SIZE {n}")
    b_slow = np.clip(lut, 0.0, 1.0).transpose(2, 1, 0, 3).reshape(-1, 3)
    for r, g, b in b_slow:
        lines.append(f"{r:.6f} {g:.6f} {b:.6f}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def resample_to_camera_srgb16(
    src_lut: np.ndarray,
    domain_min: np.ndarray,
    domain_max: np.ndarray,
    input_space: str = "srgb",
    condition: str = "none",
    preserve_white_tint: bool = True,
) -> np.ndarray:
    """Project external LUT into X-Pro3 16^3 sRGB D65 lattice with optional Color Engine v2 conditioning."""
    g = np.linspace(0.0, 1.0, LUT_GRID_N, dtype=np.float64)
    rr, gg, bb = np.meshgrid(g, g, g, indexing="ij")
    cam_grid = np.stack([rr, gg, bb], axis=-1)
    query = convert_srgb_to_input_space(cam_grid, input_space)
    lut16 = eval_lut_n(src_lut, query, domain_min=domain_min, domain_max=domain_max)

    cond = condition.lower()
    if cond == "none":
        return np.clip(lut16, 0.0, 1.0)
    if cond != "v2":
        raise ValueError(f"Unsupported condition mode: {condition!r}")

    wht_pt = lut16[15, 15, 15].copy() if preserve_white_tint else np.array([1.0, 1.0, 1.0])
    lch = srgb_to_oklch(lut16)
    conditioned = oklch_to_srgb_gamut_mapped(lch, knee=0.80)
    conditioned = decast_raw_lut(conditioned, neutral_keep=0.35)
    conditioned, _ = smooth_residual_against_prior(
        conditioned, smooth_lambda=0.45, prior_lambda=0.04, anchor_white=not preserve_white_tint
    )
    conditioned[0, 0, 0] = [0.0, 0.0, 0.0]
    if not preserve_white_tint:
        conditioned[15, 15, 15] = [1.0, 1.0, 1.0]
    else:
        conditioned[15, 15, 15] = np.clip(wht_pt, 0.85, 1.0)
    for _ in range(3):
        conditioned = enforce_monotonic_axes(conditioned, strength=1.0)
    return np.clip(conditioned, 0.0, 1.0)


def build_extra_luts_entry(
    native_bytes: bytes,
    slug: str,
    name: str,
    lines: tuple[str, str, str],
    lines_en: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    if len(native_bytes) != LUT_SIZE_BYTES:
        raise ValueError(f"Expected {LUT_SIZE_BYTES} B native LUT, got {len(native_bytes)}")
    if len(lines) != 3:
        raise ValueError(f"lines must have exactly 3 strings, got {len(lines)}")
    entry: dict[str, Any] = {
        "slug": slug,
        "name": name[:16],
        "lines": list(lines),
        "lut12_b64": base64.b64encode(native_bytes).decode("ascii"),
    }
    if lines_en is not None and any(lines_en):
        entry["lines_en"] = list(lines_en)
    return entry


def builtin_extra_luts_bundle() -> list[dict[str, Any]]:
    from xp3_build import make_builtin_starter_looks

    looks = make_builtin_starter_looks()
    return [
        build_extra_luts_entry(lk.lut_native_bytes, lk.slug, lk.name, lk.lines, lk.lines_en)
        for lk in looks
    ]


def merge_slot_into_bundle(
    entry: dict[str, Any],
    slot: int,
    *,
    merge_builtin: bool = False,
    base_json: Path | None = None,
) -> list[dict[str, Any]]:
    if not (1 <= slot <= MAX_BUILTIN_SLOTS):
        raise ValueError(
            f"--slot for --extra-luts-json must be in 1..{MAX_BUILTIN_SLOTS} (use `pack-look` for dynamic SD slots 1..{MAX_SLOTS}), got {slot}"
        )
    if base_json is not None and merge_builtin:
        raise ValueError("Specify at most one of --base-json and --merge-builtin.")
    if base_json is not None:
        items = json.loads(base_json.read_text("utf-8"))
        if not isinstance(items, list) or not (1 <= len(items) <= MAX_BUILTIN_SLOTS):
            raise ValueError(f"{base_json}: expected JSON list of 1..{MAX_BUILTIN_SLOTS} slot entries.")
        if slot == len(items) + 1 and len(items) < MAX_BUILTIN_SLOTS:
            items.append(entry)
            return items
        if slot > len(items):
            raise ValueError(
                f"--slot {slot} exceeds base-json length {len(items)} (use --merge-builtin for {MAX_BUILTIN_SLOTS} slots)."
            )
        items[slot - 1] = entry
        return items
    if merge_builtin:
        items = builtin_extra_luts_bundle()
        items[slot - 1] = entry
        return items
    if slot != 1:
        raise ValueError(
            f"--slot {slot} requires --merge-builtin or --base-json so slots 1..{slot - 1} are preserved."
        )
    return [entry]


def _sanitize_en_line(text: str, max_chars: int = 31) -> str:
    s = (
        text.replace("\u00b7", "/")
        .replace("\u00d7", "x")
        .replace("\u2014", "-")
        .replace("\u2013", "-")
        .replace("\u2026", "...")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )
    s = unicodedata.normalize("NFKD", s)
    cleaned = "".join(ch if 0x20 <= ord(ch) <= 0x7E else " " for ch in s)
    cleaned = " ".join(cleaned.split()).strip(" /,-:;|.")
    while "//" in cleaned:
        cleaned = cleaned.replace("//", "/")
    return cleaned[:max_chars].strip()


def _build_en_fallback_lines(
    lines: tuple[str, ...],
    disp_name: str,
    slug: str,
) -> tuple[str, str, str]:
    sanitized = [_sanitize_en_line(ln) for ln in list(lines)[:3]]
    while len(sanitized) < 3:
        sanitized.append("")
    name_clean = (
        _sanitize_en_line(disp_name, max_chars=28)
        or _sanitize_en_line(slug.replace("-", " ").replace("_", " ").upper(), max_chars=28)
        or "CUSTOM 3D LUT"
    )
    defaults = (
        name_clean,
        "Custom 12-bit 3D LUT",
        "SD XP3LOOK Package",
    )
    out: list[str] = []
    for idx in range(3):
        val = sanitized[idx]
        if not val or len(val) < 2:
            val = defaults[idx]
        out.append(val[:31])
    return (out[0], out[1], out[2])


def _ensure_stock_ffboot(stock_ffboot_path: Path, dat_path: Path = DEFAULT_DAT_PATH) -> bytes:
    if stock_ffboot_path.exists():
        return stock_ffboot_path.read_bytes()
    if stock_ffboot_path == DEFAULT_STOCK_FFBOOT and dat_path.exists():
        stock_ffboot_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "recovery_unpack.py"),
                "--dat",
                str(dat_path),
                "--unpack-stock-only",
                str(stock_ffboot_path),
            ],
            check=True,
        )
        return stock_ffboot_path.read_bytes()
    raise ValueError(f"Stock ffboot.bin required for GVFF vector templates not found: {stock_ffboot_path}")


def build_xp3look_package(
    native_bytes: bytes,
    *,
    slot: int,
    slug: str,
    name: str,
    lines: tuple[str, str, str],
    lines_en: tuple[str, str, str] | None = None,
    badge_tag: str | None = None,
    stamp_name: str | None = None,
    recipe_dict: dict[str, Any] | None = None,
    include_recipe: bool = True,
    stock_ffboot_path: Path = DEFAULT_STOCK_FFBOOT,
) -> bytes:
    """Build a standalone 28,672 B (XLK1) dynamic SD look package for A:\\XP3LOOK\\LOOK_01..16.BIN."""
    if len(native_bytes) != LUT_SIZE_BYTES:
        raise ValueError(f"Expected {LUT_SIZE_BYTES} B native LUT, got {len(native_bytes)}")
    if not (1 <= slot <= MAX_SLOTS):
        raise ValueError(f"XLK1 slot must be in 1..{MAX_SLOTS}, got {slot}")

    from gvff_codec import (
        badge_tag_for_name,
        build_custom_canister_60x30,
        build_custom_dial_icon_36x36,
        gvff_byte_len,
    )
    from recipe_io import _default_cfw_iq_overrides, encode_recipe_entry_ui
    from sublcd_filmbox import SUBLCD_BYTES, build_custom_filmbox_176x176
    from xp3_build import lut_fast_integrity_hash, lut_integrity_hash, rle_compress_sublcd

    stock_ffboot = _ensure_stock_ffboot(stock_ffboot_path)
    e_off = 0x001EB498 + 0x696 * 12
    gw, gh, gflg, gvff_src = struct.unpack_from("<HHII", stock_ffboot, e_off)
    if stock_ffboot[gvff_src : gvff_src + 4] != b"GVFF":
        raise ValueError(f"Expected stock GVFF canister template at {gvff_src:#x}")
    stock_gvff = stock_ffboot[gvff_src : gvff_src + gvff_byte_len(stock_ffboot, gvff_src)]
    stock_dial_sel = stock_ffboot[0x002FB514 : 0x002FB514 + gvff_byte_len(stock_ffboot, 0x002FB514)]
    stock_dial_unsel = stock_ffboot[0x002FBC84 : 0x002FBC84 + gvff_byte_len(stock_ffboot, 0x002FBC84)]

    disp_name = name[:12]
    tag = badge_tag[:4].upper() if badge_tag else badge_tag_for_name(disp_name)
    canister_gvff = build_custom_canister_60x30(stock_gvff, tag)
    while len(canister_gvff) > (XLK_META_BYTES - 0x200) and len(tag) > 2:
        tag = tag[:-1]
        canister_gvff = build_custom_canister_60x30(stock_gvff, tag)
    dial_sel_gvff = build_custom_dial_icon_36x36(stock_dial_sel, tag)
    dial_unsel_gvff = build_custom_dial_icon_36x36(stock_dial_unsel, tag)
    if len(canister_gvff) > (XLK_META_BYTES - 0x200):
        raise ValueError(f"Canister GVFF {len(canister_gvff)} B exceeds {XLK_META_BYTES - 0x200} B")
    if len(dial_sel_gvff) > XLK_DIAL_MAX or len(dial_unsel_gvff) > XLK_DIAL_MAX:
        raise ValueError(f"Dial GVFF ({len(dial_sel_gvff)}, {len(dial_unsel_gvff)}) exceeds {XLK_DIAL_MAX} B")

    filmbox_raw = build_custom_filmbox_176x176(slot, disp_name, slug, tag)
    if len(filmbox_raw) != SUBLCD_BYTES:
        raise ValueError(f"Unexpected Sub-LCD bitmap size {len(filmbox_raw)}")
    rle_blob = rle_compress_sublcd(filmbox_raw)
    if not (16 <= len(rle_blob) <= XLK_RLE_MAX):
        raise ValueError(f"Sub-LCD PackBits RLE {len(rle_blob)} B exceeds {XLK_RLE_MAX} B")

    idx = slot - 1
    meta_buf = bytearray(XLK_META_BYTES)
    struct.pack_into("<4I", meta_buf, 0x000, 0x010, 0x030, 0x070, 0x0B0)
    disp_name_bmp = "".join(ch for ch in disp_name if ord(ch) <= 0xFFFF)[:12]
    meta_buf[0x010:0x030] = (disp_name_bmp.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]
    for li, ln in enumerate(lines[:3]):
        ln_clean = ln.replace("\u00b7", "/")
        ln_clean.encode("gb2312")
        la = 0x030 + li * 0x40
        meta_buf[la : la + 64] = (ln_clean[:28].encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
    if lines_en is not None and any(lines_en):
        en_lines = tuple(_sanitize_en_line(ln_en, max_chars=31) for ln_en in list(lines_en)[:3])
    else:
        en_lines = _build_en_fallback_lines(lines, disp_name, slug)
    for li, ln_en in enumerate(en_lines[:3]):
        la_en = 0x100 + li * 0x40
        meta_buf[la_en : la_en + 64] = (ln_en[:31].encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
    struct.pack_into("<HHBH", meta_buf, 0x0F0, gw, gh, gflg & 0xFF, 0x0901 + idx)
    meta_buf[0x200 : 0x200 + len(canister_gvff)] = canister_gvff

    flags = 0
    rcp_bytes = bytes(32)
    if include_recipe:
        if recipe_dict is None:
            recipe_dict = _default_cfw_iq_overrides(slug)
        rcp_bytes = encode_recipe_entry_ui(recipe_dict)
        if recipe_dict.get("enabled", True):
            flags |= 1

    packed_lut = pack_xpro3_12bit(native_bytes)
    lut_hash = lut_integrity_hash(native_bytes)
    lut_fast_hash = lut_fast_integrity_hash(native_bytes)

    st_ascii = (stamp_name or disp_name).upper().encode("ascii", errors="ignore")[:11]
    stamp_field = st_ascii.ljust(12, b"\x00")

    pkg = bytearray(XLK_FILE_BYTES)
    pkg[0x0040:0x0060] = rcp_bytes
    pkg[0x0060:0x0660] = meta_buf
    pkg[0x0660 : 0x0660 + len(dial_sel_gvff)] = dial_sel_gvff
    pkg[0x0E60 : 0x0E60 + len(dial_unsel_gvff)] = dial_unsel_gvff
    pkg[0x1660 : 0x1660 + len(rle_blob)] = rle_blob
    pkg[0x2800:0x7000] = packed_lut

    crc_fnv = xlk_payload_crc_fnv(bytes(pkg[0x0040:]))
    struct.pack_into(
        "<6I4H12s20s",
        pkg,
        0,
        XLK_FILE_MAGIC,
        XLK_FILE_VERSION,
        XLK_FILE_BYTES,
        crc_fnv,
        lut_hash,
        lut_fast_hash,
        len(rle_blob),
        len(dial_sel_gvff),
        len(dial_unsel_gvff),
        flags,
        stamp_field,
        b"\x00" * 20,
    )
    return bytes(pkg)


def validate_lut_pipeline(
    input_path: Path,
    *,
    input_space: str = "srgb",
    condition: str = "none",
    source_path: Path | None = None,
    inverse_path: Path | None = None,
    inverse_input_space: str = "srgb",
    expect_identity: bool = False,
) -> dict[str, Any]:
    src_lut, dmin, dmax, src_meta = load_any_lut(input_path)
    cam_lut16 = resample_to_camera_srgb16(src_lut, dmin, dmax, input_space=input_space, condition=condition)

    native_bytes = float16_to_xpro3_native(cam_lut16)
    packed_bytes = pack_xpro3_12bit(native_bytes)
    unpacked_lut16 = unpack_xpro3_packed12(packed_bytes)
    roundtrip_native = float16_to_xpro3_native(unpacked_lut16)

    arr_orig = np.frombuffer(native_bytes, dtype="<u2").reshape(4096, 4)
    arr_rt = np.frombuffer(roundtrip_native, dtype="<u2").reshape(4096, 4)
    pack_max_abs_diff = int(np.max(np.abs(arr_orig.astype(np.int32) - arr_rt.astype(np.int32))))

    d3ms_blob = build_hw_d3ms_table(native_bytes)
    d3ms_ok = (
        len(d3ms_blob) == 4104
        and d3ms_blob[:4] == b"D3MS"
        and d3ms_blob[-4:] == b"D3ML"
        and max(D3SM_ROW_INDICES_64) < 256
    )
    d3ms_u16 = np.frombuffer(d3ms_blob[4:-4], dtype="<u2").reshape(8, 8, 8, 4)
    d3ms_max_diff = int(
        np.max(
            np.abs(
                d3ms_u16[:, :, :, :3].astype(np.int32)
                - np.round(unpacked_lut16[::2, ::2, ::2].transpose(2, 1, 0, 3) * 4095.0).astype(np.int32)
            )
        )
    )

    lat_audit = audit_lut(unpacked_lut16)
    cc24_srgb = lab_d50_to_srgb(_FALLBACK_CC24_LAB_D50)
    ramp17 = np.repeat(np.linspace(0.0, 1.0, 17, dtype=np.float64)[:, None], 3, axis=1)
    test_patches = np.vstack([cc24_srgb, ramp17])

    if source_path is not None:
        ref_lut, ref_min, ref_max, _ = load_any_lut(source_path)
    else:
        ref_lut, ref_min, ref_max = src_lut, dmin, dmax

    src_out = eval_lut_n(
        ref_lut, convert_srgb_to_input_space(test_patches, input_space), domain_min=ref_min, domain_max=ref_max
    )
    cam_out = eval_lut_n(unpacked_lut16, test_patches)

    src_lab = srgb_to_lab_d50(src_out)
    cam_lab = srgb_to_lab_d50(cam_out)
    fwd_de = ciede2000(src_lab, cam_lab)
    fwd_mean_de00 = float(np.mean(fwd_de))
    fwd_p95_de00 = float(np.percentile(fwd_de, 95.0))
    fwd_max_de00 = float(np.max(fwd_de))

    ramp_lab = cam_lab[24:]
    neutral_max_C = float(np.max(np.hypot(ramp_lab[:, 1], ramp_lab[:, 2])))
    cc24_ref_lab = srgb_to_lab_d50(cc24_srgb)
    identity_mean_de24 = float(np.mean(ciede2000(cc24_ref_lab, cam_lab[:24])))

    inverse_report: dict[str, Any] | None = None
    if inverse_path is not None:
        inv_lut, inv_min, inv_max, _ = load_any_lut(inverse_path)
        inv_query = convert_srgb_to_input_space(cam_out, inverse_input_space)
        rt_out = eval_lut_n(inv_lut, inv_query, domain_min=inv_min, domain_max=inv_max)
        rt_de = ciede2000(srgb_to_lab_d50(test_patches), srgb_to_lab_d50(rt_out))
        inverse_report = {
            "inverse_path": str(inverse_path),
            "roundtrip_mean_de00": round(float(np.mean(rt_de)), 4),
            "roundtrip_p95_de00": round(float(np.percentile(rt_de, 95.0)), 4),
            "roundtrip_max_de00": round(float(np.max(rt_de)), 4),
            "pass_threshold_le_1_0": bool(float(np.mean(rt_de)) <= 1.0),
        }

    checks = {
        "pack_unpack_bit_exact": pack_max_abs_diff == 0,
        "d3ms_subsampling_exact": bool(d3ms_ok and d3ms_max_diff == 0),
        "folds_zero": lat_audit["folds"] == 0,
        "neutral_monotone": bool(lat_audit["mono"]),
    }
    if condition.lower() == "none":
        checks["forward_mean_de00_le_1_2"] = fwd_mean_de00 <= 1.2
        checks["forward_p95_de00_le_2_5"] = fwd_p95_de00 <= 2.5
    if expect_identity:
        checks["identity_neutral_max_C_le_0_10"] = neutral_max_C <= 0.10
        checks["identity_mean_de24_le_0_25"] = identity_mean_de24 <= 0.25
    if inverse_report is not None:
        checks["inverse_roundtrip_mean_de00_le_1_0"] = inverse_report["pass_threshold_le_1_0"]

    return {
        "input": str(input_path),
        "source_meta": src_meta,
        "input_space": input_space,
        "condition": condition,
        "pack_roundtrip": {
            "native_bytes": len(native_bytes),
            "packed12_bytes": len(packed_bytes),
            "max_abs_diff_u12": pack_max_abs_diff,
        },
        "d3ms_hw_table": {
            "bytes": len(d3ms_blob),
            "subsampling_indices_count": len(D3SM_ROW_INDICES_64),
            "max_abs_diff_u12": d3ms_max_diff,
        },
        "lattice_audit": lat_audit,
        "forward_vs_source_cc24_ramp17": {
            "mean_de00": round(fwd_mean_de00, 4),
            "p95_de00": round(fwd_p95_de00, 4),
            "max_de00": round(fwd_max_de00, 4),
            "neutral_ramp_max_C": round(neutral_max_C, 4),
            "identity_mean_de24": round(identity_mean_de24, 4),
        },
        "inverse_roundtrip": inverse_report,
        "checks": checks,
        "all_passed": all(checks.values()),
    }


def _cmd_convert(args: argparse.Namespace) -> int:
    src_lut, dmin, dmax, src_meta = load_any_lut(args.input)
    cam_lut16 = resample_to_camera_srgb16(
        src_lut,
        dmin,
        dmax,
        input_space=args.input_space,
        condition=args.condition,
        preserve_white_tint=not args.neutral_white,
    )
    native_bytes = float16_to_xpro3_native(cam_lut16)

    fmt = args.format
    if fmt is None:
        if args.extra_luts_json is not None:
            fmt = "extra-luts-json"
        elif args.out is not None:
            suf = args.out.suffix.lower()
            if suf == ".cube":
                fmt = "cube"
            elif suf == ".json":
                fmt = "extra-luts-json"
            else:
                fmt = "bin32"
        else:
            raise ValueError("Specify --out or --extra-luts-json.")

    if fmt == "bin32":
        if args.out is None:
            raise ValueError("--out is required for bin32 format.")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(native_bytes)
        print(f"Wrote 32,768 B raw12 X-Pro3 LUT -> {args.out}")
    elif fmt == "packed12":
        if args.out is None:
            raise ValueError("--out is required for packed12 format.")
        packed = pack_xpro3_12bit(native_bytes)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(packed)
        print(f"Wrote 18,432 B packed12 X-Pro3 LUT -> {args.out}")
    elif fmt == "cube":
        if args.out is None:
            raise ValueError("--out is required for cube format.")
        comments = [
            f"Converted by Xp3 EROS lut_companion (space={args.input_space}, condition={args.condition})",
            f"Source: {args.input.name} ({src_meta.get('source_format')})",
        ]
        for ac in src_meta.get("attribution_comments", []):
            if ac not in comments:
                comments.append(ac)
        if args.attribution:
            comments.append(args.attribution)
        write_cube_file(cam_lut16, args.out, title=args.name or args.input.stem, comments=comments)
        print(f"Wrote 16^3 .cube LUT -> {args.out}")
    elif fmt == "extra-luts-json":
        target_json = args.extra_luts_json or args.out
        if target_json is None:
            raise ValueError("--extra-luts-json or --out is required for extra-luts-json format.")
        slug = args.slug or args.input.stem.lower().replace(" ", "_").replace(".", "-")
        name = args.name or args.input.stem[:12].upper()
        lines = (
            tuple(args.lines)
            if args.lines
            else (name, f"Input: {args.input_space} / {args.condition}", "Custom 12-bit 3D LUT")
        )
        lines_en = tuple(args.lines_en) if args.lines_en else None
        entry = build_extra_luts_entry(native_bytes, slug=slug, name=name, lines=lines, lines_en=lines_en)
        bundle = merge_slot_into_bundle(
            entry,
            slot=args.slot,
            merge_builtin=args.merge_builtin,
            base_json=args.base_json,
        )
        target_json.parent.mkdir(parents=True, exist_ok=True)
        target_json.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {len(bundle)}-slot extra-luts JSON (slot {args.slot} = {slug}) -> {target_json}")
    elif fmt == "xp3look":
        if args.out is None:
            raise ValueError("--out is required for xp3look format (e.g. LOOK_08.BIN).")
        slug = args.slug or args.input.stem.lower().replace(" ", "_").replace(".", "-")
        name = args.name or args.input.stem[:12].upper()
        lines = (
            tuple(args.lines)
            if args.lines
            else (name, f"Input: {args.input_space}/{args.condition}", "Dynamic SD 12-bit LUT")
        )
        lines_en = tuple(args.lines_en) if args.lines_en else None
        rcp_dict = json.loads(args.recipe_json.read_text("utf-8")) if getattr(args, "recipe_json", None) else None
        pkg = build_xp3look_package(
            native_bytes,
            slot=args.slot,
            slug=slug,
            name=name,
            lines=lines,
            lines_en=lines_en,
            badge_tag=getattr(args, "tag", None),
            stamp_name=getattr(args, "stamp_name", None),
            recipe_dict=rcp_dict,
            include_recipe=not getattr(args, "no_recipe", False),
            stock_ffboot_path=getattr(args, "stock_ffboot", DEFAULT_STOCK_FFBOOT),
        )
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(pkg)
        print(f"Wrote 28,672 B XLK1 dynamic SD look package (slot {args.slot:02d} = {name}) -> {args.out}")
    else:
        raise ValueError(f"Unsupported output format: {fmt}")

    lat = audit_lut(cam_lut16)
    print(
        f"  Audit: mono={lat['mono']} min_dL={lat['min_dL']:+.2f} folds={lat['folds']} "
        f"clip={lat['clip_lo']}/{lat['clip_hi']} wht={lat['wht']}"
    )
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    src_lut, dmin, dmax, src_meta = load_any_lut(args.input)
    cam_lut16 = resample_to_camera_srgb16(src_lut, dmin, dmax, input_space="srgb", condition="none")
    info = {
        "input": str(args.input),
        "meta": src_meta,
        "audit": audit_lut(cam_lut16),
    }
    print(json.dumps(info, indent=2, ensure_ascii=False))
    return 0


def _cmd_validate(args: argparse.Namespace) -> int:
    rep = validate_lut_pipeline(
        args.input,
        input_space=args.input_space,
        condition=args.condition,
        source_path=args.source,
        inverse_path=args.inverse,
        inverse_input_space=args.inverse_input_space,
        expect_identity=args.expect_identity,
    )
    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(rep, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(rep, indent=2, ensure_ascii=False))
    if args.strict and not rep["all_passed"]:
        return 1
    if not (rep["checks"]["pack_unpack_bit_exact"] and rep["checks"]["d3ms_subsampling_exact"]):
        return 1
    if args.expect_identity and not (
        rep["checks"].get("identity_neutral_max_C_le_0_10") and rep["checks"].get("identity_mean_de24_le_0_25")
    ):
        return 1
    if args.inverse is not None and not rep["checks"].get("inverse_roundtrip_mean_de00_le_1_0", False):
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Xp3 EROS Companion LUT Converter, Validator & XP3LOOK Packager")
    sub = ap.add_subparsers(dest="cmd", required=True)

    cv = sub.add_parser("convert", help="Convert .cube / HaldCLUT .png / .bin into X-Pro3 LUT formats")
    cv.add_argument("input", type=Path, help="Input .cube, HaldCLUT .png, or X-Pro3 .bin (32KiB/18KiB/28KiB XLK1)")
    cv.add_argument("--out", type=Path, default=None, help="Output file path (.bin / .cube / .json)")
    cv.add_argument("--format", choices=("bin32", "packed12", "cube", "extra-luts-json", "xp3look"), default=None)
    cv.add_argument("--input-space", choices=("srgb", "linear", "flog", "vlog"), default="srgb")
    cv.add_argument("--condition", choices=("none", "v2"), default="none")
    cv.add_argument("--neutral-white", action="store_true", help="Force [15,15,15] -> (4095,4095,4095) when conditioning")
    cv.add_argument("--extra-luts-json", type=Path, default=None, help="Output JSON bundle path for xp3_build.py")
    cv.add_argument("--slot", type=int, default=1, help="Target slot (1..7 for --extra-luts-json; 1..16 for xp3look)")
    cv.add_argument("--merge-builtin", action="store_true", help="Merge target --slot into the 7 built-in Xp3 EROS slots")
    cv.add_argument("--base-json", type=Path, default=None, help="Merge target --slot into an existing extra-luts JSON file")
    cv.add_argument("--slug", type=str, default=None, help="Custom slot slug")
    cv.add_argument("--name", type=str, default=None, help="Custom display name (<=12 chars for menu/Sub-LCD)")
    cv.add_argument("--tag", type=str, default=None, help="Optional 2-4 char badge tag for GVFF canister/dial icons")
    cv.add_argument("--stamp-name", type=str, default=None, help="Optional <=11 char uppercase ASCII Date Stamp film tag")
    cv.add_argument("--lines", nargs=3, default=None, help="3 custom description lines (GB2312 Chinese/ASCII)")
    cv.add_argument("--lines-en", nargs=3, default=None, help="3 optional English description lines")
    cv.add_argument("--recipe-json", type=Path, default=None, help="Optional single-slot IQ recipe JSON for xp3look")
    cv.add_argument("--no-recipe", action="store_true", help="Disable embedded IQ recipe inside xp3look package")
    cv.add_argument("--stock-ffboot", type=Path, default=DEFAULT_STOCK_FFBOOT, help="Stock ffboot.bin for GVFF templates")
    cv.add_argument("--attribution", type=str, default=None, help="Optional license/attribution comment for .cube export")

    pk = sub.add_parser("pack-look", help="Build a zero-rebuild 28,672 B XLK1 SD look package (A:\\XP3LOOK\\LOOK_01..16.BIN)")
    pk.add_argument("input", type=Path, help="Input .cube, HaldCLUT .png, or X-Pro3 .bin LUT")
    pk.add_argument("--slot", type=int, required=True, help="Target film slot 1..16 (1..7 hot-override built-ins; 8..16 extend menus)")
    pk.add_argument("--out", type=Path, required=True, help="Output LOOK_XX.BIN path (e.g. build/xp3look/LOOK_08.BIN)")
    pk.add_argument("--input-space", choices=("srgb", "linear", "flog", "vlog"), default="srgb")
    pk.add_argument("--condition", choices=("none", "v2"), default="v2")
    pk.add_argument("--neutral-white", action="store_true", help="Force [15,15,15] -> (4095,4095,4095) when conditioning")
    pk.add_argument("--slug", type=str, default=None, help="Custom slot slug (selects Sub-LCD artwork & default recipe)")
    pk.add_argument("--name", type=str, required=True, help="Menu & Sub-LCD display name (<=12 chars)")
    pk.add_argument("--tag", type=str, default=None, help="Optional 2-4 char GVFF canister/dial badge tag")
    pk.add_argument("--stamp-name", type=str, default=None, help="Optional <=11 char uppercase ASCII Date Stamp film tag")
    pk.add_argument("--lines", nargs=3, default=None, help="3 custom description lines (GB2312 Chinese/ASCII)")
    pk.add_argument("--lines-en", nargs=3, default=None, help="3 optional English description lines")
    pk.add_argument("--recipe-json", type=Path, default=None, help="Optional single-slot IQ recipe JSON")
    pk.add_argument("--no-recipe", action="store_true", help="Omit IQ recipe override (keep camera IQ untouched)")
    pk.add_argument("--stock-ffboot", type=Path, default=DEFAULT_STOCK_FFBOOT, help="Stock ffboot.bin for GVFF templates")

    ins = sub.add_parser("inspect", help="Inspect .cube / HaldCLUT .png / raw12 / packed12 / XLK1 package metadata & audit")
    ins.add_argument("input", type=Path, help="Input LUT or XLK1 LOOK_XX.BIN package")

    va = sub.add_parser("validate", help="Validate LUT packing, D3SM subsampling, monotonicity & CIEDE2000 accuracy")
    va.add_argument("input", type=Path, help="Input .cube, HaldCLUT .png, or X-Pro3 .bin LUT")
    va.add_argument("--source", type=Path, default=None, help="Optional high-res source .cube/.png to measure 16^3 quantization dE00")
    va.add_argument("--input-space", choices=("srgb", "linear", "flog", "vlog"), default="srgb")
    va.add_argument("--condition", choices=("none", "v2"), default="none")
    va.add_argument("--inverse", type=Path, default=None, help="Optional inverse .cube LUT to measure roundtrip dE00 <= 1.0")
    va.add_argument("--inverse-input-space", choices=("srgb", "linear", "flog", "vlog"), default="srgb")
    va.add_argument("--expect-identity", action="store_true", help="Assert zero-cast identity thresholds")
    va.add_argument("--strict", action="store_true", help="Exit non-zero unless ALL validation gates pass")
    va.add_argument("--json-out", type=Path, default=None, help="Optional JSON report path")
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(argv)
    if args.cmd == "convert":
        return _cmd_convert(args)
    if args.cmd == "pack-look":
        args.format = "xp3look"
        args.extra_luts_json = None
        args.merge_builtin = False
        args.base_json = None
        args.attribution = None
        return _cmd_convert(args)
    if args.cmd == "inspect":
        return _cmd_inspect(args)
    if args.cmd == "validate":
        return _cmd_validate(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
