#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""Build a RAM-only SD-boot X-Pro3 v2.00 Custom LUT Firmware (FFINIT.BIN + FFBOOT.BIN).

Strictly RAM-only (no flash writes, no .DAT modification, zero writes to R-X/R-- MMU regions).
Uses native X-Pro3 12-bit 16x16x16x4 uint16 LE 3D LUT format (32,768 bytes/slot) stored in
verified zero-overlap RWX unused RAM (0x00D8A000..0x00E20000, clear of FONT_BIG5.FDL @ 0x008A0000..0x00A00000),
R-X executable caves in Seg0/Seg1, RWX caves in overlays, and invokes the standalone GPL-2.0-only
CLI tools (`recovery_unpack.py`, `fast_sd_pack.py`) as separate subprocesses for clean license isolation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
from capstone import CS_ARCH_ARM, CS_MODE_ARM, Cs
from keystone import KS_ARCH_ARM, KS_MODE_ARM, Ks

ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from gvff_codec import (  # noqa: E402
    badge_tag_for_name,
    build_aspect_badge_gvff,
    build_custom_canister_60x30,
    build_custom_dial_icon_36x36,
    gvff_byte_len,
)
from sublcd_filmbox import SUBLCD_BYTES, build_custom_filmbox_176x176  # noqa: E402
from recipe_io import (  # noqa: E402
    RECIPE_BIN_MAGIC,
    RECIPE_BIN_SIZE,
    _default_cfw_iq_overrides,
    build_xp3rcp_bin,
)


def find_zig_exe() -> str:
    """Locate Zig executable portably (ZIG_EXE env, PATH, or Windows WinGet links)."""
    env_zig = os.environ.get("ZIG_EXE")
    if env_zig and Path(env_zig).is_file():
        return env_zig
    which_zig = shutil.which("zig")
    if which_zig:
        return which_zig
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        winget_zig = Path(local_app) / "Microsoft" / "WinGet" / "Links" / "zig.exe"
        if winget_zig.is_file():
            return str(winget_zig)
    raise FileNotFoundError(
        "Zig toolchain not found. Install Zig (https://ziglang.org/download/) and ensure "
        "'zig' is on PATH or set the ZIG_EXE environment variable."
    )

STOCK_FFBOOT_SIZE = 66_535_424
STOCK_FFBOOT_SHA256 = "4806038ec4f727364e9a610b853c00b52fd8de134411b39d4875f314580475a5"
STOCK_FFINIT_SHA256 = "2ffa7d99ca1077aeae4657b12bfa5a4e4efdf3b9866fbd3cddc30b711109a063"

# Verified memory map constants (X-Pro3 v2.00)
SEG0_CAVE_START = 0x012A50FC
SEG0_CAVE_END = 0x012A6000
SEG1_CAVE_START = 0x01CE3030
SEG1_CAVE_END = 0x01CE4000
SEG1_CAVE2_START = 0x0231A2A0     # Build #30: 3,424 B verified zero R-X cave in Seg1 (Thumb-2 Light Leak kernel)
SEG1_CAVE2_END = 0x0231B000
OVERLAY_CAVE_START = 0x03F61740   # Build #35: verified 18,012 B zero-filled RWX cave (0x03F61740..0x03F65D9C, 0 stock refs)
OVERLAY_CAVE_END = 0x03F65D9C
OVERLAY_CAVE2_START = 0x03C05380  # Build #37: verified 3,200 B zero-filled RWX cave at JPEG Overlay end (0 u32/movw refs)
OVERLAY_CAVE2_END = 0x03C06000
OVERLAY_CAVE3_START = 0x03DED510  # Build #42: verified 2,800 B zero-filled RWX cave (0 u32/movw/B/BL refs)
OVERLAY_CAVE3_END = 0x03DEE000

# Build #40: Entire CFW RAM pool relocated to proven-zero/zero-reference RWX gap 0x00D8A000..0x00E20000
# (600 KiB, with 0x400 guard bands from Sec3 BSS end 0x00D89C00 and Sec4 start 0x00E20400;
#  completely clear of Traditional Chinese FONT_BIG5.FDL @ 0x008A0000..0x00A00000).
CFW_RAM_POOL_START = 0x00D8A000
CFW_RAM_POOL_END = 0x00E20000
CFW_RAM_GUARD_BYTES = 0x400

HAL_SCRATCH_BASE = 0x00D8A000         # 76 KiB transient JPEG-encode scratch (0x00D8A000..0x00D9D000, zero-init)
DIAL_ICON_STORE_BASE = 0x00D9D000     # 14 dial icons + 24 aspect icons + ptr tables (<= 0xD000 -> 0x00DAA000)
DIAL_ICON_MAX_BYTES = 0xD000
MEM_ALLOC_EXT_BASE = 0x00DAA000       # Extended 0x015D2B18 buffer allocation table (37*8 = 296 B)
JPEG_QT_EXT_BASE = 0x00DAA140         # Extended 0x03C04490 JPEG QT size table (45*6 = 270 B)
ASPECT_TEXT_BASE = 0x00DAA280         # 6x 32 B UTF-16LE labels ("L 4:3".."S 65:24")
MENU_012C_EXT_BASE = 0x00DAA340       # Extended I.Q. -> Image Size menu (0x012C, 18 rows; shared arr/x18)
MENU_00BF_EXT_BASE = 0x00DAA800       # Extended Custom -> Image Size menu (0x00BF, shares arr/x18)
MENU_000A_EXT_BASE = 0x00DAA840       # Extended Fn Image Size menu (0x000A, 18 rows)
MENU_007C_EXT_BASE = 0x00DAAD00       # Extended Q-Menu Image Size menu (0x007C, 18 rows < LEAK_TEXT_ZH_BASE)
LEAK_TEXT_ZH_BASE = 0x00DAB200        # 32x 32 B UTF-16LE GB2312 Chinese labels (Leak + Stamp + Beauty -> 0x00DAB600)
LEAK_TEXT_EN_BASE = 0x00DAB600        # 32x 32 B UTF-16LE English fallback labels (Leak + Stamp + Beauty -> 0x00DABA00)
MENU_BEAUTY_BASE = 0x00DABA00         # Generic I.Q. -> Portrait Beauty & Slim menu (id=0x0416, subprop=0x0611, 5 rows)
BEAUTY_CTX_BASE = 0x00DABC00          # 28 B BeautyCtx struct (< BEAUTY_DESC_ZH_BASE)
BEAUTY_DESC_ZH_BASE = 0x00DABD00      # 12x 64 B UTF-16LE GB2312 explained submenu rows (0xFA000241..57 -> 0x00DAC000)
BEAUTY_DESC_EN_BASE = 0x00DAC000      # 12x 64 B UTF-16LE English explained submenu rows (-> 0x00DAC300)
MENU_HAL_BASE = 0x00DAC300            # Build #41: Generic I.Q. -> Halation control menu (id=0x0417, subprop=0x04DF, 4 rows)
HAL_CTX_WEAK_BASE = 0x00DAC500        # Build #41: 36 B HalCtx for Mode 2 (Weak subtle red halation on all presets)
HAL_CTX_STRONG_BASE = 0x00DAC540      # Build #41: 36 B HalCtx for Mode 3 (Strong red halation on all presets < 0x00DAC800)
BEAUTY_MAGIC = 0x42545931             # 'BTY1'
PANO6524_VIEWPORT_TABLE_BASE = 0x00DAC800 # 16x 56 B (896 B) 65:24 LiveView/EVF/LCD/ERF viewport table
ERF_VG_EXT_BASE = 0x00DACC00          # 3x2x 32 B (192 B) REC_VG_LIB ERF 4:3 & 65:24 small-window viewport table
AF_ASPECT_TABLE_BASE = 0x00DACE00     # Extended 15x 14 B 0x03935834 AF/LiveView aspect bounds table
RECIPE_STORE_BASE = 0x00DAD000        # 240 B "RCP2" table (16 B hdr + 7*32 B UI-encoded IQ recipes)
MENU_LEAK_MODE_BASE = 0x00DAD200      # Generic I.Q. -> Light Leak mode menu (id=0x0413, subprop=0x07BF)
MENU_LEAK_STYLE_BASE = 0x00DAD400     # Generic I.Q. -> Light Leak style menu (id=0x0414, subprop=0x07D0)
LEAK_DATA_BASE = 0x00DADA00           # sin_tbl(512 B) + exp_tbl(512 B) + 4-palette ramp_tbl(1536 B) -> 0x00DAE400
LEAK_CTX_BASE = 0x00DAE500            # 32 B LeakCtx struct (< MENU_STAMP_BASE)
LEAK_MAGIC = 0x4C45414B               # 'LEAK'
MENU_STAMP_BASE = 0x00DAE600          # Generic I.Q. -> Date Stamp menu (id=0x0415, subprop=0x04DB, 8 rows)
STAMP_DATA_BASE = 0x00DAE900          # StampCtx + 5x7 font + 7-seg/palettes + ModeSpec[7] + 20 col2 names + user_txt (< STATE_BASE)
STAMP_MAGIC = 0x53544D50              # 'STMP'
STATE_BASE = 0x00DAF000               # CFW_STATE struct (+0x000..+0x15F; +0x140 = STOCK_IQ_SNAP_BASE, +0x15C = bank_epoch)
STOCK_IQ_SNAP_BASE = STATE_BASE + 0x140  # 32 B pure-RAM stock IQ snapshot (+0x10 valid, +0x11 real_bank, +0x12 mode, +0x13 wb_mode, +0x14 restore_cnt, +0x18 snap_epoch, +0x1C bank_epoch)
WIDGET_TABLE_BASE = 0x00DAF200        # 2 pages * 0x300 = 0x600 -> ends 0x00DAF800
WIDGET_PAGE_STRIDE = 0x0300           # 7 * 0x54 = 588 B <= 768 B
WIDGET_STRIDE = 0x54
MAX_SLOTS = 7                         # 7 custom look slots
META_BASE = 0x00DAF800                # 7 * 0x0600 = 10.5 KiB -> 0x00DB2200 (+0x030 ZH 3L, +0x0F0 icon hdr, +0x100 EN 3L, +0x200 GVFF)
META_STRIDE = 0x0600
SUBLCD_STORE_BASE = 0x00DB2200        # 24 KiB PackBits-RLE 176x176 store (28 B offset table + <= 24,544 B -> 0x00DB8200)
SUBLCD_RLE_BYTES = 0x6000
SUBLCD_ACTIVE_BASE = 0x00DB8200       # +0x00 cur_slot (u32), +0x20 decoded 15,488 B bitmap -> ends 0x00DBBF00
SUBLCD_ACTIVE_BYTES = 0x3D00
LUT_PACKED_BASE = 0x00DBBF00          # 7 * 18,432 B = 129,024 B lossless 12-bit packed LUTs -> ends 0x00DDB700
LUT_PACKED_SLOT_BYTES = 18_432        # 2048 entry-pairs * 9 B (A==0), exact 12-bit lossless
LUT_STORE_BASE = 0x00DDB800           # 1 * 32 KiB active unpacked 12-bit LUT -> ends 0x00DE3800
MENU_000F_EXT_BASE = 0x00DE4000       # Extended Fn/Quick Film Simulation (menu 0x000F, sub_prop 0x03D4; uses <= 0x470)
MENU_012F_EXT_BASE = 0x00DE4500       # Extended I.Q. -> Film Simulation submenu (tid 0x012F, sub_prop 0x03D4; uses <= 0x470)
MENU_0050_EXT_BASE = 0x00DE4A00       # Extended I.Q. Menu (menu 0x0050, 26 rows; uses <= 0x630 -> ends <= 0x00DE5200)
MENU_007E_EXT_BASE = 0x00DE5200       # Extended Q-Menu Film Simulation (0x013BCEE0, sub_prop 0x03D4; uses <= 0x5C0 -> ends <= 0x00DE5800)
MENU_GRAIN_BASE = 0x00DE5800          # Build #42: Generic I.Q. -> Silver Grain menu (id=0x0418, subprop=0x04D7, 5 rows)
GRAIN_TEXT_ZH_BASE = 0x00DE5A00       # 8x 32 B UTF-16LE GB2312 short labels (0xFA000301..0xFA00030B)
GRAIN_TEXT_EN_BASE = 0x00DE5B00       # 8x 32 B UTF-16LE English short labels
GRAIN_DESC_ZH_BASE = 0x00DE5C00       # 8x 64 B UTF-16LE GB2312 explained popup rows (0xFA000341..0xFA000349)
GRAIN_DESC_EN_BASE = 0x00DE5E00       # 8x 64 B UTF-16LE English explained popup rows
GRAIN_CTX_BASE = 0x00DE6000           # Build #43: 556 B GrainCtx ('GRN2', seq, ptrs, last_touched, sig_c[256], sig_f[256], modes[4])
GRAIN_HD_INV_BASE = 0x00DE6400        # 512 B u16[256] C-inf logit print-curve inverse (Y -> D_neg in 0..1023)
GRAIN_HD_FWD_BASE = 0x00DE6600        # 1,024 B u8[1024] C-inf H&D print S-curve (D_neg -> Y_out)
GRAIN_FINE_TILE_BASE = 0x00DE6A00     # 4,096 B s8[64*64] isotropic silver-halide tile
GRAIN_COARSE_TILE_BASE = 0x00DE7A00   # 2,304 B s8[47*47] Gaussian emulsion clump tile (< 0x00DE8300)
GRAIN_MAGIC = 0x47524E32              # 'GRN2'
LUT_SIZE_BYTES = 32_768               # 16*16*16 * 4 * uint16 LE (R, G, B, 0)
HAL_MAGIC = 0x48414C39                # 'HAL9'
SUBLCD_GLYPH_BASE = 0x0400            # Virtual ColorDotLCD glyph IDs 0x0401..0x0407
STATE_MAGIC = 0x5850334C              # "XP3L"

STOCK_LUT_BASE = 0x0163A448
STOCK_LUT_COUNT_ADDR = 0x01642448
STOCK_LUT_PTR_SLOT = 0x0259D31C
STOCK_GVFF_CANISTER = 0x003552EC  # PRO Neg. Std / monochrome canister GVFF (60x30)
STOCK_DIAL_SEPIA_SEL = 0x002FB514   # 36x36 filled white canister (selected dial slot)
STOCK_DIAL_SEPIA_UNSEL = 0x002FBC84 # 36x36 hollow/normal canister (unselected dial slot)

# Hook addresses (4-byte ARM instructions replaced by unconditional `b` trampoline)
HOOK_COPY_LUT = 0x01089198          # str fp, [sp, #-4]!
HOOK_GET_LUT_PTR = 0x01089200       # str fp, [sp, #-4]!
HOOK_LIVEVIEW_LUT_GATE = 0x01F1D92C # push {r4, r5, r6, r7, r8, sb, fp, lr}
HOOK_CAN_USE_3DLUT = 0x01F28B68     # push {r4, r5, fp, lr} (0x01F358AC / 0x01F35010 gate for 3D LUT)
HOOK_3DLUT_DISPATCH = 0x01F286A4    # ldrb r3, [r4, #0x5a]
TARGET_3DLUT_BYPASS = 0x01F28B18    # direct 32KB LUT memcpy (no matrix)
HOOK_HWLUT_DISPATCH = 0x01F28D04    # ldrb r2, [r2, #0x5a]
TARGET_HWLUT_BYPASS = 0x01F28D7C    # direct HW LUT builder [0x0259D31C]
HOOK_FILM_MENU = 0x020B61C0         # ldr r1, [r5, #0x21d]
HOOK_MENU_DESC = 0x01011CB8         # str fp, [sp, #-4]! (menu descriptor lookup)
HOOK_SUBPROP_XLATE = 0x01011A20     # push {r4, r5, r6, r7, fp, lr} (sub_prop value translator)
HOOK_SUBPROP_SET = 0x00FFE8D4       # push {r4, r5, r6, r7, fp, lr} (real sub_prop setter for 0x03D4 & 0x00C4 & virtual props)
HOOK_SUBPROP_NOTIFY = 0x00FFE92C    # cmp r0, #1 (triggers 0x00FB04DC LiveView refresh even when 0x81 <-> 0x82 share PRO Neg. Std)
HOOK_UI_PROP_VISIBLE = 0x01F06FD0   # push {r4, r5, r6, r7, r8, sb, sl, fp, lr} (menu item enable/hide gate)
HOOK_APPLY_CUSTOM_BANK = 0x01EE6258 # push {r4, r5, fp, lr} (apply_custom_bank: I.Q./Fn/Q-Menu C1..C7/BASE switch)
HOOK_COPY_CUSTOM_BANK = 0x0100F638  # push {r4, r5, r6, r7, fp, lr} (copy_custom_bank: dst==8 loads bank into live working set)
HOOK_EXIF_PRONEG_STD = 0x0209AE5C   # mov r0, #0x500
HOOK_PB_FILMD_DEC = 0x03D06324      # cmp r1, #0x200
HOOK_PB_BADGE_1 = 0x03612304        # ldr r0, [pc, #-0x83c]
HOOK_PB_BADGE_2 = 0x0361246C        # ldr r0, [pc, #0x6e8]
HOOK_TEXT_GET = 0x038FBCCC          # movw r3, #0x1210
HOOK_TEXT_LINES = 0x0390061C        # str fp, [sp, #-4]!
HOOK_ICON_W = 0x03900A6C            # str fp, [sp, #-4]!
HOOK_ICON_H = 0x03900AC8            # str fp, [sp, #-4]!
HOOK_ICON_FMT = 0x03900B24          # str fp, [sp, #-4]!
HOOK_ICON_PTR = 0x03900B80          # str fp, [sp, #-4]!
HOOK_COLORDOTLCD_GLYPH = 0x010F20BC # sub r2, r3, #1 (Seg0 TSK_COLORDOTLCD glyph lookup, preserves lr)
HOOK_SUBLCD_WIDGET = 0x0354BFE8     # ldr r1, [r5, #4] (Overlay MEMO film-box widget submit)
HOOK_SUBLCD_ISO = 0x038EEC14        # ldr r3, [pc, #0xa50] (0x038EC89C Sub-LCD ISO branch AFTER 0x038EEC10 WB draw)
HOOK_JPEG_ENCODE = 0x02023AA8       # ldrb r3, [r8] (post-validation JPEG encode dispatch inside 0x02023904)


@dataclass(frozen=True)
class LookSpec:
    slug: str
    name: str
    lines: tuple[str, str, str]
    lut_native_bytes: bytes  # 32,768 bytes (16x16x16 x 4 x u16 LE in 0..4095)
    lines_en: tuple[str, str, str] = ("", "", "")


def lut8_to_xpro3_native(lut8_r_slowest: bytes) -> bytes:
    """Convert canonical 12,288-byte (16x16x16x3 uint8, R slowest) to X-Pro3 32,768-byte 12-bit native format."""
    if len(lut8_r_slowest) != 12_288:
        raise ValueError(f"Expected 12,288-byte LUT, got {len(lut8_r_slowest)}")
    arr = np.frombuffer(lut8_r_slowest, dtype=np.uint8).reshape(16, 16, 16, 3)
    i = np.arange(4096)
    reordered = arr[i & 15, (i >> 4) & 15, i >> 8].astype(np.uint32)
    scaled = (reordered * 0x111) // 17  # Exact match to stock 0x000..0xFFF (0x00->0, 0xFF->0xFFF)
    out = np.zeros((4096, 4), dtype="<u2")
    out[:, :3] = scaled.astype("<u2")
    return out.tobytes()


def lut_float_to_xpro3_native(lut_float: np.ndarray) -> bytes:
    """Convert float (16, 16, 16, 3) in [0, 1] directly to 32,768-byte 12-bit X-Pro3 native table."""
    arr = np.asarray(lut_float, dtype=np.float64)
    if arr.shape != (16, 16, 16, 3):
        raise ValueError(f"Expected (16, 16, 16, 3) LUT, got {arr.shape}")
    i = np.arange(4096)
    reordered = np.clip(arr[i & 15, (i >> 4) & 15, i >> 8], 0.0, 1.0)
    scaled = np.round(reordered * 4095.0).astype("<u2")
    out = np.zeros((4096, 4), dtype="<u2")
    out[:, :3] = scaled
    return out.tobytes()


def lut_integrity_hash(lut_bytes: bytes) -> int:
    """Compute exact 32-bit FNV/rotate rolling hash verified in Seg0/Seg1 R-X caves before any LUT bypass."""
    words = np.frombuffer(lut_bytes, dtype="<u4")
    h = 0x5A3C96E1
    for w in words:
        h = ((h ^ int(w)) + 0x9E3779B9) & 0xFFFFFFFF
        h = ((h << 5) | (h >> 27)) & 0xFFFFFFFF
    return h


def lut_fast_integrity_hash(lut_bytes: bytes) -> int:
    """Compute 34x-faster strided rolling hash (words +0x04 and +0x84 per 256B block = 256 words across 32KB)."""
    words = np.frombuffer(lut_bytes, dtype="<u4")
    h = 0x5A3C96E1
    for i in range(0, len(words), 64):
        for w in (int(words[i + 1]), int(words[i + 33])):
            h = ((h ^ w) + 0x9E3779B9) & 0xFFFFFFFF
            h = ((h << 5) | (h >> 27)) & 0xFFFFFFFF
    return h


def pack_lut_12bit(lut_bytes: bytes) -> bytes:
    """Losslessly pack 32,768-byte (4096x4 u16 LE, A==0) 12-bit LUT into 18,432 bytes (2 entries/9B)."""
    if len(lut_bytes) != LUT_SIZE_BYTES:
        raise ValueError(f"Expected {LUT_SIZE_BYTES} B LUT, got {len(lut_bytes)}")
    arr = np.frombuffer(lut_bytes, dtype="<u2").reshape(4096, 4)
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


def rle_compress_sublcd(data: bytes) -> bytes:
    """PackBits-style byte RLE for 176x176 4bpp SubLCD filmbox bitmaps."""
    out = bytearray()
    i, n = 0, len(data)
    while i < n:
        run = 1
        while i + run < n and run < 130 and data[i + run] == data[i]:
            run += 1
        if run >= 3:
            out.append(0x80 | (run - 3))
            out.append(data[i])
            i += run
        else:
            start = i
            lit = 0
            while i < n and lit < 128:
                r = 1
                while i + r < n and r < 3 and data[i + r] == data[i]:
                    r += 1
                if r >= 3:
                    break
                i += 1
                lit += 1
            out.append(lit - 1)
            out.extend(data[start:i])
    return bytes(out)


def load_cube_float16(path: Path, *, normalize_white: bool = False) -> np.ndarray:
    """Load a standard .cube 3D LUT (B-slowest, R-fastest) and resample to (16, 16, 16, 3) [R, G, B, 3]."""
    grid_n: int | None = None
    vals: list[list[float]] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("LUT_3D_SIZE"):
                grid_n = int(line.split()[1])
                continue
            if line[0].isalpha():
                continue
            parts = line.split()
            if len(parts) == 3:
                vals.append([float(parts[0]), float(parts[1]), float(parts[2])])
    if grid_n is None or len(vals) != grid_n ** 3:
        raise ValueError(f"Invalid .cube file {path}: expected {grid_n}^3 entries, got {len(vals)}")
    arr = np.asarray(vals, dtype=np.float32).reshape((grid_n, grid_n, grid_n, 3)).transpose(2, 1, 0, 3)
    if grid_n != 16:
        idx = np.linspace(0.0, grid_n - 1.0, 16, dtype=np.float32)
        rr, gg, bb = np.meshgrid(idx, idx, idx, indexing="ij")
        r0 = np.clip(np.floor(rr).astype(int), 0, grid_n - 2)
        g0 = np.clip(np.floor(gg).astype(int), 0, grid_n - 2)
        b0 = np.clip(np.floor(bb).astype(int), 0, grid_n - 2)
        fr = (rr - r0)[..., None]
        fg = (gg - g0)[..., None]
        fb = (bb - b0)[..., None]
        c00 = arr[r0, g0, b0] * (1.0 - fr) + arr[r0 + 1, g0, b0] * fr
        c10 = arr[r0, g0 + 1, b0] * (1.0 - fr) + arr[r0 + 1, g0 + 1, b0] * fr
        c01 = arr[r0, g0, b0 + 1] * (1.0 - fr) + arr[r0 + 1, g0, b0 + 1] * fr
        c11 = arr[r0, g0 + 1, b0 + 1] * (1.0 - fr) + arr[r0 + 1, g0 + 1, b0 + 1] * fr
        c0 = c00 * (1.0 - fg) + c10 * fg
        c1 = c01 * (1.0 - fg) + c11 * fg
        arr = c0 * (1.0 - fb) + c1 * fb
    if normalize_white:
        white_mean = float(arr[15, 15, 15].mean())
        arr = arr / max(white_mean, 0.5)
    return np.clip(arr, 0.0, 1.0).astype(np.float64)


def make_builtin_starter_looks() -> list[LookSpec]:
    """Build 7 pure-analytical 12-bit 3D LUT demonstration slots (zero third-party .cube assets)."""
    g = np.linspace(0.0, 1.0, 16)
    R, G, B = np.meshgrid(g, g, g, indexing="ij")
    grid = np.stack([R, G, B], axis=-1)

    lum = 0.2126 * R + 0.7152 * G + 0.0722 * B
    mid_w = np.exp(-((lum - 0.35) / 0.28) ** 2)

    def polish_lut_endpoints(
        arr: np.ndarray,
        toe_fill: float = 0.0,
        shadow_tint: tuple[float, float, float] | None = None,
        white_tint: tuple[float, float, float] | None = None,
        white_ceil: tuple[float, float, float] = (1.0, 1.0, 1.0),
    ) -> np.ndarray:
        """Anchor [0,0,0] black & [15,15,15] white, restore dark slopes, and apply zero-at-black tint."""
        out = arr.copy()
        blk = out[0, 0, 0].copy()
        wht = out[15, 15, 15].copy()
        denom = np.maximum(wht - blk, 1e-5)
        out = np.clip((out - blk) / denom, 0.0, 1.0)
        if toe_fill > 0.0:
            toe_w = toe_fill * np.clip(1.0 - lum / 0.26, 0.0, 1.0) ** 1.2
            nat = np.clip(grid, 0.0, 1.0) ** 1.08
            out = out * (1.0 - toe_w[..., None]) + nat * toe_w[..., None]
        if shadow_tint is not None:
            sh_bell = (1.0 - np.exp(-18.0 * lum)) * (np.clip((0.52 - lum) / 0.52, 0.0, 1.0) ** 1.5)
            for c in range(3):
                out[..., c] = np.clip(out[..., c] + shadow_tint[c] * sh_bell, 0.0, 1.0)
        if white_tint is not None:
            hi_bell = np.clip((lum - 0.35) / 0.65, 0.0, 1.0) * (1.0 - lum ** 3)
            for c in range(3):
                out[..., c] = np.clip(out[..., c] + white_tint[c] * hi_bell, 0.0, 1.0)
        out[0, 0, 0] = [0.0, 0.0, 0.0]
        out[15, 15, 15] = list(white_ceil)
        return np.clip(out, 0.0, 1.0)

    # Slot 1: EROS T800 (emerald-cyan shadows + tungsten S-curve + slight highlight warmth + red halation)
    s_curve = np.clip(grid - 0.058 * np.sin(2.0 * np.pi * grid), 0.0, 1.0)
    tungsten_lut = polish_lut_endpoints(
        s_curve,
        toe_fill=0.14,
        shadow_tint=(-0.048, +0.038, +0.022),
        white_tint=(+0.018, +0.004, -0.012),
    )
    tungsten_lut[..., 0] = np.clip(tungsten_lut[..., 0] - 0.018 * mid_w, 0.0, 1.0)
    tungsten_lut[..., 1] = np.clip(tungsten_lut[..., 1] + 0.016 * mid_w, 0.0, 1.0)
    tungsten_lut[..., 2] = np.clip(tungsten_lut[..., 2] + 0.008 * mid_w, 0.0, 1.0)
    tungsten_lut[0, 0, 0] = [0.0, 0.0, 0.0]
    tungsten_lut[15, 15, 15] = [1.0, 1.0, 1.0]

    # Slot 2: SOLAR 800 (warm amber daylight midtones + creamy ceiling + red halation)
    daylight_lut = polish_lut_endpoints(
        s_curve,
        toe_fill=0.18,
        shadow_tint=(+0.014, +0.008, -0.018),
        white_tint=(+0.026, +0.012, -0.026),
        white_ceil=(1.0, 0.985, 0.94),
    )
    daylight_lut[..., 0] = np.clip(daylight_lut[..., 0] + 0.042 * mid_w, 0.0, 1.0)
    daylight_lut[..., 1] = np.clip(daylight_lut[..., 1] + 0.018 * mid_w, 0.0, 1.0)
    daylight_lut[..., 2] = np.clip(daylight_lut[..., 2] - 0.040 * mid_w, 0.0, 1.0)
    daylight_lut[0, 0, 0] = [0.0, 0.0, 0.0]
    daylight_lut[15, 15, 15] = [1.0, 0.985, 0.94]

    # Slot 3: TOKYO 88 (deep neon cyan shadows + bold crimson-warm highlights)
    cyber_lut = polish_lut_endpoints(
        np.clip(grid - 0.075 * np.sin(2.0 * np.pi * grid), 0.0, 1.0),
        toe_fill=0.12,
        shadow_tint=(-0.052, +0.026, +0.046),
        white_tint=(+0.044, -0.012, -0.016),
    )

    # Slot 4: SKIN 400 (pastel highlight roll-off + luminous warm peach skin matrix)
    portrait_base = np.clip(0.018 + 0.972 * grid + 0.032 * np.sin(np.pi * grid), 0.0, 1.0)
    portrait_lut = polish_lut_endpoints(
        np.clip(portrait_base @ np.array([[1.06, 0.03, -0.05], [0.00, 1.02, -0.02], [-0.04, 0.02, 0.95]]).T, 0.0, 1.0),
        toe_fill=0.45,
        shadow_tint=(+0.014, +0.008, -0.012),
        white_tint=(+0.018, +0.008, -0.016),
    )

    # Slot 5: SLIDE 64 (positive reversal contrast + rich cobalt sky + crisp crimson reds)
    slide_lut = polish_lut_endpoints(
        np.clip((grid - 0.062 * np.sin(2.0 * np.pi * grid)) @ np.array([[1.12, -0.06, -0.03], [-0.02, 1.02, -0.01], [-0.04, -0.04, 1.10]]).T, 0.0, 1.0),
        toe_fill=0.32,
        shadow_tint=(+0.008, -0.002, -0.006),
        white_tint=(+0.020, +0.006, -0.016),
    )

    # Slot 6: EROS MONO (hard-edged ortho street B&W with sky-blue darkening & rich shadow bite)
    y_mono = 0.27 * R + 0.65 * G + 0.08 * B
    blue_dom = np.clip(B - 0.5 * (R + G), 0.0, 1.0)
    y_mono = np.clip(y_mono - 0.08 * blue_dom * (1.0 - 0.45 * y_mono), 0.0, 1.0)
    k_ev = 1.32
    y_ev = (k_ev * y_mono) / (1.0 + (k_ev - 1.0) * y_mono)
    sh_bite = np.clip((0.38 - y_ev) / 0.38, 0.0, 1.0)
    hi_lift = np.clip((y_ev - 0.50) / 0.50, 0.0, 1.0)
    y_s = y_ev - 0.075 * np.sin(np.pi * sh_bite) * (1.0 - np.exp(-10.0 * y_ev)) + 0.085 * np.sin(np.pi * hi_lift)
    y_curve = np.clip(y_s - 0.060 * np.sin(2.0 * np.pi * y_s), 0.0, 1.0)
    y_curve[0, 0, 0] = 0.0
    y_curve[15, 15, 15] = 1.0
    mono_lut = np.stack([y_curve, y_curve, y_curve], axis=-1)

    # Slot 7: CHROMA+ (vivid emerald-sky landscape reversal positive)
    vivid_lut = polish_lut_endpoints(
        np.clip((grid - 0.080 * np.sin(2.0 * np.pi * grid)) @ np.array([[1.15, -0.07, -0.05], [-0.04, 1.13, -0.05], [-0.03, -0.06, 1.14]]).T, 0.0, 1.0),
        toe_fill=0.18,
    )

    for tag, arr in (
        ("EROS T800", tungsten_lut),
        ("SOLAR 800", daylight_lut),
        ("TOKYO 88", cyber_lut),
        ("SKIN 400", portrait_lut),
        ("SLIDE 64", slide_lut),
        ("CHROMA+", vivid_lut),
    ):
        assert arr[15, 0, 0, 0] > arr[15, 0, 0, 1] and arr[15, 0, 0, 0] > arr[15, 0, 0, 2], f"{tag} R-corner swap!"
        assert arr[0, 15, 0, 1] > arr[0, 15, 0, 0] and arr[0, 15, 0, 1] > arr[0, 15, 0, 2], f"{tag} G-corner swap!"
        assert arr[0, 0, 15, 2] > arr[0, 0, 15, 0] and arr[0, 0, 15, 2] > arr[0, 0, 15, 1], f"{tag} B-corner swap!"

    looks = [
        LookSpec(
            slug="tungsten-hal",
            name="EROS T800",
            lines=("钨丝夜景，青翠暗部与电影反差", "开启物理高光红晕，点光层次柔和", "建议 3800-4500K 白平衡，欠曝1/3"),
            lines_en=("Night tungsten, cyan shadows", "Physical red halation ON", "Tip: 3800-4500K WB, -1/3 EV"),
            lut_native_bytes=lut_float_to_xpro3_native(tungsten_lut),
        ),
        LookSpec(
            slug="daylight-hal",
            name="SOLAR 800",
            lines=("日光校色暖调，高光通透干净", "开启物理高光红晕，肤色柔和自然", "建议日光或自动白平衡，正常测光"),
            lines_en=("Warm golden daylight curve", "Clean highs + red halation", "Tip: Daylight or Auto WB"),
            lut_native_bytes=lut_float_to_xpro3_native(daylight_lut),
        ),
        LookSpec(
            slug="cyber-teal",
            name="TOKYO 88",
            lines=("深青暗部与绯红高光，夜景层次", "高反差冷暖分离曲线，霓虹质感", "建议 4000K 白平衡，欠曝半档"),
            lines_en=("Teal shadows & crimson highs", "High-contrast night curve", "Tip: 4000K WB, -0.5 EV"),
            lut_native_bytes=lut_float_to_xpro3_native(cyber_lut),
        ),
        LookSpec(
            slug="warm-portrait",
            name="SKIN 400",
            lines=("柔和暖调人像，高光过渡细腻", "自然暖色肤质矩阵，暗部通透", "建议自动白平衡，逆光加曝1/3"),
            lines_en=("Soft highlight roll-off", "Natural warm skin matrix", "Tip: Auto WB, +1/3 EV"),
            lut_native_bytes=lut_float_to_xpro3_native(portrait_lut),
        ),
        LookSpec(
            slug="slide-vivid",
            name="SLIDE 64",
            lines=("浓郁红蓝反转片色调，反差明快", "天空通透层次分明，适合晴天", "建议日光白平衡，注意保护高光"),
            lines_en=("Deep blues & rich reds", "Crisp positive slide curve", "Tip: 5500K WB, protect HI"),
            lut_native_bytes=lut_float_to_xpro3_native(slide_lut),
        ),
        LookSpec(
            slug="mono-contrast",
            name="EROS MONO",
            lines=("正色黑白高反差曲线，层次硬朗", "中间调利落扎实，暗部深邃沉稳", "不挑色温，硬光街拍效果佳"),
            lines_en=("Ortho B&W high S-curve", "Crisp mids & deep blacks", "Tip: Any WB, strong light"),
            lut_native_bytes=lut_float_to_xpro3_native(mono_lut),
        ),
        LookSpec(
            slug="vivid-chrome",
            name="CHROMA+",
            lines=("高饱和风光反转色调，色彩浓郁", "红黄饱满通透，蓝天细节层次佳", "建议日光白平衡，晴天风光适用"),
            lines_en=("High-chroma landscape look", "Punchy reds & rich blues", "Tip: Daylight WB, bright sun"),
            lut_native_bytes=lut_float_to_xpro3_native(vivid_lut),
        ),
    ]
    for lk in looks:
        for line in lk.lines:
            line.encode("gb2312")  # Enforce strict GB2312-80 compatibility with X-Pro3 FONT_GB.FDL
    return looks

def _compile_thumb2_c(
    c_src: Path,
    entry_symbol: str,
    opt_flag: str,
    ld_sections: str,
    extract_sections: dict[str, int] | None = None,
    *,
    gc_sections: bool = False,
) -> tuple[dict[str, bytes] | bytes, int]:
    """Shared freestanding Thumb-2 Cortex-A7 Zig compiler/linker helper with strict zero-.data/.bss/.rodata check."""
    zig_exe = find_zig_exe()
    if not c_src.exists():
        raise FileNotFoundError(f"Missing C source: {c_src}")

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        ld_path = tmp_dir / "kernel.ld"
        obj_path = tmp_dir / "kernel.o"
        elf_path = tmp_dir / "kernel.elf"
        bin_path = tmp_dir / "kernel.bin"
        ld_path.write_text(
            f"ENTRY({entry_symbol})\nSECTIONS {{\n{ld_sections}\n"
            "  /DISCARD/ : { *(.ARM.exidx*) *(.ARM.attributes*) *(.comment*) *(.note*) }\n}\n",
            encoding="ascii",
        )
        cc_cmd = [
            zig_exe, "cc",
            "-target", "thumb-freestanding-eabi",
            "-mcpu=cortex_a7", "-mfloat-abi=soft", opt_flag,
            "-fomit-frame-pointer", "-ffreestanding", "-fno-builtin", "-fno-stack-protector",
        ]
        if extract_sections is None:
            cc_cmd.append("-ffunction-sections")
            if gc_sections:
                cc_cmd.append("-fdata-sections")
        cc_cmd.extend(["-c", str(c_src), "-o", str(obj_path)])
        subprocess.run(cc_cmd, check=True)

        ld_cmd = [zig_exe, "ld.lld", "-T", str(ld_path)]
        if gc_sections:
            ld_cmd.extend(["--gc-sections", "-e", entry_symbol])
        elif extract_sections is not None:
            ld_cmd.extend(["-e", entry_symbol])
        ld_cmd.extend([str(obj_path), "-o", str(elf_path)])
        subprocess.run(ld_cmd, check=True)

        elf_bytes = elf_path.read_bytes()
        entry_addr = struct.unpack_from("<I", elf_bytes, 24)[0]
        if (entry_addr & 1) == 0:
            raise RuntimeError(f"Expected Thumb odd entry address for {entry_symbol}, got {entry_addr:#x}")
        e_shoff = struct.unpack_from("<I", elf_bytes, 32)[0]
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", elf_bytes, 46)
        shdrs = [struct.unpack_from("<10I", elf_bytes, e_shoff + i * e_shentsize) for i in range(e_shnum)]
        shstr = elf_bytes[shdrs[e_shstrndx][4] : shdrs[e_shstrndx][4] + shdrs[e_shstrndx][5]]
        extracted: dict[str, bytes] = {}
        for sh in shdrs:
            sname = shstr[sh[0] :].split(b"\x00", 1)[0].decode("ascii", errors="ignore")
            if sname in (".data", ".bss", ".rodata") and sh[5] > 0:
                raise RuntimeError(f"Unexpected ELF section {sname} ({sh[5]} B) in {c_src.name}")
            if extract_sections is not None and sname in extract_sections:
                exp_addr = extract_sections[sname]
                if sh[3] != exp_addr:
                    raise RuntimeError(f"{c_src.name} {sname} addr {sh[3]:#x} != {exp_addr:#x}")
                extracted[sname] = elf_bytes[sh[4] : sh[4] + sh[5]]

        if extract_sections is not None:
            for sname in extract_sections:
                if not extracted.get(sname):
                    raise RuntimeError(f"Missing section {sname} in {c_src.name}")
            return extracted, entry_addr

        subprocess.run([zig_exe, "objcopy", "-O", "binary", str(elf_path), str(bin_path)], check=True)
        return bin_path.read_bytes(), entry_addr


def build_grain_blob(grain_code_addr: int) -> tuple[bytes, int, bytes, bytes, bytes, bytes, bytes]:
    """Compile src/grain/xpro3_grain.c (threshold-free density-space) & bake H&D + sublayer curves + tiles."""
    code_bytes, entry_addr = _compile_thumb2_c(
        ROOT / "src" / "grain" / "xpro3_grain.c",
        "xpro3_grain_ycc422",
        "-Os",
        f"  . = {grain_code_addr:#x};\n  .text : {{ *(.text.entry) *(.text*) *(.rodata*) }}",
    )
    assert isinstance(code_bytes, bytes)

    k = 6.2
    def _sig(x):
        return 1.0 / (1.0 + np.exp(-x))

    s0, s1 = _sig(-0.5 * k), _sig(0.5 * k)
    u_lo, u_hi = -0.25, 1.25
    u_grid = np.linspace(u_lo, u_hi, 1024, dtype=np.float64)
    hd_fwd = np.clip(np.round(((_sig(k * (u_grid - 0.5)) - s0) / (s1 - s0)) * 255.0), 0, 255).astype(np.uint8)

    y_norm = np.linspace(0.0, 1.0, 256, dtype=np.float64)
    p_sig = np.clip(s0 + y_norm * (s1 - s0), 1e-6, 1.0 - 1e-6)
    u_inv = 0.5 + np.log(p_sig / (1.0 - p_sig)) / k
    hd_inv = np.clip(np.round((u_inv - u_lo) / (u_hi - u_lo) * 1023.0), 0, 1023).astype("<u2")

    dc = _sig(5.6 * (u_inv - 0.16))
    df = _sig(4.8 * (u_inv - 0.44))
    sig_c_f = np.sqrt(np.clip(dc * (1.0 - 0.95 * dc), 0.0, 1.0)) * _sig(-6.0 * (u_inv - 0.44))
    sig_f_f = np.sqrt(np.clip(df * (1.0 - 0.95 * df), 0.0, 1.0)) * _sig(-4.8 * (u_inv - 0.62))
    sig_c = np.clip(np.round(sig_c_f / float(np.max(sig_c_f)) * 255.0), 0, 255).astype(np.uint8)
    sig_f = np.clip(np.round(sig_f_f / float(np.max(sig_f_f)) * 255.0), 0, 255).astype(np.uint8)

    def make_clump_tile(n: int, sigma: float, rng_seed: int) -> bytes:
        rng = np.random.default_rng(rng_seed)
        raw = rng.standard_normal((n, n))
        fy = np.fft.fftfreq(n) * n
        fx = np.fft.fftfreq(n) * n
        ky = np.exp(-0.5 * (2.0 * math.pi * fy * sigma / n) ** 2)
        kx = np.exp(-0.5 * (2.0 * math.pi * fx * sigma / n) ** 2)
        filt = np.fft.ifft2(np.fft.fft2(raw) * (ky[:, None] * kx[None, :])).real
        filt -= float(np.mean(filt))
        std = float(np.std(filt))
        if std > 1e-9:
            filt = filt * (38.0 / std)
        return np.clip(np.round(filt), -120, 120).astype(np.int8).tobytes()

    fine_tile_bytes = make_clump_tile(64, 0.52, 20261226)
    coarse_tile_bytes = make_clump_tile(47, 1.05, 20260417)
    assert len(fine_tile_bytes) == 4096
    assert len(coarse_tile_bytes) == 2209

    modes_packed = struct.pack(
        "<4B4B4B4B",
        42,  52, 0x00, 0,  # 1: FINE   (subtle 1px silver tooth)
        84,  72, 0x03, 0,  # 2: CINE   (organic 2x2 clumps + subtle shadow dye cloud)
        138, 92, 0x03, 0,  # 3: COARSE (classic 35mm shadow clumps)
        205, 118, 0x05, 0, # 4: PUSH   (pushed ISO 3200 shadow texture)
    )
    ctx_bytes = struct.pack(
        "<7I",
        GRAIN_MAGIC,
        0,
        GRAIN_FINE_TILE_BASE,
        GRAIN_COARSE_TILE_BASE,
        0,
        GRAIN_HD_INV_BASE,
        GRAIN_HD_FWD_BASE,
    ) + sig_c.tobytes() + sig_f.tobytes() + modes_packed
    assert len(ctx_bytes) == 556
    return code_bytes, entry_addr, ctx_bytes, hd_inv.tobytes(), hd_fwd.tobytes(), fine_tile_bytes, coarse_tile_bytes


def build_halation_overlay_blob(hal_code_addr: int) -> tuple[bytes, int, int, int]:
    """Compile src/halation/xpro3_halation.c (Thumb-2 -Os) with Zig and pack LUT/light/HalCtx for OVERLAY_CAVE."""
    code_bytes, entry_addr = _compile_thumb2_c(
        ROOT / "src" / "halation" / "xpro3_halation.c",
        "xpro3_halate_ycc422",
        "-Os",
        f"  . = {hal_code_addr:#x};\n  .text : {{ *(.text.entry) *(.text*) *(.rodata*) }}",
    )
    assert isinstance(code_bytes, bytes)

    code_padded = code_bytes.ljust((len(code_bytes) + 15) & ~15, b"\x00")
    lut_n = 512
    e_max = 16384

    def srgb_to_lin(v: float) -> float:
        return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4

    def lin_to_srgb(x: float) -> float:
        x = max(0.0, min(1.0, x))
        return x * 12.92 if x <= 0.0031308 else 1.055 * (x ** (1.0 / 2.4)) - 0.055

    # Build #9 Tightened Highlight trigger: start at sRGB 247 (a_boost=3.0) so bright white walls/foliage stay crisp
    # while true bulbs, LEDs, and specular rims (249..255) ignite deep scarlet-crimson halation without amber fog.
    l0 = srgb_to_lin(247.0 / 255.0)
    lw = srgb_to_lin(1.0)
    a_boost = 3.0
    boost_denom = math.exp(a_boost) - a_boost - 1.0
    light_tbl = np.zeros(256, dtype="<u2")
    for v in range(256):
        if v >= 254.5:
            light_tbl[v] = e_max
        else:
            dx = (srgb_to_lin(v / 255.0) - l0) / (lw - l0)
            if dx <= 0.0:
                light_tbl[v] = 0
            else:
                dx = min(1.0, dx)
                val = (math.exp(a_boost * dx) - a_boost * dx - 1.0) / boost_denom
                light_tbl[v] = min(e_max, round(e_max * val))

    # Build #9 Deep Scarlet-Crimson halation LUT (reduced G bleed from 0.36 -> 0.20 so thin halos stay red, not yellow soft-glow):
    t_arr = np.linspace(0.0, 1.0, lut_n, dtype=np.float64)
    toe = np.clip(t_arr / 0.015, 0.0, 1.0) ** 1.8
    curve_r = 0.62 * (1.0 - np.exp(-3.4 * t_arr)) * (0.04 + 0.96 * toe)
    curve_g = 0.20 * (1.0 - np.exp(-2.8 * (t_arr ** 1.65))) * (0.01 + 0.99 * (toe ** 1.5))
    curve_b = 0.025 * (1.0 - np.exp(-2.4 * (t_arr ** 2.2))) * (toe ** 2.0)
    curve_r[0] = curve_g[0] = curve_b[0] = 0.0
    hal_lut16 = np.round(np.stack([curve_r, curve_g, curve_b], axis=0) * 65535.0).astype("<u2")

    # Compact exact srgb2lin[256] + dual-zone lin2srgb tables (max_err < 0.8 levels)
    srgb2lin_tbl = np.array([round(srgb_to_lin(i / 255.0) * 65535.0) for i in range(256)], dtype="<u2")
    fine_tbl = np.array([round(lin_to_srgb((i * 16) / 65535.0) * 255.0) for i in range(257)], dtype=np.uint8)
    coarse_tbl = np.array([round(lin_to_srgb((4096 + i * 64) / 65535.0) * 255.0) for i in range(961)], dtype=np.uint8)

    lut_addr = hal_code_addr + len(code_padded)
    light_addr = lut_addr + 3 * lut_n * 2
    srgb2lin_addr = light_addr + 512
    l2s_fine_addr = srgb2lin_addr + 512
    l2s_coarse_addr = l2s_fine_addr + 257
    tables_raw = hal_lut16.tobytes() + light_tbl.tobytes() + srgb2lin_tbl.tobytes() + fine_tbl.tobytes() + coarse_tbl.tobytes()
    tables_padded = tables_raw.ljust((len(tables_raw) + 3) & ~3, b"\x00")
    ctx_addr = hal_code_addr + len(code_padded) + len(tables_padded)
    ctx_bytes = struct.pack(
        "<7I4H",
        HAL_MAGIC,
        lut_addr,
        light_addr,
        srgb2lin_addr,
        l2s_fine_addr,
        l2s_coarse_addr,
        HAL_SCRATCH_BASE,
        1,              # wide_mid_passes (1 pass r=1 on sw<=144)
        2,              # wide_tail_passes (tightened 3 -> 2 passes r=1 for focused crimson halo)
        580,            # gain (tightened 704 -> 580 so bright edges don't bloom wide)
        (155 << 8) | 67,  # bg_atten_k=155 (stronger bright-background contrast suppression) | dir_k=67 (low byte)
    )
    blob = code_padded + tables_padded + ctx_bytes
    return blob, ctx_addr, len(code_bytes), entry_addr


def build_light_leak_blob(
    code_addr: int,
    data_base: int,
    ctx_addr: int,
    srgb2lin_addr: int,
    l2s_fine_addr: int,
    l2s_coarse_addr: int,
) -> tuple[bytes, int, bytes, bytes]:
    """Compile src/light_leak/xpro3_light_leak.c (Build #31/#40: 6-Morphology x 4-Palette Thumb-2 -Os) and pack optical tables + LeakCtx."""
    code_bytes, entry_addr = _compile_thumb2_c(
        ROOT / "src" / "light_leak" / "xpro3_light_leak.c",
        "xpro3_light_leak_ycc422",
        "-Os",
        f"  . = {code_addr:#x};\n  .text : {{ *(.text.entry) *(.text*) *(.rodata*) }}",
    )
    assert isinstance(code_bytes, bytes)

    # Build optical lookup tables (sin_tbl[256] s16 + exp_tbl[256] u16 + 4-palette ramp_tbl[4*3*64] u16)
    sin_tbl = np.array([round(16384.0 * math.sin(2.0 * math.pi * i / 256.0)) for i in range(256)], dtype="<i2")
    exp_tbl = np.array([round(65535.0 * math.exp(-5.5 * i / 255.0)) for i in range(256)], dtype="<u2")

    t = np.linspace(0.0, 1.0, 64, dtype=np.float64)
    toe = np.clip(t / 0.10, 0.0, 1.0) ** 2.0
    ramps = np.zeros((4, 3, 64), dtype="<u2")
    # Palette 0: Ruby-Vermilion-Peach (classic back-door 35mm red-orange -> hot coral-peach filament)
    r0 = np.clip(0.98 * (1.0 - np.exp(-3.4 * (t ** 1.18))) * (0.04 + 0.96 * toe), 0.0, 1.0)
    g0 = np.clip((0.35 * (t ** 2.70) + 0.042 * (t ** 1.45)) * toe, 0.0, 1.0)
    b0 = np.clip(0.13 * (t ** 4.1) * toe, 0.0, 1.0)
    ramps[0] = np.round(np.stack([r0, g0, b0]) * 65535.0).astype("<u2")
    # Palette 1: Showa Warm Amber-Gold (translucent tungsten amber-tangerine flare)
    r1 = np.clip(0.88 * (1.0 - np.exp(-2.9 * (t ** 1.20))) * (0.04 + 0.96 * toe), 0.0, 1.0)
    g1 = np.clip((0.28 * (t ** 2.10) + 0.056 * (t ** 1.32)) * toe, 0.0, 1.0)
    b1 = np.clip(0.080 * (t ** 3.5) * toe, 0.0, 1.0)
    ramps[1] = np.round(np.stack([r1, g1, b1]) * 65535.0).astype("<u2")
    # Palette 2: Expired Magenta-Crimson (vintage cross-process ruby-magenta burn)
    r2 = np.clip(0.92 * (1.0 - np.exp(-3.2 * (t ** 1.18))) * (0.04 + 0.96 * toe), 0.0, 1.0)
    g2 = np.clip(0.11 * (t ** 3.2) * toe, 0.0, 1.0)
    b2 = np.clip((0.22 * (t ** 2.15) + 0.025 * (t ** 1.25)) * toe, 0.0, 1.0)
    ramps[2] = np.round(np.stack([r2, g2, b2]) * 65535.0).astype("<u2")
    # Palette 3: Dusk Rose-Peach (organic soft rose-coral veil for corner bloom & diagonal flares)
    r3 = np.clip(0.86 * (1.0 - np.exp(-2.7 * (t ** 1.22))) * (0.04 + 0.96 * toe), 0.0, 1.0)
    g3 = np.clip((0.21 * (t ** 2.15) + 0.038 * (t ** 1.35)) * toe, 0.0, 1.0)
    b3 = np.clip((0.18 * (t ** 2.45) + 0.024 * (t ** 1.30)) * toe, 0.0, 1.0)
    ramps[3] = np.round(np.stack([r3, g3, b3]) * 65535.0).astype("<u2")
    ramps[:, :, 0] = 0

    sin_addr = data_base
    exp_addr = sin_addr + 512
    ramp_addr = exp_addr + 512
    data_blob = sin_tbl.tobytes() + exp_tbl.tobytes() + ramps.tobytes()
    assert data_base + len(data_blob) <= ctx_addr, f"LEAK_DATA overflow: {data_base + len(data_blob):#x} > {ctx_addr:#x}"

    ctx_bytes = struct.pack(
        "<8I",
        LEAK_MAGIC,
        srgb2lin_addr,
        l2s_fine_addr,
        l2s_coarse_addr,
        sin_addr,
        exp_addr,
        ramp_addr,
        0,
    )
    return code_bytes, entry_addr, data_blob, ctx_bytes


def build_date_stamp_blob(
    code_addr: int,
    data_base: int,
    looks: list[LookSpec],
) -> tuple[bytes, int, bytes]:
    """Compile src/date_stamp/xpro3_date_stamp.c (Build #40: Quartz 7-seg + 5x7 dot-matrix Thumb-2 -Oz) and pack StampCtx + tables."""
    code_bytes, entry_addr = _compile_thumb2_c(
        ROOT / "src" / "date_stamp" / "xpro3_date_stamp.c",
        "xpro3_date_stamp_ycc422",
        "-Oz",
        f"  . = {code_addr:#x};\n  .text : {{ *(.text.entry) *(.text*) *(.rodata*) }}",
        gc_sections=True,
    )
    assert isinstance(code_bytes, bytes)

    # Compact 44-glyph 5x7 dot-matrix bitmap table (5 cols x 7 rows, LSB=row0)
    font5x7 = [
        (0x00, 0x00, 0x00, 0x00, 0x00),  # 0 ' '
        (0x00, 0x07, 0x00, 0x00, 0x00),  # 1 '\'' (col 1 + adv 92 -> clean tight '26 kerning, zero overlap)
        (0x08, 0x08, 0x3E, 0x08, 0x08),  # 2 '+'
        (0x08, 0x08, 0x08, 0x08, 0x08),  # 3 '-'
        (0x00, 0x60, 0x00, 0x00, 0x00),  # 4 '.' (compact optically centered dot)
        (0x20, 0x10, 0x08, 0x04, 0x02),  # 5 '/'
        (0x3E, 0x51, 0x49, 0x45, 0x3E),  # 6 '0'
        (0x00, 0x42, 0x7F, 0x40, 0x00),  # 7 '1'
        (0x62, 0x51, 0x49, 0x49, 0x46),  # 8 '2'
        (0x22, 0x41, 0x49, 0x49, 0x36),  # 9 '3'
        (0x18, 0x14, 0x12, 0x7F, 0x10),  # 10 '4'
        (0x27, 0x45, 0x45, 0x45, 0x39),  # 11 '5'
        (0x3C, 0x4A, 0x49, 0x49, 0x30),  # 12 '6'
        (0x01, 0x71, 0x09, 0x05, 0x03),  # 13 '7'
        (0x36, 0x49, 0x49, 0x49, 0x36),  # 14 '8'
        (0x06, 0x49, 0x49, 0x29, 0x1E),  # 15 '9'
        (0x00, 0x00, 0x36, 0x00, 0x00),  # 16 ':'
        (0x7E, 0x11, 0x11, 0x11, 0x7E),  # 17 'A'
        (0x7F, 0x49, 0x49, 0x49, 0x36),  # 18 'B'
        (0x3E, 0x41, 0x41, 0x41, 0x22),  # 19 'C'
        (0x7F, 0x41, 0x41, 0x22, 0x1C),  # 20 'D'
        (0x7F, 0x49, 0x49, 0x49, 0x41),  # 21 'E'
        (0x7F, 0x09, 0x09, 0x09, 0x01),  # 22 'F'
        (0x3E, 0x41, 0x49, 0x49, 0x7A),  # 23 'G'
        (0x7F, 0x08, 0x08, 0x08, 0x7F),  # 24 'H'
        (0x00, 0x41, 0x7F, 0x41, 0x00),  # 25 'I'
        (0x20, 0x40, 0x41, 0x3F, 0x01),  # 26 'J'
        (0x7F, 0x08, 0x14, 0x22, 0x41),  # 27 'K'
        (0x7F, 0x40, 0x40, 0x40, 0x40),  # 28 'L'
        (0x7F, 0x02, 0x0C, 0x02, 0x7F),  # 29 'M'
        (0x7F, 0x04, 0x08, 0x10, 0x7F),  # 30 'N'
        (0x3E, 0x41, 0x41, 0x41, 0x3E),  # 31 'O'
        (0x7F, 0x09, 0x09, 0x09, 0x06),  # 32 'P'
        (0x3E, 0x41, 0x51, 0x21, 0x5E),  # 33 'Q'
        (0x7F, 0x09, 0x19, 0x29, 0x46),  # 34 'R'
        (0x46, 0x49, 0x49, 0x49, 0x31),  # 35 'S'
        (0x01, 0x01, 0x7F, 0x01, 0x01),  # 36 'T'
        (0x3F, 0x40, 0x40, 0x40, 0x3F),  # 37 'U'
        (0x1F, 0x20, 0x40, 0x20, 0x1F),  # 38 'V'
        (0x3F, 0x40, 0x38, 0x40, 0x3F),  # 39 'W'
        (0x63, 0x14, 0x08, 0x14, 0x63),  # 40 'X'
        (0x07, 0x08, 0x70, 0x08, 0x07),  # 41 'Y'
        (0x61, 0x51, 0x49, 0x45, 0x43),  # 42 'Z'
        (0x00, 0x00, 0x18, 0x00, 0x00),  # 43 '·'
    ]
    seg7_masks = bytes([0x3F, 0x06, 0x5B, 0x4F, 0x66, 0x6D, 0x7D, 0x07, 0x7F, 0x6F])
    # Build #36: Refined tall/slender Japanese quartz 7-segment proportions (crisp corner joints)
    seg7_coords = bytes([
        34, 22, 94, 22,
        108, 36, 108, 114,
        108, 142, 108, 220,
        34, 234, 94, 234,
        20, 142, 20, 220,
        20, 36, 20, 114,
        34, 128, 94, 128,
    ])
    palettes = bytes([
        255, 108, 28,  236, 20, 8,    # 0: Quartz Slant Red-Orange LED
        255, 184, 48,  242, 92, 14,   # 1: Micro Dot Warm Tungsten Amber
        255, 148, 40,  232, 48, 10,   # 2: Slim Quartz Persimmon-Orange
        255, 124, 30,  238, 28, 8,    # 3: Date + Time Night Flash Orange
        255, 134, 34,  232, 36, 8,    # 4: Dual-line Unified Warm Vermilion-Orange
        255, 208, 52,  0, 0, 0,       # 5: Retro CCD Crisp Gold (zero bloom, dark drop-shadow)
        255, 78, 30,   215, 16, 8,    # 6: Darkroom Deep Vermilion Red
    ])
    # ModeSpec[7] (fmt, style, h_k, pal_idx, r_core, r_edge, r_bloom, bloom_k) for modes 1..7
    mode_specs = bytes([
        0, 0x03, 35, 0, 12, 20, 68, 168,  # 1: QUARTZ SLANT ('YY MM DD, 4.5 deg slender 7-seg, red-orange)
        0, 0x00, 32, 1, 13, 18, 50, 145,  # 2: MICRO DOT    ('YY MM DD, 0 deg fine 5x7 micro-dot, tungsten amber)
        0, 0x01, 34, 2, 10, 17, 54, 132,  # 3: SLIM QUARTZ  ('YY MM DD, 0 deg upright ultra-slim 7-seg, persimmon)
        1, 0x03, 30, 3, 11, 19, 62, 172,  # 4: DATE + TIME  ('YY MM DD HH:MM, 4.5 deg 7-seg, night orange)
        0, 0x11, 35, 4, 10, 17, 52, 136,  # 5: DATE + FILM (BIG 0° slim 7-seg top + SMALL 0° dot bottom, unified pal=4)
        2, 0x08, 31, 5, 17, 22, 28, 0,    # 6: RETRO CCD   (YYYY/MM/DD, connected 5x7 gold + dark drop-shadow)
        3, 0x10, 32, 6, 14, 19, 44, 124,  # 7: DARKROOM    (BIG YYYY.MM.DD top + SMALL film bottom, unified 5x7 deep red)
    ])
    custom_names = [b""] + [lk.name.upper().encode("ascii", errors="ignore")[:11] for lk in looks[:7]]
    while len(custom_names) < 8:
        custom_names.append(b"")
    # Build #40: Exact 20-entry col2 table strictly aligned with 0x0209AD70 & cap_ptr[0x5C4] (0..19)
    stock_names = [
        b"PROVIA",       # 0x00 (0)
        b"ASTIA",        # 0x01 (1)
        b"PROVIA",       # 0x02 (2, unused -> PROVIA)
        b"VELVIA",       # 0x03 (3)
        b"MONOCHROME",   # 0x04 (4, B&W legacy)
        b"SEPIA",        # 0x05 (5)
        b"PROVIA",       # 0x06 (6, unused -> PROVIA)
        b"MONOCHROME",   # 0x07 (7)
        b"MONO+YE",      # 0x08 (8)
        b"MONO+R",       # 0x09 (9)
        b"MONO+G",       # 0x0A (10)
        b"PRO NEG.S",    # 0x0B (11, host slot when active_slot==0)
        b"PRO NEG.H",    # 0x0C (12)
        b"CL.CHROME",    # 0x0D (13)
        b"ACROS",        # 0x0E (14)
        b"ACROS+YE",     # 0x0F (15)
        b"ACROS+R",      # 0x10 (16)
        b"ACROS+G",      # 0x11 (17)
        b"ETERNA",       # 0x12 (18)
        b"CL.NEG",       # 0x13 (19)
    ]

    font_off = 0x20
    tbl_off = font_off + len(font5x7) * 5
    t_bytes = seg7_masks + seg7_coords + palettes
    modes_off = (tbl_off + len(t_bytes) + 3) & ~3
    cn_off = modes_off + len(mode_specs)
    sn_off = cn_off + 8 * 12
    ut_off = sn_off + 20 * 12
    data_blob = bytearray(ut_off + 32)
    struct.pack_into(
        "<8I",
        data_blob,
        0,
        STAMP_MAGIC,
        data_base + font_off,
        data_base + tbl_off,
        data_base + cn_off,
        data_base + sn_off,
        data_base + ut_off,
        data_base + modes_off,
        0,
    )
    for i, cols in enumerate(font5x7):
        data_blob[font_off + i * 5 : font_off + i * 5 + 5] = bytes(cols)
    data_blob[tbl_off : tbl_off + len(t_bytes)] = t_bytes
    data_blob[modes_off : modes_off + len(mode_specs)] = mode_specs
    for i, nm in enumerate(custom_names):
        data_blob[cn_off + i * 12 : cn_off + i * 12 + len(nm)] = nm[:11]
    for i, nm in enumerate(stock_names):
        data_blob[sn_off + i * 12 : sn_off + i * 12 + len(nm)] = nm[:11]
    assert data_base + len(data_blob) <= STATE_BASE, f"STAMP_DATA overflow: {data_base + len(data_blob):#x} > {STATE_BASE:#x}"
    return code_bytes, entry_addr, bytes(data_blob)


def build_beauty_slim_blob(
    main_addr: int,
    skin_addr: int,
) -> tuple[bytes, bytes, int, bytes]:
    """Compile src/beauty_slim/xpro3_beauty_slim.c (Build #40: Thumb-2 -Oz split across OVERLAY_CAVE2 + OVERLAY_CAVE) & pack BeautyCtx."""
    secs, entry_addr = _compile_thumb2_c(
        ROOT / "src" / "beauty_slim" / "xpro3_beauty_slim.c",
        "xpro3_beauty_slim_ycc422",
        "-Oz",
        f"  .text.main {main_addr:#x} : {{ *(.text.entry) *(.text) *(.rodata*) }}\n"
        f"  .text.skin {skin_addr:#x} : {{ *(.text.skin) }}",
        extract_sections={".text.main": main_addr, ".text.skin": skin_addr},
    )
    assert isinstance(secs, dict)
    main_bytes, skin_bytes = secs[".text.main"], secs[".text.skin"]

    # BeautyCtx (28 B): magic, scratch_addr, scratch_bytes, BeautyParam[4] (sm_k, lift_k, cb_add, flags)
    ctx_bytes = struct.pack(
        "<3I16B",
        BEAUTY_MAGIC,
        HAL_SCRATCH_BASE,
        0x13000,
        118, 10, 3, 0,  # Mode 1: SKIN SOFT (natural edge-preserving smoothing + translucent lift)
        168, 16, 4, 1,  # Mode 2: SKIN GLOW (stronger smoothing + 1/8 black-mist dreamy highlight glow)
        132, 11, 3, 0,  # Mode 3: FACE SLIM (natural beauty + hardware Face-Box local jaw liquify)
        136, 12, 3, 0,  # Mode 4: CCD SLIM  (classic CCD orientation-aware slimming + skin beauty)
    )
    return main_bytes, skin_bytes, entry_addr, ctx_bytes


class ArmAssembler:
    """Thin wrapper over Keystone ARM assembler + branch helper."""

    def __init__(self) -> None:
        self.ks = Ks(KS_ARCH_ARM, KS_MODE_ARM)
        self.cs = Cs(CS_ARCH_ARM, CS_MODE_ARM)

    def asm(self, code: str, base_addr: int) -> bytes:
        enc, _ = self.ks.asm(code, base_addr)
        if not enc:
            raise RuntimeError(f"Keystone failed at {base_addr:#x}")
        return bytes(enc)

    def encode_b(self, src_addr: int, dst_addr: int) -> bytes:
        delta = dst_addr - (src_addr + 8)
        if delta % 4 != 0 or not (-0x02000000 <= delta <= 0x01FFFFFC):
            raise ValueError(f"ARM branch out of range: {src_addr:#x} -> {dst_addr:#x}")
        imm24 = (delta >> 2) & 0xFFFFFF
        return struct.pack("<I", 0xEA000000 | imm24)


def patch_u32(buf: bytearray, addr: int, expected: int, new_bytes: bytes, label: str) -> None:
    actual = struct.unpack_from("<I", buf, addr)[0]
    if actual != expected:
        raise ValueError(f"{label} @ {addr:#x}: expected {expected:#010x}, found {actual:#010x}")
    buf[addr : addr + 4] = new_bytes


def verify_zero_ram_overlap(stock_ffboot: bytes, cfw_ram_regions: list[tuple[str, int, int]]) -> None:
    """Build-time automatic zero-overlap assertion against ALL stock X-Pro3 v2.00 RAM reservations.

    Parses directly from stock ffboot.bin:
    1. Section Table @ 0x00D20040 (36B entries, terminates on id==0xFF; strictly checks load_addr!=0 and load_sz>0)
    2. Overlay Sub-table @ 0x00D201F8 (24B entries, terminates on id==0xFF)
    3. Seg0 NAND Main Table @ 0x015BFA6C..0x015BFC70 (43 x 12B, size = blocks * 0x20000 -> catches FONT_BIG5.FDL!)
    4. Seg0 NAND Sub-table @ 0x015BFD18..0x015BFD48 (3 x 16B, size = blocks * 0x20000)
    5. 4 hardcoded hardware/OS reserved ranges: [0, 0x40000), [0x9C000, 0x120000), [0xBA0000, 0xCA0000), [0x3F74000, 0x4000000).
    """
    reserved: list[tuple[str, int, int]] = [
        ("HARDCODED_BOOT_VECTORS", 0x00000000, 0x00040000),
        ("HARDCODED_KERNEL_LOW", 0x0009C000, 0x00120000),
        ("HARDCODED_HEAP_RESERVE", 0x00BA0000, 0x00CA0000),
        ("HARDCODED_TOP_STACK", 0x03F74000, 0x04000000),
    ]
    # 1. Section Table @ 0x00D20040 (36 B = 9 x u32 per entry)
    for idx in range(32):
        off = 0x00D20040 + idx * 36
        sec_id, load_addr, load_sz, bss_addr, bss_sz = struct.unpack_from("<5I", stock_ffboot, off)
        if sec_id == 0xFF:
            break
        if load_addr != 0 and load_sz > 0:
            reserved.append((f"SECTION_{sec_id}_LOAD", load_addr, load_addr + load_sz))
        if bss_addr != 0 and bss_sz > 0:
            reserved.append((f"SECTION_{sec_id}_BSS", bss_addr, bss_addr + bss_sz))
    # 2. Overlay Sub-table @ 0x00D201F8 (24 B = 6 x u32 per entry)
    for idx in range(32):
        off = 0x00D201F8 + idx * 24
        ovl_id, ovl_addr, ovl_sz = struct.unpack_from("<3I", stock_ffboot, off)
        if ovl_id == 0xFF:
            break
        if ovl_addr != 0 and ovl_sz > 0:
            reserved.append((f"OVERLAY_{ovl_id}", ovl_addr, ovl_addr + ovl_sz))
    # 3. Seg0 NAND Main Table @ 0x015BFA6C..0x015BFC70 (43 x 12 B: flash_off, blocks, ram_addr)
    for idx in range(43):
        off = 0x015BFA6C + idx * 12
        _, blocks, ram_addr = struct.unpack_from("<3I", stock_ffboot, off)
        sz = blocks * 0x20000
        if ram_addr != 0 and sz > 0:
            reserved.append((f"NAND_MAIN_{idx}", ram_addr, ram_addr + sz))
    # 4. Seg0 NAND Sub-table @ 0x015BFD18..0x015BFD48 (3 x 16 B: flash_off, blocks, ram_addr, pad)
    for idx in range(3):
        off = 0x015BFD18 + idx * 16
        _, blocks, ram_addr, _ = struct.unpack_from("<4I", stock_ffboot, off)
        sz = blocks * 0x20000
        if ram_addr != 0 and sz > 0:
            reserved.append((f"NAND_SUB_{idx}", ram_addr, ram_addr + sz))

    # Check guarded CFW pool span + every individual CFW RAM region against all stock reservations
    pool_checked = [("CFW_RAM_POOL_GUARDED", CFW_RAM_POOL_START - CFW_RAM_GUARD_BYTES, CFW_RAM_POOL_END + CFW_RAM_GUARD_BYTES)]
    for c_name, c_lo, c_hi in pool_checked + cfw_ram_regions:
        if not (c_lo < c_hi):
            raise ValueError(f"Invalid CFW RAM region {c_name}: [{c_lo:#x}, {c_hi:#x})")
        if c_name != "CFW_RAM_POOL_GUARDED" and (c_lo < CFW_RAM_POOL_START or c_hi > CFW_RAM_POOL_END):
            raise ValueError(
                f"CFW RAM region {c_name} [{c_lo:#x}, {c_hi:#x}) escapes safe pool [{CFW_RAM_POOL_START:#x}, {CFW_RAM_POOL_END:#x})!"
            )
        for r_name, r_lo, r_hi in reserved:
            if c_lo < r_hi and r_lo < c_hi:
                raise ValueError(
                    f"RAM OVERLAP DETECTED: {c_name} [{c_lo:#x}, {c_hi:#x}) collides with stock {r_name} [{r_lo:#x}, {r_hi:#x})!"
                )
    # Also verify pairwise zero overlap among declared CFW RAM regions
    ordered = sorted(cfw_ram_regions, key=lambda item: item[1])
    for (n1, lo1, hi1), (n2, lo2, hi2) in zip(ordered, ordered[1:]):
        if hi1 > lo2:
            raise ValueError(f"Internal CFW RAM overlap: {n1} [{lo1:#x}, {hi1:#x}) vs {n2} [{lo2:#x}, {hi2:#x})!")


def build_cfw_image(
    stock_ffboot: bytes,
    looks: list[LookSpec],
    default_active_slot: int = 0,
    enable_sd_log: bool = False,
    default_recipe_mode: int = 0,
) -> tuple[bytes, dict[str, Any]]:
    """Patch a verified stock X-Pro3 v2.00 ffboot.bin into RAM-only CFW image."""
    if len(stock_ffboot) != STOCK_FFBOOT_SIZE or hashlib.sha256(stock_ffboot).hexdigest() != STOCK_FFBOOT_SHA256:
        raise ValueError("Input ffboot.bin does not match X-Pro3 v2.00 SHA-256/size pin.")
    if not (1 <= len(looks) <= MAX_SLOTS):
        raise ValueError(f"Expected 1..{MAX_SLOTS} looks, got {len(looks)}")
    if not (0 <= default_active_slot <= len(looks)):
        raise ValueError(f"Invalid default_active_slot {default_active_slot}")

    buf = bytearray(stock_ffboot)

    cfw_ram_regions = [
        ("HAL_SCRATCH", HAL_SCRATCH_BASE, HAL_SCRATCH_BASE + 0x13000),
        ("DIAL_ICON_STORE", DIAL_ICON_STORE_BASE, DIAL_ICON_STORE_BASE + DIAL_ICON_MAX_BYTES),
        ("ASPECT_TABLES_AND_MENUS", MEM_ALLOC_EXT_BASE, LEAK_TEXT_ZH_BASE),
        ("RW_UI_TEXT_AND_BEAUTY", LEAK_TEXT_ZH_BASE, HAL_CTX_STRONG_BASE + 0x40),
        ("PANO6524_ERF_AF_TABLES", PANO6524_VIEWPORT_TABLE_BASE, RECIPE_STORE_BASE),
        ("RECIPE_LEAK_STAMP_AREA", RECIPE_STORE_BASE, STATE_BASE),
        ("STATE_TO_LUT_STORE", STATE_BASE, LUT_STORE_BASE + LUT_SIZE_BYTES),
        ("MENU_EXT_REGION", MENU_000F_EXT_BASE, MENU_007E_EXT_BASE + 0x600),
        ("GRAIN_REGION", MENU_GRAIN_BASE, GRAIN_COARSE_TILE_BASE + 0x900),
    ]
    verify_zero_ram_overlap(stock_ffboot, cfw_ram_regions)

    # Verify all target caves and entire CFW RAM pool are all-zero in stock firmware.
    for name, lo, hi in (
        ("Seg0_R-X_cave", SEG0_CAVE_START, SEG0_CAVE_END),
        ("Seg1_R-X_cave", SEG1_CAVE_START, SEG1_CAVE_END),
        ("Seg1_R-X_cave2", SEG1_CAVE2_START, SEG1_CAVE2_END),
        ("Overlay_RWX_cave", OVERLAY_CAVE_START, OVERLAY_CAVE_END),
        ("Overlay_RWX_cave2", OVERLAY_CAVE2_START, OVERLAY_CAVE2_END),
        ("Overlay_RWX_cave3", OVERLAY_CAVE3_START, OVERLAY_CAVE3_END),
        ("CFW_RAM_POOL", CFW_RAM_POOL_START, CFW_RAM_POOL_END),
    ):
        if any(buf[lo:hi]):
            raise ValueError(f"{name} ({lo:#x}..{hi:#x}) is NOT empty in stock ffboot!")

    # 1. Store all 7 lossless 12-bit packed LUTs inside verified CFW RAM pool (0x00D8A000..0x00E20000)
    #    and pre-populate the single 32 KiB active LUT buffer + immutable R-X hashes.
    slot_hashes: list[int] = []
    slot_fast_hashes: list[int] = []
    for idx, look in enumerate(looks):
        if len(look.lut_native_bytes) != LUT_SIZE_BYTES:
            raise ValueError(f"{look.slug}: LUT must be {LUT_SIZE_BYTES} bytes")
        packed_lut = pack_lut_12bit(look.lut_native_bytes)
        p_off = LUT_PACKED_BASE + idx * LUT_PACKED_SLOT_BYTES
        buf[p_off : p_off + LUT_PACKED_SLOT_BYTES] = packed_lut
        slot_hashes.append(lut_integrity_hash(look.lut_native_bytes))
        slot_fast_hashes.append(lut_fast_integrity_hash(look.lut_native_bytes))

    boot_lut_slot = default_active_slot if default_active_slot >= 1 else 1
    buf[LUT_STORE_BASE : LUT_STORE_BASE + LUT_SIZE_BYTES] = looks[boot_lut_slot - 1].lut_native_bytes
    lut_sum = int(np.frombuffer(buf[LUT_PACKED_BASE : LUT_PACKED_BASE + len(looks) * LUT_PACKED_SLOT_BYTES], "<u4").sum(dtype=np.uint64) & 0xFFFFFFFF)

    # 1b. Patch Still Film Simulation & I.Q. menu descriptors IN PLACE (stock_desc->arr/x18 -> 0x00DE4000..0x00DE5800):
    # - 0x000F (0x013A7D40, sub_prop=0x03D4): Fn / Quick Film Simulation list (11 stock + N custom)
    # - 0x012F (0x013CD540, sub_prop=0x03D4): Main MENU -> I.Q. -> Film Simulation submenu (11 stock + N custom)
    # - 0x0050 (0x013CE6A0): I.Q. Menu (26 rows: stock 22 + Leak Mode/Style + Date Stamp + Portrait Beauty)
    # - 0x007E (0x013BCEE0, sub_prop=0x03D4): Q-Menu Film Simulation grid (17 stock + N custom)
    # (Build #40 P1-5: BKT 0x0092/0x03DC & Movie 0x03D7 remain pure stock to prevent active_slot cross-talk!)
    def clone_and_extend_film_menu(stock_desc: int, dst_base: int, template_row: int, x18_mode: str) -> int:
        desc_hdr = bytearray(stock_ffboot[stock_desc : stock_desc + 0x28])
        st_arr, st_x18 = struct.unpack_from("<II", desc_hdr, 0x14)
        st_cnt = 0
        while struct.unpack_from("<I", stock_ffboot, st_arr + st_cnt * 8)[0] != 0x7FFFFFFE:
            st_cnt += 1
            if st_cnt >= 48:
                raise ValueError(f"Unbounded menu arr at {stock_desc:#x}")
        dst_arr = dst_base + 0x40
        tot_rows = st_cnt + len(looks) + 1
        dst_x18 = (dst_arr + tot_rows * 8 + 0x0F) & ~0x0F
        buf[dst_base : dst_base + 0x28] = desc_hdr
        struct.pack_into("<II", buf, dst_base + 0x14, dst_arr, dst_x18)
        # Build #34: Patch stock descriptor's arr/x18 pointers IN PLACE so EVERY parent/child/ro_menu_tbl/rw_menu_tbl
        # reference keeps 100% stock pointer identity (zero split-brain across tab switches or 0x00F21F08/0x01CF9024).
        struct.pack_into("<II", buf, stock_desc + 0x14, dst_arr, dst_x18)
        buf[dst_arr : dst_arr + st_cnt * 8] = stock_ffboot[st_arr : st_arr + st_cnt * 8]
        buf[dst_x18 : dst_x18 + st_cnt * 0x30] = stock_ffboot[st_x18 : st_x18 + st_cnt * 0x30]
        tmpl_x18 = bytes(stock_ffboot[st_x18 + template_row * 0x30 : st_x18 + (template_row + 1) * 0x30])
        for idx in range(len(looks)):
            row = st_cnt + idx
            struct.pack_into("<II", buf, dst_arr + row * 8, 0x81 + idx, 0)
            x18_off = dst_x18 + row * 0x30
            buf[x18_off : x18_off + 0x30] = tmpl_x18
            if x18_mode == "canister_text":
                struct.pack_into("<II", buf, x18_off + 4, 0xFC000001 + idx, 0xFA000001 + idx * 2)
            elif x18_mode == "text_only":
                struct.pack_into("<II", buf, x18_off + 8, 0xFA000001 + idx * 2, 0xFA000002 + idx * 2)
            elif x18_mode == "qgrid_icon":
                pass  # Preserve stock PRO Neg. Std Q-menu tile icon template
            # Keep custom 3-line description in x18[3] when menu carries descriptions (x18[3] != 0)
            if struct.unpack_from("<I", tmpl_x18, 0x0C)[0] != 0:
                struct.pack_into("<I", buf, x18_off + 0x0C, 0xFA000002 + idx * 2)
            # Assign distinct 36x36 dual-state OpenVG canister dial icons whenever template carries stock 0xFF00077A/37E
            if struct.unpack_from("<I", tmpl_x18, 0x10)[0] == 0xFF00077A:
                struct.pack_into("<I", buf, x18_off + 0x10, 0xFC000101 + idx)
                struct.pack_into("<I", buf, x18_off + 0x18, 0xFC000201 + idx)
        end_row = st_cnt + len(looks)
        struct.pack_into("<II", buf, dst_arr + end_row * 8, 0x7FFFFFFE, 0)
        buf[dst_x18 + end_row * 0x30 : dst_x18 + (end_row + 1) * 0x30] = b"\xff" * 0x30
        return dst_x18 + (end_row + 1) * 0x30

    def clone_parent_menu_patch(
        stock_desc: int,
        dst_base: int,
        match_child: int,
        new_child: int,
        insert_after_row: int | None = None,
        extra_rows: list[tuple[int, int, int]] | None = None,
    ) -> int:
        desc_hdr = bytearray(stock_ffboot[stock_desc : stock_desc + 0x28])
        st_arr, st_x18 = struct.unpack_from("<II", desc_hdr, 0x14)
        st_cnt = 0
        while struct.unpack_from("<I", stock_ffboot, st_arr + st_cnt * 8)[0] != 0x7FFFFFFE:
            st_cnt += 1
        ins_list = extra_rows or []
        new_cnt = st_cnt + len(ins_list)
        dst_arr = dst_base + 0x40
        tot_rows = new_cnt + 1
        dst_x18 = (dst_arr + tot_rows * 8 + 0x0F) & ~0x0F
        buf[dst_base : dst_base + 0x28] = desc_hdr
        struct.pack_into("<II", buf, dst_base + 0x14, dst_arr, dst_x18)
        struct.pack_into("<II", buf, stock_desc + 0x14, dst_arr, dst_x18)

        out_row = 0
        patched = (match_child == 0)
        for row in range(st_cnt):
            val, child = struct.unpack_from("<II", stock_ffboot, st_arr + row * 8)
            if match_child and child == match_child:
                child = new_child
                patched = True
            struct.pack_into("<II", buf, dst_arr + out_row * 8, val, child)
            buf[dst_x18 + out_row * 0x30 : dst_x18 + (out_row + 1) * 0x30] = stock_ffboot[
                st_x18 + row * 0x30 : st_x18 + (row + 1) * 0x30
            ]
            out_row += 1
            if insert_after_row is not None and row == insert_after_row:
                tmpl_x18 = bytearray(stock_ffboot[st_x18 + row * 0x30 : st_x18 + (row + 1) * 0x30])
                for ex_val, ex_child, ex_text_id in ins_list:
                    struct.pack_into("<II", buf, dst_arr + out_row * 8, ex_val, ex_child)
                    row_x18 = bytearray(tmpl_x18)
                    struct.pack_into("<I", row_x18, 4, ex_text_id)
                    buf[dst_x18 + out_row * 0x30 : dst_x18 + (out_row + 1) * 0x30] = row_x18
                    out_row += 1
        struct.pack_into("<II", buf, dst_arr + out_row * 8, 0x7FFFFFFE, 0)
        buf[dst_x18 + out_row * 0x30 : dst_x18 + (out_row + 1) * 0x30] = b"\xff" * 0x30
        assert patched, f"Expected child {match_child:#x} inside {stock_desc:#x}"
        return dst_x18 + (out_row + 1) * 0x30

    def build_generic_iq_submenu(
        dst_base: int,
        menu_id: int,
        subprop: int,
        parent_desc: int,
        rows: list[tuple[int, int] | tuple[int, int, int]],
    ) -> int:
        """Clone pure generic Long Exp NR (0x0140D018, w0=0x50, flg=8) submenu with zero Overlay hacks."""
        dst_arr = dst_base + 0x40
        tot_rows = len(rows) + 1
        dst_x18 = (dst_arr + tot_rows * 8 + 0x0F) & ~0x0F
        struct.pack_into(
            "<8I",
            buf,
            dst_base,
            0x00000050,  # w0: parent menu ID = 0x0050 (I.Q.)
            subprop,     # sub_prop (0x07BF / 0x07D0 / 0x04DB / 0x0611, <= 0x07D0 hard limit in 0x00F219F8)
            8,           # flg = 8 (generic popup list, 0 hardcoded Overlay checks)
            0,           # w3 = 0
            parent_desc, # parent = 0x013CE6A0 (stock I.Q. descriptor)
            dst_arr,
            dst_x18,
            menu_id,     # id (0x0413..0x0416, unused > max stock 0x0412)
        )
        for idx, row_spec in enumerate(rows):
            if len(row_spec) == 3:
                val, status_tid, popup_tid = row_spec
            else:
                val, status_tid = row_spec
                popup_tid = status_tid
            struct.pack_into("<II", buf, dst_arr + idx * 8, val, 0)
            xoff = dst_x18 + idx * 0x30
            buf[xoff : xoff + 0x30] = b"\x00" * 0x30
            # x18[1] (+4) = short status text on I.Q. parent menu right column;
            # x18[2] (+8) = wide (498px) submenu popup row label (can carry inline explanation!)
            struct.pack_into("<II", buf, xoff + 4, status_tid, popup_tid)
        end_i = len(rows)
        struct.pack_into("<II", buf, dst_arr + end_i * 8, 0x7FFFFFFE, 0)
        buf[dst_x18 + end_i * 0x30 : dst_x18 + (end_i + 1) * 0x30] = b"\xff" * 0x30
        return dst_x18 + (end_i + 1) * 0x30

    # Build #37: Populate standalone I.Q. Light Leak (0x0413/0x07BF, 0x0414/0x07D0), Date Stamp (0x0415/0x04DB),
    # & Portrait Beauty/Slim (0x0416/0x0611) submenus + unified bilingual UTF-16LE text tables (0xFA000201..0xFA000233).
    leak_labels_zh = (
        "漏光效果", "漏光风格",
        "关", "弱 35%", "弱 70%", "强 35%", "强 100%",
        "随机盲盒", "片门焦散", "边角掠光", "烧片齿孔",
        "日期印字",
        "关", "斜体石英", "微光点阵", "纤细石英", "日期时间", "双行胶卷", "复古 CCD", "暗房印记",
        "人像美颜",
        "关", "自然柔肤", "水光柔焦", "美颜瘦脸", "复古瘦身",
        "光晕效果",
        "自动", "关", "弱", "强",
    )
    leak_labels_en = (
        "LIGHT LEAK", "LEAK STYLE",
        "OFF", "WEAK 35%", "WEAK 70%", "STRONG 35%", "STRONG 100%",
        "RANDOM MIX", "HINGE SLIT", "SOFT FLARE", "BURN SPROCK",
        "DATE STAMP",
        "OFF", "QUARTZ SLANT", "MICRO DOT", "SLIM QUARTZ", "DATE + TIME", "DATE + FILM", "RETRO CCD", "DARKROOM",
        "PORTRAIT",
        "OFF", "SKIN SOFT", "SKIN GLOW", "FACE SLIM", "CCD SLIM",
        "HALATION",
        "AUTO", "OFF", "WEAK", "STRONG",
    )
    assert len(leak_labels_zh) == len(leak_labels_en) <= 32
    for ti, (zh_s, en_s) in enumerate(zip(leak_labels_zh, leak_labels_en)):
        zh_s.encode("gb2312")  # Enforce strict GB2312-80 compatibility with X-Pro3 FONT_GB.FDL
        za = LEAK_TEXT_ZH_BASE + ti * 32
        ea = LEAK_TEXT_EN_BASE + ti * 32
        buf[za : za + 32] = (zh_s.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]
        buf[ea : ea + 32] = (en_s.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]

    # Build #38/#39: Wide 64B explained popup labels (IDs 0xFA000241..0xFA00024F -> r2=32..39)
    # Keeps parent I.Q. status compact (x18[1]) while clearly explaining each mode in the popup list (x18[2]).
    beauty_desc_zh = (
        "自然柔肤  保边磨皮去黄",
        "水光柔焦  柔肤+1/8黑柔",
        "美颜瘦脸  需开人脸/不弯背景",
        "复古瘦身  横瘦脸/竖瘦身拉腿",
        "轻漏光  35%概率随机触发",
        "轻漏光  70%概率高频触发",
        "浓漏光  35%概率随机触发",
        "浓漏光  100%每张必出",
        "自动  仅Slot1/2预设开启",
        "关  全部胶片强制关闭",
        "弱  全胶片细腻红光晕",
        "强  全胶片电影强红晕",
    )
    beauty_desc_en = (
        "SKIN SOFT - Smooth+Bright",
        "SKIN GLOW - Soft+1/8 Mist",
        "FACE SLIM (FaceDetect ON)",
        "CCD SLIM - H:Face V:Body",
        "SUBTLE - 35% Random Chance",
        "SUBTLE - 70% High Chance",
        "STRONG - 35% Random Chance",
        "STRONG - 100% Every Shot",
        "AUTO - Slot 1/2 Only",
        "OFF - Force Off All",
        "WEAK - Subtle Red All",
        "STRONG - Bold Red All",
    )
    assert len(beauty_desc_zh) == len(beauty_desc_en) == 12
    for di, (zh_d, en_d) in enumerate(zip(beauty_desc_zh, beauty_desc_en)):
        zh_d.encode("gb2312")  # Enforce strict GB2312-80 compatibility with FONT_GB.FDL
        zda = BEAUTY_DESC_ZH_BASE + di * 64
        eda = BEAUTY_DESC_EN_BASE + di * 64
        buf[zda : zda + 64] = (zh_d.encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
        buf[eda : eda + 64] = (en_d.encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]

    assert build_generic_iq_submenu(
        MENU_LEAK_MODE_BASE,
        0x0413,
        0x07BF,
        0x013CE6A0,  # Build #34: exact stock I.Q. Menu (0x0050) descriptor (zero parent/child split-brain!)
        [
            (0, 0xFA000205),               # 关 / OFF
            (1, 0xFA000207, 0xFA000249),   # Parent: 弱 35% | Popup: 轻漏光  35%概率随机触发
            (2, 0xFA000209, 0xFA00024B),   # Parent: 弱 70% | Popup: 轻漏光  70%概率高频触发
            (3, 0xFA00020B, 0xFA00024D),   # Parent: 强 35% | Popup: 浓漏光  35%概率随机触发
            (4, 0xFA00020D, 0xFA00024F),   # Parent: 强 100% | Popup: 浓漏光  100%每张必出
        ],
    ) <= MENU_LEAK_STYLE_BASE
    assert build_generic_iq_submenu(
        MENU_LEAK_STYLE_BASE,
        0x0414,
        0x07D0,
        0x013CE6A0,  # Build #34: exact stock I.Q. Menu (0x0050) descriptor
        [
            (0, 0xFA00020F),  # 随机盲盒 / RANDOM MIX (default!)
            (1, 0xFA000211),  # 片门焦散 / HINGE SLIT
            (2, 0xFA000213),  # 边角掠光 / SOFT FLARE
            (3, 0xFA000215),  # 烧片齿孔 / BURN SPROCK
        ],
    ) <= LEAK_DATA_BASE
    assert build_generic_iq_submenu(
        MENU_STAMP_BASE,
        0x0415,
        0x04DB,      # Build #36: UI_SETP_MF_ASSIST_MICROPRISM_MOVIE — 0 callers in 34MB FW (fixes 0x0762 post-shot reset!)
        0x013CE6A0,  # Build #34+: exact stock I.Q. Menu (0x0050) descriptor
        [
            (0, 0xFA000219),  # 关 / OFF (default!)
            (1, 0xFA00021B),  # 斜体石英 / QUARTZ SLANT
            (2, 0xFA00021D),  # 微光点阵 / MICRO DOT
            (3, 0xFA00021F),  # 纤细石英 / SLIM QUARTZ
            (4, 0xFA000221),  # 日期时间 / DATE + TIME
            (5, 0xFA000223),  # 双行胶卷 / DATE + FILM
            (6, 0xFA000225),  # 复古 CCD / RETRO CCD
            (7, 0xFA000227),  # 暗房印记 / DARKROOM
        ],
    ) <= STAMP_DATA_BASE

    assert build_generic_iq_submenu(
        MENU_BEAUTY_BASE,
        0x0416,
        0x0611,      # Build #37: UI_SETP_RAW_DEV_SMOOTH_SKIN — 0 callers in 34MB FW, zero post-shot reset!
        0x013CE6A0,  # Exact stock I.Q. Menu (0x0050) descriptor
        [
            (0, 0xFA00022B),               # 关 / OFF (default!)
            (1, 0xFA00022D, 0xFA000241),   # Parent: 自然柔肤 | Popup: 自然柔肤  保边磨皮去黄
            (2, 0xFA00022F, 0xFA000243),   # Parent: 水光柔焦 | Popup: 水光柔焦  柔肤+1/8黑柔
            (3, 0xFA000231, 0xFA000245),   # Parent: 美颜瘦脸 | Popup: 美颜瘦脸  人脸收颌不弯背景
            (4, 0xFA000233, 0xFA000247),   # Parent: 复古瘦身 | Popup: 复古瘦身  横瘦脸/竖瘦身拉腿
        ],
    ) <= BEAUTY_CTX_BASE

    assert build_generic_iq_submenu(
        MENU_HAL_BASE,
        0x0417,
        0x04DF,      # Build #41: Dead prop slot (0 stock menus, 0 runtime callers, zero post-shot reset!)
        0x013CE6A0,
        [
            (0, 0xFA000237, 0xFA000251),   # 自动
            (1, 0xFA000239, 0xFA000253),   # 关
            (2, 0xFA00023B, 0xFA000255),   # 弱
            (3, 0xFA00023D, 0xFA000257),   # 强
        ],
    ) <= HAL_CTX_WEAK_BASE

    # Build #42-#45: Threshold-Free Density-Space Silver-Halide Grain (0xFA0003xx) & submenu
    grain_labels_zh = ("银盐颗粒", "关", "细柔", "电影", "粗粒", "重度")
    grain_labels_en = ("SILVER GRAIN", "OFF", "FINE", "CINE", "COARSE", "PUSH")
    for ti, (zh_s, en_s) in enumerate(zip(grain_labels_zh, grain_labels_en)):
        zh_s.encode("gb2312")
        za = GRAIN_TEXT_ZH_BASE + ti * 32
        ea = GRAIN_TEXT_EN_BASE + ti * 32
        buf[za : za + 32] = (zh_s.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]
        buf[ea : ea + 32] = (en_s.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]

    grain_desc_zh = (
        "关  恢复原厂颗粒",
        "细柔  细腻齿感(关原厂)",
        "电影  夜间团簇(关原厂)",
        "粗粒  复古颗粒(关原厂)",
        "重度  逼冲强粒(关原厂)",
    )
    grain_desc_en = (
        "OFF - Restore Stock",
        "FINE (Stock OFF)",
        "CINE (Stock OFF)",
        "COARSE (Stock OFF)",
        "PUSH (Stock OFF)",
    )
    for di, (zh_d, en_d) in enumerate(zip(grain_desc_zh, grain_desc_en)):
        zh_d.encode("gb2312")
        zda = GRAIN_DESC_ZH_BASE + di * 64
        eda = GRAIN_DESC_EN_BASE + di * 64
        buf[zda : zda + 64] = (zh_d.encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
        buf[eda : eda + 64] = (en_d.encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]

    assert build_generic_iq_submenu(
        MENU_GRAIN_BASE,
        0x0418,
        0x04D7,      # Dead prop slot (UI_SETP_MF_ASSIST_STD_MOVIE, 3 table-only hits, 0 callers!)
        0x013CE6A0,
        [
            (0, 0xFA000303, 0xFA000341),   # 关
            (1, 0xFA000305, 0xFA000343),   # 细柔
            (2, 0xFA000307, 0xFA000345),   # 电影
            (3, 0xFA000309, 0xFA000347),   # 粗粒
            (4, 0xFA00030B, 0xFA000349),   # 重度
        ],
    ) <= GRAIN_TEXT_ZH_BASE

    assert clone_and_extend_film_menu(0x013A7D40, MENU_000F_EXT_BASE, 5, "text_only") <= MENU_012F_EXT_BASE
    assert clone_and_extend_film_menu(0x013CD540, MENU_012F_EXT_BASE, 5, "canister_text") <= MENU_0050_EXT_BASE
    assert clone_parent_menu_patch(
        0x013CE6A0,
        MENU_0050_EXT_BASE,
        0,
        0,
        insert_after_row=5,  # Right below Grain Effect (row 5, 颗粒效果) -> 28 rows = 4 I.Q. pages!
        extra_rows=[
            (0x0089, MENU_HAL_BASE, 0xFA000235),     # Build #41: 0x0089 has 0 stock menu & 0 Overlay cmp hits!
            (0x00CF, MENU_GRAIN_BASE, 0xFA000301),   # Build #42+: 0x00CF has 0 stock menu & 0 Overlay cmp hits!
            (0x00E9, MENU_LEAK_MODE_BASE, 0xFA000201),
            (0x00EA, MENU_LEAK_STYLE_BASE, 0xFA000203),
            (0x00ED, MENU_STAMP_BASE, 0xFA000217),
            (0x00CE, MENU_BEAUTY_BASE, 0xFA000229),  # Build #38: 0x00CE has 0 stock menu & 0 Overlay cmp hits!
        ],
    ) <= MENU_007E_EXT_BASE
    assert clone_and_extend_film_menu(0x013BCEE0, MENU_007E_EXT_BASE, 5, "qgrid_icon") <= MENU_007E_EXT_BASE + 0x600

    # 1c. Extend IMAGE SIZE (0x03B9) menus IN PLACE to 18 rows (L/M/S x {4:3, 3:2, 16:9, 1:1, 65:24})
    def extend_aspect_menu(stock_desc: int, dst_base: int, icon_slot_hi: int | None, with_text: bool, shared_arr_x18: tuple[int, int] | None = None) -> tuple[int, int, int]:
        hdr = bytearray(stock_ffboot[stock_desc : stock_desc + 0x28])
        st_arr, st_x18 = struct.unpack_from("<II", hdr, 0x14)
        if shared_arr_x18 is not None:
            buf[dst_base : dst_base + 0x28] = hdr
            struct.pack_into("<II", buf, dst_base + 0x14, *shared_arr_x18)
            struct.pack_into("<II", buf, stock_desc + 0x14, *shared_arr_x18)
            return dst_base + 0x28, *shared_arr_x18
        # Build row lookup by UI value from stock 12 rows; borrow template x18 from row 4 (L 16:9) / 7 (M) / 10 (S)
        orig_rows: dict[int, bytes] = {}
        for r in range(12):
            v = struct.unpack_from("<I", stock_ffboot, st_arr + r * 8)[0]
            orig_rows[v] = bytes(stock_ffboot[st_x18 + r * 0x30 : st_x18 + (r + 1) * 0x30])
        spec = [
            (0x15, orig_rows[0x15], None), (0x16, orig_rows[0x16], None), (0x17, orig_rows[0x17], None),
            (0x00, orig_rows[0x01], 0), (0x01, orig_rows[0x01], None), (0x02, orig_rows[0x02], None), (0x03, orig_rows[0x03], None), (0x04, orig_rows[0x02], 1),
            (0x07, orig_rows[0x08], 2), (0x08, orig_rows[0x08], None), (0x09, orig_rows[0x09], None), (0x0A, orig_rows[0x0A], None), (0x0B, orig_rows[0x09], 3),
            (0x0E, orig_rows[0x0F], 4), (0x0F, orig_rows[0x0F], None), (0x10, orig_rows[0x10], None), (0x11, orig_rows[0x11], None), (0x12, orig_rows[0x10], 5),
        ]
        dst_arr = dst_base + 0x40
        dst_x18 = (dst_arr + (len(spec) + 1) * 8 + 0x0F) & ~0x0F
        buf[dst_base : dst_base + 0x28] = hdr
        struct.pack_into("<II", buf, dst_base + 0x14, dst_arr, dst_x18)
        struct.pack_into("<II", buf, stock_desc + 0x14, dst_arr, dst_x18)
        for row_i, (val, tmpl, c_idx) in enumerate(spec):
            struct.pack_into("<II", buf, dst_arr + row_i * 8, val, 0)
            xoff = dst_x18 + row_i * 0x30
            buf[xoff : xoff + 0x30] = tmpl
            if c_idx is not None:
                if icon_slot_hi == 3:
                    struct.pack_into("<II", buf, xoff + 4, 0xFC000301 + c_idx, 0xFC000601 + c_idx)
                elif icon_slot_hi == 4:
                    struct.pack_into("<II", buf, xoff + 8, 0xFC000401 + c_idx, 0)
                    struct.pack_into("<I", buf, xoff + 0x10, 0xFC000401 + c_idx)
                elif icon_slot_hi == 5:
                    struct.pack_into("<I", buf, xoff + 0x10, 0xFC000501 + c_idx)
                if with_text:
                    struct.pack_into("<I", buf, xoff + 8, 0xFA000101 + c_idx)
        end_i = len(spec)
        struct.pack_into("<II", buf, dst_arr + end_i * 8, 0x7FFFFFFE, 0)
        buf[dst_x18 + end_i * 0x30 : dst_x18 + (end_i + 1) * 0x30] = b"\xff" * 0x30
        return dst_x18 + (end_i + 1) * 0x30, dst_arr, dst_x18

    end_12c, arr_12c, x18_12c = extend_aspect_menu(0x013E2F98, MENU_012C_EXT_BASE, 3, False)
    assert end_12c <= MENU_00BF_EXT_BASE
    assert extend_aspect_menu(0x013E2FB8, MENU_00BF_EXT_BASE, 3, False, (arr_12c, x18_12c))[0] <= MENU_000A_EXT_BASE
    assert extend_aspect_menu(0x013A95B0, MENU_000A_EXT_BASE, 4, False)[0] <= MENU_007C_EXT_BASE
    assert extend_aspect_menu(0x013BFD78, MENU_007C_EXT_BASE, 5, False)[0] <= LEAK_TEXT_ZH_BASE

    # 2. Populate metadata (UTF-16LE name + 3 lines + custom OpenVG GVFF icon) + RWX widgets.
    # Read real 60x30 GVFF template from 0x001EB498 + 0x696*12 using exact parser length.
    e_off = 0x001EB498 + 0x696 * 12
    gw, gh, gflg, gvff_src = struct.unpack_from("<HHII", stock_ffboot, e_off)
    if stock_ffboot[gvff_src : gvff_src + 4] != b"GVFF":
        raise ValueError(f"Expected GVFF signature at {gvff_src:#x}")
    stock_gvff_len = gvff_byte_len(stock_ffboot, gvff_src)
    stock_gvff_payload = bytes(stock_ffboot[gvff_src : gvff_src + stock_gvff_len])
    max_gvff_slot_bytes = META_STRIDE - 0x200

    # Read 36x36 selected & unselected stock dial canister templates (SEPIA 0x002FB514 / 0x002FBC84)
    dial_sel_len = gvff_byte_len(stock_ffboot, STOCK_DIAL_SEPIA_SEL)
    dial_unsel_len = gvff_byte_len(stock_ffboot, STOCK_DIAL_SEPIA_UNSEL)
    stock_dial_sel = bytes(stock_ffboot[STOCK_DIAL_SEPIA_SEL : STOCK_DIAL_SEPIA_SEL + dial_sel_len])
    stock_dial_unsel = bytes(stock_ffboot[STOCK_DIAL_SEPIA_UNSEL : STOCK_DIAL_SEPIA_UNSEL + dial_unsel_len])
    dial_cursor = DIAL_ICON_STORE_BASE + 0x98  # +0x00/+0x1C dial ptrs, +0x38/+0x50/+0x68/+0x80 aspect icon ptrs

    # Synthesize 6x4 aspect GVFF badges keeping exact stock [L]/[M]/[S] pill + "4:3"/"65:24" ratio
    asp_labels_long = ("L 4:3", "L 65:24", "M 4:3", "M 65:24", "S 4:3", "S 65:24")
    asp_ratio_texts = ("4:3", "65:24", "4:3", "65:24", "4:3", "65:24")
    pill_templates_150 = (0x00635B90, 0x00637144, 0x00638C38)
    pill_templates_72 = (0x002D0A4C, 0x002D1FDC, 0x002D3AAC)
    pill_templates_80 = (0x0053E19C, 0x0053EF28, 0x0053FD94)
    for ci, (lbl_long, ratio_txt) in enumerate(zip(asp_labels_long, asp_ratio_texts)):
        t_addr = ASPECT_TEXT_BASE + ci * 32
        buf[t_addr : t_addr + 32] = (lbl_long.encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]
        sz_i = ci // 2
        for ti, (src_p, tw, th, tbl_off) in enumerate((
            (pill_templates_150[sz_i], 150, 42, 0x38),
            (pill_templates_72[sz_i], 72, 36, 0x50),
            (pill_templates_80[sz_i], 80, 48, 0x68),
            (pill_templates_150[sz_i], 136, 32, 0x80),
        )):
            t_len = gvff_byte_len(stock_ffboot, src_p)
            blob = build_aspect_badge_gvff(stock_ffboot[src_p : src_p + t_len], ratio_txt, tw, th)
            if dial_cursor + len(blob) > DIAL_ICON_STORE_BASE + DIAL_ICON_MAX_BYTES:
                raise ValueError(f"Aspect icon pool overflow at {ci}/{ti}: {dial_cursor + len(blob):#x}")
            buf[dial_cursor : dial_cursor + len(blob)] = blob
            struct.pack_into("<I", buf, DIAL_ICON_STORE_BASE + tbl_off + ci * 4, dial_cursor)
            dial_cursor = (dial_cursor + len(blob) + 3) & ~3

    # Clone stock PRO Neg. Std widgets as RW templates for slots 1..16
    stock_pb_widget_ptr_1 = struct.unpack_from("<I", stock_ffboot, 0x03612B48)[0]
    stock_pb_widget_ptr_2 = struct.unpack_from("<I", stock_ffboot, 0x03612B5C)[0]
    base_widget_1 = bytearray(stock_ffboot[stock_pb_widget_ptr_1 : stock_pb_widget_ptr_1 + WIDGET_STRIDE])
    base_widget_2 = bytearray(stock_ffboot[stock_pb_widget_ptr_2 : stock_pb_widget_ptr_2 + WIDGET_STRIDE])

    look_gvff_meta: list[tuple[str, int, str]] = []
    look_dial_meta: list[tuple[str, str]] = []
    look_sublcd_hashes: list[str] = []
    for idx, look in enumerate(looks):
        m_off = META_BASE + idx * META_STRIDE
        # +0x000: ptr table (4 * u32: name, line1, line2, line3)
        # +0x010: name UTF-16LE (max 32 B)
        # +0x030: ZH line1 UTF-16LE (max 64 B)
        # +0x070: ZH line2 UTF-16LE (max 64 B)
        # +0x0B0: ZH line3 UTF-16LE (max 64 B)
        # +0x0F0: width(H), height(H), flags(B), exif_mode(H)
        # +0x100: EN line1 UTF-16LE (max 64 B)
        # +0x140: EN line2 UTF-16LE (max 64 B)
        # +0x180: EN line3 UTF-16LE (max 64 B)
        # +0x200: custom OpenVG GVFF canister buffer (exact full payload)
        name_addr = m_off + 0x010
        l1_addr = m_off + 0x030
        l2_addr = m_off + 0x070
        l3_addr = m_off + 0x0B0
        gvff_addr = m_off + 0x200
        struct.pack_into("<4I", buf, m_off, name_addr, l1_addr, l2_addr, l3_addr)
        buf[name_addr : name_addr + 32] = (look.name[:12].encode("utf-16-le") + b"\x00\x00").ljust(32, b"\x00")[:32]
        for l_idx, line in enumerate(look.lines[:3]):
            la = m_off + 0x030 + l_idx * 0x40
            buf[la : la + 64] = (line[:28].encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
        en_lines = look.lines_en if any(look.lines_en) else look.lines
        for l_idx, line_en in enumerate(en_lines[:3]):
            la_en = m_off + 0x100 + l_idx * 0x40
            buf[la_en : la_en + 64] = (line_en[:31].encode("utf-16-le") + b"\x00\x00").ljust(64, b"\x00")[:64]
        struct.pack_into("<HHBH", buf, m_off + 0x0F0, gw, gh, gflg & 0xFF, 0x901 + idx)
        tag = badge_tag_for_name(look.name)
        custom_gvff = build_custom_canister_60x30(stock_gvff_payload, tag)
        if len(custom_gvff) > max_gvff_slot_bytes:
            raise ValueError(f"{look.slug}: GVFF payload {len(custom_gvff)} > {max_gvff_slot_bytes}")
        buf[gvff_addr : gvff_addr + len(custom_gvff)] = custom_gvff
        look_gvff_meta.append((tag, len(custom_gvff), hashlib.sha256(custom_gvff).hexdigest()))

        # Synthesize 36x36 selected & unselected dial canister GVFF icons inside DIAL_ICON_STORE_BASE
        dial_sel_gvff = build_custom_dial_icon_36x36(stock_dial_sel, tag)
        dial_unsel_gvff = build_custom_dial_icon_36x36(stock_dial_unsel, tag)
        sel_addr = dial_cursor
        sel_end = (sel_addr + len(dial_sel_gvff) + 3) & ~3
        unsel_addr = sel_end
        unsel_end = (unsel_addr + len(dial_unsel_gvff) + 3) & ~3
        if unsel_end > DIAL_ICON_STORE_BASE + DIAL_ICON_MAX_BYTES:
            raise ValueError(f"Dial icon pool overflow at slot {idx + 1}: {unsel_end:#x}")
        buf[sel_addr : sel_addr + len(dial_sel_gvff)] = dial_sel_gvff
        buf[unsel_addr : unsel_addr + len(dial_unsel_gvff)] = dial_unsel_gvff
        struct.pack_into("<I", buf, DIAL_ICON_STORE_BASE + idx * 4, sel_addr)
        struct.pack_into("<I", buf, DIAL_ICON_STORE_BASE + 0x1C + idx * 4, unsel_addr)
        dial_cursor = unsel_end
        look_dial_meta.append((hashlib.sha256(dial_sel_gvff).hexdigest(), hashlib.sha256(dial_unsel_gvff).hexdigest()))

        # Populate RWX playback widgets at WIDGET_TABLE_BASE (page1 @ +0x0000, page2 @ +WIDGET_PAGE_STRIDE)
        w1_off = WIDGET_TABLE_BASE + idx * WIDGET_STRIDE
        w1_entry = bytearray(base_widget_1)
        struct.pack_into("<I", w1_entry, 4, 0xFC000001 + idx)  # Custom canister icon_id
        buf[w1_off : w1_off + WIDGET_STRIDE] = w1_entry

        w2_off = WIDGET_TABLE_BASE + WIDGET_PAGE_STRIDE + idx * WIDGET_STRIDE
        w2_entry = bytearray(base_widget_2)
        struct.pack_into("<I", w2_entry, 4, 0xFC000001 + idx)
        buf[w2_off : w2_off + WIDGET_STRIDE] = w2_entry

        # Populate PackBits-RLE compressed 176x176 4bpp Rear Color Sub-LCD bitmap
        filmbox_blob = build_custom_filmbox_176x176(idx + 1, look.name, look.slug, tag)
        if len(filmbox_blob) != SUBLCD_BYTES:
            raise ValueError(f"{look.slug}: filmbox size {len(filmbox_blob)} != {SUBLCD_BYTES}")
        look_sublcd_hashes.append(hashlib.sha256(filmbox_blob).hexdigest())
        if idx + 1 == boot_lut_slot:
            struct.pack_into("<I", buf, SUBLCD_ACTIVE_BASE, boot_lut_slot)
            buf[SUBLCD_ACTIVE_BASE + 0x20 : SUBLCD_ACTIVE_BASE + 0x20 + SUBLCD_BYTES] = filmbox_blob
        rle_blob = rle_compress_sublcd(filmbox_blob)
        if idx == 0:
            sub_cursor = 0x20
        struct.pack_into("<I", buf, SUBLCD_STORE_BASE + idx * 4, sub_cursor)
        if sub_cursor + len(rle_blob) > SUBLCD_RLE_BYTES:
            raise ValueError(f"SubLCD RLE pool overflow at slot {idx + 1}: {sub_cursor + len(rle_blob)} > {SUBLCD_RLE_BYTES}")
        buf[SUBLCD_STORE_BASE + sub_cursor : SUBLCD_STORE_BASE + sub_cursor + len(rle_blob)] = rle_blob
        sub_cursor += len(rle_blob)

    # 3. Populate CFW_STATE struct at STATE_BASE (0x00DAF000)
    struct.pack_into(
        "<8I",
        buf,
        STATE_BASE,
        STATE_MAGIC,
        len(looks),
        default_active_slot,
        0,  # playback_slot
        lut_sum,
        LUT_STORE_BASE,
        META_BASE,
        WIDGET_TABLE_BASE,
    )
    struct.pack_into("<I", buf, STATE_BASE + 0x40, SUBLCD_STORE_BASE)
    struct.pack_into("<I", buf, STATE_BASE + 0x44, 0)
    struct.pack_into("<I", buf, STATE_BASE + 0x48, 0)
    struct.pack_into("<3I", buf, STATE_BASE + 0x70, boot_lut_slot, LUT_PACKED_BASE, SUBLCD_ACTIVE_BASE)
    buf[STATE_BASE + 0x3C] = 0xFF  # Build #29: init last_isp_film to 0xFF (not 0x00 PROVIA!) so boot never leaks halation
    buf[STATE_BASE + 0x7E] = 0 if enable_sd_log else 1  # Mute synchronous UI-thread SD logger in Beta 1 unless --enable-sd-log
    # Build #27: NVRAM-Safe shadow banks for 0x03B9 (UI_SETP_PIXEL) and 0x03BD (UI_SETP_ASPECT), 0xFF = use stock $BACKUP
    SHADOW_03B9_BASE = STATE_BASE + 0x100
    SHADOW_03BD_BASE = STATE_BASE + 0x110
    buf[SHADOW_03B9_BASE : SHADOW_03B9_BASE + 16] = b"\xFF" * 16
    buf[SHADOW_03BD_BASE : SHADOW_03BD_BASE + 16] = b"\xFF" * 16
    # Build #30/#32: Pure-RAM Light Leak state (zero $BACKUP / NVRAM touch!)
    # +0x120: leak_mode (0=OFF, 1..4), +0x121: leak_style (0..3), +0x122: shot_phase (0=idle,1=in_raf,2=after_raf0,3=in_jpg),
    # +0x124: latched per-shot seed, +0x128: applied_cnt, +0x12C: last_blended
    buf[STATE_BASE + 0x120] = 0
    buf[STATE_BASE + 0x121] = 0
    buf[STATE_BASE + 0x122] = 0
    buf[STATE_BASE + 0x123] = 0
    struct.pack_into("<3I", buf, STATE_BASE + 0x124, 0x58503330, 0, 0)
    buf[STATE_BASE + 0x138] = 0  # Build #37: pure-RAM beauty_mode (0=OFF, 1..4)
    struct.pack_into("<I", buf, STATE_BASE + 0x13C, 0)  # beauty_last_work telemetry

    # 3b. Populate default slot-linked IQ recipe table ("RCP2", 240 B @ RECIPE_STORE_BASE)
    # Open-source default is mode=0 (opt-in) to protect stock camera LIVE IQ settings unless explicitly enabled.
    default_recipes = [_default_cfw_iq_overrides(lk.slug) for lk in looks]
    rcp_blob = build_xp3rcp_bin(default_recipes, mode=default_recipe_mode)
    buf[RECIPE_STORE_BASE : RECIPE_STORE_BASE + RECIPE_BIN_SIZE] = rcp_blob

    asm = ArmAssembler()
    symbols: dict[str, int] = {}

    def verify_lut_asm(tag: str, fast_steady: bool = False) -> str:
        hashes_words = "\n        ".join(f".word 0x{h:08X}" for h in slot_hashes)
        fast_words = "\n        ".join(f".word 0x{h:08X}" for h in slot_fast_hashes)
        if fast_steady:
            steady_entry = f"beq fast_check_{tag}"
            fast_block = f"""
    fast_check_{tag}:
        ldr r2, [r12, #0x14]
        ldr r3, [r2, #0x04]
        cmp r3, #0x1000
        bhs hash_mismatch_{tag}
        ldr r3, =0x5A3C96E1
        ldr r5, =0x9E3779B9
        mov r1, r2
        add r8, r2, #0x8000
    fast_loop_{tag}:
        ldr r4, [r1, #4]
        eor r3, r3, r4
        add r3, r3, r5
        ror r3, r3, #27
        ldr r4, [r1, #0x84]
        eor r3, r3, r4
        add r3, r3, r5
        ror r3, r3, #27
        add r1, r1, #0x100
        cmp r1, r8
        bne fast_loop_{tag}
        adr r4, fast_hashes_tbl_{tag}
        ldr r4, [r4, r7, lsl #2]
        cmp r3, r4
        bne hash_mismatch_{tag}
        mov r3, #0
        b ok_{tag}
            """
            fast_tbl = f"""
    fast_hashes_tbl_{tag}:
        {fast_words}
            """
        else:
            steady_entry = f"beq check_hash_{tag}"
            fast_block = ""
            fast_tbl = ""
        return f"""
        push {{r0, r1, r4, r5, r6, r7, r8, r9, r10, lr}}
        mov r6, r2
        sub r7, r6, #1
        mov r10, #0
        ldr r0, [r12, #0x70]
        cmp r0, r6
        {steady_entry}
    do_unpack_{tag}:
        mov r10, #1
        mov r0, #0
        str r0, [r12, #0x70]
        movw r5, #0x4800
        ldr r0, [r12, #0x74]
        mla r0, r7, r5, r0
        ldr r1, [r12, #0x14]
        add r8, r1, #0x8000
        mov r9, #0
    unpack_loop_{tag}:
        ldrb r2, [r0, #0]
        ldrb r3, [r0, #1]
        and r4, r3, #0x0F
        orr r2, r2, r4, lsl #8
        strh r2, [r1, #0]
        ldrb r4, [r0, #2]
        lsr r3, r3, #4
        orr r3, r3, r4, lsl #4
        strh r3, [r1, #2]
        ldrb r2, [r0, #3]
        ldrb r3, [r0, #4]
        and r4, r3, #0x0F
        orr r2, r2, r4, lsl #8
        strh r2, [r1, #4]
        strh r9, [r1, #6]
        ldrb r4, [r0, #5]
        lsr r3, r3, #4
        orr r3, r3, r4, lsl #4
        strh r3, [r1, #8]
        ldrb r2, [r0, #6]
        ldrb r3, [r0, #7]
        and r4, r3, #0x0F
        orr r2, r2, r4, lsl #8
        strh r2, [r1, #10]
        ldrb r4, [r0, #8]
        lsr r3, r3, #4
        orr r3, r3, r4, lsl #4
        strh r3, [r1, #12]
        strh r9, [r1, #14]
        add r0, r0, #9
        add r1, r1, #16
        cmp r1, r8
        bne unpack_loop_{tag}
    check_hash_{tag}:
        ldr r2, [r12, #0x14]
        ldr r3, [r2, #0x04]
        cmp r3, #0x1000
        bhs hash_mismatch_{tag}
        ldr r3, =0x5A3C96E1
        ldr r5, =0x9E3779B9
        mov r1, r2
        add r8, r2, #0x8000
    hash_loop_{tag}:
        ldr r4, [r1], #4
        eor r3, r3, r4
        add r3, r3, r5
        ror r3, r3, #27
        cmp r1, r8
        bne hash_loop_{tag}
        adr r4, hashes_tbl_{tag}
        ldr r4, [r4, r7, lsl #2]
        cmp r3, r4
        bne hash_mismatch_{tag}
        str r6, [r12, #0x70]
        mov r3, #0
        b ok_{tag}
    {fast_block}
    hash_mismatch_{tag}:
        cmp r10, #0
        beq do_unpack_{tag}
        mov r0, #0
        str r0, [r12, #0x70]
        mov r3, #1
    ok_{tag}:
        pop {{r0, r1, r4, r5, r6, r7, r8, r9, r10, lr}}
        bx lr
    .ltorg
    hashes_tbl_{tag}:
        {hashes_words}
    {fast_tbl}
        """

    # ------------------------------------------------------------------
    # 4A. Assemble Seg0 R-X Cave (0x012A50FC)
    # ------------------------------------------------------------------
    seg0_pc = SEG0_CAVE_START
    symbols["seg0_verify_lut"] = seg0_pc
    c_ver0 = asm.asm(verify_lut_asm("seg0", fast_steady=True), seg0_pc)
    buf[seg0_pc : seg0_pc + len(c_ver0)] = c_ver0
    seg0_pc = (seg0_pc + len(c_ver0) + 3) & ~3

    # hook_get_lut_ptr: hooked at 0x01089200 (`str fp, [sp, #-4]!`)
    symbols["hook_get_lut_ptr"] = seg0_pc
    code_get = asm.asm(
        f"""
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x20]
        add r3, r3, #1
        str r3, [r12, #0x20]
        cmp r0, #0
        beq stock_get
        cmp r1, #0
        bne stock_get
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_get
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq stock_get
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_get
        push {{lr}}
        bl 0x{symbols['seg0_verify_lut']:08X}
        pop {{lr}}
        cmp r3, #0
        bne stock_get
        str r2, [r0]
        ldr r3, [r12, #0x24]
        add r3, r3, #1
        str r3, [r12, #0x24]
        mov r0, #1
        bx lr
    stock_get:
        str fp, [sp, #-4]!
        b 0x{HOOK_GET_LUT_PTR + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_get)] = code_get
    seg0_pc = (seg0_pc + len(code_get) + 3) & ~3

    # hook_copy_lut: hooked at 0x01089198 (`str fp, [sp, #-4]!`)
    symbols["hook_copy_lut"] = seg0_pc
    code_copy = asm.asm(
        f"""
        cmp r0, #0
        beq stock_copy
        cmp r1, #0
        bne stock_copy
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_copy
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq stock_copy
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_copy
        push {{lr}}
        bl 0x{symbols['seg0_verify_lut']:08X}
        pop {{lr}}
        cmp r3, #0
        bne stock_copy
        mov r1, r2
        mov r2, #0x8000
        add r12, r1, r2
    copy_loop:
        ldr r3, [r1], #4
        str r3, [r0], #4
        cmp r1, r12
        bne copy_loop
        mov r0, #1
        bx lr
    stock_copy:
        str fp, [sp, #-4]!
        b 0x{HOOK_COPY_LUT + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_copy)] = code_copy
    seg0_pc = (seg0_pc + len(code_copy) + 3) & ~3

    # hook_colordotlcd_glyph: hooked at 0x010F20BC (`sub r2, r3, #1`) inside TSK_COLORDOTLCD
    # Preserves lr (X coordinate) and r3 on fallback; decodes PackBits-RLE 176x176 4bpp bitmap on slot change.
    symbols["hook_colordotlcd_glyph"] = seg0_pc
    code_sublcd = asm.asm(
        f"""
        movw r0, #0x{SUBLCD_GLYPH_BASE + 1:04X}
        cmp r3, r0
        blo fallback_glyph
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x00]
        movw r2, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r2, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r0, r2
        bne fallback_glyph
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x04]
        movw r2, #0x{SUBLCD_GLYPH_BASE:04X}
        add r0, r2, r0
        cmp r3, r0
        bhi fallback_glyph
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x40]
        cmp r0, #0
        beq fallback_glyph
        movw r0, #0x{SUBLCD_GLYPH_BASE:04X}
        sub r0, r3, r0
        ldr r4, [r2, #0x78]
        ldr r1, [r4, #0x00]
        cmp r1, r0
        beq sublcd_ready
        push {{r0, r2, r3, r5, r6, r7, lr}}
        sub r5, r0, #1
        ldr r6, [r2, #0x40]
        ldr r5, [r6, r5, lsl #2]
        add r5, r6, r5
        add r6, r4, #0x20
        movw r7, #{SUBLCD_BYTES}
        add r7, r6, r7
    rle_loop:
        cmp r6, r7
        bhs rle_done
        ldrb r3, [r5], #1
        tst r3, #0x80
        bne rle_run
        add r3, r3, #1
    rle_lit:
        ldrb r1, [r5], #1
        strb r1, [r6], #1
        subs r3, r3, #1
        bne rle_lit
        b rle_loop
    rle_run:
        sub r3, r3, #0x7D
        ldrb r1, [r5], #1
    rle_fill:
        strb r1, [r6], #1
        subs r3, r3, #1
        bne rle_fill
        b rle_loop
    rle_done:
        pop {{r0, r2, r3, r5, r6, r7, lr}}
        str r0, [r4, #0x00]
    sublcd_ready:
        add r4, r4, #0x20
        ldr r0, [r2, #0x48]
        add r0, r0, #1
        str r0, [r2, #0x48]
        mov r1, #176
        mov r7, #176
        b 0x{0x010F20F4:08X}
    fallback_glyph:
        sub r2, r3, #1
        b 0x{HOOK_COLORDOTLCD_GLYPH + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_sublcd)] = code_sublcd
    seg0_pc = (seg0_pc + len(code_sublcd) + 3) & ~3

    # (Build #31: cfw_sd_log_emit relocated to Seg1 Cave 1 to free 780 B in Seg0 Cave;
    #  Seg0 never calls cfw_sd_log_emit, only Seg1/Overlay do.)

    # Build #34: HOOK_MENU_DESC (0x01011CB8) removed! All extended menus patch stock_desc->arr/x18 IN PLACE,
    # keeping 100% stock pointer identity (and restoring ro_menu_tbl[0x007C/0x007E/0x00BF] to pure stock!).

    # Build #40 P1-6: Shared Seg0 custom-bank invalidation helper (clobbers only r12; preserves r0..r11)
    # Invalidates STOCK_IQ_SNAP_BASE+0x10 (snap_valid=0), clears active_slot/last_recipe_slot/pending, increments bank_epoch.
    symbols["seg0_invalidate_bank_state"] = seg0_pc
    code_inv0 = asm.asm(
        f"""
        push {{r2, r3}}
        ldr r12, =0x{STATE_BASE:08X}
        ldr r2, [r12, #0x00]
        ldr r3, =0x{STATE_MAGIC:08X}
        cmp r2, r3
        bne inv0_done
        mov r2, #0
        str r2, [r12, #0x08]
        strb r2, [r12, #0x3D]
        strb r2, [r12, #0x3E]
        strb r2, [r12, #0x150]
        ldr r3, [r12, #0x15C]
        add r3, r3, #1
        str r3, [r12, #0x15C]
    inv0_done:
        pop {{r2, r3}}
        bx lr
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_inv0)] = code_inv0
    seg0_pc = (seg0_pc + len(code_inv0) + 3) & ~3

    # hook_subprop_xlate: hooked at 0x01011A20 (`push {r4, r5, r6, r7, fp, lr}`)
    # Build #40 P1-5: Strictly isolates 0x03D4 (Still Film Sim) from 0x03D7 (Movie) & 0x03DC (BKT).
    # Stock table 0x01380810 (PRO Neg. Std row 12): col0=12, col1=6, col2=0x0B, col3=5.
    symbols["hook_subprop_xlate"] = seg0_pc
    code_xlate = asm.asm(
        f"""
        movw r12, #0x07BF
        cmp r0, r12
        beq xlate_leak_mode
        movw r12, #0x07D0
        cmp r0, r12
        beq xlate_leak_style
        movw r12, #0x04DF
        cmp r0, r12
        beq xlate_leak_style
        movw r12, #0x04DB
        cmp r0, r12
        beq xlate_stamp_mode
        movw r12, #0x0611
        cmp r0, r12
        beq xlate_leak_mode
        movw r12, #0x04D7
        cmp r0, r12
        beq xlate_leak_mode
        movw r12, #0x03D4
        cmp r0, r12
        bne stock_xlate
        b xlate_film_entry
    xlate_leak_mode:
        cmp r1, #4
        bhi stock_xlate
        b xlate_leak_ok
    xlate_leak_style:
        cmp r1, #3
        bhi stock_xlate
        b xlate_leak_ok
    xlate_stamp_mode:
        cmp r1, #7
        bhi stock_xlate
    xlate_leak_ok:
        ldr r12, =0x016A09D8
        mov r2, #0
        strb r2, [r12]
        mov r0, r1
        bx lr
    xlate_film_entry:
        ldr r12, =0x{STATE_BASE:08X}
        ldr r12, [r12, #0x00]
        push {{r4}}
        ldr r4, =0x{STATE_MAGIC:08X}
        cmp r12, r4
        pop {{r4}}
        bne stock_xlate
        cmp r2, #1
        bhi xlate_check_active
        cmp r1, #0x81
        blo xlate_check_active
        ldr r12, =0x{STATE_BASE:08X}
        ldr r12, [r12, #0x04]
        add r12, r12, #0x80
        cmp r1, r12
        bhi stock_xlate
        ldr r12, =0x016A09D8
        mov r2, #0
        strb r2, [r12]
        cmp r3, #1
        movls r0, r1
        bxls lr
        cmp r3, #2
        moveq r0, #6
        bxeq lr
        cmp r3, #3
        moveq r0, #0x0B
        bxeq lr
        cmp r3, #4
        moveq r0, #5
        movne r0, #0
        bx lr
    xlate_check_active:
        cmp r3, #0
        bne stock_xlate
        cmp r2, #1
        cmpeq r1, #12
        beq xlate_maybe_custom
        cmp r2, #2
        cmpeq r1, #6
        beq xlate_maybe_custom
        cmp r2, #3
        cmpeq r1, #0x0B
        beq xlate_maybe_custom
        cmp r2, #4
        cmpeq r1, #5
        bne stock_xlate
    xlate_maybe_custom:
        ldr r12, =0x{STATE_BASE:08X}
        ldr r12, [r12, #0x08]
        cmp r12, #0
        beq stock_xlate
        push {{r4}}
        ldr r4, =0x{STATE_BASE:08X}
        ldr r4, [r4, #0x04]
        cmp r12, r4
        pop {{r4}}
        bhi stock_xlate
        mov r0, r12
        ldr r12, =0x016A09D8
        mov r2, #0
        strb r2, [r12]
        add r0, r0, #0x80
        bx lr
    stock_xlate:
        push {{r4, r5, r6, r7, fp, lr}}
        b 0x{HOOK_SUBPROP_XLATE + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_xlate)] = code_xlate
    seg0_pc = (seg0_pc + len(code_xlate) + 3) & ~3

    # hook_subprop_set: hooked at 0x00FFE8D4 (`push {r4, r5, r6, r7, fp, lr}`)
    # Build #40: Strictly isolates Still Film Sim (0x03D4) from 0x03D7/0x03DC; invalidates snapshot+slot on 0x00C4;
    # skips auto-recipe/snapshot triggers when u8 [0x01A54A23] == 1 (boIsCustomSetSaveMode editing).
    symbols["hook_subprop_set"] = seg0_pc
    code_spset = asm.asm(
        f"""
        movw r12, #0x07BF
        cmp r0, r12
        beq set_leak_mode
        movw r12, #0x07D0
        cmp r0, r12
        beq set_leak_style
        movw r12, #0x04DB
        cmp r0, r12
        beq set_stamp_mode
        movw r12, #0x0611
        cmp r0, r12
        beq set_beauty_mode
        movw r12, #0x04DF
        cmp r0, r12
        beq set_hal_mode
        movw r12, #0x04D7
        cmp r0, r12
        beq set_grain_mode
        cmp r0, #0x00C4
        bne spset_check_film
        push {{r4, r5, r6, r7, fp, lr}}
        bl 0x{symbols['seg0_invalidate_bank_state']:08X}
        b 0x{HOOK_SUBPROP_SET + 4:08X}
    set_grain_mode:
        ldr pc, [pc, #-4]
        .word 0x00000000
    set_hal_mode:
        cmp r1, #3
        movhi r1, #0
        ldr r12, =0x{STATE_BASE:08X}
        strb r1, [r12, #0x139]
        mov r0, #1
        bx lr
    set_beauty_mode:
        cmp r1, #4
        movhi r1, #0
        ldr r12, =0x{STATE_BASE:08X}
        strb r1, [r12, #0x138]
        mov r0, #1
        bx lr
    set_stamp_mode:
        cmp r1, #7
        movhi r1, #0
        ldr r12, =0x{STATE_BASE:08X}
        strb r1, [r12, #0x123]
        mov r0, #1
        bx lr
    set_leak_style:
        cmp r1, #3
        movhi r1, #0
        ldr r12, =0x{STATE_BASE:08X}
        strb r1, [r12, #0x121]
        mov r0, #1
        bx lr
    set_leak_mode:
        cmp r1, #4
        movhi r1, #0
        ldr r12, =0x{STATE_BASE:08X}
        strb r1, [r12, #0x120]
        mov r0, #1
        bx lr
    spset_check_film:
        movw r12, #0x03D4
        cmp r0, r12
        bne stock_spset
        push {{r4, r5}}
        ldr r4, =0x{STATE_BASE:08X}
        ldr r5, [r4, #0x00]
        ldr r12, =0x{STATE_MAGIC:08X}
        cmp r5, r12
        bne pop_stock_spset
        uxth r5, r1
        orr r5, r5, r0, lsl #16
        str r5, [r4, #0x58]
        cmp r1, #0x81
        blo check_stock_spset
        ldr r5, [r4, #0x04]
        add r5, r5, #0x80
        cmp r1, r5
        bhi pop_stock_spset
        sub r12, r1, #0x80
        mov r1, #12
        b update_slot_spset
    check_stock_spset:
        cmp r1, #21
        bhi pop_stock_spset
        mov r12, #0
    update_slot_spset:
        ldr r5, [r4, #0x08]
        str r12, [r4, #0x08]
        cmp r2, #0
        bne pop_stock_spset
        ldr r2, =0x01A54A23
        ldrb r2, [r2]
        cmp r2, #1
        beq clear_r2_pop_stock
        ldrb r2, [r4, #0x3E]
        strb r12, [r4, #0x3E]
        cmp r5, r12
        cmpeq r2, r12
        beq clear_r2_pop_stock
        mov r5, #1
        strb r5, [r4, #0x7C]
        cmp r12, #0
        beq check_restore_snap
        cmp r2, r12
        strbne r5, [r4, #0x3D]
        b clear_r2_pop_stock
    check_restore_snap:
        cmp r2, #0
        movne r5, #2
        strbne r5, [r4, #0x3D]
    clear_r2_pop_stock:
        mov r2, #0
    pop_stock_spset:
        pop {{r4, r5}}
    stock_spset:
        push {{r4, r5, r6, r7, fp, lr}}
        b 0x{HOOK_SUBPROP_SET + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_spset)] = code_spset
    _ldr_pc_pat = struct.pack("<II", 0xE51FF004, 0x00000000)
    _idx_g = code_spset.find(_ldr_pc_pat)
    assert _idx_g >= 0, "Missing set_grain_mode trampoline placeholder"
    grain_tramp_addr = seg0_pc + _idx_g + 4
    seg0_pc = (seg0_pc + len(code_spset) + 3) & ~3

    # cfw_apply_slot_recipe(r0=slot): applies preset IQ parameters via 0x00FB2988 during outer 0x00FB061C..0x00FB04DC batch.
    # Build #40 P0-4 + P1-6:
    # - Skips when u8 [0x01A54A23] == 1 (boIsCustomSetSaveMode custom-bank edit mode).
    # - Maps WB mode (0..11) to real 12-way WB Shift R (0x0403..0x040E, Kelvin 8 -> 0x0407) & B (sp_r+0x1A, Kelvin -> 0x0421).
    # - Stores real active bank u8 [0x01A54A25], snap_wb_mode (+0x13), and bank_epoch (+0x18 vs +0x1C) to prevent cross-bank contamination.
    symbols["cfw_apply_slot_recipe"] = seg0_pc
    code_rcp = asm.asm(
        f"""
        push {{r4-r10, fp, lr}}
        sub sp, sp, #272
        mov r5, r0
        ldr r0, =0x01A54A23
        ldrb r0, [r0]
        cmp r0, #1
        beq rcp_done
        cmp r5, #0
        bne rcp_custom_entry

        ldr r9, =0x{STOCK_IQ_SNAP_BASE:08X}
        ldrb r0, [r9, #0x10]
        cmp r0, #0
        beq rcp_done
        mov r0, #0
        strb r0, [r9, #0x10]
        ldr r0, =0x01A54A25
        ldrb r0, [r0]
        ldrb r1, [r9, #0x11]
        cmp r1, r0
        bne rcp_done
        ldr r0, [r9, #0x18]
        ldr r1, [r9, #0x1C]
        cmp r0, r1
        bne rcp_done
        ldrb r7, [r9, #0x12]
        cmp r7, #0
        beq rcp_done
        bl 0x0104B1FC
        mov r6, r0
        ldr r0, [r9, #0x14]
        add r0, r0, #1
        str r0, [r9, #0x14]
        mov r8, r9
        b rcp_apply_entry

    rcp_custom_entry:
        ldr r4, =0x{RECIPE_STORE_BASE:08X}
        ldr r0, [r4, #0x00]
        ldr r1, =0x{RECIPE_BIN_MAGIC:08X}
        cmp r0, r1
        bne rcp_done
        cmp r5, #1
        blo rcp_done
        cmp r5, #7
        bhi rcp_done

        ldr r0, [r4, #0x08]
        cmp r0, #0
        bne rcp_check_mode
        mov r0, #1
        str r0, [r4, #0x08]
        ldr r0, =0x0199353C
        ldr r0, [r0]
        cmp r0, #0
        beq rcp_check_mode

        mov r0, #0
        bl 0x0114DC1C
        cmp r0, #0x41
        blt rcp_sd_try1
        cmp r0, #0x5A
        bgt rcp_sd_try1
        mov r6, r0
        bl 0x0114D490
        cmp r0, #0
        beq rcp_sd_have_drv
    rcp_sd_try1:
        mov r0, #1
        bl 0x0114DC1C
        cmp r0, #0x41
        blt rcp_check_mode
        cmp r0, #0x5A
        bgt rcp_check_mode
        mov r6, r0
        bl 0x0114D490
        cmp r0, #0
        bne rcp_check_mode

    rcp_sd_have_drv:
        add r8, sp, #240
        strb r6, [r8]
        adr r1, rcp_path_tail
        add r2, r8, #1
    rcp_cp_path:
        ldrb r0, [r1], #1
        strb r0, [r2], #1
        cmp r0, #0
        bne rcp_cp_path

        mov r0, r8
        mov r1, #0
        bl 0x0114E660
        cmp r0, #0
        beq rcp_check_mode
        mov r9, r0
        mov r1, #{RECIPE_BIN_SIZE}
        mov r2, sp
        bl 0x0114E7C0
        mov r6, r0
        mov r0, r9
        bl 0x0114E754
        cmp r6, #{RECIPE_BIN_SIZE}
        bne rcp_check_mode
        ldr r0, [sp, #0x00]
        ldr r1, =0x{RECIPE_BIN_MAGIC:08X}
        cmp r0, r1
        bne rcp_check_mode
        ldr r0, [sp, #0x04]
        cmp r0, #2
        bhi rcp_check_mode
        str r0, [r4, #0x04]
        mov r1, #0x10
    rcp_cp_entries:
        ldr r0, [sp, r1]
        str r0, [r4, r1]
        add r1, r1, #4
        cmp r1, #{RECIPE_BIN_SIZE}
        blo rcp_cp_entries

    rcp_check_mode:
        ldr r7, [r4, #0x04]
        cmp r7, #0
        beq rcp_done
        sub r0, r5, #1
        add r8, r4, #0x10
        add r8, r8, r0, lsl #5
        ldr r0, [r8, #0x10]
        tst r0, #1
        beq rcp_done

        bl 0x0104B1FC
        mov r6, r0

        ldr r9, =0x{STOCK_IQ_SNAP_BASE:08X}
        ldrb r0, [r9, #0x10]
        cmp r0, #0
        beq rcp_take_snap
        ldr r0, =0x01A54A25
        ldrb r0, [r0]
        ldrb r1, [r9, #0x11]
        cmp r0, r1
        bne rcp_take_snap
        ldr r0, [r9, #0x18]
        ldr r1, [r9, #0x1C]
        cmp r0, r1
        beq rcp_apply_entry
    rcp_take_snap:
        push {{r4, r5}}
        adr r4, rcp_tex_sps
        mov r5, #0
    snap_tex_loop:
        ldrh r0, [r4], #2
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strb r0, [r9, r5]
        add r5, r5, #1
        cmp r5, #10
        blo snap_tex_loop
        ldr r0, =0x03E9
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strb r0, [r9, #0x0A]
        ldr r0, =0x035C
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strb r0, [r9, #0x0B]
        strb r0, [r9, #0x13]
        mov r5, r0
        ldr r0, =0x035E
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strh r0, [r9, #0x0C]
        cmp r5, #11
        movhi r5, #0
        adr r4, rcp_wb_shift_r_off
        ldrb r4, [r4, r5]
        add r4, r4, #0x0400
        mov r0, r4
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strb r0, [r9, #0x0E]
        add r0, r4, #0x1A
        mov r1, #0
        mov r2, #0
        mov r3, r6
        bl 0x00FFE944
        strb r0, [r9, #0x0F]
        mov r0, #1
        strb r0, [r9, #0x10]
        ldr r0, =0x01A54A25
        ldrb r0, [r0]
        strb r0, [r9, #0x11]
        strb r7, [r9, #0x12]
        ldr r0, [r9, #0x1C]
        str r0, [r9, #0x18]
        pop {{r4, r5}}

    rcp_apply_entry:
        adr r9, rcp_tex_sps
        mov r10, #0
    rcp_tex_loop:
        ldrh r0, [r9], #2
        ldrb r1, [r8, r10]
        cmp r10, #0
        ldreq r12, rcp_grain_guard_ptr
        blxeq r12
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988
        add r10, r10, #1
        cmp r10, #10
        blo rcp_tex_loop

        cmp r7, #2
        blo rcp_applied
        ldr r0, =0x03E9
        ldrb r1, [r8, #0x0A]
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988

        ldr r0, =0x035C
        ldrb r1, [r8, #0x0B]
        mov r10, r1
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988

        cmp r5, #0
        beq rcp_chk_k_val
        cmp r10, #8
        bne rcp_set_wb_shift
    rcp_chk_k_val:
        ldrh r1, [r8, #0x0C]
        ldr r0, =2500
        cmp r1, r0
        blo rcp_set_wb_shift
        ldr r0, =0x035E
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988

    rcp_set_wb_shift:
        cmp r10, #11
        movhi r10, #0
        adr r9, rcp_wb_shift_r_off
        ldrb r10, [r9, r10]
        add r10, r10, #0x0400
        mov r0, r10
        ldrb r1, [r8, #0x0E]
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988

        add r0, r10, #0x1A
        ldrb r1, [r8, #0x0F]
        mov r2, #0
        mov r3, r6
        bl 0x00FB2988

    rcp_applied:
        cmp r5, #0
        beq rcp_done
        ldr r0, [r4, #0x0C]
        add r0, r0, #1
        str r0, [r4, #0x0C]

    rcp_done:
        add sp, sp, #272
        pop {{r4-r10, fp, pc}}
    .ltorg
    .balign 2
    rcp_tex_sps:
        .hword 0x00CA, 0x00CB, 0x036C, 0x00CD, 0x00CE, 0x03FC, 0x03FE, 0x03F6, 0x03F8, 0x036A
    rcp_grain_guard_ptr:
        .word 0xDEADBEEF
    .balign 4
    rcp_wb_shift_r_off:
        .byte 3, 8, 9, 10, 11, 12, 13, 14, 7, 4, 5, 6
    .balign 4
    rcp_path_tail:
        .byte 0x3A, 0x5C, 0x58, 0x50, 0x33, 0x52, 0x43, 0x50, 0x2E, 0x42, 0x49, 0x4E, 0x00, 0x00, 0x00, 0x00
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_rcp)] = code_rcp
    _rcp_guard_idx = code_rcp.find(struct.pack("<I", 0xDEADBEEF))
    assert _rcp_guard_idx >= 0, "Missing rcp_grain_guard_ptr placeholder"
    rcp_grain_guard_patch_addr = seg0_pc + _rcp_guard_idx
    seg0_pc = (seg0_pc + len(code_rcp) + 3) & ~3

    # hook_subprop_notify: hooked at 0x00FFE92C (`cmp r0, #1`)
    # Triggers 0x00FB04DC LiveView refresh and applies slot-linked IQ recipe (1) or restores stock snapshot (2).
    symbols["hook_subprop_notify"] = seg0_pc
    code_spn = asm.asm(
        f"""
        movw r12, #0x03D4
        cmp r5, r12
        bne done_spnotify
        ldr r12, =0x{STATE_BASE:08X}
        ldrb r2, [r12, #0x7C]
        cmp r2, #0
        beq check_rcp_pending
        mov r2, #0
        strb r2, [r12, #0x7C]
        mov r0, #1
    check_rcp_pending:
        ldrb r2, [r12, #0x3D]
        cmp r2, #0
        beq done_spnotify
        mov r3, #0
        strb r3, [r12, #0x3D]
        push {{r0-r3, r12, lr}}
        cmp r2, #2
        moveq r0, #0
        ldrbne r0, [r12, #0x3E]
        bl 0x{symbols['cfw_apply_slot_recipe']:08X}
        pop {{r0-r3, r12, lr}}
        mov r0, #1
    done_spnotify:
        cmp r0, #1
        b 0x{HOOK_SUBPROP_NOTIFY + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_spn)] = code_spn
    seg0_pc = (seg0_pc + len(code_spn) + 3) & ~3

    # Build #40 P1-6: seg0_hook_copy_custom_bank hooked at 0x0100F638 (`push {r4, r5, r6, r7, fp, lr}`)
    # When dst (r1) == 8 (loading C1..C7/BASE into live working bank), immediately invalidate snapshot + active_slot + epoch.
    symbols["seg0_hook_copy_custom_bank"] = seg0_pc
    code_cpbank = asm.asm(
        f"""
        push {{r4, r5, r6, r7, fp, lr}}
        cmp r1, #8
        bleq 0x{symbols['seg0_invalidate_bank_state']:08X}
        b 0x{HOOK_COPY_CUSTOM_BANK + 4:08X}
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(code_cpbank)] = code_cpbank
    seg0_pc = (seg0_pc + len(code_cpbank) + 3) & ~3

    # seg0_pano6524_crop_65_24: jumped from 0x01173970 + 3*4 (aspect_crop case r2 == 4 -> 24:65)
    symbols["pano6524_crop_65_24"] = seg0_pc
    c_xcrop = asm.asm(
        f"""
        mov r2, #24
        mov lr, #65
        b 0x011739C4
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_xcrop)] = c_xcrop
    seg0_pc = (seg0_pc + len(c_xcrop) + 3) & ~3

    # seg0_find222c_aspect: hooked at 0x01171FC0 (`cmp r0, #1`)
    # Prevents 0x01172044 spin trap and 0-remaining-shots fallback for asp==4 by aliasing asp=4 -> asp=2 in 0x015D222C
    symbols["seg0_find222c_aspect"] = seg0_pc
    c_f222 = asm.asm(
        """
        cmp r3, #4
        moveq r3, #2
        cmp r0, #1
        b 0x01171FC4
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_f222)] = c_f222
    seg0_pc = (seg0_pc + len(c_f222) + 3) & ~3

    # seg0_fill222c_wh: hooked at 0x01172280 (`ldrb r3, [r5, #2]`)
    # Restores true 65:24 W/H into [r4+2]/[r4+4] after 0x01172024 lookup when [r5, #6] == 4
    symbols["seg0_fill222c_wh"] = seg0_pc
    c_fill222 = asm.asm(
        """
        ldrb r2, [r5, #6]
        cmp r2, #4
        bne done_fill222c
        ldrb r2, [r5, #5]
        cmp r2, #0
        movweq r0, #6240
        movweq r1, #2304
        beq write_fill222c
        cmp r2, #1
        movweq r0, #4416
        movweq r1, #1632
        beq write_fill222c
        cmp r2, #2
        bne done_fill222c
        movw r0, #3120
        movw r1, #1152
    write_fill222c:
        strh r0, [r4, #2]
        strh r1, [r4, #4]
    done_fill222c:
        ldrb r3, [r5, #2]
        b 0x01172284
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_fill222)] = c_fill222
    seg0_pc = (seg0_pc + len(c_fill222) + 3) & ~3

    # seg0_aspect_ratio_24_65: jumped from 0x0117624C + 4*4 (0x01176238 case asp==4 -> write (24, 65) for AF engine & EXIF)
    symbols["seg0_aspect_ratio_24_65"] = seg0_pc
    c_asp2465 = asm.asm(
        """
        mov r3, #24
        strh r3, [r0]
        mov r3, #65
        strh r3, [r0, #2]
        b 0x0117627C
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_asp2465)] = c_asp2465
    seg0_pc = (seg0_pc + len(c_asp2465) + 3) & ~3

    # Build #26: Seg0 LiveView/EVF/LCD/OVF viewport aspect hooks (0x011FF10C & 0x011C21A8)
    # 1) seg0_11ff10c_pano6524: hooked at 0x011FF188 (`cmp r3, #0x11`), recognizes (24, 65) -> asp_idx=7 (preserves 17:9 at idx=4)
    symbols["seg0_11ff10c_pano6524"] = seg0_pc
    c_11ff10c = asm.asm(
        """
        cmp r3, #65
        bne not_pano6524_11ff10c
        ldrh r2, [r0]
        cmp r2, #24
        moveq r0, #7
        beq 0x011FF160
    not_pano6524_11ff10c:
        cmp r3, #0x11
        b 0x011FF18C
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_11ff10c)] = c_11ff10c
    seg0_pc = (seg0_pc + len(c_11ff10c) + 3) & ~3

    # 2) seg0_11c21f0_pano6524: hooked at 0x011C21F0 (`cmp r4, #7`), redirects asp_idx=7 to PANO6524_VIEWPORT_TABLE_BASE[disp*8 + submode]
    symbols["seg0_11c21f0_pano6524"] = seg0_pc
    c_11c21f0 = asm.asm(
        f"""
        cmp r4, #7
        bne stock_11c21f0
        add r1, r5, r0, lsl #3
        mov r2, #0x38
        movw r0, #0x{PANO6524_VIEWPORT_TABLE_BASE & 0xFFFF:04X}
        movt r0, #0x{(PANO6524_VIEWPORT_TABLE_BASE >> 16) & 0xFFFF:04X}
        mla r1, r2, r1, r0
        b 0x011C221C
    stock_11c21f0:
        cmp r4, #7
        b 0x011C21F4
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_11c21f0)] = c_11c21f0
    seg0_pc = (seg0_pc + len(c_11c21f0) + 3) & ~3

    # Build #27: NVRAM-Safe lock for 0x03B9 (UI_SETP_PIXEL) & 0x03BD (UI_SETP_ASPECT)
    # Keeps active 4:3 / 65:24 values purely in CFW RAM shadow arrays (STATE_BASE+0x100/+0x110) while
    # guaranteeing $BACKUP[bank]+0x2CB/+0x2CC (and therefore internal Flash NVRAM) ONLY ever receives
    # stock-safe values (3:2 / 16:9 / 1:1). Even hot-pulling the SD card or battery on 65:24/4:3 leaves
    # stock boot 100% healthy.
    symbols["seg0_nvram_set_03b9"] = seg0_pc
    c_set03b9 = asm.asm(
        f"""
        cmp r5, #16
        bhs skip_sh_03b9
        movw r2, #0x{SHADOW_03B9_BASE & 0xFFFF:04X}
        movt r2, #0x{(SHADOW_03B9_BASE >> 16) & 0xFFFF:04X}
        mvn r12, #0xE5000000
        cmp r4, r12
        moveq r12, #0xFF
        movne r12, r6
        strb r12, [r2, r5]
    skip_sh_03b9:
        mov r2, r6
        cmp r2, #0x00
        cmpne r2, #0x04
        moveq r2, #0x01
        cmp r2, #0x07
        cmpne r2, #0x0B
        moveq r2, #0x08
        cmp r2, #0x0E
        cmpne r2, #0x12
        moveq r2, #0x0F
        cmp r2, #0x12
        movhi r2, #0x01
        strb r2, [r3, #0x2cb]
        b 0x00FC96B8
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_set03b9)] = c_set03b9
    seg0_pc = (seg0_pc + len(c_set03b9) + 3) & ~3

    symbols["seg0_nvram_set_03bd"] = seg0_pc
    c_set03bd = asm.asm(
        f"""
        cmp r5, #16
        bhs skip_sh_03bd
        movw r2, #0x{SHADOW_03BD_BASE & 0xFFFF:04X}
        movt r2, #0x{(SHADOW_03BD_BASE >> 16) & 0xFFFF:04X}
        mvn r12, #0xE5000000
        cmp r4, r12
        moveq r12, #0xFF
        movne r12, r6
        strb r12, [r2, r5]
    skip_sh_03bd:
        mov r2, r6
        cmp r2, #1
        cmpne r2, #2
        cmpne r2, #3
        movne r2, #1
        strb r2, [r3, #0x2cc]
        b 0x00FC99B4
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_set03bd)] = c_set03bd
    seg0_pc = (seg0_pc + len(c_set03bd) + 3) & ~3

    symbols["seg0_nvram_get_03b9"] = seg0_pc
    c_get03b9 = asm.asm(
        f"""
        cmp r1, #16
        bhs stock_get_03b9
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x00]
        movw r3, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r3, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r0, r3
        bne stock_get_03b9
        add r2, r2, #0x100
        ldrb r0, [r2, r1]
        cmp r0, #0xFF
        beq stock_get_03b9
        pop {{fp, pc}}
    stock_get_03b9:
        movw r2, #0x11e0
        b 0x0100403C
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_get03b9)] = c_get03b9
    seg0_pc = (seg0_pc + len(c_get03b9) + 3) & ~3

    symbols["seg0_nvram_get_03bd"] = seg0_pc
    c_get03bd = asm.asm(
        f"""
        cmp r1, #16
        bhs stock_get_03bd
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x00]
        movw r3, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r3, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r0, r3
        bne stock_get_03bd
        add r2, r2, #0x110
        ldrb r0, [r2, r1]
        cmp r0, #0xFF
        beq stock_get_03bd
        pop {{fp, pc}}
    stock_get_03bd:
        movw r2, #0x11e0
        b 0x010040B4
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_get03bd)] = c_get03bd
    seg0_pc = (seg0_pc + len(c_get03bd) + 3) & ~3

    # Build #34/#35/#40: seg0_vprop_get hooked at 0x0100CD88 (`movw r3, #0x3b9`, default exit of 0x00FFE944 after `push {fp, lr}`)
    # Returns pure-RAM virtual properties 0x07BF (leak_mode), 0x07D0 (leak_style), 0x04DB (stamp_mode), & 0x0611 (beauty_mode)
    # without touching $BACKUP NVRAM, guarded by STATE_MAGIC.
    symbols["seg0_vprop_get"] = seg0_pc
    c_vget = asm.asm(
        f"""
        movw r12, #0x07BF
        cmp r0, r12
        movweq r1, #0x120
        beq do_vprop_read
        movw r12, #0x07D0
        cmp r0, r12
        movweq r1, #0x121
        beq do_vprop_read
        movw r12, #0x04DB
        cmp r0, r12
        movweq r1, #0x123
        beq do_vprop_read
        movw r12, #0x0611
        cmp r0, r12
        movweq r1, #0x138
        beq do_vprop_read
        movw r12, #0x04DF
        cmp r0, r12
        movweq r1, #0x139
        beq do_vprop_read
        movw r12, #0x04D7
        cmp r0, r12
        bne stock_vprop_get
        movw r1, #0x13A
    do_vprop_read:
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r0, [r2, #0x00]
        movw r3, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r3, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r0, r3
        bne vprop_ret0
        ldrb r0, [r2, r1]
        pop {{fp, pc}}
    vprop_ret0:
        mov r0, #0
        pop {{fp, pc}}
    stock_vprop_get:
        movw r3, #0x3b9
        b 0x0100CD8C
        """,
        seg0_pc,
    )
    buf[seg0_pc : seg0_pc + len(c_vget)] = c_vget
    seg0_pc = (seg0_pc + len(c_vget) + 3) & ~3
    assert seg0_pc <= SEG0_CAVE_END, f"Seg0 cave overflow: {seg0_pc:#x} > {SEG0_CAVE_END:#x}"

    # ------------------------------------------------------------------
    # 4B. Assemble Seg1 R-X Cave (0x01CE3030)
    # ------------------------------------------------------------------
    seg1_pc = SEG1_CAVE_START
    symbols["seg1_verify_lut"] = seg1_pc
    c_ver1 = asm.asm(verify_lut_asm("seg1", fast_steady=True), seg1_pc)
    buf[seg1_pc : seg1_pc + len(c_ver1)] = c_ver1
    seg1_pc = (seg1_pc + len(c_ver1) + 3) & ~3

    # Build #31/#40: cfw_sd_log_emit(tag, arg1, latch_off, latch_val) is conditionally assembled ONLY with --enable-sd-log,
    # reclaiming ~800 B of Seg1 Cave 1 headroom in default production builds.
    if enable_sd_log:
        symbols["cfw_sd_log_emit"] = seg1_pc
        code_sdlog = asm.asm(
            f"""
        push {{r4-r10, fp, lr}}
        add fp, sp, #32
        sub sp, sp, #132
        mov r4, r0
        mov r5, r1
        str r2, [sp, #120]
        str r3, [sp, #124]

        ldr r7, =0x{STATE_BASE:08X}
        ldrb r0, [r7, #0x7E]
        cmp r0, #0
        bne log_ret0_unguard
        ldr r0, [r7, #0x60]
        cmp r0, #0
        bne log_ret0_unguard
        mov r0, #1
        str r0, [r7, #0x60]

        ldr r0, =0x0199353C
        ldr r0, [r0]
        cmp r0, #0
        beq log_fail

        mov r0, #0
        bl 0x0114DC1C
        cmp r0, #0x41
        blt try_slot1
        cmp r0, #0x5A
        bgt try_slot1
        mov r6, r0
        bl 0x0114D490
        cmp r0, #0
        beq have_drive
    try_slot1:
        mov r0, #1
        bl 0x0114DC1C
        cmp r0, #0x41
        blt log_fail
        cmp r0, #0x5A
        bgt log_fail
        mov r6, r0
        bl 0x0114D490
        cmp r0, #0
        bne log_fail

    have_drive:
        add r8, sp, #8
        strb r6, [r8]
        adr r1, path_tail
        add r2, r8, #1
    copy_path:
        ldrb r0, [r1], #1
        strb r0, [r2], #1
        cmp r0, #0
        bne copy_path

        mov r0, r8
        mov r1, #2
        bl 0x0114E660
        cmp r0, #0
        beq open_create
        mov r9, r0
        mov r3, #2
        str r3, [sp]
        mov r1, #0
        mov r2, #0
        mov r3, #0
        bl 0x0114E888
        b format_line
    open_create:
        mov r0, r8
        mov r1, #1
        bl 0x0114E660
        cmp r0, #0
        beq log_fail
        mov r9, r0

    format_line:
        add r8, sp, #24
        str r4, [r8], #4

        ldr r0, =0x0052504A
        bic r1, r4, #0xFF000000
        cmp r1, r0
        beq format_jprb

        movw r0, #0x3D4D
        ldr r1, [r7, #0x00]
        bl append_kv_hex

        movw r0, #0x3D53
        ldr r1, [r7, #0x08]
        bl append_kv_hex

        movw r0, #0x3D52
        mov r1, r5
        bl append_kv_hex

        movw r0, #0x3D4C
        ldr r1, =0x{LUT_STORE_BASE:08X}
        ldr r1, [r1, #0x04]
        bl append_kv_hex

        movw r0, #0x3D50
        ldr r1, =0x{STOCK_LUT_PTR_SLOT:08X}
        ldr r1, [r1]
        bl append_kv_hex

        movw r0, #0x3D42
        ldr r1, =0x0258D31C
        ldr r1, [r1, #0x04]
        cmp r1, #0
        movw r2, #0x531C
        movt r2, #0x0259
        ldreq r1, [r2, #0x04]
        bl append_kv_hex

        movw r0, #0x3D44
        ldr r1, [r7, #0x28]
        bl append_kv_hex

        movw r0, #0x3D48
        ldr r1, [r7, #0x2C]
        bl append_kv_hex
        b format_eol

    format_jprb:
        lsr r0, r4, #24
        sub r0, r0, #0x30
        and r0, r0, #3
        add r10, r7, #0x90
        add r10, r10, r0, lsl #5
        adr r6, jprb_keys
        mov r5, #0
    jprb_kv_loop:
        ldrh r0, [r6], #2
        ldr r1, [r10, r5, lsl #2]
        bl append_kv_hex
        add r5, r5, #1
        cmp r5, #8
        blo jprb_kv_loop

    format_eol:

        mov r0, #0x20
        strb r0, [r8], #1
        strb r0, [r8], #1
        mov r0, #0x0D
        strb r0, [r8], #1
        mov r0, #0x0A
        strb r0, [r8], #1

        mov r0, r9
        mov r1, #96
        add r2, sp, #24
        bl 0x0114E824
        mov r6, r0

        mov r0, r9
        mov r1, #0
        mov r2, #0
        bl 0x0114E754
        cmp r6, #96
        bne log_fail
        cmp r0, #0
        bne log_fail

        ldr r1, [sp, #120]
        ldr r2, [sp, #124]
        str r2, [r7, r1]
        ldr r0, [r7, #0x5C]
        add r0, r0, #1
        str r0, [r7, #0x5C]
        mov r0, #0
        str r0, [r7, #0x60]
        mov r0, #1
        b log_done

    log_fail:
        mov r0, #0
        str r0, [r7, #0x60]
    log_ret0_unguard:
        mov r0, #0
    log_done:
        add sp, sp, #132
        pop {{r4-r10, fp, pc}}

    append_kv_hex:
        mov r2, #0x20
        strb r2, [r8], #1
        and r2, r0, #0xFF
        strb r2, [r8], #1
        lsr r2, r0, #8
        strb r2, [r8], #1
        mov r3, #28
    hex_loop:
        lsr r2, r1, r3
        and r2, r2, #0xF
        cmp r2, #10
        addlo r2, r2, #0x30
        addhs r2, r2, #0x37
        strb r2, [r8], #1
        subs r3, r3, #4
        bge hex_loop
        bx lr

    .ltorg
    .balign 4
    jprb_keys:
        .hword 0x3D4D, 0x3D53, 0x3D52, 0x3D4C, 0x3D50, 0x3D42, 0x3D44, 0x3D48
    path_tail:
        .byte 0x3A, 0x5C, 0x58, 0x50, 0x33, 0x43, 0x46, 0x57, 0x2E, 0x4C, 0x4F, 0x47, 0x00, 0x00, 0x00, 0x00
        """,
            seg1_pc,
        )
        buf[seg1_pc : seg1_pc + len(code_sdlog)] = code_sdlog
        seg1_pc = (seg1_pc + len(code_sdlog) + 3) & ~3

    # hook_ui_prop_visible: hooked at 0x01F06FD0 (`push {r4, r5, r6, r7, r8, sb, sl, fp, lr}`)
    # Evaluates visibility/enable state of custom menu rows 0x81..0x80+N using PRO Neg. Std (12) rules,
    # aspect rows 4:3 / 65:24, and Build #34 standalone I.Q. Light Leak rows (0x0009: 0x00E9/0x00EA, 0x07BF, 0x07D0).
    symbols["hook_ui_prop_visible"] = seg1_pc
    c_uivis = asm.asm(
        f"""
        cmp r0, #0x0009
        bne chk_leak_sub_uivis
        cmp r1, #0x0089
        cmpne r1, #0x00CF
        cmpne r1, #0x00E9
        cmpne r1, #0x00EA
        cmpne r1, #0x00ED
        cmpne r1, #0x00CE
        moveq r0, #0
        bxeq lr
    chk_leak_sub_uivis:
        movw r12, #0x07BF
        cmp r0, r12
        movwne r12, #0x0611
        cmpne r0, r12
        movwne r12, #0x04D7
        cmpne r0, r12
        bne chk_leak_style_uivis
        cmp r1, #4
        movls r0, #0
        bxls lr
    chk_leak_style_uivis:
        movw r12, #0x07D0
        cmp r0, r12
        movwne r12, #0x04DF
        cmpne r0, r12
        bne chk_stamp_uivis
        cmp r1, #3
        movls r0, #0
        bxls lr
    chk_stamp_uivis:
        movw r12, #0x04DB
        cmp r0, r12
        bne chk_aspect_uivis
        cmp r1, #7
        movls r0, #0
        bxls lr
    chk_aspect_uivis:
        movw r12, #0x03B9
        cmp r0, r12
        bne chk_film_uivis
        cmp r1, #0x00
        cmpne r1, #0x04
        moveq r1, #0x01
        beq stock_uivis
        cmp r1, #0x07
        cmpne r1, #0x0B
        moveq r1, #0x08
        beq stock_uivis
        cmp r1, #0x0E
        cmpne r1, #0x12
        moveq r1, #0x0F
        b stock_uivis
    chk_film_uivis:
        movw r12, #0x03D4
        cmp r0, r12
        bne stock_uivis
        ldr r12, =0x{STATE_BASE:08X}
        ldr r12, [r12, #0x00]
        push {{r4}}
        ldr r4, =0x{STATE_MAGIC:08X}
        cmp r12, r4
        pop {{r4}}
        bne stock_uivis
        cmp r1, #0x81
        blo stock_uivis
        ldr r12, =0x{STATE_BASE:08X}
        ldr r12, [r12, #0x04]
        add r12, r12, #0x80
        cmp r1, r12
        bhi stock_uivis
        mov r1, #12
    stock_uivis:
        push {{r4, r5, r6, r7, r8, sb, sl, fp, lr}}
        b 0x{HOOK_UI_PROP_VISIBLE + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_uivis)] = c_uivis
    seg1_pc = (seg1_pc + len(c_uivis) + 3) & ~3

    # hook_liveview_lut_gate: hooked at 0x01F1D92C (`push {r4, r5, r6, r7, r8, sb, fp, lr}`)
    # Stock 0x01F34CC8 -> 0x01F28B68 -> 0x011B721C leaves [r1, #0x20] = 0 for PRO Neg. Std (0x06)
    # when Color Chrome is OFF, skipping 3D LUT in LiveView/RAWDEV. Force [r1, #0x20] = 1 when
    # host film (0x06 / 0x0B) is active, stage bit 0x20 is requested ([r1, #0x44]), and LUT is valid.
    symbols["hook_liveview_lut_gate"] = seg1_pc
    c_lv = asm.asm(
        f"""
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne done_lv_gate
        ldrb r3, [r1, #0x5a]
        strb r3, [r12, #0x3c]
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq done_lv_gate
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi done_lv_gate
        ldrb r3, [r1, #0x5a]
        cmp r3, #0x06
        cmpne r3, #0x0B
        bne done_lv_gate
        ldrb r3, [r1, #0x143]
        cmp r3, #7
        beq done_lv_gate
        push {{lr}}
        bl 0x{symbols['seg1_verify_lut']:08X}
        pop {{lr}}
        cmp r3, #0
        bne done_lv_gate
        mov r3, #1
        strb r3, [r1, #0x20]
        strb r3, [r1, #0x42]
        ldr r3, [r12, #0x38]
        add r3, r3, #1
        str r3, [r12, #0x38]
    done_lv_gate:
        push {{r4-r9, fp, lr}}
        b 0x{HOOK_LIVEVIEW_LUT_GATE + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_lv)] = c_lv
    seg1_pc = (seg1_pc + len(c_lv) + 3) & ~3

    # hook_can_use_3dlut: hooked at 0x01F28B68 (`push {r4, r5, fp, lr}`)
    # Stock 0x01F28B68 returns 0 for PRO Neg. Std (0x06/0x0B) when Color Chrome Effect is OFF,
    # blocking 0x01F358AC -> 0x01F358CC (Still JPEG 3D LUT) and 0x01F35010 / 0x01F353FC.
    symbols["hook_can_use_3dlut"] = seg1_pc
    c_can3d = asm.asm(
        f"""
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_can_3d
        ldrb r3, [r0, #0x5a]
        strb r3, [r12, #0x3c]
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq stock_can_3d
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_can_3d
        ldrb r3, [r0, #0x5a]
        cmp r3, #0x06
        cmpne r3, #0x0B
        bne stock_can_3d
        ldrb r3, [r0, #0x143]
        cmp r3, #7
        beq stock_can_3d
        push {{lr}}
        bl 0x{symbols['seg1_verify_lut']:08X}
        pop {{lr}}
        cmp r3, #0
        bne stock_can_3d
        mov r0, #1
        bx lr
    stock_can_3d:
        push {{r4, r5, fp, lr}}
        b 0x{HOOK_CAN_USE_3DLUT + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_can3d)] = c_can3d
    seg1_pc = (seg1_pc + len(c_can3d) + 3) & ~3

    # hook_3dlut_dispatch: hooked at 0x01F286A4 (`ldrb r3, [r4, #0x5a]`)
    # Note: 0x01F362DC maps NVRAM PRO Neg. Std (0x0B) -> pipeline [r4, #0x5a] = 0x06!
    # Applies custom LUT bypass only when host slot PRO Neg. Std (0x06 / 0x0B) is active and LUT is valid;
    # otherwise restores [0x0259D31C] = STOCK_LUT_BASE so non-host film simulations stay stock.
    symbols["hook_3dlut_dispatch"] = seg1_pc
    c1 = asm.asm(
        f"""
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_3d
        ldrb r3, [r4, #0x5a]
        strb r3, [r12, #0x3c]
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq stock_3d
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_3d
        ldrb r3, [r4, #0x5a]
        cmp r3, #0x06
        cmpne r3, #0x0B
        bne stock_3d
        push {{lr}}
        bl 0x{symbols['seg1_verify_lut']:08X}
        pop {{lr}}
        cmp r3, #0
        bne stock_3d
        ldr r3, =0x{STOCK_LUT_PTR_SLOT:08X}
        str r2, [r3]
        ldr r3, [r12, #0x28]
        add r3, r3, #1
        str r3, [r12, #0x28]
        b 0x{TARGET_3DLUT_BYPASS:08X}
    stock_3d:
        ldr r2, =0x{STOCK_LUT_BASE:08X}
        ldr r3, =0x{STOCK_LUT_PTR_SLOT:08X}
        str r2, [r3]
        ldrb r3, [r4, #0x5a]
        b 0x{HOOK_3DLUT_DISPATCH + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c1)] = c1
    seg1_pc = (seg1_pc + len(c1) + 3) & ~3

    # hook_hwlut_dispatch: hooked at 0x01F28D04 (`ldrb r2, [r2, #0x5a]`)
    symbols["hook_hwlut_dispatch"] = seg1_pc
    c2 = asm.asm(
        f"""
        push {{r0, r2, r3, lr}}
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r0, =0x{STATE_MAGIC:08X}
        cmp r3, r0
        bne stock_hw
        ldr r0, [r12, #0x08]
        cmp r0, #0
        beq stock_hw
        ldr r3, [r12, #0x04]
        cmp r0, r3
        bhi stock_hw
        ldrb r3, [r2, #0x5a]
        strb r3, [r12, #0x7f]
        cmp r3, #0x06
        cmpne r3, #0x0B
        bne stock_hw
        mov r2, r0
        bl 0x{symbols['seg1_verify_lut']:08X}
        cmp r3, #0
        bne stock_hw
        ldr r3, =0x{STOCK_LUT_PTR_SLOT:08X}
        str r2, [r3]
        ldr r3, [r12, #0x2c]
        add r3, r3, #1
        str r3, [r12, #0x2c]
        pop {{r0, r2, r3, lr}}
        b 0x{TARGET_HWLUT_BYPASS:08X}
    stock_hw:
        ldr r0, =0x{STOCK_LUT_BASE:08X}
        ldr r3, =0x{STOCK_LUT_PTR_SLOT:08X}
        str r0, [r3]
        pop {{r0, r2, r3, lr}}
        ldrb r2, [r2, #0x5a]
        b 0x{HOOK_HWLUT_DISPATCH + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c2)] = c2
    seg1_pc = (seg1_pc + len(c2) + 3) & ~3

    # hook_film_menu_dispatch: hooked at 0x020B61C0 (`ldr r1, [r5, #0x21d]`)
    # Build #40 P0-2 fix: [r5, #0x21d] holds col3 (1..17 where 5 = PRO Neg. Std -> output [r4, #5] = 0x0B col2;
    # 11 = 0x0B Classic Chrome -> output 0x0D). Preserve active_slot when col3 == 5 and write 0x0B for custom slots!
    symbols["hook_film_menu_dispatch"] = seg1_pc
    sdlog_fm_asm = (
        f"""
        ldrb r0, [r12, #0x7E]
        cmp r0, #0
        bne after_menu_log
        ldr r0, [r12, #0x5C]
        cmp r0, #48
        bhs after_menu_log
        ldr r0, [r12, #0x60]
        cmp r0, #0
        bne after_menu_log
        ldr r0, [r12, #0x54]
        cmp r0, r1
        beq after_menu_log
        push {{r0-r12, lr}}
        mov r2, #0x54
        mov r3, r1
        ldr r0, =0x554E454D
        ldr r12, =0x{symbols['cfw_sd_log_emit']:08X}
        blx r12
        pop {{r0-r12, lr}}
    after_menu_log:
        """
        if enable_sd_log
        else ""
    )
    c3 = asm.asm(
        f"""
        ldr r1, [r5, #0x21d]
        ldr r12, =0x{STATE_BASE:08X}
        {sdlog_fm_asm}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_fm
        cmp r1, #0x100
        ble check_stock_fm
        sub r2, r1, #0x100
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_fm
        str r2, [r12, #0x08]
        mov r3, #0x0B
        strb r3, [r4, #5]
        b 0x020B622C
    check_stock_fm:
        cmp r1, #5
        beq stock_fm
        cmp r1, #1
        blt stock_fm
        cmp r1, #17
        bgt stock_fm
        mov r2, #0
        str r2, [r12, #0x08]
    stock_fm:
        b 0x{HOOK_FILM_MENU + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c3)] = c3
    seg1_pc = (seg1_pc + len(c3) + 3) & ~3

    # hook_exif_filmmode: hooked at 0x0209AE5C (`mov r0, #0x500`)
    symbols["hook_exif_filmmode"] = seg1_pc
    c4 = asm.asm(
        f"""
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_exif
        ldr r2, [r12, #0x08]
        cmp r2, #0
        beq stock_exif
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_exif
        add r0, r2, #0x900
        ldr r3, [r12, #0x30]
        add r3, r3, #1
        str r3, [r12, #0x30]
        b 0x0209AE88
    stock_exif:
        mov r0, #0x500
        b 0x0209AE88
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c4)] = c4
    seg1_pc = (seg1_pc + len(c4) + 3) & ~3

    # ------------------------------------------------------------------
    # 4C. Assemble Overlay RWX Cave (0x03F62000) + Compiled Halation Kernel
    # (Placed before hook_jpeg_encode_probe so seg1 trampoline knows exact entry/ctx addresses)
    # ------------------------------------------------------------------
    ovl_pc = OVERLAY_CAVE_START

    # hook_pb_filmmode_decode: hooked at 0x03D06324 (`cmp r1, #0x200`)
    # Preserve r2 on stock fallback because 0x03D06388 reads r2!
    symbols["hook_pb_filmmode_decode"] = ovl_pc
    o1 = asm.asm(
        f"""
        push {{r2}}
        ldr r12, =0x{STATE_BASE:08X}
        ldr r3, [r12, #0x00]
        ldr r2, =0x{STATE_MAGIC:08X}
        cmp r3, r2
        bne stock_pbdec
        movw r2, #0x0901
        cmp r1, r2
        blt stock_pbdec_clear
        movw r2, #0x0910
        cmp r1, r2
        bgt stock_pbdec_clear
        sub r2, r1, #0x900
        ldr r3, [r12, #0x04]
        cmp r2, r3
        bhi stock_pbdec_clear
        str r2, [r12, #0x0c]
        ldr r3, [r12, #0x34]
        add r3, r3, #1
        str r3, [r12, #0x34]
        mov r3, #6
        strb r3, [r0, #0x3a3]
        pop {{r2}}
        b 0x03D0635C
    stock_pbdec_clear:
        mov r2, #0
        str r2, [r12, #0x0c]
    stock_pbdec:
        pop {{r2}}
        cmp r1, #0x200
        b 0x{HOOK_PB_FILMD_DEC + 4:08X}
        """,
        ovl_pc,
    )
    buf[ovl_pc : ovl_pc + len(o1)] = o1
    ovl_pc = (ovl_pc + len(o1) + 3) & ~3

    # hook_pb_badge_1 & hook_pb_badge_2: hooked at 0x03612304 & 0x0361246C
    # Preserve r1, r2, r3 (coordinates/flags already staged for 0x03584858)!
    for idx_b, (h_addr, stock_ptr, tbl_off, lbl) in enumerate(
        (
            (HOOK_PB_BADGE_1, stock_pb_widget_ptr_1, 0x0000, "hook_pb_badge_1"),
            (HOOK_PB_BADGE_2, stock_pb_widget_ptr_2, WIDGET_PAGE_STRIDE, "hook_pb_badge_2"),
        )
    ):
        symbols[lbl] = ovl_pc
        ob = asm.asm(
            f"""
            push {{r1, r2, r3}}
            ldr r12, =0x{STATE_BASE:08X}
            ldr r3, [r12, #0x00]
            ldr r2, =0x{STATE_MAGIC:08X}
            cmp r3, r2
            bne stock_b{idx_b}
            ldr r2, [r12, #0x0c]
            cmp r2, #0
            beq stock_b{idx_b}
            ldr r3, [r12, #0x04]
            cmp r2, r3
            bhi stock_b{idx_b}
            sub r2, r2, #1
            mov r3, #0x{WIDGET_STRIDE:X}
            mul r2, r2, r3
            ldr r0, [r12, #0x1c]
            add r0, r0, #0x{tbl_off:X}
            add r0, r0, r2
            pop {{r1, r2, r3}}
            b 0x{h_addr + 4:08X}
        stock_b{idx_b}:
            ldr r0, =0x{stock_ptr:08X}
            pop {{r1, r2, r3}}
            b 0x{h_addr + 4:08X}
            """,
            ovl_pc,
        )
        buf[ovl_pc : ovl_pc + len(ob)] = ob
        ovl_pc = (ovl_pc + len(ob) + 3) & ~3

    # (hook_text_get & hook_text_lines relocated to Seg1 R-X Cave 1 in Build #30 to free ~330 B in OVERLAY_CAVE)

    # Icon hooks for 0xFC0000xx (film 60x30), 0xFC0001xx/02xx (dial 36x36), 0xFC0003xx..06xx (aspect badges)
    icon_bodies = {
        "hook_icon_w": f"""
            cmp r3, #0
            beq banner_w_{'{'}lbl{'}'}
            cmp r3, #3
            movlt r0, #36
            moveq r0, #150
            cmp r3, #4
            moveq r0, #72
            cmp r3, #5
            moveq r0, #80
            cmp r3, #6
            moveq r0, #136
            bx lr
        banner_w_{'{'}lbl{'}'}:
            ldr r12, =0x{STATE_BASE:08X}
            ldr r0, [r12, #0x18]
            movw r3, #0x{META_STRIDE:X}
            mla r0, r2, r3, r0
            add r0, r0, #0x0F0
            ldrh r0, [r0, #0]
            bx lr
        """,
        "hook_icon_h": f"""
            cmp r3, #0
            beq banner_h_{'{'}lbl{'}'}
            cmp r3, #3
            movlt r0, #36
            moveq r0, #42
            cmp r3, #4
            moveq r0, #36
            cmp r3, #5
            moveq r0, #48
            cmp r3, #6
            moveq r0, #32
            bx lr
        banner_h_{'{'}lbl{'}'}:
            ldr r12, =0x{STATE_BASE:08X}
            ldr r0, [r12, #0x18]
            movw r3, #0x{META_STRIDE:X}
            mla r0, r2, r3, r0
            add r0, r0, #0x0F0
            ldrh r0, [r0, #2]
            bx lr
        """,
        "hook_icon_fmt": f"""
            mov r0, #1
            bx lr
        """,
        "hook_icon_ptr": f"""
            cmp r3, #0
            beq banner_ptr_{'{'}lbl{'}'}
            cmp r3, #2
            movlt r12, #0x00
            moveq r12, #0x1C
            cmp r3, #3
            moveq r12, #0x38
            cmp r3, #4
            moveq r12, #0x50
            cmp r3, #5
            moveq r12, #0x68
            cmp r3, #6
            moveq r12, #0x80
            ldr r0, =0x{DIAL_ICON_STORE_BASE:08X}
            add r0, r0, r12
            ldr r0, [r0, r2, lsl #2]
            bx lr
        banner_ptr_{'{'}lbl{'}'}:
            ldr r12, =0x{STATE_BASE:08X}
            ldr r0, [r12, #0x18]
            movw r3, #0x{META_STRIDE:X}
            mla r0, r2, r3, r0
            add r0, r0, #0x200
            bx lr
        """,
    }
    for lbl, h_addr in (
        ("hook_icon_w", HOOK_ICON_W),
        ("hook_icon_h", HOOK_ICON_H),
        ("hook_icon_fmt", HOOK_ICON_FMT),
        ("hook_icon_ptr", HOOK_ICON_PTR),
    ):
        symbols[lbl] = ovl_pc
        body = icon_bodies[lbl].replace("{lbl}", lbl)
        oi = asm.asm(
            f"""
            lsr r3, r0, #24
            cmp r3, #0xFC
            bne stock_{lbl}
            and r2, r0, #0xFF
            cmp r2, #0
            beq ret0_{lbl}
            sub r2, r2, #1
            ubfx r3, r0, #8, #4
            cmp r3, #3
            bhs chk_asp_{lbl}
            ldr r12, =0x{STATE_BASE:08X}
            ldr r12, [r12, #0x04]
            cmp r2, r12
            bhs ret0_{lbl}
            b body_{lbl}
        chk_asp_{lbl}:
            cmp r3, #6
            bhi ret0_{lbl}
            cmp r2, #6
            bhs ret0_{lbl}
        body_{lbl}:
            {body}
        ret0_{lbl}:
            mov r0, #0
            bx lr
        stock_{lbl}:
            str fp, [sp, #-4]!
            b 0x{h_addr + 4:08X}
            """,
            ovl_pc,
        )
        buf[ovl_pc : ovl_pc + len(oi)] = oi
        ovl_pc = (ovl_pc + len(oi) + 3) & ~3

    # hook_sublcd_widget: hooked at 0x0354BFE8 (`ldr r1, [r5, #4]`)
    # When stock submits PRO Neg. Std (0x12D, while 0x12C is PRO Neg. Hi) and active_slot in 1..num_looks,
    # substitutes virtual glyph 0x400 + active_slot so diff check 0x03583360 auto-redraws.
    # Only logs film-box glyph changes (0x11E..0x130) so tiny overlay widgets (0x131/0x154) don't flood XP3CFW.LOG.
    symbols["hook_sublcd_widget"] = ovl_pc
    sdlog_sublcd_asm = (
        f"""
        ldrb r0, [r2, #0x7E]
        cmp r0, #0
        bne sublcd_check_replace
        ldr r0, [r2, #0x5C]
        cmp r0, #48
        bhs sublcd_check_replace
        ldr r0, [r2, #0x60]
        cmp r0, #0
        bne sublcd_check_replace
        ldr r0, [r2, #0x58]
        ldr r3, [r2, #0x6C]
        cmp r0, r3
        beq check_subw_log
        push {{r0-r12, lr}}
        mov r1, r0
        mov r3, r0
        mov r2, #0x6C
        ldr r0, =0x54455353
        ldr r12, =0x{symbols['cfw_sd_log_emit']:08X}
        blx r12
        pop {{r0-r12, lr}}
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
    check_subw_log:
        ldr r0, [r2, #0x5C]
        cmp r0, #12
        bhs check_shot_log
        movw r0, #0x011E
        cmp r1, r0
        blo check_shot_log
        movw r0, #0x0130
        cmp r1, r0
        bhi check_shot_log
        ldr r0, [r2, #0x50]
        cmp r0, r1
        bne do_log_subw
    check_shot_log:
        ldr r0, [r2, #0x30]
        ldr r3, [r2, #0x64]
        cmp r0, r3
        bls check_jprb_log
        push {{r0-r12, lr}}
        mov r1, r0
        mov r3, r0
        mov r2, #0x64
        ldr r0, =0x544F4853
        ldr r12, =0x{symbols['cfw_sd_log_emit']:08X}
        blx r12
        pop {{r0-r12, lr}}
    check_jprb_log:
        ldr r0, [r2, #0x80]
        ldr r3, [r2, #0x84]
        cmp r0, r3
        beq sublcd_check_replace
        push {{r0-r12, lr}}
        mov r5, r0
        mov r4, #0
    jprb_loop:
        add r6, r2, #0x90
        add r6, r6, r4, lsl #5
        ldr r0, [r6, #0x00]
        cmp r0, #0
        beq jprb_next
        ldr r0, =0x3052504A
        add r0, r0, r4, lsl #24
        mov r1, r4
        mov r2, #0x84
        mov r3, r5
        ldr r12, =0x{symbols['cfw_sd_log_emit']:08X}
        blx r12
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
    jprb_next:
        add r4, r4, #1
        cmp r4, #3
        blo jprb_loop
        pop {{r0-r12, lr}}
        b sublcd_check_replace
    do_log_subw:
        push {{r0-r12, lr}}
        mov r2, #0x50
        mov r3, r1
        ldr r0, =0x57425553
        ldr r12, =0x{symbols['cfw_sd_log_emit']:08X}
        blx r12
        pop {{r0-r12, lr}}
        """
        if enable_sd_log
        else ""
    )
    code_sublcd_w = asm.asm(
        f"""
        ldr r1, [r5, #4]
        movw r2, #0x{STATE_BASE & 0xFFFF:04X}
        movt r2, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        {sdlog_sublcd_asm}
    sublcd_check_replace:
        movw r0, #0x012D
        cmp r1, r0
        beq sublcd_host_match
        movw r0, #0x011E
        cmp r1, r0
        bne sublcd_check_other_stock
        ldrb r0, [r2, #0x3C]
        cmp r0, #0xFF
        cmpne r0, #0x06
        cmpne r0, #0x0B
        beq sublcd_host_match
        mov r0, #1
        strb r0, [r2, #0x3F]
        b stock_sublcd_widget
    sublcd_check_other_stock:
        movw r0, #0x011F
        cmp r1, r0
        blo stock_sublcd_widget
        movw r0, #0x0130
        cmp r1, r0
        bhi stock_sublcd_widget
        mov r0, #1
        strb r0, [r2, #0x3F]
        b stock_sublcd_widget
    sublcd_host_match:
        mov r0, #0
        strb r0, [r2, #0x3F]
        ldr r0, [r2, #0x00]
        movw r3, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r3, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r0, r3
        bne stock_sublcd_widget
        ldr r3, [r2, #0x08]
        cmp r3, #0
        beq stock_sublcd_widget
        ldr r0, [r2, #0x04]
        cmp r3, r0
        bhi stock_sublcd_widget
        ldr r0, [r2, #0x40]
        cmp r0, #0
        beq stock_sublcd_widget
        movw r0, #0x{SUBLCD_GLYPH_BASE:04X}
        add r1, r0, r3
        ldr r0, [r2, #0x44]
        add r0, r0, #1
        str r0, [r2, #0x44]
    stock_sublcd_widget:
        b 0x{HOOK_SUBLCD_WIDGET + 4:08X}
        """,
        ovl_pc,
    )
    buf[ovl_pc : ovl_pc + len(code_sublcd_w)] = code_sublcd_w
    ovl_pc = (ovl_pc + len(code_sublcd_w) + 3) & ~3

    # hook_sublcd_iso: hooked at 0x038EEC14 (`ldr r3, [pc, #0xa50]` inside 0x038EC89C, right after 0x038EEC10 bl #0x38f20b0 WB draw)
    # When active_slot is 1..num_looks, subprop_xlate returns 0x81..0x87 which misses every stock FilmMode
    # case in 0x038EC89C's ISO switch (falling out without drawing ISO). Route directly to 0x038EF51C
    # (White ISO 0x038F124C at Y=130..170) so custom dark filmboxes always show BOTH WB and crisp live white ISO.
    symbols["hook_sublcd_iso"] = ovl_pc
    code_sublcd_iso = asm.asm(
        f"""
        movw r3, #0x{STATE_BASE & 0xFFFF:04X}
        movt r3, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r2, [r3, #0x00]
        movw r12, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r12, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r2, r12
        bne stock_sublcd_iso
        ldr r2, [r3, #0x08]
        cmp r2, #0
        beq stock_sublcd_iso
        ldr r12, [r3, #0x04]
        cmp r2, r12
        bhi stock_sublcd_iso
        ldrb r12, [r3, #0x3F]
        cmp r12, #0
        bne stock_sublcd_iso
        b 0x038EF51C
    stock_sublcd_iso:
        ldr r3, =0x01A55328
        b 0x{HOOK_SUBLCD_ISO + 4:08X}
        """,
        ovl_pc,
    )
    buf[ovl_pc : ovl_pc + len(code_sublcd_iso)] = code_sublcd_iso
    ovl_pc = (ovl_pc + len(code_sublcd_iso) + 3) & ~3

    # Pack compiled Thumb-2 C halation kernel + LUT + light curve + HalCtx into OVERLAY_CAVE (saves ~2.3 KiB vs ARM -O2!)
    hal_code_addr = (ovl_pc + 15) & ~15
    hal_blob, hal_ctx_addr, hal_code_len, hal_entry_addr = build_halation_overlay_blob(hal_code_addr)
    ovl_pc = hal_code_addr + len(hal_blob)
    buf[hal_code_addr : ovl_pc] = hal_blob
    symbols["xpro3_halate_ycc422"] = hal_entry_addr
    symbols["hal_ctx"] = hal_ctx_addr
    symbols["hal_ctx_weak"] = HAL_CTX_WEAK_BASE
    symbols["hal_ctx_strong"] = HAL_CTX_STRONG_BASE
    hal_hdr_28 = bytes(buf[hal_ctx_addr : hal_ctx_addr + 28])
    buf[HAL_CTX_WEAK_BASE : HAL_CTX_WEAK_BASE + 36] = hal_hdr_28 + struct.pack(
        "<4H", 1, 2, 170, (195 << 8) | 67
    )
    buf[HAL_CTX_STRONG_BASE : HAL_CTX_STRONG_BASE + 36] = hal_hdr_28 + struct.pack(
        "<4H", 2, 4, 960, (90 << 8) | 67
    )

    # Build #30: Pack compiled Thumb-2 35mm Light Leak kernel into Seg1 R-X Cave 2 (0x0231A2A0..0x0231B000)
    # and optical tables + LeakCtx into LEAK_DATA_BASE/LEAK_CTX_BASE, sharing HalCtx sRGB<->linear tables!
    hal_srgb2lin, hal_l2s_fine, hal_l2s_coarse = struct.unpack_from("<3I", buf, hal_ctx_addr + 0x0C)
    leak_code_bytes, leak_entry_addr, leak_data_blob, leak_ctx_bytes = build_light_leak_blob(
        SEG1_CAVE2_START,
        LEAK_DATA_BASE,
        LEAK_CTX_BASE,
        hal_srgb2lin,
        hal_l2s_fine,
        hal_l2s_coarse,
    )
    seg1_cave2_end_used = (SEG1_CAVE2_START + len(leak_code_bytes) + 3) & ~3
    buf[SEG1_CAVE2_START : SEG1_CAVE2_START + len(leak_code_bytes)] = leak_code_bytes
    buf[LEAK_DATA_BASE : LEAK_DATA_BASE + len(leak_data_blob)] = leak_data_blob
    buf[LEAK_CTX_BASE : LEAK_CTX_BASE + len(leak_ctx_bytes)] = leak_ctx_bytes
    symbols["xpro3_light_leak_ycc422"] = leak_entry_addr
    symbols["leak_ctx"] = LEAK_CTX_BASE

    # Build #40 P1-6: seg1_hook_apply_custom_bank hooked at 0x01EE6258 (`push {r4, r5, fp, lr}`)
    # Placed in Seg1 R-X Cave 2 so both default and --enable-sd-log builds keep generous Seg1 Cave 1 headroom.
    # Covers ALL I.Q. / Fn / Q-Menu transitions across C1..C7 and BASE (including r0==7 BASE which bypasses 0x0100F638!).
    symbols["seg1_hook_apply_custom_bank"] = seg1_cave2_end_used
    code_apbank = asm.asm(
        f"""
        push {{r4, r5, fp, lr}}
        movw r4, #0x{STATE_BASE & 0xFFFF:04X}
        movt r4, #0x{(STATE_BASE >> 16) & 0xFFFF:04X}
        ldr r5, [r4, #0x00]
        movw r12, #0x{STATE_MAGIC & 0xFFFF:04X}
        movt r12, #0x{(STATE_MAGIC >> 16) & 0xFFFF:04X}
        cmp r5, r12
        bne done_apbank
        mov r5, #0
        str r5, [r4, #0x08]
        strb r5, [r4, #0x3D]
        strb r5, [r4, #0x3E]
        add r12, r4, #0x140
        strb r5, [r12, #0x10]
        ldr r5, [r12, #0x1C]
        add r5, r5, #1
        str r5, [r12, #0x1C]
    done_apbank:
        b 0x{HOOK_APPLY_CUSTOM_BANK + 4:08X}
        """,
        seg1_cave2_end_used,
    )
    buf[seg1_cave2_end_used : seg1_cave2_end_used + len(code_apbank)] = code_apbank
    seg1_cave2_end_used = (seg1_cave2_end_used + len(code_apbank) + 3) & ~3
    assert seg1_cave2_end_used <= SEG1_CAVE2_END, (
        f"Seg1 Cave 2 overflow: {seg1_cave2_end_used:#x} > {SEG1_CAVE2_END:#x}"
    )

    # Build #35: Pack compiled Thumb-2 Quartz Date & Film Stamp kernel into OVERLAY_CAVE + data blob into STAMP_DATA_BASE
    stamp_code_addr = (ovl_pc + 15) & ~15
    stamp_code_bytes, stamp_entry_addr, stamp_data_blob = build_date_stamp_blob(
        stamp_code_addr,
        STAMP_DATA_BASE,
        looks,
    )
    ovl_pc = (stamp_code_addr + len(stamp_code_bytes) + 3) & ~3
    buf[stamp_code_addr : stamp_code_addr + len(stamp_code_bytes)] = stamp_code_bytes
    buf[STAMP_DATA_BASE : STAMP_DATA_BASE + len(stamp_data_blob)] = stamp_data_blob
    symbols["xpro3_date_stamp_ycc422"] = stamp_entry_addr
    symbols["stamp_ctx"] = STAMP_DATA_BASE

    # Extra Overlay text/icon/bounds hooks so custom IDs (0xFA...... & 0xFC......) work across ALL UI metrics & draw callers
    ovl_extra_patches: list[tuple[int, int, int, str]] = []
    ovl_stub_specs = [
        ("ovl_text_cls", 0x038FBC40, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            moveq r0, #1
            bxeq lr
            cmp r3, #0xFC
            beq 0x038FBC80
            movw r3, #0x1210
            b 0x038FBC44
        """),
        ("ovl_text_lines_safe", 0x039007D4, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            beq 0x03900820
            cmp r3, #0xFC
            moveq r0, #1
            bxeq lr
            movw r3, #0x1210
            b 0x039007D8
        """),
        ("ovl_text_sp1", 0x03900498, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            moveq r0, #30
            beq 0x039004D8
            movw r3, #0x1210
            b 0x0390049C
        """),
        ("ovl_text_sp2", 0x03900524, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            moveq r0, #36
            beq 0x03900564
            movw r3, #0x1210
            b 0x03900528
        """),
        ("ovl_text_sp3", 0x039005B0, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            bne not_fa_sp3
            orr r3, r0, r0, lsr #8
            tst r3, #1
            movne r0, #48
            moveq r0, #32
            b 0x039005F0
        not_fa_sp3:
            movw r3, #0x1210
            b 0x039005B4
        """),
        ("ovl_text_height", 0x03900864, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            bne not_fa_h
            ubfx r3, r0, #8, #8
            cmp r3, #2
            cmpne r3, #3
            movweq r0, #0x05B0
            beq 0x03900874
            orr r3, r0, r0, lsr #8
            tst r3, #1
            movwne r0, #0x04B2
            movweq r0, #0x0184
            b 0x03900874
        not_fa_h:
            movw r3, #0x1210
            b 0x03900868
        """),
        ("ovl_text_flag", 0x03900964, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            moveq r0, #0
            bxeq lr
            movw r3, #0x1210
            b 0x03900968
        """),
        ("ovl_size_w_334", 0x03900334, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFC
            bne not_fc_w334
            add sp, fp, #0
            pop {fp}
            b 0x03900A6C
        not_fc_w334:
            cmp r3, #0xFA
            bne not_fa_w334
            ubfx r3, r0, #8, #8
            cmp r3, #2
            cmpne r3, #3
            movweq r0, #0x05B0
            beq 0x03900344
            orr r3, r0, r0, lsr #8
            tst r3, #1
            movwne r0, #0x04B2
            movweq r0, #0x0184
            b 0x03900344
        not_fa_w334:
            movw r3, #0x1210
            b 0x03900338
        """),
        ("ovl_size_h_3c0", 0x039003C0, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFC
            bne not_fc_h3c0
            add sp, fp, #0
            pop {fp}
            b 0x03900AC8
        not_fc_h3c0:
            cmp r3, #0xFA
            bne not_fa_h3c0
            ubfx r3, r0, #8, #8
            cmp r3, #2
            cmpne r3, #3
            movweq r0, #0x05B0
            beq 0x039003D0
            orr r3, r0, r0, lsr #8
            tst r3, #1
            movwne r0, #0x04B2
            movweq r0, #0x0184
            b 0x039003D0
        not_fa_h3c0:
            movw r3, #0x1210
            b 0x039003C4
        """),
        ("ovl_dial_h_be58", 0x0356BE58, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            beq 0x0356BE64
            movw r3, #0x1210
            b 0x0356BE5C
        """),
        ("ovl_dial_h_c158", 0x0356C158, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            beq 0x0356C164
            movw r3, #0x1210
            b 0x0356C15C
        """),
        ("ovl_text_scale", 0x039009D8, 0xE301C210, """
            lsr r12, r0, #24
            cmp r12, #0xFA
            bne not_fa_scale
            ubfx r12, r0, #8, #8
            cmp r12, #2
            cmpne r12, #3
            bne fa_non_leak_scale
            movw r12, #0xBE98
            movt r12, #0x03BF
            ldr r12, [r12]
            cmp r12, #0
            beq fa_leak_scale_100
            add r12, r12, #0x2D00
            ldr r12, [r12, #0x84]
            cmp r12, #0
            beq fa_leak_scale_100
            movw r0, #0x05B0
            mov r1, #0
            movw ip, #0x1210
            b 0x039009DC
        fa_leak_scale_100:
            mov r1, #100
            strh r1, [r2]
            strh r1, [r3]
            bx lr
        fa_non_leak_scale:
            tst r0, #1
            movne r1, #76
            moveq r1, #50
            strh r1, [r2]
            strh r1, [r3]
            bx lr
        not_fa_scale:
            movw ip, #0x1210
            b 0x039009DC
        """),
        ("ovl_guard_fa148", 0x038FA148, 0xE2452001, """
            lsr r2, r5, #24
            cmp r2, #0xFA
            beq 0x038FA15C
            sub r2, r5, #1
            b 0x038FA14C
        """),
        ("ovl_guard_faee8", 0x038FAEE8, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            beq 0x038FAEF4
            movw r3, #0x1210
            b 0x038FAEEC
        """),
        ("ovl_guard_fb1a4", 0x038FB1A4, 0xE3013210, """
            lsr r3, r7, #24
            cmp r3, #0xFA
            beq 0x038FB1B4
            movw r3, #0x1210
            b 0x038FB1A8
        """),
        ("ovl_guard_fc144", 0x038FC144, 0xE3013210, """
            ldr r2, [fp, #8]
            lsr r3, r2, #24
            cmp r3, #0xFA
            beq 0x038FC154
            movw r3, #0x1210
            b 0x038FC148
        """),
        ("ovl_guard_fccb8", 0x038FCCB8, 0xE3013210, """
            ldr r2, [fp, #8]
            lsr r3, r2, #24
            cmp r3, #0xFA
            beq 0x038FCCC8
            movw r3, #0x1210
            b 0x038FCCBC
        """),
        ("ovl_guard_06bc", 0x039006BC, 0xE3013210, """
            lsr r3, r10, #24
            cmp r3, #0xFA
            beq 0x039006CC
            movw r3, #0x1210
            b 0x039006C0
        """),
        ("ovl_guard_0c08", 0x03900C08, 0xE3013210, """
            lsr r3, r5, #24
            cmp r3, #0xFA
            beq 0x03900C14
            movw r3, #0x1210
            b 0x03900C0C
        """),
        ("ovl_guard_0cdc", 0x03900CDC, 0xE2852401, """
            lsr r2, r5, #24
            cmp r2, #0xFC
            beq 0x03900CEC
            add r2, r5, #0x1000000
            b 0x03900CE0
        """),
        ("ovl_guard_0d3c", 0x03900D3C, 0xE3013210, """
            lsr r3, r5, #24
            cmp r3, #0xFA
            beq 0x03900D48
            movw r3, #0x1210
            b 0x03900D40
        """),
        ("ovl_guard_0dcc", 0x03900DCC, 0xE2852401, """
            lsr r2, r5, #24
            cmp r2, #0xFC
            beq 0x03900DDC
            add r2, r5, #0x1000000
            b 0x03900DD0
        """),
        ("ovl_draw_81bc", 0x035481BC, 0xE3012210, """
            lsr r2, r4, #24
            cmp r2, #0xFA
            bne not_fa_81bc
            ubfx r2, r4, #8, #8
            cmp r2, #2
            cmpne r2, #3
            beq 0x035481CC
            tst r4, #1
            beq 0x03548328
            movw r2, #0x2B78
            movt r2, #0x0337
            ldrb r12, [r2, #0x11]
            orr r12, r12, #0x20
            strb r12, [r2, #0x11]
            b 0x03548328
        not_fa_81bc:
            movw r2, #0x1210
            b 0x035481C0
        """),
        ("ovl_draw_81fc", 0x035481FC, 0xE2842401, """
            lsr r2, r4, #24
            cmp r2, #0xFC
            beq 0x03548340
            cmp r2, #0xFA
            beq 0x03548224
            add r2, r4, #0x1000000
            b 0x03548200
        """),
        ("ovl_draw_8510", 0x03548510, 0xE3013210, """
            lsr r3, r4, #24
            cmp r3, #0xFA
            bne not_fa_8510
            mov r10, #1
            cmp r6, #4
            b 0x03548528
        not_fa_8510:
            movw r3, #0x1210
            b 0x03548514
        """),
        ("ovl_draw_8d0c", 0x03548D0C, 0xE3013210, """
            lsr r3, r0, #24
            cmp r3, #0xFA
            beq 0x03548D38
            movw r3, #0x1210
            b 0x03548D10
        """),
        ("ovl_draw_a070", 0x0354A070, 0xE2842401, """
            lsr r2, r4, #24
            cmp r2, #0xFC
            beq 0x0354A130
            cmp r2, #0xFA
            beq 0x0354A098
            add r2, r4, #0x1000000
            b 0x0354A074
        """),
        ("ovl_draw_a3b0", 0x0354A3B0, 0xE2842401, """
            lsr r2, r4, #24
            cmp r2, #0xFC
            beq 0x0354A3E4
            add r2, r4, #0x1000000
            b 0x0354A3B4
        """),
        ("ovl_draw_a5d8", 0x0354A5D8, 0xE3012210, """
            lsr r2, r4, #24
            cmp r2, #0xFA
            bne not_fa_a5d8
            ubfx r2, r4, #8, #8
            cmp r2, #2
            cmpne r2, #3
            beq 0x0354A5E8
            b 0x0354A748
        not_fa_a5d8:
            movw r2, #0x1210
            b 0x0354A5DC
        """),
        ("ovl_draw_a618", 0x0354A618, 0xE2842401, """
            lsr r2, r4, #24
            cmp r2, #0xFC
            beq 0x0354A760
            add r2, r4, #0x1000000
            b 0x0354A61C
        """),
        ("ovl_draw_a834", 0x0354A834, 0xE3013210, """
            lsr r3, r4, #24
            cmp r3, #0xFA
            beq 0x0354A840
            movw r3, #0x1210
            b 0x0354A838
        """),
        ("ovl_draw_ad38", 0x0354AD38, 0xE3012210, """
            lsr r2, r4, #24
            cmp r2, #0xFA
            bne not_fa_ad38
            ubfx r2, r4, #8, #8
            cmp r2, #2
            cmpne r2, #3
            beq 0x0354AD48
            b 0x0354AE88
        not_fa_ad38:
            movw r2, #0x1210
            b 0x0354AD3C
        """),
        ("ovl_draw_ad78", 0x0354AD78, 0xE2842401, """
            lsr r2, r4, #24
            cmp r2, #0xFC
            beq 0x0354AD88
            add r2, r4, #0x1000000
            b 0x0354AD7C
        """),
        ("ovl_draw_b0c8", 0x0354B0C8, 0xE3013210, """
            lsr r3, r4, #24
            cmp r3, #0xFA
            beq 0x0354B0D4
            movw r3, #0x1210
            b 0x0354B0CC
        """),
        ("ovl_draw_b378", 0x0354B378, 0xE35004FF, """
            lsr r3, r0, #24
            cmp r3, #0xFC
            bne not_fc_b378
            push {r0-r3, r12, lr}
            bl 0x03900A6C
            mov r8, r0
            ldr r0, [sp]
            bl 0x03900AC8
            mov r7, r0
            pop {r0-r3, r12, lr}
            mov sb, #0x64
            str sb, [fp, #-0x124]
            b 0x0354B388
        not_fc_b378:
            cmp r0, #0xff000000
            b 0x0354B37C
        """),
    ]
    for s_name, s_site, s_exp, s_code in ovl_stub_specs:
        symbols[s_name] = ovl_pc
        o_stub = asm.asm(s_code, ovl_pc)
        buf[ovl_pc : ovl_pc + len(o_stub)] = o_stub
        ovl_pc = (ovl_pc + len(o_stub) + 3) & ~3
        ovl_extra_patches.append((s_site, s_exp, symbols[s_name], s_name.upper()))
    # Pack Thumb-2 Density-Space Silver-Halide Grain kernel + ARM wrappers + text helpers into OVERLAY_CAVE3
    (
        grain_code_bytes,
        grain_entry_addr,
        grain_ctx_bytes,
        grain_hd_inv_bytes,
        grain_hd_fwd_bytes,
        grain_fine_bytes,
        grain_coarse_bytes,
    ) = build_grain_blob(OVERLAY_CAVE3_START)
    buf[OVERLAY_CAVE3_START : OVERLAY_CAVE3_START + len(grain_code_bytes)] = grain_code_bytes
    buf[GRAIN_CTX_BASE : GRAIN_CTX_BASE + len(grain_ctx_bytes)] = grain_ctx_bytes
    buf[GRAIN_HD_INV_BASE : GRAIN_HD_INV_BASE + len(grain_hd_inv_bytes)] = grain_hd_inv_bytes
    buf[GRAIN_HD_FWD_BASE : GRAIN_HD_FWD_BASE + len(grain_hd_fwd_bytes)] = grain_hd_fwd_bytes
    buf[GRAIN_FINE_TILE_BASE : GRAIN_FINE_TILE_BASE + len(grain_fine_bytes)] = grain_fine_bytes
    buf[GRAIN_COARSE_TILE_BASE : GRAIN_COARSE_TILE_BASE + len(grain_coarse_bytes)] = grain_coarse_bytes
    ovl3_pc = (OVERLAY_CAVE3_START + len(grain_code_bytes) + 3) & ~3
    symbols["xpro3_grain_ycc422"] = grain_entry_addr
    symbols["grain_ctx"] = GRAIN_CTX_BASE

    symbols["ovl3_grain_text"] = ovl3_pc
    c_gtxt = asm.asm(
        f"""
        cmp r1, #0
        bne gtxt_ret0
        tst r2, #1
        beq gtxt_ret0
        lsr r2, r2, #1
        ldr r12, =0x03361C14
        ldrb r12, [r12]
        cmp r2, #6
        bhs gtxt_desc
        cmp r12, #2
        ldreq r0, =0x{GRAIN_TEXT_ZH_BASE:08X}
        ldrne r0, =0x{GRAIN_TEXT_EN_BASE:08X}
        add r0, r0, r2, lsl #5
        pop {{fp, pc}}
    gtxt_desc:
        sub r2, r2, #32
        cmp r2, #5
        bhs gtxt_ret0
        cmp r12, #2
        ldreq r0, =0x{GRAIN_DESC_ZH_BASE:08X}
        ldrne r0, =0x{GRAIN_DESC_EN_BASE:08X}
        add r0, r0, r2, lsl #6
        pop {{fp, pc}}
    gtxt_ret0:
        mov r0, #0
        pop {{fp, pc}}
        """,
        ovl3_pc,
    )
    buf[ovl3_pc : ovl3_pc + len(c_gtxt)] = c_gtxt
    ovl3_pc = (ovl3_pc + len(c_gtxt) + 3) & ~3

    symbols["ovl3_grain_tlines"] = ovl3_pc
    c_gtln = asm.asm(
        """
        tst r2, #1
        moveq r0, #0
        bxeq lr
        lsr r2, r2, #1
        cmp r2, #6
        movlo r0, #1
        bxlo lr
        sub r2, r2, #32
        cmp r2, #5
        movlo r0, #1
        movhs r0, #0
        bx lr
        """,
        ovl3_pc,
    )
    buf[ovl3_pc : ovl3_pc + len(c_gtln)] = c_gtln
    ovl3_pc = (ovl3_pc + len(c_gtln) + 3) & ~3

    symbols["ovl_check_grain"] = ovl3_pc
    c_gchk = asm.asm(
        f"""
        push {{r4, lr}}
        ldr r2, =0x{STATE_BASE:08X}
        ldrb r3, [r2, #0x13A]
        cmp r3, #0
        beq grain_chk_skip
        cmp r3, #4
        bhi grain_chk_skip
        add r4, sp, #8
        sub sp, sp, #8
        ldr r1, =0x{GRAIN_CTX_BASE:08X}
        str r1, [sp, #0]
        str r3, [sp, #4]
        ldmia r4, {{r0, r1, r2, r3}}
        ldr r12, =0x{grain_entry_addr:08X}
        blx r12
        add sp, sp, #8
        ldr r2, =0x{GRAIN_CTX_BASE:08X}
        str r0, [r2, #0x10]
        cmp r0, #0
        movne r10, #1
    grain_chk_skip:
        pop {{r4, pc}}
        """,
        ovl3_pc,
    )
    buf[ovl3_pc : ovl3_pc + len(c_gchk)] = c_gchk
    ovl3_pc = (ovl3_pc + len(c_gchk) + 3) & ~3

    symbols["ovl3_set_grain_mode"] = ovl3_pc
    c_gset = asm.asm(
        f"""
        push {{r4, r5, r6, lr}}
        cmp r1, #4
        movhi r1, #0
        mov r4, r1
        ldr r5, =0x{STATE_BASE:08X}
        ldr r0, [r5, #0x00]
        ldr r12, =0x{STATE_MAGIC:08X}
        cmp r0, r12
        bne gset_done
        strb r4, [r5, #0x13A]
        ldr r12, =0x0104B1FC
        blx r12
        subs r6, r0, #0
        beq gset_done
        cmp r4, #0
        beq gset_restore
        ldrb r0, [r5, #0x13B]
        tst r0, #0x80
        bne gset_force_off
        mov r0, #0x00CA
        mov r1, #0
        mov r2, #0
        mov r3, r6
        ldr r12, =0x00FFE944
        blx r12
        cmp r0, #2
        movhi r0, #2
        orr r0, r0, #0x80
        strb r0, [r5, #0x13B]
    gset_force_off:
        mov r0, #0x00CA
        mov r1, #0
        mov r2, #0
        mov r3, r6
        ldr r12, =0x00FFE944
        blx r12
        cmp r0, #2
        beq gset_done
        mov r0, #0x00CA
        mov r1, #2
        mov r2, #0
        mov r3, r6
        ldr r12, =0x00FB2988
        blx r12
        b gset_done
    gset_restore:
        ldrb r1, [r5, #0x13B]
        tst r1, #0x80
        beq gset_done
        and r1, r1, #3
        cmp r1, #2
        movhi r1, #2
        mov r0, #0
        strb r0, [r5, #0x13B]
        mov r0, #0x00CA
        mov r2, #0
        mov r3, r6
        ldr r12, =0x00FB2988
        blx r12
    gset_done:
        mov r0, #1
        pop {{r4, r5, r6, pc}}
        """,
        ovl3_pc,
    )
    buf[ovl3_pc : ovl3_pc + len(c_gset)] = c_gset
    ovl3_pc = (ovl3_pc + len(c_gset) + 3) & ~3
    struct.pack_into("<I", buf, grain_tramp_addr, symbols["ovl3_set_grain_mode"])

    symbols["ovl3_rcp_grain_guard"] = ovl3_pc
    c_rgg = asm.asm(
        f"""
        push {{r4}}
        ldr r12, =0x{STATE_BASE:08X}
        ldr r4, [r12, #0x00]
        push {{r5}}
        ldr r5, =0x{STATE_MAGIC:08X}
        cmp r4, r5
        pop {{r5}}
        bne rgg_done
        ldrb r4, [r12, #0x13A]
        cmp r4, #0
        beq rgg_done
        cmp r1, #2
        movhi r1, #2
        orr r4, r1, #0x80
        strb r4, [r12, #0x13B]
        mov r1, #2
    rgg_done:
        pop {{r4}}
        bx lr
        """,
        ovl3_pc,
    )
    buf[ovl3_pc : ovl3_pc + len(c_rgg)] = c_rgg
    ovl3_pc = (ovl3_pc + len(c_rgg) + 3) & ~3
    struct.pack_into("<I", buf, rcp_grain_guard_patch_addr, symbols["ovl3_rcp_grain_guard"])
    assert ovl3_pc <= OVERLAY_CAVE3_END, f"Overlay cave 3 overflow: {ovl3_pc:#x} > {OVERLAY_CAVE3_END:#x}"

    # Build #31: hook_text_get & hook_text_lines placed cleanly inside OVERLAY_CAVE (Thumb-2 Halation freed +2.3 KiB!)
    symbols["hook_text_get"] = ovl_pc
    s_txt = asm.asm(
        f"""
        lsr r3, r0, #24
        cmp r3, #0xFC
        beq 0x038FBD5C
        cmp r3, #0xFA
        bne stock_tget
        and r2, r0, #0xFF
        cmp r2, #0
        beq stock_tret0
        ubfx r3, r0, #8, #8
        cmp r3, #3
        beq 0x{symbols["ovl3_grain_text"]:08X}
        cmp r3, #2
        beq check_leak_text
        cmp r3, #1
        bne check_film_text
        cmp r2, #6
        bhi stock_tret0
        cmp r1, #0
        bne stock_tret0
        sub r2, r2, #1
        ldr r0, =0x{ASPECT_TEXT_BASE:08X}
        add r0, r0, r2, lsl #5
        pop {{fp, pc}}
    check_leak_text:
        cmp r1, #0
        bne stock_tret0
        tst r2, #1
        beq stock_tret0
        lsr r2, r2, #1
        ldr r12, =0x03361C14
        ldrb r12, [r12]
        cmp r2, #31
        bhs check_beauty_desc_text
        cmp r12, #2
        ldreq r0, =0x{LEAK_TEXT_ZH_BASE:08X}
        ldrne r0, =0x{LEAK_TEXT_EN_BASE:08X}
        add r0, r0, r2, lsl #5
        pop {{fp, pc}}
    check_beauty_desc_text:
        sub r2, r2, #32
        cmp r2, #12
        bhs stock_tret0
        cmp r12, #2
        ldreq r0, =0x{BEAUTY_DESC_ZH_BASE:08X}
        ldrne r0, =0x{BEAUTY_DESC_EN_BASE:08X}
        add r0, r0, r2, lsl #6
        pop {{fp, pc}}
    check_film_text:
        sub r2, r2, #1
        lsr r3, r2, #1
        ldr r12, =0x{STATE_BASE:08X}
        ldr r0, [r12, #0x04]
        cmp r3, r0
        bhs stock_tret0
        ldr r0, [r12, #0x18]
        movw r12, #0x{META_STRIDE:X}
        mla r0, r3, r12, r0
        tst r2, #1
        beq t_name
        cmp r1, #3
        bhs stock_tret0
        lsl r1, r1, #6
        ldr r12, =0x03361C14
        ldrb r12, [r12]
        cmp r12, #2
        addeq r0, r0, #0x30
        addne r0, r0, #0x100
        add r0, r0, r1
        ldrh r2, [r0]
        cmp r2, #0
        moveq r0, #0
        pop {{fp, pc}}
    t_name:
        add r0, r0, #0x10
        pop {{fp, pc}}
    stock_tret0:
        mov r0, #0
        pop {{fp, pc}}
    stock_tget:
        movw r3, #0x1210
        b 0x{HOOK_TEXT_GET + 4:08X}
        """,
        ovl_pc,
    )
    buf[ovl_pc : ovl_pc + len(s_txt)] = s_txt
    ovl_pc = (ovl_pc + len(s_txt) + 3) & ~3

    symbols["hook_text_lines"] = ovl_pc
    s_tlines = asm.asm(
        f"""
        lsr r3, r0, #24
        cmp r3, #0xFA
        bne stock_tl
        and r2, r0, #0xFF
        cmp r2, #0
        moveq r0, #0
        bxeq lr
        ubfx r3, r0, #8, #8
        cmp r3, #3
        beq 0x{symbols["ovl3_grain_tlines"]:08X}
        cmp r3, #2
        bne chk_asp_tlines
        tst r2, #1
        moveq r0, #0
        bxeq lr
        lsr r2, r2, #1
        cmp r2, #31
        movlo r0, #1
        bxlo lr
        sub r2, r2, #32
        cmp r2, #12
        movlo r0, #1
        movhs r0, #0
        bx lr
    chk_asp_tlines:
        cmp r3, #1
        bne check_film_tlines
        cmp r2, #6
        movls r0, #1
        movhi r0, #0
        bx lr
    check_film_tlines:
        sub r2, r2, #1
        tst r2, #1
        moveq r0, #1
        bxeq lr
        lsr r3, r2, #1
        ldr r12, =0x{STATE_BASE:08X}
        ldr r0, [r12, #0x04]
        cmp r3, r0
        movhs r0, #0
        bxhs lr
        ldr r0, [r12, #0x18]
        movw r12, #0x{META_STRIDE:X}
        mla r0, r3, r12, r0
        ldr r12, =0x03361C14
        ldrb r12, [r12]
        cmp r12, #2
        addeq r0, r0, #0xB0
        addne r0, r0, #0x180
        ldrh r1, [r0]
        cmp r1, #0
        movne r0, #3
        moveq r0, #2
        bx lr
    stock_tl:
        str fp, [sp, #-4]!
        b 0x{HOOK_TEXT_LINES + 4:08X}
        """,
        ovl_pc,
    )
    buf[ovl_pc : ovl_pc + len(s_tlines)] = s_tlines
    ovl_pc = (ovl_pc + len(s_tlines) + 3) & ~3

    # Build #37: Pack Thumb-2 Portrait Beauty & Slim kernel across OVERLAY_CAVE2 (.text.main + ARM dispatcher) & OVERLAY_CAVE (.text.skin)
    beauty_skin_addr = (ovl_pc + 15) & ~15
    beauty_main_addr = OVERLAY_CAVE2_START
    beauty_main_bytes, beauty_skin_bytes, beauty_entry_addr, beauty_ctx_bytes = build_beauty_slim_blob(
        beauty_main_addr,
        beauty_skin_addr,
    )
    ovl_pc = (beauty_skin_addr + len(beauty_skin_bytes) + 3) & ~3
    assert ovl_pc <= OVERLAY_CAVE_END, f"Overlay cave overflow: {ovl_pc:#x} > {OVERLAY_CAVE_END:#x}"
    buf[beauty_skin_addr : beauty_skin_addr + len(beauty_skin_bytes)] = beauty_skin_bytes
    buf[beauty_main_addr : beauty_main_addr + len(beauty_main_bytes)] = beauty_main_bytes
    buf[BEAUTY_CTX_BASE : BEAUTY_CTX_BASE + len(beauty_ctx_bytes)] = beauty_ctx_bytes
    ovl2_pc = (beauty_main_addr + len(beauty_main_bytes) + 3) & ~3
    symbols["xpro3_beauty_slim_ycc422"] = beauty_entry_addr
    symbols["beauty_ctx"] = BEAUTY_CTX_BASE

    # ARM wrapper inside OVERLAY_CAVE2 called from hook_jpeg_encode_probe (saves ~60 B in tight Seg1 Cave 1!)
    symbols["ovl_check_beauty_slim"] = ovl2_pc
    c_bchk = asm.asm(
        f"""
        push {{r4, lr}}
        ldr r2, =0x{STATE_BASE:08X}
        ldrb r3, [r2, #0x138]
        cmp r3, #0
        beq beauty_chk_skip
        cmp r3, #4
        bhi beauty_chk_skip
        ldr r12, [sp, #44]
        add r4, sp, #8
        sub sp, sp, #16
        ldr r1, =0x{BEAUTY_CTX_BASE:08X}
        str r1, [sp, #0]
        str r3, [sp, #4]
        str r12, [sp, #8]
        ldmia r4, {{r0, r1, r2, r3}}
        ldr r12, =0x{beauty_entry_addr:08X}
        blx r12
        add sp, sp, #16
        ldr r2, =0x{STATE_BASE:08X}
        str r0, [r2, #0x13C]
        cmp r0, #0
        movne r10, #1
    beauty_chk_skip:
        pop {{r4, pc}}
        """,
        ovl2_pc,
    )
    buf[ovl2_pc : ovl2_pc + len(c_bchk)] = c_bchk
    ovl2_pc = (ovl2_pc + len(c_bchk) + 3) & ~3
    assert ovl2_pc <= OVERLAY_CAVE2_END, f"Overlay cave 2 overflow: {ovl2_pc:#x} > {OVERLAY_CAVE2_END:#x}"

    # seg1_clip_letterbox: Build #32 shared symmetric digital-black letterbox/pillarbox clipper for
    # 160x120 Thumb & 640x480 Screennail (leaves full-res >= 2080 untouched in 2 insns).
    # In: r0=ycc_addr, r1=w_px, r2=h_px, r3=stride -> Out: r0=ycc_eff, r1=w_eff, r2=h_eff (r3 preserved)
    symbols["seg1_clip_letterbox"] = seg1_pc
    c_clip = asm.asm(
        """
        cmp r1, #640
        bxhi lr
        cmp r2, #64
        bxlo lr
        push {r4-r11, lr}
        lsr r11, r1, #5
        lsl r11, r11, #2
        lsr r7, r1, #4
        lsl r7, r7, #2
        add r4, r0, r11
        mov r5, r3
        lsr r6, r2, #1
        bl scan_bar_arm
        cmp r8, #0
        beq try_pillarbox
        mov r10, r8
        sub r9, r2, #1
        mla r4, r9, r3, r0
        add r4, r4, r11
        rsb r5, r3, #0
        bl scan_bar_arm
        cmp r8, r10
        movhi r8, r10
        cmp r8, #0
        beq try_pillarbox
        add r9, r8, r8, lsl #2
        lsl r9, r9, #1
        add r10, r2, r2, lsl #1
        cmp r9, r10
        bhi try_pillarbox
        mla r0, r8, r3, r0
        sub r2, r2, r8, lsl #1
        pop {r4-r11, pc}
    try_pillarbox:
        lsr r9, r2, #4
        mul r11, r9, r3
        lsr r9, r2, #3
        mul r7, r9, r3
        add r4, r0, r11
        mov r5, #4
        lsr r6, r1, #2
        bl scan_bar_arm
        cmp r8, #0
        popeq {r4-r11, pc}
        mov r10, r8
        sub r9, r1, #2
        add r4, r0, r11
        add r4, r4, r9, lsl #1
        mvn r5, #3
        bl scan_bar_arm
        cmp r8, r10
        movhi r8, r10
        cmp r8, #0
        popeq {r4-r11, pc}
        lsl r9, r8, #2
        cmp r9, r1, lsr #1
        pophi {r4-r11, pc}
        add r0, r0, r9
        sub r1, r1, r9
        pop {r4-r11, pc}
    scan_bar_arm:
        push {r9, r10, r11}
        mov r8, #0
    sb_outer:
        cmp r8, r6
        bhs sb_done
        mov r9, r4
        mov r10, #8
    sb_inner:
        ldr r12, [r9]
        and r11, r12, #0xFF
        cmp r11, #2
        bhi sb_done
        ubfx r11, r12, #8, #8
        cmp r11, #2
        bhi sb_done
        ubfx r11, r12, #16, #8
        sub r11, r11, #126
        cmp r11, #4
        bhi sb_done
        ubfx r11, r12, #24, #8
        sub r11, r11, #126
        cmp r11, #4
        bhi sb_done
        add r9, r9, r7
        subs r10, r10, #1
        bne sb_inner
        add r4, r4, r5
        add r8, r8, #1
        b sb_outer
    sb_done:
        pop {r9, r10, r11}
        bx lr
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_clip)] = c_clip
    seg1_pc = (seg1_pc + len(c_clip) + 3) & ~3

    # hook_jpeg_encode_probe: hooked at 0x02023AA8 (`ldrb r3, [r8]`) inside 0x02023904
    # Guards r8/r6/ycc, latches ONE per-shot Light Leak seed across 160/640/RAF/Main, clips playback letterbox/pillarbox,
    # applies real red halation on Slots 1&2, then applies 35mm Photochemical Light Leak when enabled, and flushes DCache.
    symbols["hook_jpeg_encode_probe"] = seg1_pc
    c_jprb = asm.asm(
        f"""
        push {{r0-r12, lr}}
        cmp r8, #0x01000000
        blo skip_jprb_probe
        cmp r8, #0x40000000
        bhs skip_jprb_probe
        cmp r5, #0x01000000
        blo skip_jprb_probe
        cmp r5, #0x40000000
        bhs skip_jprb_probe
        ldrb r0, [r5, #0x619]
        cmp r0, #0
        bne skip_jprb_probe
        ldr r7, =0x{STATE_BASE:08X}
        ldr r3, [r7, #0x80]
        add r3, r3, #1
        str r3, [r7, #0x80]
        ldrb r4, [r8, #0]
        ldrb r5, [r8, #1]
        ldrb r0, [r7, #0x122]
        mov r1, #0
        cmp r0, #0
        moveq r1, #1
        cmp r5, #2
        bne chk_jpg_roll
        cmp r0, #2
        moveq r1, #1
        cmp r4, #1
        moveq r1, #1
        b chk_roll_done
    chk_jpg_roll:
        cmp r4, #1
        bne chk_roll_done
        cmp r0, #3
        moveq r1, #1
    chk_roll_done:
        cmp r1, #0
        beq update_shot_phase
        ldr r0, [r7, #0x124]
        eor r0, r0, r3, lsl #7
        ldr r1, =0x9E3779B9
        add r0, r0, r1
        ror r0, r0, #13
        str r0, [r7, #0x124]
    update_shot_phase:
        cmp r5, #2
        bne phase_jpg
        cmp r4, #0
        moveq r0, #2
        movne r0, #1
        b store_shot_phase
    phase_jpg:
        cmp r4, #0
        moveq r0, #0
        movne r0, #3
    store_shot_phase:
        strb r0, [r7, #0x122]
        cmp r4, #2
        movhi r1, #2
        movls r1, r4
        add r7, r7, #0x90
        add r7, r7, r1, lsl #5
        orr r0, r4, r5, lsl #8
        orr r0, r0, r3, lsl #16
        str r0, [r7, #0x00]
        str r6, [r7, #0x04]
        ldr r0, =0xDEAD0002
        str r0, [r7, #0x08]
        str r0, [r7, #0x0C]
        str r0, [r7, #0x10]
        str r0, [r7, #0x14]
        str r0, [r7, #0x18]
        str r0, [r7, #0x1C]
        cmp r6, #0x01000000
        blo skip_jprb_probe
        cmp r6, #0x40000000
        bhs skip_jprb_probe
        ldr r0, [r6, #0x04]
        str r0, [r7, #0x04]
        ldr r1, [r6, #0x08]
        str r1, [r7, #0x08]
        ldr r1, [r6, #0x0C]
        str r1, [r7, #0x0C]
        ldr r9, [r6, #0x10]
        str r9, [r7, #0x10]
        ldr r5, [r6, #0x14]
        str r5, [r7, #0x14]
        tst r0, #3
        bne skip_jprb_probe
        tst r1, #3
        bne skip_jprb_probe
        tst r9, #3
        bne skip_jprb_probe
        cmp r0, #0x01000000
        blo skip_jprb_probe
        cmp r0, #0xF0000000
        bhs skip_jprb_probe
        cmp r5, #48
        blo skip_jprb_probe
        cmp r9, #128
        blo skip_jprb_probe
        cmp r1, r9
        blo skip_jprb_probe
        mov r3, r1
        mov r2, r5
        lsr r1, r9, #1
        bl 0x{symbols["seg1_clip_letterbox"]:08X}
        push {{r0, r1, r2, r3}}
        mov r10, #0
        mov r3, #0
        str r3, [r7, #0x1C]
        cmp r4, #2
        bhi hal_sample_post
        ldr r2, =0x{STATE_BASE:08X}
        ldr r3, [r2, #0x00]
        ldr r12, =0x{STATE_MAGIC:08X}
        cmp r3, r12
        bne hal_sample_post
        ldr r12, =0x{symbols["ovl_check_beauty_slim"]:08X}
        blx r12
        ldr r2, =0x{STATE_BASE:08X}
        ldrb r1, [r2, #0x139]
        cmp r1, #1
        beq check_light_leak
        cmp r1, #2
        beq hal_use_weak
        cmp r1, #3
        beq hal_use_strong
        cmp r1, #0
        bne check_light_leak
        ldr r3, [r2, #0x08]
        cmp r3, #1
        cmpne r3, #2
        bne check_light_leak
        ldr r12, [sp, #36]
        ldrb r12, [r12, #0x5C4]
        cmp r12, #0x0B
        bne check_light_leak
        ldr r12, =0x{hal_ctx_addr:08X}
        b hal_do_call
    hal_use_weak:
        ldr r12, =0x{HAL_CTX_WEAK_BASE:08X}
        b hal_do_call
    hal_use_strong:
        ldr r12, =0x{HAL_CTX_STRONG_BASE:08X}
    hal_do_call:
        ldmia sp, {{r0, r1, r2, r3}}
        sub sp, sp, #8
        str r12, [sp, #0]
        ldr r12, =0x{hal_entry_addr:08X}
        blx r12
        add sp, sp, #8
        str r0, [r7, #0x1C]
        cmp r0, #0
        movne r10, #1
    check_light_leak:
        ldr r2, =0x{STATE_BASE:08X}
        ldrb r3, [r2, #0x120]
        cmp r3, #0
        beq check_date_stamp
        cmp r3, #4
        bhi check_date_stamp
        ldrb r12, [r2, #0x121]
        and r12, r12, #3
        ldr r0, [r2, #0x124]
        sub sp, sp, #16
        ldr r1, =0x{LEAK_CTX_BASE:08X}
        str r1, [sp, #0]
        str r3, [sp, #4]
        str r12, [sp, #8]
        str r0, [sp, #12]
        add r12, sp, #16
        ldmia r12, {{r0, r1, r2, r3}}
        ldr r12, =0x{leak_entry_addr:08X}
        blx r12
        add sp, sp, #16
        ldr r2, =0x{STATE_BASE:08X}
        str r0, [r2, #0x12C]
        cmp r0, #0
        beq check_date_stamp
        ldr r1, [r2, #0x128]
        add r1, r1, #1
        str r1, [r2, #0x128]
        mov r10, #1
    check_date_stamp:
        ldr r12, =0x{symbols["ovl_check_grain"]:08X}
        blx r12
        ldr r2, =0x{STATE_BASE:08X}
        ldrb r3, [r2, #0x123]
        cmp r3, #0
        beq maybe_dcache_flush
        cmp r3, #7
        bhi maybe_dcache_flush
        ldr r12, [sp, #36]
        ldr r0, [r2, #0x08]
        sub sp, sp, #16
        ldr r1, =0x{STAMP_DATA_BASE:08X}
        str r1, [sp, #0]
        str r3, [sp, #4]
        str r12, [sp, #8]
        str r0, [sp, #12]
        add r12, sp, #16
        ldmia r12, {{r0, r1, r2, r3}}
        ldr r12, =0x{stamp_entry_addr:08X}
        blx r12
        add sp, sp, #16
        ldr r2, =0x{STATE_BASE:08X}
        str r0, [r2, #0x134]
        cmp r0, #0
        beq maybe_dcache_flush
        ldr r1, [r2, #0x130]
        add r1, r1, #1
        str r1, [r2, #0x130]
        mov r10, #1
    maybe_dcache_flush:
        cmp r10, #0
        beq hal_sample_post
        mov r0, #0
        mov r1, #0
        ldr r12, =0x00058C7C
        blx r12
    hal_sample_post:
        add sp, sp, #16
        ldr r0, [r6, #0x04]
        ldr r1, [r6, #0x0C]
        ldr r4, [r6, #0x10]
        ldr r5, [r6, #0x14]
        lsr r5, r5, #1
        mul r1, r5, r1
        lsr r4, r4, #1
        bic r4, r4, #3
        add r0, r0, r1
        add r4, r0, r4
        ldr r0, [r4, #0x00]
        str r0, [r7, #0x18]
    skip_jprb_probe:
        pop {{r0-r12, lr}}
        ldrb r3, [r8]
        b 0x{HOOK_JPEG_ENCODE + 4:08X}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_jprb)] = c_jprb
    seg1_pc = (seg1_pc + len(c_jprb) + 3) & ~3

    # seg1_pano6524_bucket: hooked at 0x020E2D64 (`mov r0, #1`) inside screennail bucket selector 0x020E2BF4
    symbols["seg1_pano6524_bucket"] = seg1_pc
    c_xbkt = asm.asm(
        """
        ldr r2, =0x0002B000
        cmp r3, r2
        movhs r0, #5
        movlo r0, #1
        pop {r4, r5, fp, pc}
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_xbkt)] = c_xbkt
    seg1_pc = (seg1_pc + len(c_xbkt) + 3) & ~3

    # seg1_2043efc_pan: hooked at 0x02043EFC (`b 0x02043FC4`) inside LV/ISP crop switch when asp == 4
    symbols["seg1_2043efc_pan"] = seg1_pc
    c_2043 = asm.asm(
        """
        cmp r3, #4
        bne 0x02043FC4
        ldr r2, [fp, #-0x3c]
        movw r1, #12099
        mul r3, r2, r1
        lsr r3, r3, #15
        str r3, [fp, #-0x38]
        str r2, [fp, #-0x34]
        b 0x02044020
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_2043)] = c_2043
    seg1_pc = (seg1_pc + len(c_2043) + 3) & ~3

    # seg1_bottom_bar_aspect: hooked at 0x035A1874 (`cmp r3, #3`) for "WxH (XXM)" bottom status bar
    # Preserves r1! Sets r7=W, r6=H and jumps to 0x035A18BC for 4:3 (r2==0) and PAN (r2==4) across L/M/S (r3=0..2)
    symbols["seg1_bottom_bar_aspect"] = seg1_pc
    c_bbar = asm.asm(
        """
        cmp r3, #2
        bhi stock_bbar
        cmp r2, #0
        beq bbar_4_3
        cmp r2, #4
        beq bbar_pan
    stock_bbar:
        cmp r3, #3
        b 0x035A1878
    bbar_4_3:
        cmp r3, #0
        moveq r6, #4160
        movweq r7, #5536
        beq 0x035A18BC
        cmp r3, #1
        movweq r6, #2944
        movweq r7, #3920
        beq 0x035A18BC
        movw r6, #2080
        movw r7, #2768
        b 0x035A18BC
    bbar_pan:
        cmp r3, #0
        movweq r6, #2304
        movweq r7, #6240
        beq 0x035A18BC
        cmp r3, #1
        movweq r6, #1632
        movweq r7, #4416
        beq 0x035A18BC
        movw r6, #1152
        movw r7, #3120
        b 0x035A18BC
        """,
        seg1_pc,
    )
    buf[seg1_pc : seg1_pc + len(c_bbar)] = c_bbar
    seg1_pc = (seg1_pc + len(c_bbar) + 3) & ~3

    # Build #25: 65:24 (asp==4) still capture/save crash fixes (0x020B0E80, RECFDI 0x02080600/A20/A38/B38, 0x0207FA70, 0x0201693C)
    seg1_pano6524_save_specs = [
        ("seg1_20b0e80_pano6524", """
            mov r3, #24
            strh r3, [r4, #0x14]
            mov r3, #65
            strh r3, [r4, #0x16]
            b 0x020B0F78
        """),
        ("seg1_recfdi_600", """
            cmp r1, #4
            moveq r1, #2
            movw r3, #0x9994
            b 0x02080604
        """),
        ("seg1_recfdi_a20", """
            cmp r1, #4
            moveq r1, #2
            cmp r1, #3
            b 0x02080A24
        """),
        ("seg1_recfdi_a38", """
            cmp r2, #4
            moveq r2, #2
            cmp r2, #3
            b 0x02080A3C
        """),
        ("seg1_recfdi_b38", """
            cmp r3, #4
            moveq r3, #2
            movw r2, #0x9994
            b 0x02080B3C
        """),
        ("seg1_207fa70_pano6524", """
            ldr ip, [r1, #0x10]
            lsr r6, ip, #1
            movw r3, #0xE85F
            movt r3, #0x5E85
            umull r3, r0, r6, r3
            b 0x0207FAE8
        """),
        ("seg1_201693c_pano6524", """
            cmp r0, #4
            moveq r3, #2
            beq 0x0201698C
            mov r0, #0
            b 0x0201696C
        """),
        ("seg1_1ff95b0_erf", f"""
            cmp sb, #0
            moveq r3, #0
            beq do_erf_ext
            cmp sb, #4
            moveq r3, #1
            beq do_erf_ext
            cmp sb, #2
            b 0x01FF95B4
        do_erf_ext:
            add r2, r3, r8, lsl #1
            lsl r2, r2, #5
            movw r1, #0x{ERF_VG_EXT_BASE & 0xFFFF:04X}
            movt r1, #0x{(ERF_VG_EXT_BASE >> 16) & 0xFFFF:04X}
            add r3, r1, r2
            b 0x01FF96AC
        """),
    ]
    for s_name, s_code in seg1_pano6524_save_specs:
        symbols[s_name] = seg1_pc
        s_blob = asm.asm(s_code, seg1_pc)
        buf[seg1_pc : seg1_pc + len(s_blob)] = s_blob
        seg1_pc = (seg1_pc + len(s_blob) + 3) & ~3
    assert seg1_pc <= SEG1_CAVE_END, f"Seg1 cave overflow: {seg1_pc:#x} > {SEG1_CAVE_END:#x}"

    # ------------------------------------------------------------------
    # 5. Install verified 4-byte branch hooks at original call sites
    # ------------------------------------------------------------------
    patches = [
        (HOOK_GET_LUT_PTR, 0xE52DB004, symbols["hook_get_lut_ptr"], "HOOK_GET_LUT_PTR"),
        (HOOK_COPY_LUT, 0xE52DB004, symbols["hook_copy_lut"], "HOOK_COPY_LUT"),
        (HOOK_COLORDOTLCD_GLYPH, 0xE2432001, symbols["hook_colordotlcd_glyph"], "HOOK_COLORDOTLCD_GLYPH"),
        (HOOK_SUBPROP_XLATE, 0xE92D48F0, symbols["hook_subprop_xlate"], "HOOK_SUBPROP_XLATE"),
        (HOOK_SUBPROP_SET, 0xE92D48F0, symbols["hook_subprop_set"], "HOOK_SUBPROP_SET"),
        (HOOK_SUBPROP_NOTIFY, 0xE3500001, symbols["hook_subprop_notify"], "HOOK_SUBPROP_NOTIFY"),
        (HOOK_UI_PROP_VISIBLE, 0xE92D4FF0, symbols["hook_ui_prop_visible"], "HOOK_UI_PROP_VISIBLE"),
        (HOOK_APPLY_CUSTOM_BANK, 0xE92D4830, symbols["seg1_hook_apply_custom_bank"], "HOOK_APPLY_CUSTOM_BANK"),
        (HOOK_COPY_CUSTOM_BANK, 0xE92D48F0, symbols["seg0_hook_copy_custom_bank"], "HOOK_COPY_CUSTOM_BANK"),
        (HOOK_LIVEVIEW_LUT_GATE, 0xE92D4BF0, symbols["hook_liveview_lut_gate"], "HOOK_LIVEVIEW_LUT_GATE"),
        (HOOK_CAN_USE_3DLUT, 0xE92D4830, symbols["hook_can_use_3dlut"], "HOOK_CAN_USE_3DLUT"),
        (HOOK_3DLUT_DISPATCH, 0xE5D4305A, symbols["hook_3dlut_dispatch"], "HOOK_3DLUT_DISPATCH"),
        (HOOK_HWLUT_DISPATCH, 0xE5D2205A, symbols["hook_hwlut_dispatch"], "HOOK_HWLUT_DISPATCH"),
        (HOOK_FILM_MENU, 0xE595121D, symbols["hook_film_menu_dispatch"], "HOOK_FILM_MENU"),
        (HOOK_EXIF_PRONEG_STD, 0xE3A00C05, symbols["hook_exif_filmmode"], "HOOK_EXIF_PRONEG_STD"),
        (HOOK_PB_FILMD_DEC, 0xE3510C02, symbols["hook_pb_filmmode_decode"], "HOOK_PB_FILMD_DEC"),
        (HOOK_PB_BADGE_1, 0xE59F083C, symbols["hook_pb_badge_1"], "HOOK_PB_BADGE_1"),
        (HOOK_PB_BADGE_2, 0xE59F06E8, symbols["hook_pb_badge_2"], "HOOK_PB_BADGE_2"),
        (HOOK_TEXT_GET, 0xE3013210, symbols["hook_text_get"], "HOOK_TEXT_GET"),
        (HOOK_TEXT_LINES, 0xE52DB004, symbols["hook_text_lines"], "HOOK_TEXT_LINES"),
        (HOOK_ICON_W, 0xE52DB004, symbols["hook_icon_w"], "HOOK_ICON_W"),
        (HOOK_ICON_H, 0xE52DB004, symbols["hook_icon_h"], "HOOK_ICON_H"),
        (HOOK_ICON_FMT, 0xE52DB004, symbols["hook_icon_fmt"], "HOOK_ICON_FMT"),
        (HOOK_ICON_PTR, 0xE52DB004, symbols["hook_icon_ptr"], "HOOK_ICON_PTR"),
        (HOOK_SUBLCD_WIDGET, 0xE5951004, symbols["hook_sublcd_widget"], "HOOK_SUBLCD_WIDGET"),
        (HOOK_SUBLCD_ISO, 0xE59F3A50, symbols["hook_sublcd_iso"], "HOOK_SUBLCD_ISO"),
        (HOOK_JPEG_ENCODE, 0xE5D83000, symbols["hook_jpeg_encode_probe"], "HOOK_JPEG_ENCODE"),
        (0x020E2D64, 0xE3A00001, symbols["seg1_pano6524_bucket"], "PANO6524_BUCKET5"),
        (0x01171FC0, 0xE3500001, symbols["seg0_find222c_aspect"], "FIND222C_ASPECT"),
        (0x01172280, 0xE5D53002, symbols["seg0_fill222c_wh"], "FILL222C_WH"),
        (0x02043E80, 0xEAFFFFFE, 0x02043E84, "BYPASS_2043E80_TRAP"),
        (0x02043EFC, 0xEA000030, symbols["seg1_2043efc_pan"], "HOOK_2043EFC_PAN"),
        (0x02044700, 0xEAFFFFFE, 0x020449C0, "BYPASS_2044700_TRAP"),
        (0x035A1874, 0xE3530003, symbols["seg1_bottom_bar_aspect"], "HOOK_BOTTOM_BAR_ASPECT"),
        (0x020B0E80, 0xEA000037, symbols["seg1_20b0e80_pano6524"], "HOOK_20B0E80_PANO6524_HDR"),
        (0x02080600, 0xE3093994, symbols["seg1_recfdi_600"], "HOOK_RECFDI_600"),
        (0x02080A20, 0xE3510003, symbols["seg1_recfdi_a20"], "HOOK_RECFDI_A20"),
        (0x02080A38, 0xE3520003, symbols["seg1_recfdi_a38"], "HOOK_RECFDI_A38"),
        (0x02080B38, 0xE3092994, symbols["seg1_recfdi_b38"], "HOOK_RECFDI_B38"),
        (0x02020264, 0xEAFFFFFE, 0x0202028C, "BYPASS_2020264_DATESTAMP_TRAP"),
        (0x02016968, 0xE3A00000, symbols["seg1_201693c_pano6524"], "HOOK_201693C_PANO6524"),
        (0x011FF188, 0xE3530011, symbols["seg0_11ff10c_pano6524"], "HOOK_11FF10C_PANO6524_RATIO"),
        (0x011C21F0, 0xE3540007, symbols["seg0_11c21f0_pano6524"], "HOOK_11C21F0_PANO6524_VIEWPORT"),
        (0x01FF95B0, 0xE3590002, symbols["seg1_1ff95b0_erf"], "HOOK_1FF95B0_ERF_ASPECT"),
        (0x00FC96B4, 0xE5C362CB, symbols["seg0_nvram_set_03b9"], "HOOK_NVRAM_SAFE_SET_03B9"),
        (0x00FC99B0, 0xE5C362CC, symbols["seg0_nvram_set_03bd"], "HOOK_NVRAM_SAFE_SET_03BD"),
        (0x01004038, 0xE30121E0, symbols["seg0_nvram_get_03b9"], "HOOK_NVRAM_SAFE_GET_03B9"),
        (0x010040B0, 0xE30121E0, symbols["seg0_nvram_get_03bd"], "HOOK_NVRAM_SAFE_GET_03BD"),
        (0x0100CD88, 0xE30033B9, symbols["seg0_vprop_get"], "HOOK_VPROP_GET_LEAK"),
    ] + ovl_extra_patches
    for src, exp, dst, lbl in patches:
        patch_u32(buf, src, exp, asm.encode_b(src, dst), lbl)

    # Build #27 defense-in-depth: eliminate primary boot & playback/QT infinite spin-traps (`b .`)
    patch_u32(buf, 0x01172044, 0xEAFFFFFE, struct.pack("<I", 0xE3A00003), "ANTI_TRAP_1172044_L_32")
    patch_u32(buf, 0x03C03B5C, 0xEAFFFFFE, struct.pack("<I", 0xE3A00001), "ANTI_TRAP_3C03B5C_QT")

    # Build #22: Independent 5-aspect expansion (3:2, restored native 16:9, 1:1, enabled 4:3, added 65:24)
    # Preserves stock 16:9 (6240x3512 / 4416x2488 / 3120x1760), 3:2, and 1:1 100% untouched.
    def _patch_u16_pair(addr: int, exp_w: int, exp_h: int, new_w: int, new_h: int, lbl: str) -> None:
        w, h = struct.unpack_from("<HH", buf, addr)
        if (w, h) != (exp_w, exp_h):
            raise ValueError(f"{lbl} @ {addr:#x}: expected ({exp_w},{exp_h}), got ({w},{h})")
        struct.pack_into("<HH", buf, addr, new_w, new_h)

    def _patch_movwt_addr(addr_lo: int, addr_hi: int, exp_old: int, new_val: int, lbl: str) -> None:
        lo_ins = struct.unpack_from("<I", buf, addr_lo)[0]
        hi_ins = struct.unpack_from("<I", buf, addr_hi)[0]
        old_lo = ((lo_ins >> 4) & 0xF000) | (lo_ins & 0xFFF)
        old_hi = ((hi_ins >> 4) & 0xF000) | (hi_ins & 0xFFF)
        if ((old_hi << 16) | old_lo) != exp_old:
            raise ValueError(f"{lbl} @ {addr_lo:#x}: expected ptr {exp_old:#x}, got {((old_hi << 16) | old_lo):#x}")
        reg_lo = lo_ins & 0xFFF0F000
        reg_hi = hi_ins & 0xFFF0F000
        lo = new_val & 0xFFFF
        hi = (new_val >> 16) & 0xFFFF
        struct.pack_into("<II", buf, addr_lo, reg_lo | ((lo & 0xF000) << 4) | (lo & 0xFFF), reg_hi | ((hi & 0xF000) << 4) | (hi & 0xFFF))

    # 1. Seg0 primary W/H tables 0x015D32D8 & 0x015D35BC (stride 5 per L/M/S): [0,5,10]=4:3, [4,9,14]=65:24
    for idx, new_w, new_h, lbl in (
        (0, 5536, 4160, "aspect_L_4_3"),
        (5, 3920, 2944, "aspect_M_4_3"),
        (10, 2768, 2080, "aspect_S_4_3"),
        (4, 6240, 2304, "aspect_L_65_24"),
        (9, 4416, 1632, "aspect_M_65_24"),
        (14, 3120, 1152, "aspect_S_65_24"),
    ):
        patch_u32(buf, 0x015D32D8 + idx * 4, 0, struct.pack("<I", new_w), f"{lbl}_W")
        patch_u32(buf, 0x015D35BC + idx * 4, 0, struct.pack("<I", new_h), f"{lbl}_H")

    # 2. Seg0 size x aspect support matrix 0x015D38A0 (col[4] = 0, 1, 2 for L, M, S)
    for sz in range(3):
        off = 0x015D38A0 + sz * 8 + 4
        if buf[off] != 0xFF:
            raise ValueError(f"0x015D38A0[{sz}][4]: expected 0xFF, got {buf[off]:#x}")
        buf[off] = sz

    # 3. Seg0 u16 still dim table 0x015D2238..C0 & ISP/JPEG table 0x0164C748..F8 dormant 4:3 slots
    for addr, nw, nh, lbl in (
        (0x015D2238, 5536, 4160, "15d22_L_4_3_a"),
        (0x015D2240, 5536, 4160, "15d22_L_4_3_b"),
        (0x015D2278, 3920, 2944, "15d22_M_4_3_a"),
        (0x015D2280, 3920, 2944, "15d22_M_4_3_b"),
        (0x015D22B8, 2768, 2080, "15d22_S_4_3_a"),
        (0x015D22C0, 2768, 2080, "15d22_S_4_3_b"),
    ):
        _patch_u16_pair(addr, 0, 0, nw, nh, lbl)
    for base_off in (0x0164C748, 0x0164C7A8):
        for step, nw, nh, lbl in ((0, 5536, 4160, "L_4_3"), (0x20, 3920, 2944, "M_4_3"), (0x40, 2768, 2080, "S_4_3")):
            _patch_u16_pair(base_off + step, 0, 0, nw, nh, f"164c7_{base_off:#x}_{lbl}_a")
            _patch_u16_pair(base_off + step + 0x10, 0, 0, nw, nh, f"164c7_{base_off:#x}_{lbl}_b")

    # 4. Seg0 u32 image-size table 0x01419138 (stride 20B): enable 4:3 (0x00,0x07,0x0E) & 65:24 (0x04,0x0B,0x12)
    for row_idx, exp_id, nw, nh, new_flags, lbl in (
        (12, 0x0E, 2768, 2080, 0x00000A01, "14191_S_4_3"),
        (13, 0x12, 3120, 1152, 0x00000B01, "14191_S_65_24"),
        (16, 0x00, 5536, 4160, 0x00000E01, "14191_L_4_3"),
        (17, 0x04, 6240, 2304, 0x00000F01, "14191_L_65_24"),
        (20, 0x07, 3920, 2944, 0x00001201, "14191_M_4_3"),
        (21, 0x0B, 4416, 1632, 0x00001301, "14191_M_65_24"),
    ):
        row_addr = 0x01419138 + row_idx * 20
        cur_id, _, ew, eh, ef = struct.unpack_from("<5I", buf, row_addr)
        if cur_id != exp_id or (ew, eh) != (3120, 2080) or (ef & 0xFF) != 0:
            raise ValueError(f"{lbl} @ {row_addr:#x}: unexpected {cur_id:#x} {ew}x{eh} flags={ef:#x}")
        struct.pack_into("<III", buf, row_addr + 8, nw, nh, new_flags)

    # 5. Seg0 xlate[0x03B9] 0x0138B700: make 0x04, 0x0B, 0x12 visible in UI/menus (col2 = 0, 1, 2; col3 = 0)
    for raw_id, sz_idx in ((0x04, 0), (0x0B, 1), (0x12, 2)):
        off = 0x0138B700 + raw_id * 16
        c0, c1, c2, c3 = struct.unpack_from("<4I", buf, off)
        if c0 != sz_idx or c2 != 0x7FFFFFFE or c3 != 0x7FFFFFFE:
            raise ValueError(f"xlate[0x03B9][{raw_id:#x}] unexpected ({c0:#x}, {c1:#x}, {c2:#x}, {c3:#x})")
        struct.pack_into("<II", buf, off + 8, sz_idx, 0)

    # 5b. Seg1 remaining-shots index table 0x0231E8F4 (0x01CF5D9C): map asp=4 (65:24) out-of-range [74..91] -> 1:1 slots [8..23] (< 57)
    for shot_row, exp_old, new_slot in (
        (0, 74, 8),   # L Normal
        (1, 73, 7),   # L Fine
        (2, 83, 16),  # M Normal
        (3, 82, 15),  # M Fine
        (4, 92, 24),  # S Normal
        (5, 91, 23),  # S Fine
    ):
        shot_off = 0x0231E8F4 + shot_row * 8 + 4
        if buf[shot_off] != exp_old:
            raise ValueError(f"0x0231E8F4[row={shot_row}, asp=4] expected {exp_old}, found {buf[shot_off]}")
        buf[shot_off] = new_slot

    # 6. Seg0 aspect_cropper 0x01173958 jump table: case r2==4 (0x01173970 + 12) -> pano6524_crop_65_24 (24:65)
    patch_u32(buf, 0x01173970 + 12, 0x0117398C, struct.pack("<I", symbols["pano6524_crop_65_24"]), "aspect_crop_case4")
    # 6b. Seg0 0x01176238 AF/EXIF aspect ratio table: case asp==4 -> write (24, 65) (matches stock 0x012A71C0 row 5 13x5 AF grid)
    patch_u32(buf, 0x0117625C, 0x0117627C, struct.pack("<I", symbols["seg0_aspect_ratio_24_65"]), "af_aspect_ratio_24_65")
    # 6b-2. Build #28: Fix 0x012A71C0 row 0 (4:3) AF grid cols 13 -> 11 (GFX 4:3 sensor leftover!).
    # On X-Pro3's 3:2 sensor, 4:3 active LCD width is 800px (8000): 13 * 630 = 8190 > 8000 underflowed
    # `mls r3, r4, r1, r8; add r8, r8, r3, lsr #1` at 0x011FE9F4 to +2.1B, stretching the 4:3 AF box full-width!
    # 11 cols matches 5:4 / 7:6 rows (11 * 630 = 6930 <= 8000, centered on sensor cols 1..11).
    patch_u32(buf, 0x012A71CC, 13, struct.pack("<I", 11), "af_grid_4_3_cols_11")
    # 6c. Seg1 0x0207FA70 thumbnail/screennail crop jump table: case asp==4 -> exact 24:65 crop
    patch_u32(buf, 0x0207FABC, 0x0207FC0C, struct.pack("<I", symbols["seg1_207fa70_pano6524"]), "thumb_crop_pano6524")
    # 6d. Overlay 0x0359EFD4 AF/LiveView bounds table (0x03935834: 9 stock rows -> 15 rows at AF_ASPECT_TABLE_BASE adding 4:3 & 65:24)
    af_tbl_cursor = AF_ASPECT_TABLE_BASE
    buf[af_tbl_cursor : af_tbl_cursor + 9 * 14] = stock_ffboot[0x03935834 : 0x03935834 + 9 * 14]
    af_tbl_cursor += 9 * 14
    for af_mode, af_asp, aw, ah, top, bot, left, right in (
        (2, 0, 1024, 768, 44, 44, 58, 58),
        (1, 0, 640, 480, 28, 28, 36, 36),
        (0, 0, 320, 240, 14, 14, 18, 18),
        (2, 4, 1024, 768, 195, 195, 0, 0),
        (1, 4, 640, 480, 122, 122, 0, 0),
        (0, 4, 320, 240, 61, 61, 0, 0),
    ):
        struct.pack_into("<BB6H", buf, af_tbl_cursor, af_mode, af_asp, aw, ah, top, bot, left, right)
        af_tbl_cursor += 14
    assert af_tbl_cursor <= RECIPE_STORE_BASE, f"AF_ASPECT_TABLE overflow: {af_tbl_cursor:#x} > {RECIPE_STORE_BASE:#x}"
    patch_u32(buf, 0x0359F24C, 0x03935835, struct.pack("<I", AF_ASPECT_TABLE_BASE + 1), "af_aspect_tbl_lit")
    patch_u32(buf, 0x0359F01C, 0xE3540009, struct.pack("<I", 0xE354000F), "af_aspect_tbl_cnt")
    patch_u32(buf, 0x0359F040, 0xE3560008, struct.pack("<I", 0xE356000E), "af_aspect_tbl_max")
    _patch_movwt_addr(0x0359F05C, 0x0359F060, 0x03935834, AF_ASPECT_TABLE_BASE, "af_aspect_tbl_ptr")

    # 6e. Build #26: Synchronized EVF (1280x960), LCD (900x600), OVF BrightFrame & ERF (375x250) LiveView aspect viewports
    # 6e-1) Patch stock 0x015E4B7C asp=0 (4:3) entries in-place (previously cloned 3:2) so LiveView mask + AF/OVF boxes align 4:3
    vp_4_3_rows = (
        # (disp, submode, 14x u32: panel_w, panel_h, img_w, img_h, img_x, img_y, m_top, m_bot, m_left, m_right, act_w, act_h, act_x, act_y)
        (0, 0, (900, 600, 900, 600, 0, 0, 0, 0, 50, 50, 800, 600, 50, 0)),           # LCD 900x600 -> 800x600 (4:3)
        (0, 1, (1280, 960, 1280, 852, 0, 54, 0, 0, 72, 72, 1136, 852, 72, 54)),      # EVF 1280x960 -> 1136x852 (4:3)
        (0, 2, (1280, 960, 1088, 720, 96, 120, 0, 0, 64, 64, 960, 720, 160, 120)),   # EVF small -> 960x720 (4:3)
        (0, 3, (1280, 960, 376, 250, 904, 710, 0, 0, 21, 21, 334, 250, 925, 710)),   # ERF OVF mini -> 334x250 (4:3)
        (1, 4, (720, 480, 720, 480, 0, 0, 83, 83, 67, 235, 418, 314, 67, 83)),       # Aux 720x480 large -> 418x314 (4:3)
        (1, 5, (720, 480, 720, 480, 0, 0, 180, 180, 532, 28, 160, 120, 532, 180)),   # Aux 720x480 small -> 160x120 (4:3)
        (1, 6, (1280, 960, 1280, 852, 4, 54, 148, 150, 119, 423, 738, 554, 123, 202)),  # Aux 1280x960 dual -> 738x554 (4:3)
        (1, 7, (1280, 960, 1280, 852, 0, 54, 320, 320, 939, 59, 282, 212, 939, 374)),   # Aux 1280x960 thumb -> 282x212 (4:3)
    )
    for vp_disp, vp_sub, vp_vals in vp_4_3_rows:
        vp_off = 0x015E4B7C + vp_disp * 0xC40 + vp_sub * 0x188 + 0 * 0x38
        struct.pack_into("<14I", buf, vp_off, *vp_vals)

    # 6e-2) Populate dedicated 65:24 viewport table at PANO6524_VIEWPORT_TABLE_BASE (16 x 56B = 896B, asp_idx=7)
    pano6524_vp_cursor = PANO6524_VIEWPORT_TABLE_BASE
    pano6524_vp_rows = {
        (0, 0): (900, 600, 900, 600, 0, 0, 134, 134, 0, 0, 900, 332, 0, 134),          # LCD 900x600 -> 900x332 (65:24)
        (0, 1): (1280, 960, 1280, 852, 0, 54, 190, 190, 0, 0, 1280, 472, 0, 244),      # EVF 1280x960 -> 1280x472 (65:24)
        (0, 2): (1280, 960, 1088, 720, 96, 120, 161, 161, 4, 4, 1080, 398, 100, 281),  # EVF small -> 1080x398 (65:24)
        (0, 3): (1280, 960, 376, 250, 904, 710, 56, 56, 0, 1, 375, 138, 904, 766),     # ERF OVF mini -> 375x138 (65:24)
        (1, 4): (720, 480, 720, 480, 0, 0, 153, 153, 40, 208, 472, 174, 40, 153),      # Aux 720x480 large -> 472x174 (65:24)
        (1, 5): (720, 480, 720, 480, 0, 0, 206, 206, 520, 16, 184, 68, 520, 206),      # Aux 720x480 small -> 184x68 (65:24)
        (1, 6): (1280, 960, 1280, 852, 4, 54, 272, 274, 72, 376, 832, 306, 76, 326),   # Aux 1280x960 dual -> 832x306 (65:24)
        (1, 7): (1280, 960, 1280, 852, 0, 54, 367, 367, 920, 40, 320, 118, 920, 421),  # Aux 1280x960 thumb -> 320x118 (65:24)
    }
    for vp_disp in range(2):
        for vp_sub in range(8):
            vals = pano6524_vp_rows.get((vp_disp, vp_sub))
            if vals is not None:
                struct.pack_into("<14I", buf, pano6524_vp_cursor, *vals)
            else:
                stock_ref = 0x015E4B7C + vp_disp * 0xC40 + vp_sub * 0x188 + 1 * 0x38
                buf[pano6524_vp_cursor : pano6524_vp_cursor + 0x38] = stock_ffboot[stock_ref : stock_ref + 0x38]
            pano6524_vp_cursor += 0x38
    assert pano6524_vp_cursor <= ERF_VG_EXT_BASE, f"PANO6524_VIEWPORT_TABLE overflow: {pano6524_vp_cursor:#x} > {ERF_VG_EXT_BASE:#x}"

    # 6e-3) Patch REC_VG_LIB hardware LiveView viewport table 0x02417018 (replace GFX100 1024x768/1600x1200/bad-stride entries)
    # Record layout (<12H2I = 32B): r4_x, r4_y, r4_w, r4_h, dst_x, dst_y, dst_w, dst_h, buf_w, buf_h, stride, pad, off_x, off_y
    vg_patches = (
        # mode=0: normal LiveView letterbox/pillarbox framing
        (0, 0,  (0, 0, 900, 600,     50, 0, 800, 600,     900, 600, 1440, 0, 0, 0)),     # LCD 4:3
        (0, 4,  (0, 0, 900, 600,     0, 134, 900, 332,    900, 600, 1440, 0, 0, 0)),     # LCD 65:24
        (0, 7,  (0, 54, 1280, 852,   72, 54, 1136, 852,   1280, 852, 1440, 0, 0, 0)),    # EVF 4:3
        (0, 11, (0, 54, 1280, 852,   0, 244, 1280, 472,   1280, 852, 1440, 0, 0, 0)),    # EVF 65:24
        # mode=1 & mode=2: full-frame/magnify modes -> fix buffer stride from stale 900/1280 to real 1440
        (1, 0,  (0, 0, 900, 600,     0, 0, 900, 600,      900, 600, 1440, 0, 0, 0)),
        (1, 4,  (0, 0, 900, 600,     0, 0, 900, 600,      900, 600, 1440, 0, 0, 0)),
        (1, 7,  (0, 0, 1280, 960,    0, 0, 1280, 960,     1280, 960, 1440, 0, 0, 0)),
        (1, 11, (0, 0, 1280, 960,    0, 0, 1280, 960,     1280, 960, 1440, 0, 0, 0)),
        (2, 0,  (0, 0, 900, 600,     0, 0, 900, 600,      900, 600, 1440, 0, 0, 0)),
        (2, 4,  (0, 0, 900, 600,     0, 0, 900, 600,      900, 600, 1440, 0, 0, 0)),
        (2, 7,  (0, 0, 1280, 960,    0, 0, 1280, 960,     1280, 960, 1440, 0, 0, 0)),
        (2, 11, (0, 0, 1280, 960,    0, 0, 1280, 960,     1280, 960, 1440, 0, 0, 0)),
    )
    for vg_mode, vg_idx, vg_rec in vg_patches:
        vg_off = 0x02417018 + (vg_mode * 17 + vg_idx) * 0x20
        struct.pack_into("<12H2I", buf, vg_off, *vg_rec)

    # 6e-4) Populate ERF (OVF corner electronic rangefinder) 4:3 & 65:24 entries at ERF_VG_EXT_BASE (3 modes x 2 entries x 32B)
    erf_cursor = ERF_VG_EXT_BASE
    for erf_mode, erf_off_y in ((0, 0), (1, 54), (2, 54)):
        # entry 0 = ERF 4:3 (334x250 @ 925,710); entry 1 = ERF 65:24 (375x138 @ 904,766)
        struct.pack_into("<12H2I", buf, erf_cursor,      904, 710, 375, 250, 925, 710, 334, 250, 1280, 852, 1440, 0, 0, erf_off_y)
        struct.pack_into("<12H2I", buf, erf_cursor + 32, 904, 710, 375, 250, 904, 766, 375, 138, 1280, 852, 1440, 0, 0, erf_off_y)
        erf_cursor += 64
    assert erf_cursor <= AF_ASPECT_TABLE_BASE, f"ERF_VG_EXT overflow: {erf_cursor:#x} > {AF_ASPECT_TABLE_BASE:#x}"

    # 7. Relocated JPEG capture buffer allocation table (0x015D2B18 -> MEM_ALLOC_EXT_BASE = 0x009BB000)
    mem_alloc_rows = list(struct.unpack_from("<24Q", buf, 0x015D2B18))
    mem_alloc_extra = [
        (0, 1, 0, 0, 0x01100000),
        (0, 0, 0, 0, 0x00BA0000),
        (1, 1, 0, 0, 0x008D0000),
        (1, 0, 0, 0, 0x005F0000),
        (2, 1, 0, 0, 0x00480000),
        (2, 0, 0, 0, 0x00310000),
        (0, 1, 4, 0, 0x00CA2000),
        (0, 0, 4, 0, 0x00882000),
        (1, 1, 4, 0, 0x00674000),
        (1, 0, 4, 0, 0x00463000),
        (2, 1, 4, 0, 0x0035A000),
        (2, 0, 4, 0, 0x00252000),
        (12, 8, 8, 0, 0x0131C000),
    ]
    mem_cursor = MEM_ALLOC_EXT_BASE
    for raw64 in mem_alloc_rows:
        struct.pack_into("<Q", buf, mem_cursor, raw64)
        mem_cursor += 8
    for a, b, c, pad, val in mem_alloc_extra:
        struct.pack_into("<BBBBI", buf, mem_cursor, a, b, c, pad, val)
        mem_cursor += 8
    assert mem_cursor <= JPEG_QT_EXT_BASE, f"MEM_ALLOC_EXT overflow: {mem_cursor:#x} > {JPEG_QT_EXT_BASE:#x}"
    _patch_movwt_addr(0x01174A08, 0x01174A0C, 0x015D2B18, MEM_ALLOC_EXT_BASE, "mem_alloc_ptr1")
    _patch_movwt_addr(0x01174A4C, 0x01174A50, 0x015D2B18, MEM_ALLOC_EXT_BASE, "mem_alloc_ptr2")

    # 8. Relocated JPEG QT lookup table (0x03C04490 -> JPEG_QT_EXT_BASE = 0x009BB140, 33 stock + 11 new + term)
    qt_cursor = JPEG_QT_EXT_BASE
    qt_stock_bytes = bytes(buf[0x03C04490 : 0x03C04490 + 33 * 6])
    buf[qt_cursor : qt_cursor + len(qt_stock_bytes)] = qt_stock_bytes
    qt_cursor += len(qt_stock_bytes)
    for qw, qh, qb4, qb5 in (
        (5536, 4160, 1, 0x02),
        (3920, 2944, 1, 0x03),
        (2768, 2080, 1, 0x04),
        (768, 576, 1, 0x1E),
        (384, 288, 1, 0x1F),
        (6240, 2304, 1, 0x08),
        (4416, 1632, 1, 0x09),
        (3120, 1152, 1, 0x0A),
        (768, 288, 1, 0x20),
        (384, 144, 1, 0x21),
        (2048, 752, 1, 0x2A),
        (0, 0, 4, 0x00),
    ):
        struct.pack_into("<HHBB", buf, qt_cursor, qw, qh, qb4, qb5)
        qt_cursor += 6
    assert qt_cursor <= ASPECT_TEXT_BASE, f"JPEG_QT_EXT overflow: {qt_cursor:#x} > {ASPECT_TEXT_BASE:#x}"
    _patch_movwt_addr(0x03C034A4, 0x03C034A8, 0x03C04490, JPEG_QT_EXT_BASE, "jpeg_qt_ptr1")
    _patch_movwt_addr(0x03C034F8, 0x03C034FC, 0x03C04490, JPEG_QT_EXT_BASE, "jpeg_qt_ptr2")
    patch_u32(buf, 0x03C034C4, 0xE35C002C, struct.pack("<I", 0xE35C0030), "jpeg_qt_loop_cap")

    # 9. Seg1 & Overlay dormant 4:3 Q16.16 screennail/display tables (0x024459D0..E8, 0x03F46CF8..71C)
    for addr, nw, nh, lbl in (
        (0x024459D0, 5536, 4160, "24459_L_4_3"),
        (0x024459D8, 3920, 2944, "24459_M_4_3"),
        (0x024459E0, 2768, 2080, "24459_S_4_3"),
        (0x024459E8, 768, 576, "24459_T_4_3"),
    ):
        _patch_u16_pair(addr, 0, 0, nw, nh, lbl)
    for addr, nw, nh, lbl in (
        (0x03F46CF8, 5536, 4160, "3f46c_L_4_3"),
        (0x03F46D04, 3920, 2944, "3f46d_M_4_3"),
        (0x03F46D10, 2768, 2080, "3f46d_S_4_3"),
        (0x03F46D1C, 768, 576, "3f46d_T_4_3"),
    ):
        _patch_u16_pair(addr, 0, 0, nw, nh, lbl)

    manifest = {
        "schema": "xpro3-cfw-manifest-1",
        "camera_model": "FUJIFILM X-Pro3",
        "firmware_version": "2.00",
        "stock_ffboot_sha256": STOCK_FFBOOT_SHA256,
        "ram_only": True,
        "sd_log_enabled": bool(enable_sd_log),
        "ram_pool": {
            "start": hex(CFW_RAM_POOL_START),
            "end": hex(CFW_RAM_POOL_END),
            "guard_bytes": CFW_RAM_GUARD_BYTES,
        },
        "lut_store": {
            "base": hex(LUT_STORE_BASE),
            "packed_base": hex(LUT_PACKED_BASE),
            "packed_slot_bytes": LUT_PACKED_SLOT_BYTES,
            "slot_size": LUT_SIZE_BYTES,
            "max_slots": MAX_SLOTS,
            "slot_count": len(looks),
            "default_active_slot": default_active_slot,
            "store_word_sum": hex(lut_sum),
            "slot_hashes": [hex(h) for h in slot_hashes],
        },
        "state_base": hex(STATE_BASE),
        "meta_base": hex(META_BASE),
        "meta_stride": hex(META_STRIDE),
        "widget_table_base": hex(WIDGET_TABLE_BASE),
        "sublcd_store": {
            "base": hex(SUBLCD_STORE_BASE),
            "active_base": hex(SUBLCD_ACTIVE_BASE),
            "encoding": "packbits_rle",
            "bitmap_bytes": SUBLCD_BYTES,
            "dimensions": "176x176x4bpp",
            "virtual_glyph_base": hex(SUBLCD_GLYPH_BASE),
        },
        "dial_icon_store": {
            "base": hex(DIAL_ICON_STORE_BASE),
            "used_bytes": dial_cursor - DIAL_ICON_STORE_BASE,
            "max_bytes": DIAL_ICON_MAX_BYTES,
        },
        "recipe_store": {
            "base": hex(RECIPE_STORE_BASE),
            "bytes": RECIPE_BIN_SIZE,
            "default_mode": default_recipe_mode,
            "sd_override": "A:\\XP3RCP.BIN",
        },
        "light_leak": {
            "menu_mode_base": hex(MENU_LEAK_MODE_BASE),
            "menu_style_base": hex(MENU_LEAK_STYLE_BASE),
            "text_zh_base": hex(LEAK_TEXT_ZH_BASE),
            "text_en_base": hex(LEAK_TEXT_EN_BASE),
            "data_base": hex(LEAK_DATA_BASE),
            "ctx_base": hex(LEAK_CTX_BASE),
            "code_base": hex(SEG1_CAVE2_START),
            "code_bytes": len(leak_code_bytes),
            "entry_addr": hex(leak_entry_addr),
        },
        "date_stamp": {
            "menu_base": hex(MENU_STAMP_BASE),
            "subprop": "0x4db",
            "data_base": hex(STAMP_DATA_BASE),
            "code_base": hex(stamp_code_addr),
            "code_bytes": len(stamp_code_bytes),
            "entry_addr": hex(stamp_entry_addr),
        },
        "halation": {
            "row_id": "0x89",
            "menu_id": "0x417",
            "subprop": "0x4df",
            "menu_base": hex(MENU_HAL_BASE),
            "state_mode_addr": hex(STATE_BASE + 0x139),
            "ctx_std_addr": hex(hal_ctx_addr),
            "ctx_weak_addr": hex(HAL_CTX_WEAK_BASE),
            "ctx_strong_addr": hex(HAL_CTX_STRONG_BASE),
            "entry_addr": hex(hal_entry_addr),
            "modes": ["AUTO (SLOT 1/2)", "OFF", "WEAK (ALL)", "STRONG (ALL)"],
        },
        "shadow_grain": {
            "row_id": "0xcf",
            "menu_id": "0x418",
            "subprop": "0x4d7",
            "menu_base": hex(MENU_GRAIN_BASE),
            "state_mode_addr": hex(STATE_BASE + 0x13A),
            "saved_stock_grain_addr": hex(STATE_BASE + 0x13B),
            "ctx_base": hex(GRAIN_CTX_BASE),
            "last_touched_addr": hex(GRAIN_CTX_BASE + 0x10),
            "hd_inv_addr": hex(GRAIN_HD_INV_BASE),
            "hd_fwd_addr": hex(GRAIN_HD_FWD_BASE),
            "fine_tile_addr": hex(GRAIN_FINE_TILE_BASE),
            "coarse_tile_addr": hex(GRAIN_COARSE_TILE_BASE),
            "code_base": hex(OVERLAY_CAVE3_START),
            "code_bytes": len(grain_code_bytes),
            "entry_addr": hex(grain_entry_addr),
            "model": "density_space_poisson_binomial_hd",
            "modes": ["OFF", "FINE", "CINE", "COARSE", "PUSH"],
        },
        "beauty_slim": {
            "menu_base": hex(MENU_BEAUTY_BASE),
            "subprop": "0x611",
            "ctx_base": hex(BEAUTY_CTX_BASE),
            "main_code_base": hex(beauty_main_addr),
            "main_code_bytes": len(beauty_main_bytes),
            "skin_code_base": hex(beauty_skin_addr),
            "skin_code_bytes": len(beauty_skin_bytes),
            "entry_addr": hex(beauty_entry_addr),
        },
        "caves_used": {
            "seg0_rx": [hex(SEG0_CAVE_START), hex(seg0_pc)],
            "seg1_rx": [hex(SEG1_CAVE_START), hex(seg1_pc)],
            "seg1_rx_cave2": [hex(SEG1_CAVE2_START), hex(seg1_cave2_end_used)],
            "overlay_rwx": [hex(OVERLAY_CAVE_START), hex(ovl_pc)],
            "overlay_rwx_cave2": [hex(OVERLAY_CAVE2_START), hex(ovl2_pc)],
            "overlay_rwx_cave3": [hex(OVERLAY_CAVE3_START), hex(ovl3_pc)],
        },
        "symbols": {k: hex(v) for k, v in symbols.items()},
        "hooks": [{"site": hex(s), "target": hex(d), "name": n} for s, _, d, n in patches],
        "looks": [
            {
                "slot": i + 1,
                "slug": lk.slug,
                "name": lk.name,
                "badge_tag": look_gvff_meta[i][0],
                "lines": list(lk.lines),
                "lines_en": list(lk.lines_en) if any(lk.lines_en) else list(lk.lines),
                "exif_filmmode": hex(0x901 + i),
                "text_id_name": hex(0xFA000001 + i * 2),
                "text_id_desc": hex(0xFA000002 + i * 2),
                "icon_id": hex(0xFC000001 + i),
                "dial_sel_icon_id": hex(0xFC000101 + i),
                "dial_unsel_icon_id": hex(0xFC000201 + i),
                "dial_sel_sha256": look_dial_meta[i][0],
                "dial_unsel_sha256": look_dial_meta[i][1],
                "gvff_bytes": look_gvff_meta[i][1],
                "gvff_sha256": look_gvff_meta[i][2],
                "sublcd_glyph_id": hex(SUBLCD_GLYPH_BASE + i + 1),
                "sublcd_sha256": look_sublcd_hashes[i],
                "lut_sha256": hashlib.sha256(lk.lut_native_bytes).hexdigest(),
            }
            for i, lk in enumerate(looks)
        ],
    }
    return bytes(buf), manifest



def main() -> None:
    ap = argparse.ArgumentParser(description="Build RAM-only X-Pro3 v2.00 Custom LUT SD boot files.")
    ap.add_argument("--stock-ffboot", type=Path, default=None, help="Optional cached unpacked stock ffboot.bin")
    ap.add_argument("--dat", type=Path, default=ROOT / "inputs" / "FWUP0021.DAT", help="Path to official X-Pro3 v2.00 FWUP0021.DAT")
    ap.add_argument(
        "--fujimod-dir",
        type=Path,
        default=None,
        help="Path to upstream fujimod checkout or crates/recovery/assets (or set XP3_FUJIMOD_DIR)",
    )
    ap.add_argument("--out-dir", type=Path, default=ROOT / "build" / "sd", help="Output directory for FFINIT.BIN + FFBOOT.BIN")
    ap.add_argument("--boot-mode", choices=("fast", "rom"), default="fast", help="SD boot loader mode (fast=packed+SDMA, rom=stock Boot ROM read)")
    ap.add_argument("--default-slot", type=int, default=0, help="Active LUT slot at boot (0=stock default, 1..7=custom look)")
    ap.add_argument(
        "--recipe-mode",
        type=int,
        choices=(0, 1, 2),
        default=0,
        help="Mechanism B slot-linked IQ preset mode (0=off opt-in default, 1=texture-only, 2=full recipe)",
    )
    ap.add_argument("--enable-sd-log", action="store_true", help=r"Enable synchronous A:\XP3CFW.LOG diagnostic writer")
    ap.add_argument("--extra-luts-json", type=Path, default=None, help="Optional JSON list of {slug,name,lines,[lines_en],cube_path|lut8_b64|lut12_b64}")
    args = ap.parse_args()

    stock_cache = args.stock_ffboot or (ROOT / "build" / "stock_ffboot.bin")
    if stock_cache.exists():
        stock_bytes = stock_cache.read_bytes()
    else:
        stock_cache.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                str(TOOLS_DIR / "recovery_unpack.py"),
                "--dat",
                str(args.dat),
                "--unpack-stock-only",
                str(stock_cache),
            ],
            check=True,
        )
        stock_bytes = stock_cache.read_bytes()

    looks = make_builtin_starter_looks()
    if args.extra_luts_json is not None:
        import base64

        custom_items = json.loads(args.extra_luts_json.read_text(encoding="utf8"))
        if not isinstance(custom_items, list) or not custom_items:
            raise ValueError("--extra-luts-json must contain a non-empty JSON list of look specs")
        json_dir = args.extra_luts_json.resolve().parent
        looks = []
        for idx, item in enumerate(custom_items):
            if "cube_path" in item:
                cube_p = Path(item["cube_path"])
                if not cube_p.is_absolute():
                    cube_p = json_dir / cube_p
                raw = lut_float_to_xpro3_native(load_cube_float16(cube_p))
            elif "lut12_b64" in item:
                raw = base64.b64decode(item["lut12_b64"])
            elif "lut8_b64" in item:
                raw = lut8_to_xpro3_native(base64.b64decode(item["lut8_b64"]))
            else:
                raise ValueError(f"--extra-luts-json item #{idx} ({item.get('slug')!r}) must specify cube_path, lut12_b64, or lut8_b64")
            raw_lines = list(item.get("lines", ("", "", "")))[:3]
            while len(raw_lines) < 3:
                raw_lines.append("")
            lines_zh = tuple(str(s) for s in raw_lines)
            if "lines_en" in item and item["lines_en"]:
                raw_en = list(item["lines_en"])[:3]
                while len(raw_en) < 3:
                    raw_en.append("")
                lines_en = tuple(str(s) for s in raw_en)
            else:
                lines_en = ("", "", "")
            looks.append(LookSpec(str(item["slug"]), str(item["name"]), lines_zh, raw, lines_en))

    raw_cfw, manifest = build_cfw_image(
        stock_bytes,
        looks,
        default_active_slot=args.default_slot,
        enable_sd_log=args.enable_sd_log,
        default_recipe_mode=args.recipe_mode,
    )

    out_dir: Path = args.out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / "raw_cfw_ffboot.bin"
    raw_path.write_bytes(raw_cfw)

    pack_cmd = [
        sys.executable,
        str(TOOLS_DIR / "fast_sd_pack.py"),
        "--mode",
        args.boot_mode,
        "--dat",
        str(args.dat),
        "--base",
        str(raw_path),
        "--out",
        str(out_dir),
    ]
    if args.fujimod_dir is not None:
        pack_cmd.extend(["--fujimod-dir", str(args.fujimod_dir)])
    subprocess.run(pack_cmd, check=True)
    sd_info = json.loads((out_dir / "fast_manifest.json").read_text(encoding="utf-8"))
    manifest["sd_pair"] = sd_info
    manifest["raw_cfw_ffboot_sha256"] = hashlib.sha256(raw_cfw).hexdigest()
    (out_dir / "cfw_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    (out_dir / "SHA256SUMS").write_text(
        f"{sd_info['ffinit_sha256']}  FFINIT.BIN\n{sd_info['ffboot_sha256']}  FFBOOT.BIN\n",
        encoding="utf8",
    )

    print(f"Built X-Pro3 v2.00 RAM-only CFW ({len(looks)} LUT slots, default={args.default_slot}, recipe_mode={args.recipe_mode}, boot={args.boot_mode})")
    print(f"  FFINIT.BIN : {sd_info['ffinit_bytes']:,} B (sha256={sd_info['ffinit_sha256'][:16]}...)")
    print(f"  FFBOOT.BIN : {sd_info['ffboot_bytes']:,} B ({sd_info['mode']}, sha256={sd_info['ffboot_sha256'][:16]}...)")
    print(f"  Caves used : seg0={manifest['caves_used']['seg0_rx']}, seg1={manifest['caves_used']['seg1_rx']}, ovl={manifest['caves_used']['overlay_rwx']}")
    print(f"  Manifest   : {out_dir / 'cfw_manifest.json'}")


if __name__ == "__main__":
    main()
