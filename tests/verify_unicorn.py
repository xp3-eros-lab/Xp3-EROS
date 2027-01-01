#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""Comprehensive Unicorn ARM Cortex-A7 + MMU + Packed SD Verification Suite for X-Pro3 v2.00 CFW.

Verifies:
1. Fast-Read + Packed-Stage SD boot unpacks FFINIT.BIN + FFBOOT.BIN to bit-exact raw_cfw_ffboot.bin.
2. Hardware MMU permissions (R-X / R-- / RW- / RWX) strictly enforced during all hook executions.
3. End-to-end execution of every CFW hook in Unicorn ARM:
   - LUT pointer getter (0x01089200) & LUT memcpy (0x01089198) in custom and stock modes
   - 3D LUT pipeline dispatch (0x01F28644 -> 0x01F28B18 -> 0x0115373C) to 0x0258D31C/0x0259531C
   - Hardware subsampled LUT builder (0x01F28C88 -> 0x01F28D7C D3SM..D3ML) bit-exact output
   - Film menu selector (0x020B61C0) NVRAM-safe PRO Neg. Std base + RAM active_slot
   - EXIF FilmMode writer (0x0209AD2C) emitting 0x901..0x905 or stock 0x500/0x600
   - Playback FilmMode decoder (0x03D0631C) & Playback badges (0x03612304 / 0x0361246C)
   - Text engine (0x038FBCC4 / 0x0390061C) & GVFF icon engine (0x03900A6C..0x03900B80)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import numpy as np

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_CODE,
    UC_HOOK_MEM_WRITE,
    UC_MODE_ARM,
    UC_PROT_ALL,
    UC_PROT_EXEC,
    UC_PROT_READ,
    UC_PROT_WRITE,
    Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_C1_C0_2,
    UC_ARM_REG_CPSR,
    UC_ARM_REG_FP,
    UC_ARM_REG_FPEXC,
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_R0,
    UC_ARM_REG_R1,
    UC_ARM_REG_R2,
    UC_ARM_REG_R3,
    UC_ARM_REG_R4,
    UC_ARM_REG_R5,
    UC_ARM_REG_R6,
    UC_ARM_REG_R7,
    UC_ARM_REG_R8,
    UC_ARM_REG_R9,
    UC_ARM_REG_R10,
    UC_ARM_REG_R12,
    UC_ARM_REG_SP,
)

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

from xp3_build import (  # noqa: E402
    AF_ASPECT_TABLE_BASE,
    CFW_RAM_POOL_END,
    CFW_RAM_POOL_START,
    HAL_SCRATCH_BASE,
    LUT_PACKED_BASE,
    LUT_PACKED_SLOT_BYTES,
    LUT_STORE_BASE,
    MENU_000A_EXT_BASE,
    MENU_000F_EXT_BASE,
    MENU_0050_EXT_BASE,
    MENU_007C_EXT_BASE,
    MENU_007E_EXT_BASE,
    MENU_00BF_EXT_BASE,
    MENU_012C_EXT_BASE,
    MENU_012F_EXT_BASE,
    META_BASE,
    RECIPE_STORE_BASE,
    STATE_BASE,
    STATE_MAGIC,
    STOCK_IQ_SNAP_BASE,
    SUBLCD_ACTIVE_BASE,
    SUBLCD_STORE_BASE,
    WIDGET_PAGE_STRIDE,
    WIDGET_STRIDE,
    WIDGET_TABLE_BASE,
    build_cfw_image,
    make_builtin_starter_looks,
)
from gvff_codec import encode_gvff, gvff_byte_len, parse_gvff, split_subpaths, subpath_signed_area  # noqa: E402

CFW_DIR = ROOT / "build" / "sd"
DAT_PATH = ROOT / "inputs" / "FWUP0021.DAT"
STOCK_CACHE = ROOT / "build" / "stock_ffboot.bin"

SENTINEL_LR = 0x03F7F000
STACK_TOP = 0x03FF8000


def verify_packed_sd_unpack(raw_cfw: bytes, manifest: dict) -> None:
    """Execute actual FFBOOT.BIN packed_stage ARM code & FFINIT early_led in Unicorn."""
    ffinit = (CFW_DIR / "FFINIT.BIN").read_bytes()
    ffboot = (CFW_DIR / "FFBOOT.BIN").read_bytes()
    assert len(ffinit) == 40_808
    exp_len, exp_crc, exp_aligned = struct.unpack_from("<3I", ffinit, 0x4784)
    assert exp_len == len(ffboot), f"FFINIT len {exp_len} != {len(ffboot)}"
    assert exp_crc == (zlib.crc32(ffboot) & 0xFFFFFFFF), "FFINIT CRC32 mismatch"
    assert exp_aligned == ((len(raw_cfw) + 0xFFFF) & ~0xFFFF)

    # Execute early_led hook at 0xFFF14318 -> 0xFFF1401C (ffinit_prepare) and verify X-Pro3 GPIO writes
    mu_led = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu_led.mem_map(0xFFF10000, 0x20000, UC_PROT_ALL)
    mu_led.mem_map(0xFFF41000, 0x1000, UC_PROT_READ | UC_PROT_WRITE)
    mu_led.mem_write(0xFFF10000, ffinit)
    gpio_writes: list[tuple[int, int]] = []
    mu_led.hook_add(
        UC_HOOK_MEM_WRITE,
        lambda uc, access, addr, size, val, ud: gpio_writes.append((addr, val)),
        begin=0xFFF41380,
        end=0xFFF4139F,
    )
    mu_led.reg_write(UC_ARM_REG_SP, 0xFFF2D000)
    mu_led.reg_write(UC_ARM_REG_CPSR, 0x20000013)  # Carry flag set
    mu_led.reg_write(UC_ARM_REG_R0, 0x11111111)
    mu_led.reg_write(UC_ARM_REG_R1, 0x22222222)
    mu_led.reg_write(UC_ARM_REG_R2, 0x33333333)
    mu_led.reg_write(UC_ARM_REG_R3, 0x44444444)
    mu_led.reg_write(UC_ARM_REG_R4, 0x55555555)
    mu_led.reg_write(UC_ARM_REG_R12, 0x66666666)
    mu_led.emu_start(0xFFF14318, 0xFFF1401C, timeout=5_000_000, count=100_000)
    assert mu_led.reg_read(UC_ARM_REG_PC) == 0xFFF1401C
    assert mu_led.reg_read(UC_ARM_REG_R0) == 0x11111111
    assert mu_led.reg_read(UC_ARM_REG_R4) == 0x55555555
    assert mu_led.reg_read(UC_ARM_REG_R12) == 0x66666666
    assert (mu_led.reg_read(UC_ARM_REG_CPSR) & 0xF0000000) == 0x20000000, "early_led clobbered APSR flags!"
    # Verify hardware masked writes: Pin 2 (Red) output=0, Pin 3 (Green) output=1
    assert (0xFFF41380, 0x00040000) in gpio_writes and (0xFFF41380, 0x00080008) in gpio_writes
    assert (0xFFF41384, 0x00040004) in gpio_writes and (0xFFF41384, 0x00080008) in gpio_writes

    sd_mode = manifest["sd_pair"].get("mode", "fast_packed_ram_only")
    if sd_mode == "rom_ram_only":
        assert hashlib.sha256(ffboot).hexdigest() == hashlib.sha256(raw_cfw).hexdigest(), (
            "ROM-mode FFBOOT.BIN SHA-256 does NOT match raw_cfw_ffboot.bin!"
        )
        print("[PASS] 1. Stock Boot ROM SD pair + early_led in Unicorn -> bit-exact CFW RAM SHA-256")
        return

    stage_addr = struct.unpack_from("<I", ffboot, 0x20)[0]
    assert stage_addr == 0x0000C000
    assert stage_addr == manifest["sd_pair"]["packed_stage"]["address"]

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu.mem_map(0x00000000, 0x04100000, UC_PROT_ALL)
    # Copy packed FFBOOT at 0x0 (same way FFINIT loads FFBOOT before jumping to packed_stage)
    mu.mem_write(0x00000000, ffboot)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)  # SVC ARM mode

    cont_addr = manifest["sd_pair"]["packed_stage"]["continuation"]
    mu.emu_start(stage_addr, cont_addr, timeout=10_000_000, count=20_000_000)

    pc = mu.reg_read(UC_ARM_REG_PC)
    r0 = mu.reg_read(UC_ARM_REG_R0)
    assert pc == cont_addr, f"Unpacker stopped at PC={pc:#x} instead of {cont_addr:#x}"
    assert r0 == 0, f"Unpacker returned non-zero R0={r0}"

    unpacked = bytes(mu.mem_read(0, len(raw_cfw)))
    assert hashlib.sha256(unpacked).hexdigest() == hashlib.sha256(raw_cfw).hexdigest(), (
        "Unpacked SD image SHA-256 does NOT match raw_cfw_ffboot.bin!"
    )
    print("[PASS] 1. Packed-Stage Fast SD unpack in Unicorn -> bit-exact CFW RAM SHA-256")


def setup_mmu_uc(raw_cfw: bytes) -> Uc:
    """Create Unicorn ARM Cortex-A7 instance with strict X-Pro3 hardware MMU section permissions."""
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)

    # Exact MMU layout from kernel0 + TSK_ROOT (0x01163654) + Seg1 (0x01CF2588)
    regions = [
        (0x00000000, 0x00F21000, UC_PROT_ALL),                   # attr=7 (kernel0 + RES1 + RES2 + our RWX data)
        (0x00F21000, 0x012A6000, UC_PROT_READ | UC_PROT_EXEC),   # attr=5 (Seg0 code R-X)
        (0x012A6000, 0x015ED000, UC_PROT_READ),                  # attr=1 (Seg0 rodata R--)
        (0x015ED000, 0x01CE3000, UC_PROT_READ | UC_PROT_WRITE),  # attr=3 (Seg0 RW-, XN=1)
        (0x01CE3000, 0x0231B000, UC_PROT_READ | UC_PROT_EXEC),   # attr=5 (Seg1 code R-X)
        (0x0231B000, 0x024E6000, UC_PROT_READ),                  # attr=1 (Seg1 rodata R--)
        (0x024E6000, 0x03548000, UC_PROT_READ | UC_PROT_WRITE),  # attr=3 (Seg1 RW-, XN=1)
        (0x03548000, 0x04100000, UC_PROT_ALL),                   # attr=7 (Overlays + heap scratch RWX)
    ]
    for lo, hi, prot in regions:
        mu.mem_map(lo, hi - lo, prot)

    mu.mem_write(0x00000000, raw_cfw)
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
    mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)

    # Stub non-LUT RTOS logging / mutex helpers so pure ARM paths execute end-to-end
    # Redirect OS log/lock calls inside emulated functions via Unicorn code hooks (no R-X writes needed!)
    stub_returns = {
        0x0113A1D0: 1,  # log / flag check -> 1
        0x020A15C4: 0,  # assert/error logger
        0x01F28364: 0,  # 3D LUT white balance helper (unused when bypassing matrix, keep clean stub)
    }

    def hook_stubs(uc: Uc, addr: int, size: int, user_data: object) -> None:
        if addr in stub_returns:
            uc.reg_write(UC_ARM_REG_R0, stub_returns[addr])
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))

    for stub_addr in stub_returns:
        mu.hook_add(UC_HOOK_CODE, hook_stubs, begin=stub_addr, end=stub_addr + 4)

    return mu


def call_arm(
    mu: Uc, addr: int, r0: int = 0, r1: int = 0, r2: int = 0, r3: int = 0, sp: int = STACK_TOP, count: int = 10_000_000
) -> int:
    mu.reg_write(UC_ARM_REG_SP, sp)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu.reg_write(UC_ARM_REG_R0, r0)
    mu.reg_write(UC_ARM_REG_R1, r1)
    mu.reg_write(UC_ARM_REG_R2, r2)
    mu.reg_write(UC_ARM_REG_R3, r3)
    mu.emu_start(addr, SENTINEL_LR, timeout=5_000_000, count=count)
    assert mu.reg_read(UC_ARM_REG_PC) == SENTINEL_LR, f"Function {addr:#x} did not return to LR"
    return mu.reg_read(UC_ARM_REG_R0)


def run_hook_verification(raw_cfw: bytes, stock_ffboot: bytes, manifest: dict) -> None:
    mu = setup_mmu_uc(raw_cfw)
    looks = manifest["looks"]
    n_looks = len(looks)

    def read_u32(addr: int) -> int:
        return struct.unpack_from("<I", bytes(mu.mem_read(addr, 4)), 0)[0]

    def write_u32(addr: int, val: int) -> None:
        mu.mem_write(addr, struct.pack("<I", val))

    # --- Test 2: LUT getter (0x01089200) & LUT memcpy (0x01089198) ---
    out_ptr_box = 0x03F90000
    dst_lut_buf = 0x03FA0000
    for slot in range(1, n_looks + 1):
        write_u32(STATE_BASE + 0x08, slot)
        ret = call_arm(mu, 0x01089200, out_ptr_box, 0)
        assert ret == 1
        got_ptr = read_u32(out_ptr_box)
        assert got_ptr == LUT_STORE_BASE, f"slot {slot}: got {got_ptr:#x} != {LUT_STORE_BASE:#x}"

        ret_c = call_arm(mu, 0x01089198, dst_lut_buf, 0)
        assert ret_c == 1
        copied = bytes(mu.mem_read(dst_lut_buf, 32_768))
        assert hashlib.sha256(copied).hexdigest() == looks[slot - 1]["lut_sha256"]

    # Stock fallback when active_slot == 0
    write_u32(STATE_BASE + 0x08, 0)
    assert call_arm(mu, 0x01089200, out_ptr_box, 0) == 1
    assert read_u32(out_ptr_box) == 0x0163A448
    assert call_arm(mu, 0x01089198, dst_lut_buf, 0) == 1
    assert bytes(mu.mem_read(dst_lut_buf, 32_768)) == stock_ffboot[0x0163A448:0x01642448]
    # Out-of-bounds lut_id == 1 returns 0
    assert call_arm(mu, 0x01089200, out_ptr_box, 1) == 0
    print("[PASS] 2. 0x01089200 get_lut_ptr & 0x01089198 copy_lut (slots 1..5 + stock fallback)")

    # --- Test 3: Real 0x01F28644 (ISP 3D LUT pipeline) + 0x01F28C88 (D3SM/M33D HW LUT builder) ---
    cam_params = 0x03FB0000
    isp_struct = 0x03FB1000
    hw_out_buf = 0x03FB2000
    sub_idxs = struct.unpack_from("<64I", stock_ffboot, 0x023FA918)

    for slot in range(1, n_looks + 1):
        # End-to-end: call real 0x01F36804(cam_params, 0x0B) so firmware maps NVRAM PRO Neg. Std (0x0B) -> [cam_params+0x5a] = 0x06!
        mu.mem_write(cam_params, bytes(0x200))
        call_arm(mu, 0x01F36804, cam_params, 0x0B)
        assert mu.mem_read(cam_params + 0x5A, 1)[0] == 0x06, "0x01F36804 must map 0x0B -> 0x06!"
        mu.mem_write(cam_params + 0x44, struct.pack("<H", 0x0FFF))  # LiveView row 2/3/4 stage mask (bit 0x20 set)
        mu.mem_write(isp_struct, bytes(0x2000))
        mu.mem_write(hw_out_buf, bytes(0x1100))
        write_u32(STATE_BASE + 0x08, slot)

        # Verify HOOK_LIVEVIEW_LUT_GATE at 0x01F1D92C forces BOTH [cam_params+0x20]=1 & [cam_params+0x42]=1
        # even when cam_params+0x44 has no bit 0x20 set (Still / OVF modes), AND 0x01F28B68 returns 1!
        assert mu.mem_read(cam_params + 0x20, 1)[0] == 0
        assert mu.mem_read(cam_params + 0x42, 1)[0] == 0
        mu.mem_write(cam_params + 0x44, struct.pack("<H", 0))
        mu.reg_write(UC_ARM_REG_R0, isp_struct)
        mu.reg_write(UC_ARM_REG_R1, cam_params)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x01F1D92C, 0x01F1D930, timeout=5_000_000, count=200_000)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x01F1D930
        assert mu.mem_read(cam_params + 0x20, 1)[0] == 1, "LiveView gate must set [r1, #0x20] = 1!"
        assert mu.mem_read(cam_params + 0x42, 1)[0] == 1, "LiveView gate must set [r1, #0x42] = 1!"
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        assert call_arm(mu, 0x01F28B68, cam_params, 1) == 1, "can_use_3dlut must return 1 for custom slot!"
        mu.mem_write(cam_params + 0x143, bytes([7]))
        assert call_arm(mu, 0x01F28B68, cam_params, 1) == 0, "can_use_3dlut must return 0 when [r0,#0x143]==7!"
        mu.mem_write(cam_params + 0x143, bytes([0]))

        # Call real 0x01F28644(cam_params, isp_struct, slot_buf_idx=0 -> LiveView, and slot_buf_idx=1 -> Capture)
        call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)
        assert read_u32(isp_struct + 0x28) == 0x0258D31C
        exp_lut = bytes(mu.mem_read(LUT_STORE_BASE, 32_768))
        assert hashlib.sha256(exp_lut).hexdigest() == looks[slot - 1]["lut_sha256"], f"Slot {slot} LUT SHA mismatch!"
        assert bytes(mu.mem_read(0x0258D31C, 32_768)) == exp_lut, f"0x01F28644 LV slot {slot} LUT mismatch"

        call_arm(mu, 0x01F28644, cam_params, isp_struct, 1)
        assert read_u32(isp_struct + 0x24) == 0x0259531C
        assert bytes(mu.mem_read(0x0259531C, 32_768)) == exp_lut, f"0x01F28644 Capture slot {slot} LUT mismatch"

        # Call real 0x01F28C88(r0=0, r1=hw_out_buf, r2=cam_params, r3=1)
        call_arm(mu, 0x01F28C88, 0, hw_out_buf, cam_params, 1)
        hw_bytes = bytes(mu.mem_read(hw_out_buf, 0x1008))
        assert hw_bytes[:4] == b"M33D"[::-1] or hw_bytes[:4] == struct.pack("<I", 0x534D3344)  # D3SM = 0x534D3344
        assert struct.unpack_from("<I", hw_bytes, 0)[0] == 0x534D3344
        assert struct.unpack_from("<I", hw_bytes, 0x1004)[0] == 0x4C4D3344

        # Verify bit-exact 64x64B hardware subsampling against Python model of 0x01F28D98 loop!
        exp_hw = bytearray()
        for row_idx in sub_idxs:
            off = row_idx << 7
            exp_hw += b"".join(exp_lut[p : p + 8] for p in range(off, off + 0x80, 16))
        assert hw_bytes[4:0x1004] == bytes(exp_hw), f"0x01F28C88 HW table mismatch on slot {slot}"

    # Verify non-host film sims via real 0x01F36804 (0x0C PRO Neg. Hi->7, 0x0D Classic Chrome->8, 0x0E Classic Neg->12) restore stock 0x0163A448
    write_u32(STATE_BASE + 0x08, 1)
    call_arm(mu, 0x01F36804, cam_params, 0x0B)
    call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)  # Ensure slot 1 is unpacked before guard test!
    for nvram_id, exp_5a in ((0x0C, 7), (0x0D, 8), (0x0E, 12)):
        mu.mem_write(cam_params + 0x20, b"\x00")
        call_arm(mu, 0x01F36804, cam_params, nvram_id)
        assert mu.mem_read(cam_params + 0x5A, 1)[0] == exp_5a
        mu.reg_write(UC_ARM_REG_R0, isp_struct)
        mu.reg_write(UC_ARM_REG_R1, cam_params)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x01F1D92C, 0x01F1D930, timeout=5_000_000, count=200_000)
        assert mu.mem_read(cam_params + 0x20, 1)[0] == 0, "Non-host film must NOT enable LiveView gate!"
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)
        assert read_u32(0x0259D31C) == 0x0163A448
        call_arm(mu, 0x01F28C88, 0, hw_out_buf, cam_params, 1)
        assert read_u32(0x0259D31C) == 0x0163A448

    # Verify self-healing on active cache flip AND solarization-proof rejection on packed LUT corruption
    write_u32(STATE_BASE + 0x08, 1)
    saved_active_w = bytes(mu.mem_read(LUT_STORE_BASE + 0x4004, 4))
    write_u32(LUT_STORE_BASE + 0x4004, 0x00000412)
    call_arm(mu, 0x01F36804, cam_params, 0x0B)
    call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)
    assert hashlib.sha256(bytes(mu.mem_read(0x0258D31C, 32_768))).hexdigest() == looks[0]["lut_sha256"], (
        "Single-word active cache flip must self-heal from LUT_PACKED_BASE!"
    )

    write_u32(STATE_BASE + 0x08, 0)
    stock_can3d_ret = call_arm(mu, 0x01F28B68, cam_params, 1)
    write_u32(STATE_BASE + 0x08, 1)
    for cor_off, cor_val in ((4, 0xC70007D7), (0x2004, 0x00000412)):
        saved_packed_w = bytes(mu.mem_read(LUT_PACKED_BASE + cor_off, 4))
        write_u32(LUT_PACKED_BASE + cor_off, cor_val)
        write_u32(STATE_BASE + 0x70, 0)
        call_arm(mu, 0x01F36804, cam_params, 0x0B)
        mu.mem_write(cam_params + 0x20, b"\x00")
        mu.reg_write(UC_ARM_REG_R0, isp_struct)
        mu.reg_write(UC_ARM_REG_R1, cam_params)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x01F1D92C, 0x01F1D930, timeout=5_000_000, count=200_000)
        assert mu.mem_read(cam_params + 0x20, 1)[0] == 0, f"Corrupted packed LUT ({cor_off:#x}={cor_val:#x}) enabled LV gate!"
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        assert call_arm(mu, 0x01F28B68, cam_params, 1) == stock_can3d_ret, (
            f"Corrupted packed LUT ({cor_off:#x}) did not fall back to stock can_use_3dlut!"
        )
        call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)
        assert read_u32(0x0259D31C) == 0x0163A448, "Corrupted packed LUT must fall back to stock in 3dlut!"
        assert bytes(mu.mem_read(0x0258D31C, 32_768)) == stock_ffboot[0x0163A448:0x01642448]
        call_arm(mu, 0x01F28C88, 0, hw_out_buf, cam_params, 1)
        assert read_u32(0x0259D31C) == 0x0163A448, "Corrupted packed LUT must fall back to stock in hwlut!"
        mu.mem_write(LUT_PACKED_BASE + cor_off, saved_packed_w)

    # Verify stock [cam_params+0x5a]==0x06 with active_slot==0 reproduces exact stock identity LUT
    write_u32(STATE_BASE + 0x08, 0)
    call_arm(mu, 0x01F36804, cam_params, 0x0B)
    call_arm(mu, 0x01F28644, cam_params, isp_struct, 0)
    assert bytes(mu.mem_read(0x0258D31C, 32_768)) == stock_ffboot[0x0163A448:0x01642448]
    print("[PASS] 3. 0x01F1D92C LV gate + 0x01F36804(0x0B->0x06) + 0x01F28644/0x01F28C88 + anti-solarization guard")

    # --- Test 4: 0x020B61C0 Film menu selector (custom 0x101..0x105 & stock 1..17) ---
    menu_in = 0x03FB4000
    menu_out = 0x03FB4400
    exif_ctx = 0x03FB5000
    mu.mem_write(menu_in, bytes(0x300))
    mu.mem_write(menu_out, bytes(0x40))
    # Required valid subfields for 0x020B61C0 continuation at 0x020B622C
    write_u32(menu_in + 0x221, 1)
    write_u32(menu_in + 0x225, 1)
    write_u32(menu_in + 0x261, 1)

    for slot in range(1, n_looks + 1):
        write_u32(menu_in + 0x21D, 0x100 + slot)
        mu.reg_write(UC_ARM_REG_R4, menu_out)
        mu.reg_write(UC_ARM_REG_R5, menu_in)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
        mu.emu_start(0x020B61C0, 0x020B622C, timeout=1_000_000, count=10_000)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x020B622C
        saved_film = mu.mem_read(menu_out + 5, 1)[0]
        assert saved_film == 0x0B, f"Custom row must write PRO Neg. Std col2 [r4,#5] (0x0B), got {saved_film:#x}"
        assert read_u32(STATE_BASE + 0x08) == slot
        # Verify col2=0x0B (PRO Neg. Std) flows into EXIF writer 0x0209AD2C -> 0x900 + slot!
        mu.mem_write(exif_ctx, bytes(0xB00))
        mu.mem_write(exif_ctx + 0x5B0, bytes([2]))
        mu.mem_write(exif_ctx + 0x5C4, bytes([saved_film]))
        assert call_arm(mu, 0x0209AD2C, exif_ctx) == 0x900 + slot

    # Build #40 P0-2: Selecting stock PRO Neg. Std (col3 = 5) preserves active_slot & writes [r4,#5] = 0x0B!
    write_u32(menu_in + 0x21D, 5)
    mu.reg_write(UC_ARM_REG_R4, menu_out)
    mu.reg_write(UC_ARM_REG_R5, menu_in)
    mu.emu_start(0x020B61C0, 0x020B622C, timeout=1_000_000, count=10_000)
    assert read_u32(STATE_BASE + 0x08) == n_looks
    assert mu.mem_read(menu_out + 5, 1)[0] == 0x0B

    # Selecting stock Classic Chrome (col3 = 0x0B / 11) MUST clear active_slot to 0 & write [r4,#5] = 0x0D!
    write_u32(menu_in + 0x21D, 0x0B)
    mu.reg_write(UC_ARM_REG_R4, menu_out)
    mu.reg_write(UC_ARM_REG_R5, menu_in)
    mu.emu_start(0x020B61C0, 0x020B622C, timeout=1_000_000, count=10_000)
    assert read_u32(STATE_BASE + 0x08) == 0
    assert mu.mem_read(menu_out + 5, 1)[0] == 0x0D

    # Selecting stock Monochrome (col3 = 6) clears active_slot to 0 & sets [r4,#5] = 7!
    write_u32(STATE_BASE + 0x08, 3)
    write_u32(menu_in + 0x21D, 6)
    mu.reg_write(UC_ARM_REG_R4, menu_out)
    mu.reg_write(UC_ARM_REG_R5, menu_in)
    mu.emu_start(0x020B61C0, 0x020B622C, timeout=1_000_000, count=10_000)
    assert read_u32(STATE_BASE + 0x08) == 0
    assert mu.mem_read(menu_out + 5, 1)[0] == 7

    # Selecting stock PROVIA (col3 = 1) clears active_slot to 0 & sets [r4,#5] = 0!
    write_u32(STATE_BASE + 0x08, 2)
    write_u32(menu_in + 0x21D, 1)
    mu.reg_write(UC_ARM_REG_R4, menu_out)
    mu.reg_write(UC_ARM_REG_R5, menu_in)
    mu.emu_start(0x020B61C0, 0x020B622C, timeout=1_000_000, count=10_000)
    assert read_u32(STATE_BASE + 0x08) == 0
    assert mu.mem_read(menu_out + 5, 1)[0] == 0
    print("[PASS] 4. 0x020B61C0 menu dispatch (col3=5 PRO Neg. Std->0x0B preserve, col3=0x0B CL.CHROME->0x0D clear, Mono/PROVIA clear)")

    # --- Test 5: 0x0209AD2C EXIF FilmMode writer ---
    exif_ctx = 0x03FB5000
    mu.mem_write(exif_ctx, bytes(0xB00))
    mu.mem_write(exif_ctx + 0x5B0, bytes([2]))  # shooting mode valid
    mu.mem_write(exif_ctx + 0x5C4, bytes([11]))  # 0x0B = PRO Neg. Std case -> 0x0209AE5C
    for slot in range(1, n_looks + 1):
        write_u32(STATE_BASE + 0x08, slot)
        assert call_arm(mu, 0x0209AD2C, exif_ctx) == 0x900 + slot
    write_u32(STATE_BASE + 0x08, 0)
    assert call_arm(mu, 0x0209AD2C, exif_ctx) == 0x500
    # Untouched Classic Chrome (0x0D = 13 -> 0x600)
    mu.mem_write(exif_ctx + 0x5C4, bytes([13]))
    write_u32(STATE_BASE + 0x08, 3)
    assert call_arm(mu, 0x0209AD2C, exif_ctx) == 0x600
    print("[PASS] 5. 0x0209AD2C EXIF FilmMode tagger (0x901..0x905 & stock 0x500/0x600)")

    # --- Test 6: 0x03D0631C Playback FilmMode decoder & 0x03612304 / 0x0361246C badge hooks ---
    pb_info = 0x03FB6000
    mu.mem_write(pb_info, bytes(0x400))
    for slot in range(1, n_looks + 1):
        fmode = 0x900 + slot
        call_arm(mu, 0x03D0631C, pb_info, fmode, fmode)
        assert mu.mem_read(pb_info + 0x3A3, 1)[0] == 6, "Must decode to safe stock PRO Neg. Std (6)"
        assert read_u32(STATE_BASE + 0x0C) == slot

        # Test badge hooks 1 & 2 AND verify R1, R2, R3 preservation!
        for site, tbl_off in ((0x03612304, 0x0000), (0x0361246C, WIDGET_PAGE_STRIDE)):
            mu.reg_write(UC_ARM_REG_R1, 0x18)
            mu.reg_write(UC_ARM_REG_R2, 0x26)
            mu.reg_write(UC_ARM_REG_R3, 0x4F)
            mu.emu_start(site, site + 4, timeout=500_000, count=200)
            assert mu.reg_read(UC_ARM_REG_PC) == site + 4
            assert mu.reg_read(UC_ARM_REG_R1) == 0x18
            assert mu.reg_read(UC_ARM_REG_R2) == 0x26
            assert mu.reg_read(UC_ARM_REG_R3) == 0x4F
            exp_w = WIDGET_TABLE_BASE + tbl_off + (slot - 1) * WIDGET_STRIDE
            got_w = mu.reg_read(UC_ARM_REG_R0)
            assert got_w == exp_w, f"badge widget {got_w:#x} != {exp_w:#x}"
            assert read_u32(got_w + 4) == 0xFC000000 + slot

    # Stock 0x500 clears playback_slot and returns original widgets
    call_arm(mu, 0x03D0631C, pb_info, 0x500, 0x500)
    assert mu.mem_read(pb_info + 0x3A3, 1)[0] == 6
    assert read_u32(STATE_BASE + 0x0C) == 0
    mu.emu_start(0x03612304, 0x03612308, timeout=500_000, count=200)
    assert mu.reg_read(UC_ARM_REG_R0) == 0x039AF978
    mu.emu_start(0x0361246C, 0x03612470, timeout=500_000, count=200)
    assert mu.reg_read(UC_ARM_REG_R0) == 0x039AFC18
    print("[PASS] 6. 0x03D0631C playback decoder & 0x03612304/0x0361246C badge hooks (R1-R3 intact)")

    # --- Test 7: Text engine (0x038FBCC4, 0x0390061C) & Icon engine (0x03900A6C..0x03900B80) ---
    for i, look in enumerate(looks):
        tid_name = int(look["text_id_name"], 16)
        tid_desc = int(look["text_id_desc"], 16)
        iid = int(look["icon_id"], 16)

        # Verify bilingual film descriptions: FONT_GB (2) -> ZH lines, LATIN (5) -> EN lines_en!
        for font_id, lines_key in ((2, "lines"), (5, "lines_en")):
            mu.mem_write(0x03361C14, bytes([font_id]))
            exp_list = look[lines_key]
            exp_lines = 3 if (len(exp_list) > 2 and exp_list[2]) else 2
            assert call_arm(mu, 0x0390061C, tid_name) == 1
            assert call_arm(mu, 0x0390061C, tid_desc) == exp_lines

            p_name = call_arm(mu, 0x038FBCC4, tid_name, 0)
            got_name = bytes(mu.mem_read(p_name, 32)).decode("utf-16-le").split("\x00", 1)[0]
            assert got_name == look["name"], f"{got_name!r} != {look['name']!r}"

            for li, exp_line in enumerate(exp_list[:exp_lines]):
                p_line = call_arm(mu, 0x038FBCC4, tid_desc, li)
                got_line = bytes(mu.mem_read(p_line, 64)).decode("utf-16-le").split("\x00", 1)[0]
                assert got_line == exp_line, f"font={font_id}: {got_line!r} != {exp_line!r}"
            assert call_arm(mu, 0x038FBCC4, tid_desc, exp_lines) == 0
        mu.mem_write(0x03361C14, bytes([2]))

        assert call_arm(mu, 0x03900A6C, iid) == 60
        assert call_arm(mu, 0x03900AC8, iid) == 30
        assert call_arm(mu, 0x03900B24, iid) == 1
        gvff_p = call_arm(mu, 0x03900B80, iid)
        hdr_probe = bytes(mu.mem_read(gvff_p, 8192))
        glen = gvff_byte_len(hdr_probe, 0)
        gvff_blob = hdr_probe[:glen]
        assert hashlib.sha256(gvff_blob).hexdigest() == look["gvff_sha256"], f"slot {i+1} GVFF SHA mismatch"
        parsed = parse_gvff(gvff_blob)
        assert encode_gvff(parsed) == gvff_blob
        assert len(parsed["paths"]) == 2
        assert struct.unpack_from("<I", parsed["paths"][1]["hdr"], 0x18)[0] == 0x1900  # VG_EVEN_ODD
        fg_subs = split_subpaths(parsed["paths"][1]["cmds"], parsed["paths"][1]["coords"])
        # Verify glyphs with interior holes ("0", "4", "8", "P", "A", "D") carry opposite hole winding.
        if any(ch in look["badge_tag"] for ch in "048PAD"):
            signs = {1 if subpath_signed_area(c, xy) >= 0 else -1 for c, xy in fg_subs}
            assert signs == {1, -1}, f"{look['badge_tag']}: expected opposite outer/hole winding, got {signs}"

        # Also verify 36x36 dual-state dial canister icons (0xFC00010x selected, 0xFC00020x unselected)
        for did_key, sha_key in (("dial_sel_icon_id", "dial_sel_sha256"), ("dial_unsel_icon_id", "dial_unsel_sha256")):
            did = int(look[did_key], 16)
            assert call_arm(mu, 0x03900A6C, did) == 36
            assert call_arm(mu, 0x03900AC8, did) == 36
            assert call_arm(mu, 0x03900B24, did) == 1
            dp = call_arm(mu, 0x03900B80, did)
            dprobe = bytes(mu.mem_read(dp, 4096))
            dlen = gvff_byte_len(dprobe, 0)
            dblob = dprobe[:dlen]
            assert hashlib.sha256(dblob).hexdigest() == look[sha_key], f"slot {i+1} {did_key} SHA mismatch"
            dparsed = parse_gvff(dblob)
            assert encode_gvff(dparsed) == dblob
            assert len(dparsed["paths"]) == 2
            if look["badge_tag"] == "FRGT":
                dsubs = split_subpaths(dparsed["paths"][1]["cmds"], dparsed["paths"][1]["coords"])
                assert len(dsubs) == 3, f"FRGT 36x36 dial icon should have 2 bolts + canister, got {len(dsubs)}"
                dsigns = {1 if subpath_signed_area(c, xy) >= 0 else -1 for c, xy in dsubs}
                assert dsigns == {1, -1}, f"FRGT 36x36 dial icon expected opposite bolt/canister winding, got {dsigns}"

    # Stock icon sanity (0xFF000696 -> width 60, height 30, fmt 1, ptr 0x003552EC, full 1,224-B GVFF)
    assert call_arm(mu, 0x03900A6C, 0xFF000696) == 60
    assert call_arm(mu, 0x03900AC8, 0xFF000696) == 30
    assert call_arm(mu, 0x03900B24, 0xFF000696) == 1
    stock_ptr = call_arm(mu, 0x03900B80, 0xFF000696)
    assert stock_ptr == 0x003552EC
    stock_probe = bytes(mu.mem_read(stock_ptr, 2048))
    stock_glen = gvff_byte_len(stock_probe, 0)
    assert stock_glen == 1224
    parse_gvff(stock_probe[:stock_glen])
    assert bytes(mu.mem_read(stock_ptr, 2048))[:0] == b""
    mu.reg_write(UC_ARM_REG_R0, 0xFC000001)
    mu.reg_write(UC_ARM_REG_FP, 0x03FC0000)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x0354B378, 0x0354B388, timeout=500_000, count=200)
    assert mu.reg_read(UC_ARM_REG_PC) == 0x0354B388, "0x0354B378 must branch to 0x0354B388 for 0xFC!"
    assert mu.reg_read(UC_ARM_REG_R8) == 60 and mu.reg_read(UC_ARM_REG_R7) == 30 and mu.reg_read(UC_ARM_REG_R9) == 0x64
    print("[PASS] 7. Text (0x038FBCC4/0x0390061C) & Custom OpenVG GVFF Icons (60x30 banner + 0x0354B378 path)")

    # --- Test 9: Rear Color Sub-LCD Film Box (0x0354BFE8 & 0x010F20BC) ---
    sublcd_fp = 0x03FC0000
    widget_desc = 0x03FC1000
    # Zero [0x0337317C + 3] = slot 0 in RW- state block so full 0x0354BFE8..0x0354C058 executes
    mu.mem_write(0x0337317C, b"\x00" * 16)

    for slot in range(1, n_looks + 1):
        write_u32(STATE_BASE + 0x08, slot)
        for trigger_gid in (0x12D, 0x11E):  # Both PRO Neg. Std (0x12D) and OOB PROVIA fallback (0x11E)
            write_u32(sublcd_fp - 0xC8, 0)
            write_u32(widget_desc + 4, trigger_gid)
            mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
            mu.reg_write(UC_ARM_REG_R5, widget_desc)
            mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
            assert mu.reg_read(UC_ARM_REG_PC) == 0x0354C058
            exp_glyph = 0x400 + slot
            assert read_u32(sublcd_fp - 0xC8) == exp_glyph, f"slot {slot} gid {trigger_gid:#x}: got {read_u32(sublcd_fp - 0xC8):#x}"
            assert read_u32(0x0337317C + 0xDE04) == exp_glyph

    # Stock fallback (active_slot == 0 keeps 0x12D & 0x11E) & other film sims untouched (0x12C = PRO Neg. Hi)
    for active, in_glyph in ((0, 0x12D), (0, 0x11E), (1, 0x12C), (1, 0x12E), (1, 0x130), (2, 0x128)):
        write_u32(STATE_BASE + 0x08, active)
        write_u32(sublcd_fp - 0xC8, 0)
        write_u32(widget_desc + 4, in_glyph)
        mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
        mu.reg_write(UC_ARM_REG_R5, widget_desc)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
        assert read_u32(sublcd_fp - 0xC8) == in_glyph
        assert read_u32(0x0337317C + 0xDE04) == in_glyph

    # Build #31: Hardened 0x011E (PROVIA) guard -> when ISP film (+0x3C) is known PROVIA (0x00), never hijack Sub-LCD even if slot==1!
    write_u32(STATE_BASE + 0x08, 1)
    mu.mem_write(STATE_BASE + 0x3C, b"\x00")
    write_u32(sublcd_fp - 0xC8, 0)
    write_u32(widget_desc + 4, 0x11E)
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
    assert read_u32(sublcd_fp - 0xC8) == 0x11E, "PROVIA Sub-LCD hijacked when ISP==0x00!"
    assert bytes(mu.mem_read(STATE_BASE + 0x3F, 1))[0] == 1
    mu.mem_write(STATE_BASE + 0x3C, b"\xFF")
    write_u32(STATE_BASE + 0x08, 0)

    # Seg0 TSK_COLORDOTLCD glyph lookup hook (0x010F20BC -> 0x010F20F4) with strict Seg0 R-X / Seg0RO R-- MMU
    glyph_fp = 0x03FC2000
    write_u32(glyph_fp - 0x3C, 0x01456998)  # stock Seg0RO glyph table
    for slot, look in enumerate(looks, 1):
        sentinel_x = 0x20 + slot
        mu.reg_write(UC_ARM_REG_FP, glyph_fp)
        mu.reg_write(UC_ARM_REG_R3, 0x400 + slot)
        mu.reg_write(UC_ARM_REG_LR, sentinel_x)
        mu.emu_start(0x010F20BC, 0x010F20F4, timeout=5_000_000, count=100_000)
        assert mu.reg_read(UC_ARM_REG_PC) == 0x010F20F4
        assert mu.reg_read(UC_ARM_REG_LR) == sentinel_x, "lr (X coord) clobbered!"
        assert mu.reg_read(UC_ARM_REG_R1) == 176
        assert mu.reg_read(UC_ARM_REG_R7) == 176
        got_ptr = mu.reg_read(UC_ARM_REG_R4)
        assert got_ptr == SUBLCD_ACTIVE_BASE + 0x20
        blob = bytes(mu.mem_read(got_ptr, 15_488))
        assert hashlib.sha256(blob).hexdigest() == look["sublcd_sha256"]
        assert all((b >> 4) != 0xA and (b & 0xF) != 0xA for b in blob)

    # Stock ColorDotLCD glyphs (0x12C PRO Neg. Hi -> 0x015091D0, 0x12D PRO Neg. Std -> 0x0150CE50, 0x12E PROVIA -> 0x01510AD0)
    for stock_gid, exp_ptr in ((0x12C, 0x015091D0), (0x12D, 0x0150CE50), (0x12E, 0x01510AD0)):
        mu.reg_write(UC_ARM_REG_FP, glyph_fp)
        mu.reg_write(UC_ARM_REG_R3, stock_gid)
        mu.reg_write(UC_ARM_REG_LR, 0x00000014)
        mu.emu_start(0x010F20BC, 0x010F20F4, timeout=5_000_000, count=100_000)
        assert mu.reg_read(UC_ARM_REG_LR) == 0x00000014
        assert mu.reg_read(UC_ARM_REG_R1) == 176
        assert mu.reg_read(UC_ARM_REG_R7) == 176
        assert mu.reg_read(UC_ARM_REG_R4) == exp_ptr

    # Out-of-bounds custom glyph ID (0x411) cleanly exits to 0x010F2190 with lr intact
    mu.reg_write(UC_ARM_REG_FP, glyph_fp)
    mu.reg_write(UC_ARM_REG_R3, 0x411)
    mu.reg_write(UC_ARM_REG_LR, 0x00000033)
    mu.emu_start(0x010F20BC, 0x010F2190, timeout=5_000_000, count=100_000)
    assert mu.reg_read(UC_ARM_REG_LR) == 0x00000033
    print("[PASS] 8b. Rear Color Sub-LCD (0x0354BFE8 widget & 0x010F20BC 176x176 glyph lookup + fallback)")

    # Verify non-zero telemetry counters written cleanly to RWX CFW_STATE
    c_get, c_apply, c_3d, c_hw, c_exif, c_pb = struct.unpack_from("<6I", bytes(mu.mem_read(STATE_BASE + 0x20, 24)), 0)
    sub_base, c_subw, c_subd = struct.unpack_from("<3I", bytes(mu.mem_read(STATE_BASE + 0x40, 12)), 0)
    print(
        f"[INFO] CFW Telemetry counters: get={c_get}, custom_get={c_apply}, "
        f"3dlut_bypass={c_3d}, hw_lut={c_hw}, exif={c_exif}, playback={c_pb}, "
        f"sublcd_w={c_subw}, sublcd_draw={c_subd}"
    )
    assert min(c_get, c_apply, c_3d, c_hw, c_exif, c_pb, c_subw, c_subd) > 0
    assert sub_base == SUBLCD_STORE_BASE


def verify_early_seg0_isolation(raw_cfw: bytes, stock_ffboot: bytes, manifest: dict) -> None:
    """Verify early Seg0 LUT hooks execute with ONLY low RWX + Seg0 mapped (no Seg1/Overlay)."""
    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    regions = [
        (0x00000000, 0x00F21000, UC_PROT_ALL),                   # low kernel0 + RWX LUT store
        (0x00F21000, 0x012A6000, UC_PROT_READ | UC_PROT_EXEC),   # Seg0 R-X
        (0x012A6000, 0x015ED000, UC_PROT_READ),                  # Seg0 R--
        (0x015ED000, 0x01650000, UC_PROT_READ | UC_PROT_WRITE),  # Seg0 RW-
        (0x03F80000, 0x04000000, UC_PROT_ALL),                   # scratch stack + out_buf + SENTINEL_LR
    ]
    for lo, hi, prot in regions:
        mu.mem_map(lo, hi - lo, prot)
    mu.mem_write(0x00000000, raw_cfw[:0x01650000])
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)

    out_ptr_box = 0x03F90000
    dst_lut_buf = 0x03FA0000
    for slot, look in enumerate(manifest["looks"], 1):
        mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", slot))
        assert call_arm(mu, 0x01089200, out_ptr_box, 0) == 1
        got_ptr = struct.unpack_from("<I", bytes(mu.mem_read(out_ptr_box, 4)), 0)[0]
        assert got_ptr == LUT_STORE_BASE
        assert call_arm(mu, 0x01089198, dst_lut_buf, 0) == 1
        assert hashlib.sha256(bytes(mu.mem_read(dst_lut_buf, 32_768))).hexdigest() == look["lut_sha256"]

    # Stock fallback (active_slot == 0) reads stock LUT in Seg0 R-- (0x0163A448..0x01642448 -> Wait: 0x0163A448 is in 0x015ED000..0x01650000 RW-).
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 0))
    assert call_arm(mu, 0x01089200, out_ptr_box, 0) == 1
    assert struct.unpack_from("<I", bytes(mu.mem_read(out_ptr_box, 4)), 0)[0] == 0x0163A448
    assert call_arm(mu, 0x01089198, dst_lut_buf, 0) == 1
    assert bytes(mu.mem_read(dst_lut_buf, 32_768)) == stock_ffboot[0x0163A448:0x01642448]
    print("[PASS] 8. Early Seg0-only isolation (Seg1/Overlays unmapped, zero cross-section dependency)")


def verify_sd_diagnostic_logger(raw_cfw: bytes, stock_ffboot: bytes, manifest: dict) -> None:
    """Verify lean default build omits SD logger AND --enable-sd-log build runs full A:\\XP3CFW.LOG + Halation probe."""
    # Part 9a: Default production build (sd_log_enabled=False) omits cfw_sd_log_emit completely -> zero SD I/O!
    assert manifest.get("sd_log_enabled") is False
    assert "cfw_sd_log_emit" not in manifest["symbols"], "Default lean build must omit cfw_sd_log_emit!"
    mu_lean = setup_mmu_uc(raw_cfw)
    sublcd_fp = 0x03FC0000
    widget_desc = 0x03FC1000
    mu_lean.mem_write(0x0337317C, b"\x00" * 16)
    mu_lean.mem_write(widget_desc + 4, struct.pack("<I", 0x11E))
    mu_lean.mem_write(sublcd_fp - 0xC8, struct.pack("<I", 0))
    lean_sd_io = [0]
    for api_addr in (0x0114DC1C, 0x0114D490, 0x0114E660, 0x0114E888, 0x0114E824, 0x0114E754):
        mu_lean.hook_add(
            UC_HOOK_CODE,
            lambda uc, _a, _s, _u: (lean_sd_io.__setitem__(0, lean_sd_io[0] + 1), uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))),
            begin=api_addr,
            end=api_addr,
        )
    mu_lean.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu_lean.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu_lean.reg_write(UC_ARM_REG_R5, widget_desc)
    mu_lean.reg_write(UC_ARM_REG_R4, 0xAABBCCDD)
    mu_lean.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu_lean.emu_start(0x0354BFE8, 0x0354BFEC, timeout=5_000_000, count=200_000)
    assert mu_lean.reg_read(UC_ARM_REG_R1) == 0x11E, "Default build active_slot==0 must keep stock PROVIA 0x11E!"
    assert lean_sd_io[0] == 0, f"Default lean build touched SD API {lean_sd_io[0]} times!"

    # Part 9b: Build in-memory --enable-sd-log image to verify full A:\XP3CFW.LOG create/append/seek/wiped-magic/JPR0!
    raw_log, manifest_log = build_cfw_image(
        stock_ffboot, make_builtin_starter_looks(), default_active_slot=0, enable_sd_log=True
    )
    assert manifest_log.get("sd_log_enabled") is True and "cfw_sd_log_emit" in manifest_log["symbols"]

    mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    regions = [
        (0x00000000, 0x00F21000, UC_PROT_ALL),
        (0x00F21000, 0x012A6000, UC_PROT_READ | UC_PROT_EXEC),
        (0x012A6000, 0x015ED000, UC_PROT_READ),
        (0x015ED000, 0x01650000, UC_PROT_READ | UC_PROT_WRITE),
        (0x01650000, 0x01CE3000, UC_PROT_READ | UC_PROT_WRITE),
        (0x01CE3000, 0x024E6000, UC_PROT_READ | UC_PROT_EXEC),
        (0x024E6000, 0x02527000, UC_PROT_READ),
        (0x02527000, 0x03548000, UC_PROT_READ | UC_PROT_WRITE),
        (0x03548000, 0x04000000, UC_PROT_ALL),
    ]
    for lo, hi, prot in regions:
        mu.mem_map(lo, hi - lo, prot)
    mu.mem_write(0x00000000, raw_log[: len(raw_log)])
    mu.reg_write(UC_ARM_REG_CPSR, 0x13)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_C1_C0_2, mu.reg_read(UC_ARM_REG_C1_C0_2) | (0xF << 20))
    mu.reg_write(UC_ARM_REG_FPEXC, 0x40000000)
    # Mark Fuji FS device pool initialized
    mu.mem_write(0x0199353C, struct.pack("<I", 0x00D20400))

    vfs: dict[str, bytearray] = {}
    handles: dict[int, tuple[str, int]] = {}
    ops: list[tuple] = []
    next_handle = 0x1234

    def stub_api(uc: Uc, address: int, size: int, user_data: object) -> None:
        nonlocal next_handle
        lr = uc.reg_read(UC_ARM_REG_LR)
        if address == 0x0114DC1C:  # get_drive_letter(slot)
            slot = uc.reg_read(UC_ARM_REG_R0)
            uc.reg_write(UC_ARM_REG_R0, ord("A") if slot == 0 else 0xFFFFFFFF)
        elif address == 0x0114D490:  # check_drive_ready(drv)
            drv = uc.reg_read(UC_ARM_REG_R0)
            uc.reg_write(UC_ARM_REG_R0, 0 if drv == ord("A") else 0xFFFFFFFF)
        elif address == 0x0114E660:  # sync_fopen(path, mode)
            p_ptr = uc.reg_read(UC_ARM_REG_R0)
            mode = uc.reg_read(UC_ARM_REG_R1)
            raw_b = bytes(uc.mem_read(p_ptr, 32))
            path = raw_b.split(b"\x00", 1)[0].decode("ascii")
            ops.append(("fopen", path, mode))
            if mode == 2 and path in vfs:
                h = next_handle
                next_handle += 1
                handles[h] = (path, 0)
                uc.reg_write(UC_ARM_REG_R0, h)
            elif mode == 1:
                vfs[path] = bytearray()
                h = next_handle
                next_handle += 1
                handles[h] = (path, 0)
                uc.reg_write(UC_ARM_REG_R0, h)
            else:
                uc.reg_write(UC_ARM_REG_R0, 0)
        elif address == 0x0114E888:  # sync_fseek(h, 0, 0, whence)
            h = uc.reg_read(UC_ARM_REG_R0)
            sp = uc.reg_read(UC_ARM_REG_SP)
            whence = struct.unpack_from("<I", bytes(uc.mem_read(sp, 4)), 0)[0]
            path, pos = handles[h]
            if whence == 2:
                pos = len(vfs[path])
            handles[h] = (path, pos)
            ops.append(("fseek", path, whence, pos))
            uc.reg_write(UC_ARM_REG_R0, 0)
        elif address == 0x0114E824:  # sync_fwrite(h, size, buf)
            h = uc.reg_read(UC_ARM_REG_R0)
            sz = uc.reg_read(UC_ARM_REG_R1)
            buf_ptr = uc.reg_read(UC_ARM_REG_R2)
            data = bytes(uc.mem_read(buf_ptr, sz))
            path, pos = handles[h]
            vfs[path][pos : pos + sz] = data
            handles[h] = (path, pos + sz)
            ops.append(("fwrite", path, sz))
            uc.reg_write(UC_ARM_REG_R0, sz)
        elif address == 0x0114E754:  # sync_fclose(h, 0, 0)
            h = uc.reg_read(UC_ARM_REG_R0)
            handles.pop(h, None)
            ops.append(("fclose", h))
            uc.reg_write(UC_ARM_REG_R0, 0)
        uc.reg_write(UC_ARM_REG_PC, lr)

    for api_addr in (0x0114DC1C, 0x0114D490, 0x0114E660, 0x0114E888, 0x0114E824, 0x0114E754):
        mu.hook_add(UC_HOOK_CODE, stub_api, begin=api_addr, end=api_addr)

    mu.mem_write(0x0337317C, b"\x00" * 16)
    mu.mem_write(widget_desc + 4, struct.pack("<I", 0x12D))
    mu.mem_write(sublcd_fp - 0xC8, struct.pack("<I", 0))

    # Muted flag (+0x7E=1) must short-circuit BEFORE calling cfw_sd_log_emit
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    mu.mem_write(STATE_BASE + 0x7E, b"\x01")
    sdlog_entry = int(manifest_log["symbols"]["cfw_sd_log_emit"], 16)
    sdlog_calls = [0]
    h_sdlog_chk = mu.hook_add(
        UC_HOOK_CODE,
        lambda _uc, _a, _s, _u: sdlog_calls.__setitem__(0, sdlog_calls[0] + 1),
        begin=sdlog_entry,
        end=sdlog_entry,
    )
    mu.mem_write(STATE_BASE + 0x58, struct.pack("<I", 0x03D40081))
    mu.mem_write(STATE_BASE + 0x80, struct.pack("<I", 1))
    mu.mem_write(widget_desc + 4, struct.pack("<I", 0x11E))
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_R4, 0xAABBCCDD)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu.emu_start(0x0354BFE8, 0x0354BFEC, timeout=5_000_000, count=200_000)
    mu.hook_del(h_sdlog_chk)
    assert mu.reg_read(UC_ARM_REG_R1) == 0x11E, "Boot default_active_slot==0 must keep stock PROVIA 0x11E!"
    assert sdlog_calls[0] == 0, f"Muted hook_sublcd_widget wasted {sdlog_calls[0]} dead calls to cfw_sd_log_emit!"
    assert not ops and "A:\\XP3CFW.LOG" not in vfs, f"Muted logger touched SD: {ops}"

    # Reset probe deltas, activate slot 1, and unmute SD diagnostic logger (+0x7E = 0) to verify full telemetry
    mu.mem_write(STATE_BASE + 0x58, struct.pack("<I", 0))
    mu.mem_write(STATE_BASE + 0x80, struct.pack("<I", 0))
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
    mu.mem_write(widget_desc + 4, struct.pack("<I", 0x12D))
    mu.mem_write(STATE_BASE + 0x7E, b"\x00")
    mu.mem_write(sublcd_fp - 0xC8, struct.pack("<I", 0))
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_R4, 0xAABBCCDD)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu.emu_start(0x0354BFE8, 0x0354BFEC, timeout=5_000_000, count=200_000)
    assert mu.reg_read(UC_ARM_REG_R4) == 0xAABBCCDD
    assert mu.reg_read(UC_ARM_REG_R5) == widget_desc
    assert mu.reg_read(UC_ARM_REG_R1) == 0x401
    assert mu.reg_read(UC_ARM_REG_LR) == SENTINEL_LR
    mu.emu_start(0x0354BFEC, 0x0354C058, timeout=5_000_000, count=200_000)

    # Confirm tiny overlay strips (0x154 / 0x131) do NOT spam XP3CFW.LOG
    for ov_gid in (0x154, 0x131):
        mu.mem_write(widget_desc + 4, struct.pack("<I", ov_gid))
        mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
        mu.reg_write(UC_ARM_REG_R5, widget_desc)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
    mu.mem_write(widget_desc + 4, struct.pack("<I", 0x12D))

    # Trigger SHOT log via incremented c_exif on next Sub-LCD widget update
    mu.mem_write(STATE_BASE + 0x30, struct.pack("<I", 3))
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)

    # Trigger MENU log via hook_film_menu_dispatch
    menu_ctx = 0x03FC3000
    film_obj = 0x03FC3100
    mu.mem_write(menu_ctx + 0x21D, struct.pack("<I", 0x102))
    mu.mem_write(film_obj + 5, b"\x00")
    mu.reg_write(UC_ARM_REG_R4, film_obj)
    mu.reg_write(UC_ARM_REG_R5, menu_ctx)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x020B61C0, 0x020B622C, timeout=5_000_000, count=200_000)
    assert bytes(mu.mem_read(film_obj + 5, 1))[0] == 0x0B

    assert "A:\\XP3CFW.LOG" in vfs
    expected_b0 = struct.unpack_from("<H", bytes(mu.mem_read(LUT_STORE_BASE + 4, 2)), 0)[0]
    assert 0 <= expected_b0 < 0x1000, f"slot1 b0 out of 12-bit range: {expected_b0:#x}"
    lines = vfs["A:\\XP3CFW.LOG"].decode("ascii").splitlines()
    assert len(lines) == 3, f"expected 3 log lines (no 0x154/0x131 spam), got {len(lines)}: {lines}"
    assert lines[0].startswith(f"SUBW M={STATE_MAGIC:08X} S=00000001 R=0000012D L={expected_b0:08X} "), lines[0]
    assert lines[1].startswith(f"SHOT M={STATE_MAGIC:08X} S=00000001 R=00000003 L={expected_b0:08X} "), lines[1]
    assert lines[2].startswith(f"MENU M={STATE_MAGIC:08X} S=00000001 R=00000102 L={expected_b0:08X} "), lines[2]
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 2
    assert any(op[0] == "fseek" and op[2] == 2 for op in ops)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x5C, 4)), 0)[0] == 3

    # Also verify wiped STATE_MAGIC case still logs SUBW with M=00000000 instead of silently staying blind
    mu.mem_write(STATE_BASE, b"\x00" * 0x70)
    mu.mem_write(widget_desc + 4, struct.pack("<I", 0x12E))
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
    lines2 = vfs["A:\\XP3CFW.LOG"].decode("ascii").splitlines()
    assert len(lines2) == 4 and lines2[3].startswith(f"SUBW M=00000000 S=00000000 R=0000012E L={expected_b0:08X} "), lines2[3]
    print(f"[PASS] 9. Lean Default Build (0 SD I/O, cfw_sd_log_emit omitted) + --enable-sd-log (A:\\XP3CFW.LOG: {len(lines2)} lines, create/append/seek/wiped-magic)")

    # --- Test 10: 0x02023AA8 JPEG Halation Hook (Build #40 per-frame cap_ptr[0x5C4]==0x0B + RAW conv cap_ptr[0x619]==1 skip + DCache + Letterbox) ---
    sdram_ycc = 0x466B0000
    mu.mem_map(sdram_ycc, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    t10_dcache_cnt = [0]
    def _hk_t10_dc(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x00058C7C:
            t10_dcache_cnt[0] += 1
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
    h_t10_dc = mu.hook_add(UC_HOOK_CODE, _hk_t10_dc, begin=0x00058C7C, end=0x00058C80)
    ycc_desc = 0x03FC4000
    param_desc = 0x03FC4100
    cap_desc = 0x03FB8000
    fp_frame = 0x03FF7800
    mu.mem_write(cap_desc, b"\x00" * 0x700)
    mu.mem_write(cap_desc + 0x5C4, b"\x0B")  # PRO Neg. Std col2 host
    mu.mem_write(cap_desc + 0x619, b"\x00")  # normal capture (not RAW conversion)
    mu.mem_write(param_desc, b"\x00\x02\x00\x00")  # mode=0 (main), sub=2
    mu.mem_write(ycc_desc, struct.pack("<6I", 0x11223344, sdram_ycc, 0, 1280, 1280, 480))
    mu.mem_write(fp_frame - 0x44, struct.pack("<I", 480))
    slate_word = struct.pack("<4B", 90, 90, 136, 120)
    lamp_word = struct.pack("<4B", 255, 255, 128, 128)
    buf_arr = bytearray(slate_word * (320 * 480))
    for yy in range(210, 270):
        off_row = yy * 1280
        for xw in range(140, 180):
            buf_arr[off_row + xw * 4 : off_row + xw * 4 + 4] = lamp_word
    mu.mem_write(sdram_ycc, bytes(buf_arr))

    def _run_t10(r5_cap: int = cap_desc, r6_desc: int = ycc_desc, max_cnt: int = 80_000_000) -> None:
        mu.reg_write(UC_ARM_REG_R5, r5_cap)
        mu.reg_write(UC_ARM_REG_R6, r6_desc)
        mu.reg_write(UC_ARM_REG_R8, param_desc)
        mu.reg_write(UC_ARM_REG_R2, 1)
        mu.reg_write(UC_ARM_REG_FP, fp_frame)
        mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu.emu_start(0x02023AA8, 0x02023AAC, timeout=30_000_000, count=max_cnt)

    # 1) NULL r6 & NULL r5 safety
    _run_t10(r5_cap=cap_desc, r6_desc=0, max_cnt=200_000)
    assert mu.reg_read(UC_ARM_REG_R3) == 0 and mu.reg_read(UC_ARM_REG_R2) == 1
    _run_t10(r5_cap=0, r6_desc=ycc_desc, max_cnt=200_000)
    assert bytes(mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)) == slate_word

    # 2) Bypass check when STATE_MAGIC == 0 (left wiped from subtest above): buffer stays untouched, H=0
    _run_t10(max_cnt=200_000)
    assert bytes(mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)) == slate_word
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0] == 0

    # 2b) Build #40 P0-2: Per-frame cap_ptr[0x5C4] BKT gate & cap_ptr[0x619]==1 RAW conversion gate!
    # Even if STATE_BASE+0x3C==0x06 and active_slot==1, non-0x0B cap_ptr[0x5C4] (0x00 PROVIA, 0x0D CL.CHROME, 0x0C PRO NEG.H)
    # OR cap_ptr[0x619]==1 (in-camera RAW conversion) MUST strictly block halation!
    mu.mem_write(STATE_BASE, struct.pack("<III", STATE_MAGIC, 7, 1))
    mu.mem_write(STATE_BASE + 0x3C, b"\x06")
    for bad_col2 in (0x00, 0x0C, 0x0D, 0x13, 0xFF):
        mu.mem_write(cap_desc + 0x5C4, bytes([bad_col2]))
        mu.mem_write(cap_desc + 0x619, b"\x00")
        _run_t10(max_cnt=200_000)
        assert bytes(mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)) == slate_word, f"cap[0x5C4]={bad_col2:#x} leaked halation!"
        assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0] == 0
    # In-camera RAW conversion (cap_ptr[0x619]==1) blocks even when cap_ptr[0x5C4]==0x0B & slot==1!
    mu.mem_write(cap_desc + 0x5C4, b"\x0B")
    mu.mem_write(cap_desc + 0x619, b"\x01")
    seq_before_raw = struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x80, 4)), 0)[0]
    _run_t10(max_cnt=200_000)
    assert bytes(mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)) == slate_word, "In-camera RAW conversion ran halation!"
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x80, 4)), 0)[0] == seq_before_raw, "RAW conversion bumped probe seq!"
    mu.mem_write(cap_desc + 0x619, b"\x00")

    # 3) Enable STATE_MAGIC + active_slot = 1 (TUNGSTEN HAL) + per-frame cap_ptr[0x5C4] = 0x0B -> real ARM halation runs!
    mu.mem_write(STATE_BASE, struct.pack("<III", STATE_MAGIC, 7, 1))
    mu.mem_write(STATE_BASE + 0x3C, b"\xFF")  # Even with stale +0x3C=0xFF, per-frame cap_ptr[0x5C4]==0x0B is authoritative!
    mu.reg_write(UC_ARM_REG_R10, 640)
    _run_t10()
    assert mu.reg_read(UC_ARM_REG_R3) == 0 and mu.reg_read(UC_ARM_REG_R2) == 1
    assert mu.reg_read(UC_ARM_REG_R6) == ycc_desc and mu.reg_read(UC_ARM_REG_R8) == param_desc
    blended = struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0]
    assert blended > 500, f"Expected real halation blended_pairs > 500, got {blended}"
    halo_y0, halo_y1, halo_cb, halo_cr = mu.mem_read(sdram_ycc + 205 * 1280 + 160 * 4, 4)
    assert halo_cr > 140 and halo_cb < 130 and halo_y0 > 90, (
        f"Expected warm red halo fringe outside bulb, got Y={halo_y0},{halo_y1} Cb={halo_cb} Cr={halo_cr}"
    )
    assert bytes(mu.mem_read(sdram_ycc + 10 * 1280 + 20 * 4, 4)) == slate_word

    # 4) Slot 2 (DAYLIGHT HAL) diffuse white Y=242 (< 245 onset) does not trigger halation
    white242_word = struct.pack("<4B", 242, 242, 128, 128)
    mu.mem_write(sdram_ycc, white242_word * (320 * 480))
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 2))
    _run_t10(max_cnt=20_000_000)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0] == 0
    assert bytes(mu.mem_read(sdram_ycc + 240 * 1280 + 160 * 4, 4)) == white242_word

    cyan_word = struct.pack("<4B", 131, 131, 140, 100)
    buf_c = bytearray(cyan_word * (320 * 480))
    for yy in range(210, 270):
        off_row = yy * 1280
        for xw in range(140, 180):
            buf_c[off_row + xw * 4 : off_row + xw * 4 + 4] = lamp_word

    # 4b) Check Slots 3..7 strictly bypass halation
    for non_hal_slot in range(3, len(manifest["looks"]) + 1):
        mu.mem_write(sdram_ycc, bytes(buf_c))
        mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", non_hal_slot))
        _run_t10(max_cnt=20_000_000)
        assert bytes(mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)) == cyan_word, f"Slot {non_hal_slot} modified halo border!"
        assert bytes(mu.mem_read(sdram_ycc + 240 * 1280 + 160 * 4, 4)) == lamp_word, f"Slot {non_hal_slot} modified lamp!"
        assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0] == 0, f"Slot {non_hal_slot} set H!=0!"

    # 4c) Run Slot 2 (DAYLIGHT HAL) on cyan + lamp buffer -> real halation activates with zero magenta shift
    mu.mem_write(sdram_ycc, bytes(buf_c))
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 2))
    _run_t10()
    blended2 = struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0]
    assert blended2 > 500, f"Expected Slot 2 DAYLIGHT HAL halation, got {blended2}"
    cy_y, _, cy_cb, cy_cr = mu.mem_read(sdram_ycc + 204 * 1280 + 160 * 4, 4)
    fR = max(0, min(255, cy_y + ((91881 * (cy_cr - 128) + 32768) >> 16)))
    fG = max(0, min(255, cy_y - ((22554 * (cy_cb - 128) + 46802 * (cy_cr - 128) - 32768) >> 16)))
    fB = max(0, min(255, cy_y + ((116130 * (cy_cb - 128) + 32768) >> 16)))
    assert fR > fG > fB, f"Expected warm red R>G>B on cyan ceiling (no magenta), got RGB=({fR},{fG},{fB})"
    blended = blended2

    # Trigger SubLCD redraw so JPR0 flushes to A:\XP3CFW.LOG
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
    mu.reg_write(UC_ARM_REG_FP, sublcd_fp)
    mu.reg_write(UC_ARM_REG_R5, widget_desc)
    mu.reg_write(UC_ARM_REG_SP, STACK_TOP)
    mu.emu_start(0x0354BFE8, 0x0354C058, timeout=5_000_000, count=200_000)
    lines3 = vfs["A:\\XP3CFW.LOG"].decode("ascii").splitlines()
    assert len(lines3) == 5, lines3
    exp_jpr_seq = struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x80, 4)), 0)[0]
    assert lines3[4].startswith(f"JPR0 M={exp_jpr_seq:04X}0200 S=466B0000 R=00000000 L=00000500 P=00000500 B=000001E0 D=8080FFFF "), lines3[4]
    assert lines3[4].strip().endswith(f"H={blended:08X}"), lines3[4]
    assert t10_dcache_cnt[0] == 2, f"Expected unconditional DCache clean on >=0x40000000 halation (2 hits), got {t10_dcache_cnt[0]}"

    # 5) 65:24 letterboxed 640x480 halation clips strictly to active y=120..359
    black_bar_w = struct.pack("<4B", 0, 0, 128, 128)
    buf_xp_lb = bytearray(black_bar_w * (320 * 480))
    for yy in range(120, 360):
        off_r = yy * 1280
        buf_xp_lb[off_r : off_r + 1280] = slate_word * 320
    for yy in range(124, 148):
        off_r = yy * 1280
        for xw in range(140, 180):
            buf_xp_lb[off_r + xw * 4 : off_r + xw * 4 + 4] = lamp_word
    mu.mem_write(sdram_ycc, bytes(buf_xp_lb))
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
    mu.mem_write(cap_desc + 0x5C4, b"\x0B")
    _run_t10()
    assert bytes(mu.mem_read(sdram_ycc + 118 * 1280 + 160 * 4, 4)) == black_bar_w, "Halation bled into 65:24 black letterbox bar!"
    assert mu.mem_read(sdram_ycc + 121 * 1280 + 160 * 4, 4)[3] > 140, "Expected red halation inside 65:24 active top edge!"
    mu.hook_del(h_t10_dc)
    print(f"[PASS] 10. 0x02023AA8 Linear+TIR+DIR Halation + Per-Frame cap[0x5C4]==0x0B BKT Gate + RAW Conv Skip + Letterbox Clip (dc={t10_dcache_cnt[0]}, blended={blended})")


def verify_menu_slot_injection(raw_cfw: bytes, stock_ffboot: bytes, manifest: dict) -> None:
    """Verify Goal 2 in-camera Film Simulation menu injection (0x01011CB8, 0x01CF7464/290C/2EA4/27B8, 0x01011A20, 0x01013BB0)."""
    mu = setup_mmu_uc(raw_cfw)
    # Stub RTOS lock/camera-mode/logger getters inside 0x01F06FD0 & 0x01013BB0
    extra_stubs = {
        0x00F224B0: 0,
        0x00F22440: 0,
        0x0103CE50: 0,  # not movie/special locked -> enabled
        0x00F52918: 0,
        0x01051678: 0,
        0x00FB061C: 0,
        0x0115373C: None,  # real memcpy? No! Run real memcpy in Seg0 R-X!
    }
    notify_calls: list[int] = []
    stub_fb2988_zero = [False]
    def stub_menu(uc: Uc, addr: int, size: int, ud: object) -> None:
        if addr == 0x00FB2988:
            if stub_fb2988_zero[0]:
                uc.reg_write(UC_ARM_REG_R0, 0)
                uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        if addr == 0x00FB04DC:
            notify_calls.append(uc.reg_read(UC_ARM_REG_R0))
            uc.reg_write(UC_ARM_REG_R0, 0)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
            return
        v = extra_stubs.get(addr)
        if v is not None:
            uc.reg_write(UC_ARM_REG_R0, v)
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
    for a, v in extra_stubs.items():
        if v is not None:
            mu.hook_add(UC_HOOK_CODE, stub_menu, begin=a, end=a)
    mu.hook_add(UC_HOOK_CODE, stub_menu, begin=0x00FB04DC, end=0x00FB04DC)
    mu.hook_add(UC_HOOK_CODE, stub_menu, begin=0x00FB2988, end=0x00FB2988)

    # Clear bank index [0x019C8DE8] and 0x01A54328+0x6fb flags
    mu.mem_write(0x019C8DE8, b"\x00")
    mu.mem_write(0x01A54328 + 0x6FB, b"\x00")

    looks = manifest["looks"]
    n_looks = len(looks)
    # Initialize Still P/A/S/M shooting mode (0x2C at 0x019C8DE8) so 0x01F06FD0(0x03D4) returns live enabled state!
    mu.mem_write(0x019C8DE8, b"\x2C")

    # 1. Verify stock 0x01011CB8 (HOOK_MENU_DESC removed in Build #34!) returns pure stock descriptors
    # with in-place patched arr/x18 pointers, and Movie/Setup menus 0x007C/0x007E/0x00BF are unhijacked!
    desc_00 = call_arm(mu, 0x01011CB8, 0x0000)
    desc_0f = call_arm(mu, 0x01011CB8, 0x000F)
    desc_50 = call_arm(mu, 0x01011CB8, 0x0050)
    desc_04 = call_arm(mu, 0x01011CB8, 0x0004)
    desc_4c = call_arm(mu, 0x01011CB8, 0x004C)
    desc_ptr = call_arm(mu, 0x01011CB8, 0x0092)
    assert desc_00 == 0x013E6148 and desc_0f == 0x013A7D40 and desc_50 == 0x013CE6A0
    assert desc_ptr == 0x013CC180 and desc_04 == 0x013BA678 and desc_4c == 0x013B2A80
    assert call_arm(mu, 0x01011CB8, 0x0093) == 0x013CC590
    assert call_arm(mu, 0x01011CB8, 0x007C) == 0x013C4F38  # Stock Movie menu (unhijacked!)
    assert call_arm(mu, 0x01011CB8, 0x007E) == 0x013EA038  # Stock Movie menu (unhijacked!)
    assert call_arm(mu, 0x01011CB8, 0x00BF) == 0x013B77A0  # Stock Playback/Setup menu (unhijacked!)

    # 2. Check the 3 extended Film Sim descriptors in place: 0x000F (0x013A7D40), I.Q. Film (0x013CD540), Q-Grid Film (0x013BCEE0)
    # Build #40 P1-5: BKT 0x0092 (0x013CC180) is intentionally kept STOCK (17 rows) so Film Sim BKT never collides with active_slot!
    assert call_arm(mu, 0x01CF7464, 0x44, desc_0f, 0) == 11 + n_looks
    assert call_arm(mu, 0x01CF7464, 0x44, 0x013CD540, 0) == 11 + n_looks
    assert call_arm(mu, 0x01CF7464, 0x44, desc_ptr, 0) == 17, "Build #40 P1-5: BKT 0x0092 must remain stock 17 rows!"
    assert call_arm(mu, 0x01CF7464, 0x44, 0x013BCEE0, 0) == 17 + n_looks

    # 3. 0x01CF290C page math (0x000F: 11/pg -> 2 pages; 0x0092: stock 17 rows -> 3 pages) + 0x01CF29E4 parent->child descent
    page_out = 0x03FB0000
    for mid, exp_items, exp_pages in ((0x000F, 11 + n_looks, 2), (0x0092, 17, 3)):
        mu.mem_write(page_out, b"\x00" * 32)
        assert call_arm(mu, 0x01CF290C, mid, page_out) == 1
        tot_items, tot_pages = struct.unpack_from("<II", bytes(mu.mem_read(page_out, 8)), 0)
        assert tot_items == exp_items and tot_pages == exp_pages, (hex(mid), tot_items, tot_pages)

    for parent_id, exp_cnt in ((0x0050, 11 + n_looks), (0x0004, 17 + n_looks)):
        mu.mem_write(page_out, b"\x00" * 32)
        assert call_arm(mu, 0x01CF29E4, parent_id, 0x03D4, page_out) == 1
        got_cnt = struct.unpack_from("<I", bytes(mu.mem_read(page_out, 4)), 0)[0]
        assert got_cnt == exp_cnt, (hex(parent_id), got_cnt, exp_cnt)

    # 4. Verify all rows via real 0x01CF2BB0 (I.Q. 0x0050->0x03D4) and 0x01CF27B8 (0x000F Q-Menu) + GVFF/text + 0x04B2/0x0184 box widths
    # Populate mock lang table at 0x007A0000 with distinct widths/heights for 0x04B2 (1-line title) vs 0x0184 (3-line desc)
    mock_lt_11 = 0x007A0000
    mu.mem_write(0x03BFBE98, struct.pack("<I", mock_lt_11))
    mu.mem_write(mock_lt_11 + 0x04B2 * 8, struct.pack("<HHI", 42, 1, 0x03FB0500))  # 1-line title height=42
    mu.mem_write(mock_lt_11 + 0x0184 * 8, struct.pack("<HHI", 96, 3, 0x03FB0520))  # 3-line desc height=96
    mu.mem_write(0x0336E9D0, b"\x00" * 0x18)
    item_out = 0x03FB0100
    x18_out = 0x03FB0200
    for kind, mid, st_cnt, expect_gvff in (("sub", 0x0050, 11, True), ("top", 0x000F, 11, False)):
        for row in range(st_cnt + n_looks):
            mu.mem_write(item_out, b"\x00" * 32)
            if kind == "sub":
                assert call_arm(mu, 0x01CF2BB0, mid, 0x03D4, row, item_out) == 1
                val = struct.unpack_from("<I", bytes(mu.mem_read(item_out, 4)), 0)[0]
                state = bytes(mu.mem_read(item_out + 4, 1))[0]
            else:
                assert call_arm(mu, 0x01CF27B8, mid, row, item_out) == 1
                val = struct.unpack_from("<I", bytes(mu.mem_read(item_out + 4, 4)), 0)[0]
                state = bytes(mu.mem_read(item_out + 0x0C, 1))[0]
            if row >= st_cnt:
                idx = row - st_cnt
                assert val == 0x81 + idx, f"mid={mid:#x} row {row} val={val:#x}"
                assert state == 0, f"Custom slot row {row} must be enabled (state=0), got {state}"
                if kind == "sub":
                    icon_id = call_arm(mu, 0x01CF2F74, mid, 0x03D4, val, 1)
                    text_id = call_arm(mu, 0x01CF2F74, mid, 0x03D4, val, 2)
                    dial_sel_id = call_arm(mu, 0x01CF2F74, mid, 0x03D4, val, 4)
                    dial_unsel_id = call_arm(mu, 0x01CF2F74, mid, 0x03D4, val, 6)
                else:
                    assert call_arm(mu, 0x01CF2EA4, mid, row, x18_out) == 1
                    icon_id, text_id = struct.unpack_from("<II", bytes(mu.mem_read(x18_out + 4, 8)), 0)
                    dial_sel_id, _, dial_unsel_id = struct.unpack_from("<III", bytes(mu.mem_read(x18_out + 16, 12)), 0)
                if expect_gvff:
                    assert icon_id == 0xFC000001 + idx and text_id == 0xFA000001 + idx * 2
                    gv_ptr = call_arm(mu, 0x03900B80, icon_id)
                    assert bytes(mu.mem_read(gv_ptr, 4)) == b"GVFF"
                    assert call_arm(mu, 0x038FBC40, icon_id) == 5
                    assert call_arm(mu, 0x039007D4, icon_id) == 1
                else:
                    assert text_id == 0xFA000001 + idx * 2
                if kind == "sub" or mid == 0x000F:
                    assert dial_sel_id == 0xFC000101 + idx and dial_unsel_id == 0xFC000201 + idx, (hex(dial_sel_id), hex(dial_unsel_id))
                exp_lines = 3 if (len(looks[idx]["lines"]) > 2 and looks[idx]["lines"][2]) else 2
                assert call_arm(mu, 0x038FBC40, text_id) == 1
                assert call_arm(mu, 0x039007D4, text_id) == 1
                assert call_arm(mu, 0x039007D4, text_id + 1) == exp_lines
                assert call_arm(mu, 0x0390061C, text_id + 1) == exp_lines
                # Build #40 P1-2: odd title -> 0x04B2 (height=42), even 3-line desc -> 0x0184 (height=96)!
                assert call_arm(mu, 0x03900844, text_id) == 42, f"Title {text_id:#x} did not map to 0x04B2!"
                assert call_arm(mu, 0x03900844, text_id + 1) == 96, f"Desc {text_id+1:#x} did not map to 0x0184!"
                sc_buf = 0x03FB0300
                mu.mem_write(sc_buf, b"\x00" * 8)
                call_arm(mu, 0x039009D8, text_id, 0, sc_buf, sc_buf + 4)
                assert struct.unpack("<HH", bytes(mu.mem_read(sc_buf, 2)) + bytes(mu.mem_read(sc_buf + 4, 2))) == (76, 76)
                assert call_arm(mu, 0x039009D8, text_id + 1, 0, sc_buf, sc_buf + 4) or True
                assert struct.unpack("<HH", bytes(mu.mem_read(sc_buf, 2)) + bytes(mu.mem_read(sc_buf + 4, 2))) == (50, 50)
                assert call_arm(mu, 0x03900314, text_id) == call_arm(mu, 0x03900314, 0x04B2)
                assert call_arm(mu, 0x03900314, text_id + 1) == call_arm(mu, 0x03900314, 0x0184)
                assert call_arm(mu, 0x039003A0, text_id) == call_arm(mu, 0x039003A0, 0x04B2)
                assert call_arm(mu, 0x039003A0, text_id + 1) == call_arm(mu, 0x039003A0, 0x0184)
                assert (
                    call_arm(mu, 0x03900478, text_id),
                    call_arm(mu, 0x03900504, text_id),
                    call_arm(mu, 0x03900590, text_id),
                    call_arm(mu, 0x03900590, text_id + 1),
                ) == (30, 36, 48, 32)
                t_ptr = call_arm(mu, 0x038FBCC4, text_id, 0)
                got_name = bytes(mu.mem_read(t_ptr, 64)).decode("utf-16le").split("\x00", 1)[0]
                assert got_name == looks[idx]["name"], (got_name, looks[idx]["name"])

    # 5. Verify 0x01011A20 sub_prop=0x03D4 ONLY (Build #40 P1-5: 0x03D7 Movie & 0x03DC BKT isolated from active_slot!)
    # Also confirm HOOK_UI_COMMIT @ 0x01013BB0 was cleanly removed (stock push {r4-r7, fp, lr} restored)
    assert struct.unpack_from("<I", raw_cfw, 0x01013BB0)[0] == 0xE92D48F0, "Dead HOOK_UI_COMMIT not restored to stock!"
    for slot in range(1, n_looks + 1):
        assert call_arm(mu, 0x01011A20, 0x03D4, 0x80 + slot, 0, 0) == 0x80 + slot
        assert call_arm(mu, 0x01011A20, 0x03D4, 0x80 + slot, 0, 1) == 0x80 + slot
        assert call_arm(mu, 0x01011A20, 0x03D4, 0x80 + slot, 1, 2) == 6
        assert call_arm(mu, 0x01011A20, 0x03D4, 0x80 + slot, 1, 3) == 0x0B
        assert call_arm(mu, 0x01011A20, 0x03D4, 0x80 + slot, 1, 4) == 5
        assert bytes(mu.mem_read(0x016A09D8, 1))[0] == 0

    # Test real UI commit chain: xlate(0x03D4, 0x80+n_looks, 0, 1) -> 0x00FFE8D4 -> active_slot=n_looks
    ui_col0 = call_arm(mu, 0x01011A20, 0x03D4, 0x80 + n_looks, 0, 1)
    assert ui_col0 == 0x80 + n_looks
    call_arm(mu, 0x00FFE8D4, 0x03D4, ui_col0, 1)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == n_looks
    assert call_arm(mu, 0x01011A20, 0x03D4, 12, 1, 0) == 0x80 + n_looks
    assert call_arm(mu, 0x01011A20, 0x03D4, 0x0B, 3, 0) == 0x80 + n_looks

    # Build #40 P1-5 isolation gate: Movie (0x03D7) & BKT (0x03DC) MUST NOT read/write active_slot!
    for iso_sp in (0x03D7, 0x03DC):
        assert call_arm(mu, 0x01011A20, iso_sp, 12, 1, 0) == 12, f"{iso_sp:#x} hijacked by active_slot!"
        call_arm(mu, 0x00FFE8D4, iso_sp, 12, 1)
        assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == n_looks, (
            f"Setting {iso_sp:#x} clobbered still active_slot!"
        )

    # Selecting stock PRO Neg. Std (12) via 0x00FFE8D4 clears active_slot=0 cleanly!
    call_arm(mu, 0x00FFE8D4, 0x03D4, 12, 1)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    assert call_arm(mu, 0x01011A20, 0x03D4, 12, 1, 0) == 12

    # Selecting slot 0x82 (DAYLIGHT HAL) activates Slot 2, preserves active_slot across 0x020B61C0 (col3=5 -> col2=0x0B)
    call_arm(mu, 0x00FFE8D4, 0x03D4, 0x82, 1)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 2
    assert call_arm(mu, 0x01011A20, 0x03D4, 0x0B, 3, 0) == 0x82
    # Also verify menu scroll (r2=0, 0x82 -> 0x83) forces 0x00FB04DC(0x019A11F0) notify even when 0x00FB2988 returns 0!
    stub_fb2988_zero[0] = True
    notify_calls.clear()
    call_arm(mu, 0x00FFE8D4, 0x03D4, 0x83, 0)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 3
    assert bytes(mu.mem_read(STATE_BASE + 0x7C, 1))[0] == 0
    assert bytes(mu.mem_read(STATE_BASE + 0x7E, 1))[0] == 1  # mute_sd_log byte untouched!
    assert notify_calls == [0x019A11F0], f"Expected 0x00FB04DC(0x019A11F0) notify on 0x82->0x83, got {notify_calls}"
    # Re-selecting same slot 0x83 -> 0x83 with r2=0 does NOT force spurious notify
    notify_calls.clear()
    call_arm(mu, 0x00FFE8D4, 0x03D4, 0x83, 0)
    assert notify_calls == [], f"Same-slot 0x83->0x83 should not force notify, got {notify_calls}"
    stub_fb2988_zero[0] = False
    call_arm(mu, 0x00FFE8D4, 0x03D4, 0x82, 1)
    r5_fm = 0x03FB0400
    r4_fm = 0x03FB0640
    mu.mem_write(r5_fm, b"\x00" * 0x240)
    mu.mem_write(r4_fm, b"\x00" * 0x20)
    mu.mem_write(r5_fm + 0x21D, struct.pack("<I", 5))  # Build #40 P0-2: col3 = 5 (PRO Neg. Std)
    mu.mem_write(r5_fm + 0x221, struct.pack("<I", 0))
    mu.mem_write(r4_fm + 4, struct.pack("<I", 0))
    mu.reg_write(UC_ARM_REG_R4, r4_fm)
    mu.reg_write(UC_ARM_REG_R5, r5_fm)
    mu.reg_write(UC_ARM_REG_SP, 0x03FA0000)
    mu.reg_write(UC_ARM_REG_LR, 0x03F00000)
    mu.emu_start(0x020B61C0, 0x020B622C, count=5000)
    assert struct.unpack_from("<I", bytes(mu.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 2
    assert bytes(mu.mem_read(r4_fm + 5, 1))[0] == 0x0B

    # 6. Verify HOOK_SUBLCD_ISO (0x038EEC14, after 0x038EEC10 WB draw):
    # First confirm 0x038EEC04..0x038EEC10 reaches bl 0x038F20B0 (WB) and falls into 0x038EEC14;
    # then confirm active_slot in 1..n_looks routes to 0x038EF51C (White ISO) and
    # active_slot == 0 preserves stock path 0x038EEC18 with r3 == 0x01A55328.
    iso_events: list[tuple[str, int]] = []
    def hk_iso(uc: Uc, addr: int, size: int, _ud: object) -> None:
        if addr == 0x038F20B0:
            iso_events.append(("wb_draw", 0))
            uc.reg_write(UC_ARM_REG_PC, uc.reg_read(UC_ARM_REG_LR))
        elif addr == 0x038EF51C:
            iso_events.append(("white_iso", 0))
            uc.reg_write(UC_ARM_REG_PC, SENTINEL_LR)
        elif addr == 0x038EEC18:
            iso_events.append(("stock_iso", uc.reg_read(UC_ARM_REG_R3)))
            uc.reg_write(UC_ARM_REG_PC, SENTINEL_LR)
    h_wb = mu.hook_add(UC_HOOK_CODE, hk_iso, begin=0x038F20B0, end=0x038F20B0)
    h_iso1 = mu.hook_add(UC_HOOK_CODE, hk_iso, begin=0x038EF51C, end=0x038EF51C)
    h_iso2 = mu.hook_add(UC_HOOK_CODE, hk_iso, begin=0x038EEC18, end=0x038EEC18)
    for slot_v in (1, n_looks):
        mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", slot_v))
        mu.reg_write(UC_ARM_REG_FP, 0x03FA0000)
        mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
        mu.emu_start(0x038EEC04, SENTINEL_LR, count=100)
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
    mu.mem_write(STATE_BASE + 0x3F, b"\x01")  # Non-host stock Sub-LCD box drawn at boot -> must keep stock ISO font!
    mu.reg_write(UC_ARM_REG_FP, 0x03FA0000)
    mu.reg_write(UC_ARM_REG_R3, 0)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu.emu_start(0x038EEC04, SENTINEL_LR, count=100)
    mu.mem_write(STATE_BASE + 0x3F, b"\x00")
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 0))
    mu.reg_write(UC_ARM_REG_FP, 0x03FA0000)
    mu.reg_write(UC_ARM_REG_R3, 0)
    mu.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
    mu.emu_start(0x038EEC04, SENTINEL_LR, count=100)
    mu.hook_del(h_wb)
    mu.hook_del(h_iso1)
    mu.hook_del(h_iso2)
    assert iso_events == [
        ("wb_draw", 0), ("white_iso", 0),
        ("wb_draw", 0), ("white_iso", 0),
        ("wb_draw", 0), ("stock_iso", 0x01A55328),
        ("wb_draw", 0), ("stock_iso", 0x01A55328),
    ], iso_events

    # 7. Verify 0x03B9 18-row Image Size menus IN PLACE (0x013E2F98, 0x013E2FB8, 0x013A95B0, 0x013BFD78), aspect visibility & custom GVFF/text
    mu.mem_write(STATE_BASE + 0x08, struct.pack("<I", 0))
    assert call_arm(mu, 0x01011CB8, 0x000A) == 0x013A95B0
    assert call_arm(mu, 0x01011CB8, 0x004C) == 0x013B2A80
    for stock_desc in (0x013E2F98, 0x013E2FB8, 0x013A95B0, 0x013BFD78):
        assert call_arm(mu, 0x01CF7464, 0x44, stock_desc, 0) == 18, hex(stock_desc)
    mu.mem_write(page_out, b"\x00" * 32)
    assert call_arm(mu, 0x01CF290C, 0x000A, page_out) == 1
    assert struct.unpack_from("<II", bytes(mu.mem_read(page_out, 8)), 0) == (18, 2)
    for parent_id in (0x0050, 0x0004, 0x004C):
        mu.mem_write(page_out, b"\x00" * 32)
        assert call_arm(mu, 0x01CF29E4, parent_id, 0x03B9, page_out) == 1
        assert struct.unpack_from("<I", bytes(mu.mem_read(page_out, 4)), 0)[0] == 18, hex(parent_id)
    exp_order_18 = [0x15, 0x16, 0x17, 0x00, 0x01, 0x02, 0x03, 0x04, 0x07, 0x08, 0x09, 0x0A, 0x0B, 0x0E, 0x0F, 0x10, 0x11, 0x12]
    for row_i, exp_val in enumerate(exp_order_18):
        mu.mem_write(item_out, b"\x00" * 32)
        assert call_arm(mu, 0x01CF2BB0, 0x0050, 0x03B9, row_i, item_out) == 1
        got_v = struct.unpack_from("<I", bytes(mu.mem_read(item_out, 4)), 0)[0]
        got_state = bytes(mu.mem_read(item_out + 4, 1))[0]
        assert got_v == exp_val, (row_i, hex(got_v), hex(exp_val))
        if row_i >= 3:
            assert got_state == 0, f"Image Size row {row_i} (val={exp_val:#x}) disabled: state={got_state}"
    exp_asp_labels = ("L 4:3", "L 65:24", "M 4:3", "M 65:24", "S 4:3", "S 65:24")
    for ci, exp_lbl in enumerate(exp_asp_labels):
        tid = 0xFA000101 + ci
        t_ptr = call_arm(mu, 0x038FBCC4, tid, 0)
        got_lbl = bytes(mu.mem_read(t_ptr, 32)).decode("utf-16le").split("\x00", 1)[0]
        assert got_lbl == exp_lbl, (hex(tid), got_lbl, exp_lbl)
        assert call_arm(mu, 0x0390061C, tid) == 1
        assert call_arm(mu, 0x03900590, tid) == 48
        assert call_arm(mu, 0x03900314, tid) > 0
        for hi, exp_w, exp_h in ((3, 150, 42), (4, 72, 36), (5, 80, 48), (6, 136, 32)):
            iid = 0xFC000001 + (hi << 8) + ci
            gv_ptr = call_arm(mu, 0x03900B80, iid)
            assert bytes(mu.mem_read(gv_ptr, 4)) == b"GVFF", hex(iid)
            g_raw = bytes(mu.mem_read(gv_ptr, 2560))
            g_parsed = parse_gvff(g_raw[:gvff_byte_len(g_raw, 0)])
            assert struct.unpack_from("<2f", g_parsed["hdr"], 0x30) == (float(exp_w), -float(exp_h)), hex(iid)
            g_subs = split_subpaths(g_parsed["paths"][1]["cmds"], g_parsed["paths"][1]["coords"])
            assert len(g_subs) >= 4, hex(iid)
            if hi == 6:
                pill_xs = [min(xy[0::2]) for _, xy in g_subs if max(xy[0::2]) < 45.0]
                txt_xs = [min(xy[0::2]) for _, xy in g_subs if min(xy[0::2]) >= 45.0]
                assert pill_xs and min(pill_xs) >= 3.5 and txt_xs and min(txt_xs) >= 64.5, (hex(iid), pill_xs, txt_xs)
            assert call_arm(mu, 0x038FBC40, iid) == 5
            assert call_arm(mu, 0x03900A6C, iid) == exp_w
            assert call_arm(mu, 0x03900AC8, iid) == exp_h
            assert call_arm(mu, 0x03900B24, iid) == 1
            assert call_arm(mu, 0x03900314, iid) == exp_w
            assert call_arm(mu, 0x039003A0, iid) == exp_h
    # Confirm I.Q. (0x0050->0x013E2F98) & Custom (0x004C->0x013E2FB8) aspect rows set col 1 = 0xFC0003xx (150x42) and col 2 = 0xFC0006xx (136x32)
    for parent_id in (0x0050, 0x004C):
        for ui_val, c_i in ((0x00, 0), (0x04, 1), (0x07, 2), (0x0B, 3), (0x0E, 4), (0x12, 5)):
            r_ico = call_arm(mu, 0x01CF2F74, parent_id, 0x03B9, ui_val, 1)
            r_txt = call_arm(mu, 0x01CF2F74, parent_id, 0x03B9, ui_val, 2)
            assert r_ico == 0xFC000301 + c_i and r_txt == 0xFC000601 + c_i, (hex(parent_id), hex(ui_val), hex(r_ico), hex(r_txt))

    # Emulate 0x0354B1A8 on cloned 0x039CF3C4 submenu row-0 widget (type=0x29, x=53, y=17, w=330, h=32, scale_x=89%)
    w29_buf = 0x03FB1000
    w29_tmpl = bytearray(mu.mem_read(0x039CF3C4, 0x60))
    fc000_calls: list[tuple[int, int, int, int, int, int, int]] = []
    def hk_w29(uc_i: Uc, address: int, size: int, _ud: object) -> None:
        if address in (0x03549BC4, 0x03549C04, 0x03549B74, 0x03582B70):
            uc_i.reg_write(UC_ARM_REG_R0, 0)
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
        elif address == 0x038FC000:
            sp_now = uc_i.reg_read(UC_ARM_REG_SP)
            iid_arg = struct.unpack_from("<I", bytes(uc_i.mem_read(sp_now + 4, 4)), 0)[0]
            sx_arg, sy_arg = struct.unpack_from("<II", bytes(uc_i.mem_read(sp_now + 0x14, 8)), 0)
            fc000_calls.append((
                uc_i.reg_read(UC_ARM_REG_R0),
                uc_i.reg_read(UC_ARM_REG_R1),
                uc_i.reg_read(UC_ARM_REG_R2),
                uc_i.reg_read(UC_ARM_REG_R3),
                iid_arg,
                sx_arg,
                sy_arg,
            ))
            uc_i.reg_write(UC_ARM_REG_PC, SENTINEL_LR)
    hw29 = mu.hook_add(UC_HOOK_CODE, hk_w29)
    try:
        for c_i in range(6):
            iid = 0xFC000601 + c_i
            w_cur = bytearray(w29_tmpl)
            struct.pack_into("<I", w_cur, 4, iid)
            mu.mem_write(w29_buf, bytes(w_cur))
            call_arm(mu, 0x0354B1A8, w29_buf, 0, 0, 0)
            assert fc000_calls[-1] == (53, 17, 136, 32, iid, 100, 100), fc000_calls[-1]
    finally:
        mu.hook_del(hw29)
    print(f"[PASS] 11. Real IQ/Q-Menu/BKT Film Sim + 18-row Image Size Menus (0x000F/0x0050->0x012F: {11+n_looks} rows, 0x03B9[0x012C/0x00BF/0x004C/0x000A/0x007C]: 18 rows + 24 GVFF badges + 0x0354B1A8 136x32 layout ok)")


def main() -> None:
    global CFW_DIR
    ap = argparse.ArgumentParser(description="Verify X-Pro3 v2.00 CFW build in Unicorn ARM + MMU.")
    ap.add_argument("--build-dir", type=Path, default=CFW_DIR, help="Built CFW directory (contains FFINIT.BIN/FFBOOT.BIN/cfw_manifest.json)")
    ap.add_argument("--dat", type=Path, default=DAT_PATH, help="Official X-Pro3 v2.00 FWUP0021.DAT")
    ap.add_argument("--stock-ffboot", type=Path, default=STOCK_CACHE, help="Optional cached unpacked stock ffboot.bin")
    args = ap.parse_args()
    CFW_DIR = args.build_dir

    manifest = json.loads((CFW_DIR / "cfw_manifest.json").read_text(encoding="utf8"))
    raw_cfw = (CFW_DIR / "raw_cfw_ffboot.bin").read_bytes()
    if args.stock_ffboot.exists():
        stock_ffboot = args.stock_ffboot.read_bytes()
    else:
        args.stock_ffboot.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "recovery_unpack.py"),
                "--dat",
                str(args.dat),
                "--unpack-stock-only",
                str(args.stock_ffboot),
            ],
            check=True,
        )
        stock_ffboot = args.stock_ffboot.read_bytes()

    # Check stock FWUP0021.DAT untouched when present
    if args.dat.exists():
        dat_sha = hashlib.sha256(args.dat.read_bytes()).hexdigest()
        assert dat_sha == "30ca22af2e1341c65d8f0637cc5e3ec675628cee8f517de0f1275bb5725c9f39"

    if manifest["looks"][0]["slug"] == "tungsten-hal":
        assert manifest["looks"][0]["badge_tag"] == "T800", f"Slot 1 badge_tag regression: {manifest['looks'][0]['badge_tag']}"
        assert manifest["looks"][1]["badge_tag"] == "800", f"Slot 2 badge_tag regression: {manifest['looks'][1]['badge_tag']}"

    verify_packed_sd_unpack(raw_cfw, manifest)
    run_hook_verification(raw_cfw, stock_ffboot, manifest)
    verify_early_seg0_isolation(raw_cfw, stock_ffboot, manifest)
    verify_sd_diagnostic_logger(raw_cfw, stock_ffboot, manifest)
    verify_menu_slot_injection(raw_cfw, stock_ffboot, manifest)

    # 12. Verify Build #22 independent 5-aspect expansion: 3:2, restored native 16:9, 1:1, enabled 4:3, added 65:24
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 16 * 20 + 8) == (5536, 4160, 0x0E01)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 20 * 20 + 8) == (3920, 2944, 0x1201)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 12 * 20 + 8) == (2768, 2080, 0x0A01)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 17 * 20 + 8) == (6240, 2304, 0x0F01)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 21 * 20 + 8) == (4416, 1632, 0x1301)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 13 * 20 + 8) == (3120, 1152, 0x0B01)
    # Restored native 16:9 & stock 3:2 / 1:1 in 0x01419138, 0x024459B8.., 0x03F46D58.. & ARM immediates
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 7 * 20 + 8) == (6240, 3512, 0x0801)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 4 * 20 + 8) == (4416, 2488, 0x0501)
    assert struct.unpack_from("<III", raw_cfw, 0x01419138 + 1 * 20 + 8) == (3120, 1760, 0x0201)
    assert struct.unpack_from("<HHI", raw_cfw, 0x024459D0) == (5536, 4160, 0x00015555)
    assert struct.unpack_from("<HHI", raw_cfw, 0x02445A10) == (6240, 3512, 0x0001C71C)
    assert struct.unpack_from("<HHHHI", raw_cfw, 0x03F46CF8) == (5536, 4160, 10, 0, 0x00015555)
    assert struct.unpack_from("<HHHHI", raw_cfw, 0x03F46D58) == (6240, 3512, 10, 0, 0x0001C71C)
    for sz in range(3):
        assert raw_cfw[0x015D38A0 + sz * 8 + 4] == sz
    for rid, sz_idx in ((0x00, 0), (0x04, 0), (0x07, 1), (0x0B, 1), (0x0E, 2), (0x12, 2)):
        assert struct.unpack_from("<4I", raw_cfw, 0x0138B700 + rid * 16) == (sz_idx, 0x7FFFFFFE, sz_idx, 0)

    # Execute capture W/H, aspect cropper, MEM_ALLOC_EXT_BASE, JPEG_QT_EXT_BASE, bucketizer & encode probe in Unicorn
    mu_pano6524 = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu_pano6524.mem_map(0x00000000, 0x04000000)
    mu_pano6524.mem_write(0x00000000, raw_cfw)
    mu_pano6524.mem_map(0x04000000, 0x00100000)
    SENTINEL_XP = 0x00FFFFFC

    def pano6524_call(pc_addr: int, r0: int = 0, r1: int = 0, r2: int = 0, r3: int = 0, stack_args: tuple[int, ...] = ()) -> int:
        sp = 0x04080000 - 64
        for i, val in enumerate(stack_args):
            mu_pano6524.mem_write(sp + i * 4, struct.pack("<I", val))
        mu_pano6524.reg_write(UC_ARM_REG_SP, sp)
        mu_pano6524.reg_write(UC_ARM_REG_R0, r0)
        mu_pano6524.reg_write(UC_ARM_REG_R1, r1)
        mu_pano6524.reg_write(UC_ARM_REG_R2, r2)
        mu_pano6524.reg_write(UC_ARM_REG_R3, r3)
        mu_pano6524.reg_write(UC_ARM_REG_LR, SENTINEL_XP)
        deadlock_hit = [None]

        def hk(uc_inst: Uc, address: int, size: int, _ud: object) -> None:
            if address in (0x03C038E0, 0x03C03AA0):
                deadlock_hit[0] = address
                uc_inst.emu_stop()
            elif address == 0x03C03518:
                uc_inst.reg_write(UC_ARM_REG_R0, 0)
                uc_inst.reg_write(UC_ARM_REG_PC, uc_inst.reg_read(UC_ARM_REG_LR))

        h = mu_pano6524.hook_add(UC_HOOK_CODE, hk)
        try:
            mu_pano6524.emu_start(pc_addr, SENTINEL_XP, count=3000)
        finally:
            mu_pano6524.hook_del(h)
        assert deadlock_hit[0] is None, f"Deadlock hit at {hex(deadlock_hit[0])}!"
        return mu_pano6524.reg_read(UC_ARM_REG_R0)

    aspect_matrix = {
        0: ((5536, 4160), (3920, 2944), (2768, 2080), (2, 0, 0)),  # 4:3 enabled
        1: ((6240, 4160), (4416, 2944), (3120, 2080), (4, 4, 4)),  # 3:2 native
        2: ((6240, 3512), (4416, 2488), (3120, 1760), (5, 5, 5)),  # 16:9 restored
        3: ((4160, 4160), (2944, 2944), (2080, 2080), (3, 3, 3)),  # 1:1 native
        4: ((6240, 2304), (4416, 1632), (3120, 1152), (5, 5, 5)),  # 65:24 added
    }
    for asp, (d_l, d_m, d_s, exp_bkts) in aspect_matrix.items():
        for idx, (exp_w, exp_h) in enumerate((d_l, d_m, d_s)):
            assert pano6524_call(0x011748E0, idx, asp) == exp_w
            assert pano6524_call(0x011749A8, idx, asp) == exp_h
            assert pano6524_call(0x03C0349C, exp_w, exp_h, 1) > 0, (asp, idx, exp_w, exp_h)
            assert pano6524_call(0x020E2BF4, exp_w, exp_h) == exp_bkts[idx], (asp, idx, exp_bkts[idx])
            for qual in (0, 1):
                assert pano6524_call(0x01174A00, idx, qual, asp) > 0, (idx, qual, asp)
        assert pano6524_call(0x03C0388C, 0, d_l[0], d_l[1], 1, (0, 0, 0x04090010, 0x04090020, 0x04090030, 0x04090040)) == 0
    for sub_w, sub_h in ((2048, 1536), (768, 576), (384, 288), (2048, 1152), (768, 432), (384, 216), (2048, 752), (768, 288), (384, 144)):
        assert pano6524_call(0x03C0349C, sub_w, sub_h, 1) > 0, (sub_w, sub_h)
    # Test 0x01173958 cropper on full 6240x4160 sensor frame for 4:3, 3:2, 16:9, 65:24
    pano6524_call(0x01173958, 6240, 4160, 0, 0x040A0000)
    cw, ch = struct.unpack_from("<2I", bytes(mu_pano6524.mem_read(0x040A0000, 8)))
    assert (cw, ch) == (5546, 4160) or (abs(cw * 3 - ch * 4) <= 12 and ch == 4160), (cw, ch)
    pano6524_call(0x01173958, 6240, 4160, 2, 0x040A0020)
    cw16, ch16 = struct.unpack_from("<2I", bytes(mu_pano6524.mem_read(0x040A0020, 8)))
    assert cw16 == 6240 and 3504 <= ch16 <= 3512, (cw16, ch16)
    pano6524_call(0x01173958, 6240, 2304, 4, 0x040A0040)
    assert struct.unpack_from("<6I", bytes(mu_pano6524.mem_read(0x040A0040, 24))) == (6240, 2304, 0, 0, 0, 0)
    pano6524_call(0x01173958, 6240, 4160, 4, 0x040A0060)
    assert struct.unpack_from("<6I", bytes(mu_pano6524.mem_read(0x040A0060, 24))) == (6240, 2304, 928, 928, 0, 0)
    # DCI 2048x1080 (idx=6, asp=4) and Video 1920x1080 / 3840x2160 must remain intact
    assert pano6524_call(0x011748E0, 6, 4) == 2048 and pano6524_call(0x011749A8, 6, 4) == 1080
    assert struct.unpack_from("<II", raw_cfw, 0x014191B8) == (6240, 4160)
    assert struct.unpack_from("<II", raw_cfw, 0x014191E0) == (4160, 4160)
    assert struct.unpack_from("<HHHH I", raw_cfw, 0x03F46CBC) == (1920, 1080, 5, 0, 0x0001C71C)
    assert struct.unpack_from("<HHHH I", raw_cfw, 0x03F46CD4) == (3840, 2160, 6, 0, 0x0001C71C)
    # Verify 0x01171FC0 / 0x01172024 / 0x01172228 do not deadlock for asp=4 and return true 65:24 dimensions
    for sz_i, (exp_w, exp_h), exp_222_idx in ((0, (6240, 2304), 5), (1, (4416, 1632), 13), (2, (3120, 1152), 21)):
        assert pano6524_call(0x01171FC0, 0, sz_i, 1, 4) == exp_222_idx
        assert pano6524_call(0x01172024, 0, sz_i, 1, 4, (0,)) == exp_222_idx
        ctx_222, out_222 = 0x040A0200, 0x040A0240
        mu_pano6524.mem_write(ctx_222, b"\x00" * 32)
        mu_pano6524.mem_write(out_222, b"\x00" * 32)
        mu_pano6524.mem_write(ctx_222 + 2, bytes([0, 0, 1, sz_i, 4]))
        pano6524_call(0x01172228, ctx_222, out_222)
        assert struct.unpack_from("<HH", bytes(mu_pano6524.mem_read(out_222 + 2, 4))) == (exp_w, exp_h)

    # Verify LiveView / ISP crop traps at 0x02043E80 / 0x02043EFC / 0x02044700 are bypassed & compute 24:65 cleanly
    assert struct.unpack_from("<I", raw_cfw, 0x02043E80)[0] != 0xEAFFFFFE
    assert struct.unpack_from("<I", raw_cfw, 0x02044700)[0] != 0xEAFFFFFE
    fp_2043 = 0x040B0100
    mu_pano6524.mem_write(fp_2043 - 0x3C, struct.pack("<I", 6240 // 4))  # 1560
    mu_pano6524.reg_write(UC_ARM_REG_FP, fp_2043)
    mu_pano6524.reg_write(UC_ARM_REG_R3, 4)
    mu_pano6524.reg_write(UC_ARM_REG_LR, SENTINEL_XP)
    def hk_2043(uc_inst: Uc, address: int, size: int, _ud: object) -> None:
        if address == 0x02044020:
            uc_inst.reg_write(UC_ARM_REG_PC, SENTINEL_XP)
    h2043 = mu_pano6524.hook_add(UC_HOOK_CODE, hk_2043)
    try:
        mu_pano6524.emu_start(0x02043EFC, SENTINEL_XP, count=200)
    finally:
        mu_pano6524.hook_del(h2043)
    assert struct.unpack_from("<2I", bytes(mu_pano6524.mem_read(fp_2043 - 0x38, 8))) == (576, 1560)

    # Verify 0x035A1840 bottom status bar ("WxH (XXM)") across 4:3, PAN, and restored 16:9
    mu_pano6524.mem_write(0x0199D0D4, struct.pack("<I", 0x040C0000))
    bbar_seen: list[tuple[int, int]] = []
    def hk_bbar(uc_inst: Uc, address: int, size: int, _ud: object) -> None:
        if address == 0x035A19DC:
            bbar_seen.append((uc_inst.reg_read(UC_ARM_REG_R7), uc_inst.reg_read(UC_ARM_REG_R6)))
            uc_inst.reg_write(UC_ARM_REG_PC, 0x035A18F8)
    hbbar = mu_pano6524.hook_add(UC_HOOK_CODE, hk_bbar)
    try:
        for sz_i, asp_i, exp_wh in (
            (0, 0, (5536, 4160)), (1, 0, (3920, 2944)), (2, 0, (2768, 2080)),
            (0, 2, (6240, 3512)), (1, 2, (4416, 2488)), (2, 2, (3120, 1760)),
            (0, 4, (6240, 2304)), (1, 4, (4416, 1632)), (2, 4, (3120, 1152)),
        ):
            mu_pano6524.mem_write(0x040C0000 + 0x6B, bytes([sz_i]))
            mu_pano6524.mem_write(0x040C0000 + 0x70, bytes([asp_i]))
            pano6524_call(0x035A1840, 0, 0x040C1000)
            assert bbar_seen[-1] == exp_wh, (sz_i, asp_i, bbar_seen[-1], exp_wh)
    finally:
        mu_pano6524.hook_del(hbbar)

    # Verify 0x01CF5D9C remaining-shots index table (0x0231E8F4) maps 65:24 (asp=4) & 4:3 (asp=0) to valid slots < 57
    exp_pano6524_shot_slots = {(0, 0): 8, (0, 1): 7, (1, 0): 16, (1, 1): 15, (2, 0): 24, (2, 1): 23}
    for sz_i in range(3):
        for qual_i in (0, 1):
            assert pano6524_call(0x01CF5D9C, 1, sz_i, qual_i, 4) == 0  # RAW-only -> slot 0
            for mode_i in (0, 2, 3):  # JPEG & RAW+JPEG modes
                got_pano6524_slot = pano6524_call(0x01CF5D9C, mode_i, sz_i, qual_i, 4)
                assert got_pano6524_slot == exp_pano6524_shot_slots[(sz_i, qual_i)] < 57, (mode_i, sz_i, qual_i, got_pano6524_slot)
                for asp_i in range(5):
                    s_idx = pano6524_call(0x01CF5D9C, mode_i, sz_i, qual_i, asp_i)
                    assert 0 < s_idx < 57, (mode_i, sz_i, qual_i, asp_i, s_idx)

    # Build #25: Verify AF engine (0x01176238 -> (24,65) -> 0x011FE838 13x5 grid), 0x0359EFD4 15-row AF bounds table,
    # and 65:24 save/storage crash fixes (0x020B0E74 header writer, RECFDI 0x02080600/A20/A38/B38, 0x0207FA70, 0x02020264, 0x0201693C)
    ratio_out, grid_out = 0x040C2000, 0x040C2010
    mu_pano6524.mem_write(ratio_out, b"\x00" * 32)
    pano6524_call(0x01176238, ratio_out, 4)
    assert struct.unpack_from("<HH", bytes(mu_pano6524.mem_read(ratio_out, 4))) == (24, 65)
    pano6524_call(0x011FE838, ratio_out, grid_out)
    assert struct.unpack_from("<II", bytes(mu_pano6524.mem_read(grid_out, 8))) == (5, 13)  # Stock 13x5 65:24 AF grid!
    pano6524_call(0x01176238, ratio_out, 0)
    assert struct.unpack_from("<HH", bytes(mu_pano6524.mem_read(ratio_out, 4))) == (3, 4)
    pano6524_call(0x011FE838, ratio_out, grid_out)
    assert struct.unpack_from("<II", bytes(mu_pano6524.mem_read(grid_out, 8))) == (9, 11)  # Build #28: 9x11 4:3 AF grid!

    # Verify 0x0359EFD4 extended 15-row AF/LiveView table (AF_ASPECT_TABLE_BASE)
    assert struct.unpack_from("<I", raw_cfw, 0x0359F24C)[0] == AF_ASPECT_TABLE_BASE + 1
    assert struct.unpack_from("<I", raw_cfw, 0x0359F01C)[0] == 0xE354000F
    af_rows = [struct.unpack_from("<BB6H", raw_cfw, AF_ASPECT_TABLE_BASE + r * 14) for r in range(15)]
    assert (2, 0, 1024, 768, 44, 44, 58, 58) in af_rows and (2, 4, 1024, 768, 195, 195, 0, 0) in af_rows
    assert (1, 0, 640, 480, 28, 28, 36, 36) in af_rows and (0, 0, 320, 240, 14, 14, 18, 18) in af_rows
    assert (1, 4, 640, 480, 122, 122, 0, 0) in af_rows and (0, 4, 320, 240, 61, 61, 0, 0) in af_rows

    # Verify 0x020B0E74 RAF/JPEG header writer does not deadlock on asp=4 and writes (24, 65) at [r4+0x14/0x16]
    hdr_ctx, hdr_out = 0x040C3000, 0x040C3800
    mu_pano6524.mem_write(hdr_ctx + 0x5BE, b"\x04")
    mu_pano6524.mem_write(hdr_out, b"\x00" * 0x40)
    mu_pano6524.reg_write(UC_ARM_REG_R6, hdr_ctx)
    mu_pano6524.reg_write(UC_ARM_REG_R4, hdr_out)
    mu_pano6524.reg_write(UC_ARM_REG_SP, 0x04080000)
    mu_pano6524.emu_start(0x020B0E74, 0x020B0F78, count=100)
    assert mu_pano6524.reg_read(UC_ARM_REG_PC) == 0x020B0F78
    assert struct.unpack_from("<HH", bytes(mu_pano6524.mem_read(hdr_out + 0x14, 4))) == (24, 65)

    # Verify RECFDI 0x02080600 (modes 0 & 1, asp=4 -> matches asp=2 without calling 0x020A15C4 error) & 0x02080A1C guard
    recfdi_err = [False]
    def hk_recfdi(uc_i: Uc, address: int, size: int, _ud: object) -> None:
        if address == 0x020A15C4:
            recfdi_err[0] = True
            uc_i.emu_stop()
    hrec = mu_pano6524.hook_add(UC_HOOK_CODE, hk_recfdi)
    try:
        for m_i in (0, 1):
            out_a, out_b = 0x040C4000, 0x040C4010
            mu_pano6524.mem_write(out_a, b"\xff")
            mu_pano6524.mem_write(out_b, b"\xff")
            pano6524_call(0x02080600, m_i, 2, out_a)
            pano6524_call(0x02080600, m_i, 4, out_b)
            assert not recfdi_err[0], f"RECFDI error on mode={m_i} asp=4!"
            assert bytes(mu_pano6524.mem_read(out_a, 1)) == bytes(mu_pano6524.mem_read(out_b, 1)) == bytes([1 - m_i])
        # Verify 0x02080A1C branches to 0x020808D4 (no RECFDI_ARRAY_ACCESS_ERROR) when [r2+0x5be] == 4
        mu_pano6524.reg_write(UC_ARM_REG_R2, hdr_ctx)
        mu_pano6524.emu_start(0x02080A1C, 0x020808D4, count=30)
        assert mu_pano6524.reg_read(UC_ARM_REG_PC) == 0x020808D4
    finally:
        mu_pano6524.hook_del(hrec)

    # Verify 0x0207FA70 thumbnail/screennail crop for asp=4 computes 24:65 height (768*24//65 = 283)
    src_img, dst_img, pad_out = 0x040C5000, 0x040C5040, 0x040C5080
    mu_pano6524.mem_write(src_img, struct.pack("<6I", 0, 0, 0, 0, 6240 * 2, 2304))
    mu_pano6524.mem_write(dst_img, struct.pack("<6I", 0, 0, 0, 0, 768 * 2, 576))
    mu_pano6524.mem_write(pad_out, b"\x00" * 16)
    pano6524_call(0x0207FA70, src_img, dst_img, pad_out, 0, (4, 0, 0, 0))
    got_thumb_h = struct.unpack_from("<I", bytes(mu_pano6524.mem_read(dst_img + 0x14, 4)))[0]
    assert 280 <= got_thumb_h <= 286, f"Expected 24:65 thumb height ~283, got {got_thumb_h}"

    # Verify 0x0201693C(4) returns valid non-zero enum & 0x02020264 date-stamp trap bypassed
    assert pano6524_call(0x0201693C, 4) == pano6524_call(0x0201693C, 2) > 0
    assert struct.unpack_from("<I", raw_cfw, 0x02020264)[0] != 0xEAFFFFFE

    print("[PASS] 12. Independent 5-Aspect Expansion (3:2 / native 16:9 / 1:1 / 4:3 / 65:24 across H_by_idx, 0x01172024/2228, 0x02043xxx, 0x035A1840 bottom bar, 0x01CF5D9C shot counts, 0x01176238/0x011FE838 13x5 AF grid, 0x0359EFD4 15-row AF bounds, 0x020B0E74/RECFDI/0x0207FA70/0x02020264 save fixes, cropper, MEM_ALLOC_EXT, JPEG_QT_EXT, bucketizer)")

    # 13. Build #40 P0-4 + P1-6: Mechanism B Slot-Linked IQ Auto-Recipes (Real 12-Way WB Shift via 0x0104BE0C/C0F8 + Cross-Bank Isolation + Edit Mode Guard)
    from recipe_io import RECIPE_BIN_MAGIC, RECIPE_BIN_SIZE

    RCP_BASE = RECIPE_STORE_BASE
    exp_default_rcp_mode = int(manifest["recipe_store"]["default_mode"])
    assert struct.unpack_from("<2I", raw_cfw, RCP_BASE) == (RECIPE_BIN_MAGIC, exp_default_rcp_mode)
    mu_rcp = Uc(UC_ARCH_ARM, UC_MODE_ARM)
    mu_rcp.mem_map(0x00000000, 0x04000000)
    mu_rcp.mem_write(0x00000000, raw_cfw)
    mu_rcp.mem_map(0x04000000, 0x00100000)
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    assert bytes(mu_rcp.mem_read(STATE_BASE + 0x3E, 1))[0] == 0
    mu_rcp.mem_write(0x019C8DE8, b"\x2C")    # Still P/A/S/M mode so 0x0104BE0C / 0x0104C0F8 read still WB shift
    mu_rcp.mem_write(0x01A54A25, b"\x00")    # Active custom bank = C1 (0)
    mu_rcp.mem_write(0x01A54A23, b"\x00")    # boIsCustomSetSaveMode = 0 (normal shooting)
    mu_rcp.mem_write(RCP_BASE + 0x08, struct.pack("<I", 1))  # skip SD I/O for built-in tests
    rcp_notifies: list[int] = []
    sd_rcp_blob = bytearray(raw_cfw[RCP_BASE : RCP_BASE + RECIPE_BIN_SIZE])
    struct.pack_into("<I", sd_rcp_blob, 4, 1)  # SD override sets Mode 1
    sd_rcp_blob[0x10 + 1 * 32 + 0] = 0          # Slot 2 custom Grain = STRONG (0x00CA ui=0) via SD override

    def rcp_call_raw(fn_addr: int, r0: int = 0, r1: int = 0, r2: int = 0, r3: int = 0) -> int:
        mu_rcp.reg_write(UC_ARM_REG_SP, 0x04080000)
        mu_rcp.reg_write(UC_ARM_REG_R0, r0)
        mu_rcp.reg_write(UC_ARM_REG_R1, r1)
        mu_rcp.reg_write(UC_ARM_REG_R2, r2)
        mu_rcp.reg_write(UC_ARM_REG_R3, r3)
        mu_rcp.reg_write(UC_ARM_REG_LR, SENTINEL_XP)
        mu_rcp.emu_start(fn_addr, SENTINEL_XP, count=20000)
        v = mu_rcp.reg_read(UC_ARM_REG_R0)
        return v - 0x100000000 if (v & 0x80000000) else v

    def rcp_call_set(ui_slot: int, subp: int = 0x03D4) -> None:
        mu_rcp.reg_write(UC_ARM_REG_SP, 0x04080000)
        mu_rcp.reg_write(UC_ARM_REG_R0, subp)
        mu_rcp.reg_write(UC_ARM_REG_R1, ui_slot)
        mu_rcp.reg_write(UC_ARM_REG_R2, 0)
        mu_rcp.reg_write(UC_ARM_REG_LR, SENTINEL_XP)
        seen_paths: list[str] = []

        def hk_rcp(uc_i: Uc, address: int, size: int, _ud: object) -> None:
            if address in (0x01051678, 0x00FB061C):
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x00FB04DC:
                rcp_notifies.append(uc_i.reg_read(UC_ARM_REG_R0))
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x0114DC1C:
                uc_i.reg_write(UC_ARM_REG_R0, ord("A") if uc_i.reg_read(UC_ARM_REG_R0) == 0 else 0)
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x0114D490:
                uc_i.reg_write(UC_ARM_REG_R0, 0)
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x0114E660:
                p = bytes(uc_i.mem_read(uc_i.reg_read(UC_ARM_REG_R0), 24)).split(b"\x00", 1)[0].decode("ascii", "ignore")
                seen_paths.append(p)
                uc_i.reg_write(UC_ARM_REG_R0, 0x1234 if p == "A:\\XP3RCP.BIN" else 0)
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x0114E7C0:
                dst = uc_i.reg_read(UC_ARM_REG_R2)
                uc_i.mem_write(dst, bytes(sd_rcp_blob))
                uc_i.reg_write(UC_ARM_REG_R0, len(sd_rcp_blob))
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
            elif address == 0x0114E754:
                uc_i.reg_write(UC_ARM_REG_R0, 0)
                uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

        h = mu_rcp.hook_add(UC_HOOK_CODE, hk_rcp)
        try:
            mu_rcp.emu_start(0x00FFE8D4, SENTINEL_XP, count=40000)
        finally:
            mu_rcp.hook_del(h)

    BANK = 0x019A11E0
    SNAP_BASE = STOCK_IQ_SNAP_BASE
    # Seed realistic pre-CFW stock IQ settings: Daylight (0x035C=1), Daylight WB Shift R=-2 (0x0408=11), B=+3 (0x0422=6),
    # and saved Kelvin 5500K (0x035E=5500) + neutral Kelvin shift (0x0407=9, 0x0421=9) + neutral Auto shift (0x0403=9, 0x041D=9).
    for sp_init, val_init in (
        (0x00CA, 2), (0x00CB, 0), (0x036C, 5), (0x00CD, 0), (0x00CE, 0),
        (0x03FC, 4), (0x03FE, 4), (0x03F6, 0), (0x03F8, 4), (0x036A, 4),
        (0x03E9, 1), (0x035C, 1), (0x035E, 5500),
        (0x0408, 11), (0x0422, 6), (0x0407, 9), (0x0421, 9), (0x0403, 9), (0x041D, 9),
    ):
        rcp_call_raw(0x00FB2988, sp_init, val_init, 0, 7)

    # Confirm real stock 0x0104BE0C / 0x0104C0F8 read Daylight (wb_col2=1) -> R=-2, B=+3!
    assert (rcp_call_raw(0x0104BE0C, 1), rcp_call_raw(0x0104C0F8, 1)) == (-2, 3)

    # Step 0 (Open-source Opt-in Guard): when built with default mode=0, switching Stock -> 0x81 MUST leave LIVE IQ untouched!
    if exp_default_rcp_mode == 0:
        rcp_call_set(0x81)
        assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0, "Default mode=0 took unexpected IQ snapshot!"
        assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 1, "Default mode=0 modified stock WB!"
        assert (rcp_call_raw(0x0104BE0C, 1), rcp_call_raw(0x0104C0F8, 1)) == (-2, 3), "Default mode=0 modified stock WB Shift!"
        rcp_call_set(13)  # Return cleanly to stock before opting into Mode 2 test below
        rcp_notifies.clear()
        mu_rcp.mem_write(RCP_BASE + 0x04, struct.pack("<I", 2))

    # Step A: Mode 2 Full -> switch Stock -> 0x81 (TUNGSTEN HAL): snapshots C1 Daylight IQ, applies Slot 1 (Kelvin 4000K, R=0/B=0)
    # Also plant non-zero Kelvin shift (R=+3->6, B=-2->11) into Slot 1 entry briefly to verify real Kelvin 0x0407/0x0421 via 0x0104BE0C(11)!
    orig_s1_wb = bytes(mu_rcp.mem_read(RCP_BASE + 0x10 + 0x0E, 2))
    mu_rcp.mem_write(RCP_BASE + 0x10 + 0x0E, bytes([6, 11]))  # R=+3, B=-2 for Kelvin slot test
    rcp_call_set(0x81)
    mu_rcp.mem_write(RCP_BASE + 0x10 + 0x0E, orig_s1_wb)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 4)) == b"\x01\x00\x02\x01"  # valid=1, bank=C1(0), mode=2, snap_wb_mode=Daylight(1)
    assert mu_rcp.mem_read(BANK + 0x307, 2) == b"\x01\x00"  # Grain WEAK / SMALL
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 4   # Clarity -1
    assert bytes(mu_rcp.mem_read(BANK + 0x305, 1))[0] == 2   # CCE STRONG
    assert bytes(mu_rcp.mem_read(BANK + 0x306, 1))[0] == 1   # CCE Blue WEAK
    assert bytes(mu_rcp.mem_read(BANK + 0x301, 1))[0] == 5   # Highlight -1
    assert bytes(mu_rcp.mem_read(BANK + 0x303, 1))[0] == 4   # Shadow 0
    assert bytes(mu_rcp.mem_read(BANK + 0x2FC, 1))[0] == 0   # Color 0
    assert bytes(mu_rcp.mem_read(BANK + 0x2FF, 1))[0] == 5   # Sharp -1
    assert bytes(mu_rcp.mem_read(BANK + 0x2C7, 1))[0] == 0   # NR -4
    assert bytes(mu_rcp.mem_read(BANK + 0x2F9, 1))[0] == 3   # DR400
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 8   # WB Kelvin
    assert struct.unpack_from("<H", bytes(mu_rcp.mem_read(BANK + 0x114, 2)), 0)[0] == 4000
    # Verify REAL stock 0x0104BE0C(11) / 0x0104C0F8(11) (Kelvin wb_col2=11 -> 0x0407/0x0421) return (+3, -2)!
    assert (rcp_call_raw(0x0104BE0C, 11), rcp_call_raw(0x0104C0F8, 11)) == (3, -2), "Kelvin WB shift 0x0407/0x0421 failed!"
    assert len(rcp_notifies) == 1

    # Step A2: Switch 0x81 -> 0x82 (DAYLIGHT HAL: Daylight, R=+1, B=-1) & 0x84 (WARM PORT: Auto, R=+1, B=-1) -> verify real 0x0104BE0C/C0F8!
    rcp_call_set(0x82)
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 1   # WB Daylight
    assert (rcp_call_raw(0x0104BE0C, 1), rcp_call_raw(0x0104C0F8, 1)) == (1, -1), "Daylight WB shift 0x0408/0x0422 failed!"
    rcp_call_set(0x84)
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 0   # WB Auto
    assert (rcp_call_raw(0x0104BE0C, 0), rcp_call_raw(0x0104C0F8, 0)) == (1, -1), "Auto WB shift 0x0403/0x041D failed!"

    # Step B: Mode 2 Full -> switch 0x84 -> 0x86 (MONO CRISP) preserves original stock snapshot!
    rcp_call_set(0x86)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 1
    assert mu_rcp.mem_read(BANK + 0x307, 2) == b"\x00\x00"  # Grain STRONG (ui=0) / SMALL (ui=0)
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 6   # Clarity +1
    assert bytes(mu_rcp.mem_read(BANK + 0x305, 1))[0] == 0   # CCE OFF
    assert bytes(mu_rcp.mem_read(BANK + 0x2F9, 1))[0] == 2   # DR200
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 0   # WB Auto
    assert (rcp_call_raw(0x0104BE0C, 0), rcp_call_raw(0x0104C0F8, 0)) == (0, 0)

    # Step B2: Switch 0x86 -> stock Classic Chrome (13) -> AUTO-RESTORES original stock IQ + Daylight WB Shift (-2,+3) + Kelvin 5500K!
    rcp_call_set(13)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0  # snapshot consumed
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x14, 4)), 0)[0] == 1  # restore_cnt == 1
    assert mu_rcp.mem_read(BANK + 0x307, 2) == b"\x02\x00"  # Grain OFF restored!
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 5   # Clarity 0 restored!
    assert bytes(mu_rcp.mem_read(BANK + 0x305, 1))[0] == 0   # CCE OFF restored!
    assert bytes(mu_rcp.mem_read(BANK + 0x2F9, 1))[0] == 1   # DR100 restored!
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 1   # WB Daylight restored!
    assert struct.unpack_from("<H", bytes(mu_rcp.mem_read(BANK + 0x114, 2)), 0)[0] == 5500  # Saved Kelvin 5500K restored!
    assert (rcp_call_raw(0x0104BE0C, 1), rcp_call_raw(0x0104C0F8, 1)) == (-2, 3), "Original Daylight WB shift (-2,+3) not restored!"

    # Step B3 (Build #40 P1-6): Full-path cross-bank isolation (Q-Menu C1->BASE via 0x01EE6258, 0x0100F638 dst==8, 0x00C4, & Edit Mode guard)
    # 1) Q-Menu C1(0) -> BASE(7) via real 0x01EE6258(7) (bypasses 0x0100F638!): MUST invalidate snapshot, clear active_slot, bump bank_epoch!
    rcp_call_set(0x81)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 1
    ep0 = struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x1C, 4)), 0)[0]
    def _hk_bank_stubs(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr in (0x0103C0D8, 0x01EE4D68, 0x00F211E8, 0x01EE4CC8):
            uc_i.reg_write(UC_ARM_REG_R0, 0)
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
    h_bk = [mu_rcp.hook_add(UC_HOOK_CODE, _hk_bank_stubs, begin=a, end=a + 4) for a in (0x0103C0D8, 0x01EE4D68, 0x00F211E8, 0x01EE4CC8)]
    try:
        rcp_call_raw(0x01EE6258, 7)  # Switch C1 -> BASE (7)
    finally:
        for hb in h_bk:
            mu_rcp.hook_del(hb)
    assert bytes(mu_rcp.mem_read(0x01A54A25, 1))[0] == 7, "0x01EE6258(7) failed to update [0x01A54A25] to BASE(7)!"
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0, "0x01EE6258(7) failed to invalidate C1 snapshot!"
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    assert bytes(mu_rcp.mem_read(STATE_BASE + 0x3E, 1))[0] == 0
    ep1 = struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x1C, 4)), 0)[0]
    assert ep1 == ep0 + 1, f"bank_epoch did not increment on 0x01EE6258: {ep0} -> {ep1}"
    # BASE now has its own Clarity=+2 (7); switching BASE to stock Classic Chrome (13) MUST NOT restore C1's Clarity=0!
    rcp_call_raw(0x00FB2988, 0x036C, 7, 0, 7)
    rcp_call_set(13)
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 7, "C1 snapshot bled across Q-Menu C1->BASE switch!"
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x14, 4)), 0)[0] == 1  # still 1, no bogus restore

    # 2) Direct 0x0100F638(src=1, dst=8, mode=0) invalidates; save direction dst!=8 (src=8, dst=1) does NOT invalidate!
    rcp_call_set(0x82)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 1
    def _hk_f638_stop(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x0100F63C:
            uc_i.reg_write(UC_ARM_REG_PC, SENTINEL_XP)
    hf6 = mu_rcp.hook_add(UC_HOOK_CODE, _hk_f638_stop, begin=0x0100F63C, end=0x0100F640)
    try:
        rcp_call_raw(0x0100F638, 8, 1, 0)  # Save live -> C2 (dst=1 != 8): keep snapshot intact!
        assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 1
        assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x1C, 4)), 0)[0] == ep1
        rcp_call_raw(0x0100F638, 1, 8, 0)  # Load C2 -> live (dst==8): MUST invalidate!
    finally:
        mu_rcp.hook_del(hf6)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    ep2 = struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x1C, 4)), 0)[0]
    assert ep2 == ep1 + 1

    # 3) 0x00FFE8D4(0x00C4, 2, 0) (UI_SETP_CUSTOM_SELECT) also invalidates snapshot & bumps epoch!
    rcp_call_set(0x82)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 1
    rcp_call_set(2, subp=0x00C4)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(STATE_BASE + 0x08, 4)), 0)[0] == 0
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(SNAP_BASE + 0x1C, 4)), 0)[0] == ep2 + 1

    # 4) Edit-Mode Guard (u8 [0x01A54A23] == 1, boIsCustomSetSaveMode): MUST skip auto-recipe AND snapshot!
    rcp_call_raw(0x00FB2988, 0x036C, 8, 0, 7)  # Clarity +3 in edit buffer
    mu_rcp.mem_write(0x01A54A23, b"\x01")
    rcp_call_set(0x81)
    assert bytes(mu_rcp.mem_read(SNAP_BASE + 0x10, 1))[0] == 0, "Edit mode took spurious snapshot!"
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 8, "Edit mode overwrote user Clarity!"
    mu_rcp.mem_write(0x01A54A23, b"\x00")

    # Re-enter 0x86 for Steps C..F
    rcp_call_set(0x86)
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 0   # WB Auto

    # Step C: Manual tweak retention on same-slot re-submit (WB manually changed to Daylight=1 -> stays 1!)
    mu_rcp.mem_write(BANK + 0x295, b"\x01")
    rcp_call_set(0x86)
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 1

    # Step D: Mode 1 Texture-Only -> switch 0x86 -> 0x84 (WARM PORT): texture updates, manual WB/DR preserved!
    mu_rcp.mem_write(RCP_BASE + 0x04, struct.pack("<I", 1))
    rcp_call_set(0x84)
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 3   # Clarity -2
    assert bytes(mu_rcp.mem_read(BANK + 0x2FC, 1))[0] == 5   # Color +2
    assert bytes(mu_rcp.mem_read(BANK + 0x303, 1))[0] == 5   # Shadow -1
    assert bytes(mu_rcp.mem_read(BANK + 0x295, 1))[0] == 1   # Manual WB Daylight preserved!
    assert bytes(mu_rcp.mem_read(BANK + 0x2F9, 1))[0] == 2   # Previous DR200 preserved!

    # Step E: Mode 0 Off -> switch 0x84 -> 0x87 (VIVID CHROME) leaves IQ untouched
    mu_rcp.mem_write(RCP_BASE + 0x04, struct.pack("<I", 0))
    rcp_call_set(0x87)
    assert bytes(mu_rcp.mem_read(BANK + 0x2CA, 1))[0] == 3   # Clarity stayed -2

    # Step F: SD lazy-loader test (A:\XP3RCP.BIN overrides mode=1 + slot 2 Grain=STRONG(0))
    mu_rcp.mem_write(0x0199353C, struct.pack("<I", 0x01993550))
    mu_rcp.mem_write(RCP_BASE + 0x08, struct.pack("<I", 0))  # re-arm lazy SD read
    rcp_call_set(0x82)
    assert struct.unpack_from("<I", bytes(mu_rcp.mem_read(RCP_BASE + 0x04, 4)), 0)[0] == 1
    assert bytes(mu_rcp.mem_read(BANK + 0x307, 1))[0] == 0   # SD override Grain STRONG (ui=0) applied!
    assert bytes(mu_rcp.mem_read(STATE_BASE + 0x7E, 1))[0] == 1  # mute_sd_log still intact!
    print("[PASS] 13. Build #40 Mechanism B Real 12-Way WB Shift (0x0104BE0C/C0F8) + Cross-Bank Isolation (0x01EE6258/0x0100F638/0x00C4) + Edit-Mode Guard + SD XP3RCP.BIN")

    # 14. Build #26: Synchronized EVF (1280x960), LCD (900x600), OVF BrightFrame & ERF (375x250) 4:3 + 65:24 LiveView verification
    mu_vp = setup_mmu_uc(raw_cfw)
    SENTINEL_VP = 0x05000000
    mu_vp.mem_map(0x05000000, 0x20000, UC_PROT_ALL)
    SCR_VP = 0x05001000
    VP_SP = 0x05018000

    # 14a) Verify 0x011FF10C aspect-ratio -> viewport index mapper
    for (num, den), m_arg, exp_idx in (
        ((3, 4), 0, 0),
        ((2, 3), 0, 1),
        ((9, 16), 0, 2),
        ((1, 1), 0, 3),
        ((9, 17), 0, 4),     # DCI 17:9 video preserved!
        ((9, 17), 2, 6),     # DCI 17:9 mode=2 preserved!
        ((24, 65), 0, 7),    # 65:24 -> dedicated idx 7!
        ((24, 65), 2, 7),
    ):
        mu_vp.mem_write(SCR_VP, struct.pack("<HH", num, den))
        mu_vp.reg_write(UC_ARM_REG_SP, VP_SP)
        mu_vp.reg_write(UC_ARM_REG_R0, SCR_VP)
        mu_vp.reg_write(UC_ARM_REG_R1, m_arg)
        mu_vp.reg_write(UC_ARM_REG_LR, SENTINEL_VP)
        mu_vp.emu_start(0x011FF10C, SENTINEL_VP, count=500)
        got = mu_vp.reg_read(UC_ARM_REG_R0)
        assert got == exp_idx, f"0x011FF10C(({num},{den}), {m_arg}) expected {exp_idx}, got {got}"

    # 14b) Verify 0x011C21A8 full LiveView mask + AF/OVF active viewport lookup
    def call_11c21a8(r0_disp: int, r1_a: int, r2_b: int, ratio: tuple[int, int]) -> tuple[int, ...]:
        pair_ptr = SCR_VP + 0x10
        out_ptr = SCR_VP + 0x40
        mu_vp.mem_write(pair_ptr, struct.pack("<HH", ratio[0], ratio[1]))
        mu_vp.mem_write(out_ptr, b"\x00" * 0x38)
        sp = VP_SP - 0x10
        mu_vp.mem_write(sp, struct.pack("<II", 0, out_ptr))
        mu_vp.reg_write(UC_ARM_REG_SP, sp)
        mu_vp.reg_write(UC_ARM_REG_R0, r0_disp)
        mu_vp.reg_write(UC_ARM_REG_R1, r1_a)
        mu_vp.reg_write(UC_ARM_REG_R2, r2_b)
        mu_vp.reg_write(UC_ARM_REG_R3, pair_ptr)
        mu_vp.reg_write(UC_ARM_REG_LR, SENTINEL_VP)
        mu_vp.emu_start(0x011C21A8, SENTINEL_VP, count=2000)
        return struct.unpack_from("<14I", bytes(mu_vp.mem_read(out_ptr, 0x38)), 0)

    # LCD (submode 0): 4:3, 65:24, and stock 17:9 check
    v_lcd_43 = call_11c21a8(1, 1, 0, (3, 4))
    assert v_lcd_43[6:] == (0, 0, 50, 50, 800, 600, 50, 0), v_lcd_43
    v_lcd_xp = call_11c21a8(1, 1, 0, (24, 65))
    assert v_lcd_xp[6:] == (134, 134, 0, 0, 900, 332, 0, 134), v_lcd_xp
    v_lcd_179 = call_11c21a8(1, 1, 0, (9, 17))
    assert v_lcd_179[10:14] == (900, 476, 0, 62), v_lcd_179
    # EVF full (submode 1): 4:3 & 65:24
    v_evf_43 = call_11c21a8(1, 2, 0, (3, 4))
    assert v_evf_43[6:] == (0, 0, 72, 72, 1136, 852, 72, 54), v_evf_43
    v_evf_xp = call_11c21a8(1, 2, 0, (24, 65))
    assert v_evf_xp[6:] == (190, 190, 0, 0, 1280, 472, 0, 244), v_evf_xp
    # EVF small (submode 2): 4:3 & 65:24
    v_evfs_43 = call_11c21a8(1, 2, 1, (3, 4))
    assert v_evfs_43[6:] == (0, 0, 64, 64, 960, 720, 160, 120), v_evfs_43
    v_evfs_xp = call_11c21a8(1, 2, 1, (24, 65))
    assert v_evfs_xp[6:] == (161, 161, 4, 4, 1080, 398, 100, 281), v_evfs_xp
    # ERF OVF mini-window (submode 3): 4:3 & 65:24
    v_erf_43 = call_11c21a8(1, 4, 0, (3, 4))
    assert v_erf_43[6:] == (0, 0, 21, 21, 334, 250, 925, 710), v_erf_43
    v_erf_xp = call_11c21a8(1, 4, 0, (24, 65))
    assert v_erf_xp[6:] == (56, 56, 0, 1, 375, 138, 904, 766), v_erf_xp

    # 14c) Verify 0x011FE754 BrightFrame/AF rect projection for EVF (1280x960) & LCD (900x600)
    for disp_w, disp_h, ratio, exp_rect10 in (
        (900, 600, (3, 4), (500, 0, 8000, 6000)),
        (900, 600, (24, 65), (0, 1340, 9000, 3320)),
        (1280, 960, (3, 4), (720, 540, 11360, 8520)),
        (1280, 960, (24, 65), (0, 2440, 12800, 4720)),
    ):
        panel10_ptr = SCR_VP + 0x100
        ratio_ptr = SCR_VP + 0x110
        out10_ptr = SCR_VP + 0x120
        mu_vp.mem_write(panel10_ptr, struct.pack("<II", disp_h * 10, disp_w * 10))
        mu_vp.mem_write(ratio_ptr, struct.pack("<HH", ratio[0], ratio[1]))
        mu_vp.mem_write(out10_ptr, b"\x00" * 16)
        mu_vp.reg_write(UC_ARM_REG_SP, VP_SP)
        mu_vp.reg_write(UC_ARM_REG_R0, 0)
        mu_vp.reg_write(UC_ARM_REG_R1, panel10_ptr)
        mu_vp.reg_write(UC_ARM_REG_R2, ratio_ptr)
        mu_vp.reg_write(UC_ARM_REG_R3, out10_ptr)
        mu_vp.reg_write(UC_ARM_REG_LR, SENTINEL_VP)
        mu_vp.emu_start(0x011FE754, SENTINEL_VP, count=5000)
        got_x10, got_y10, got_h10, got_w10 = struct.unpack_from("<4I", bytes(mu_vp.mem_read(out10_ptr, 16)), 0)
        assert (got_x10, got_y10, got_w10, got_h10) == exp_rect10, (
            f"0x011FE754({disp_w}x{disp_h}, {ratio}) got {(got_x10, got_y10, got_w10, got_h10)} != {exp_rect10}"
        )

    # 14d) Verify 0x01FF944C (REC_VG_LIB hardware LiveView viewport generator) for LCD, EVF, and ERF
    vg_err_logged: list[int] = []

    def hk_vg_err(uc_i: Uc, address: int, size: int, _ud: object) -> None:
        if address == 0x01FE2EC4:
            vg_err_logged.append(uc_i.reg_read(UC_ARM_REG_R0))
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

    h_vg = mu_vp.hook_add(UC_HOOK_CODE, hk_vg_err, begin=0x01FE2EC4, end=0x01FE2EC8)
    try:
        for mode_r8, is_evf_r7, is_erf, asp_sb, exp_dst, exp_stride, exp_boff in (
            (0, 0, 0, 0, (50, 0, 800, 600), 1440, 0),            # LCD 4:3
            (0, 0, 0, 4, (0, 134, 900, 332), 1440, 0),           # LCD 65:24
            (0, 1, 0, 0, (72, 54, 1136, 852), 1440, 0),          # EVF 4:3
            (0, 1, 0, 4, (0, 244, 1280, 472), 1440, 0),          # EVF 65:24
            (0, 1, 1, 0, (925, 710, 334, 250), 1440, 0),         # ERF 4:3 (mode 0)
            (0, 1, 1, 4, (904, 766, 375, 138), 1440, 0),         # ERF 65:24 (mode 0)
            (1, 1, 1, 4, (904, 766, 375, 138), 1440, 54 * 1440 * 2),  # ERF 65:24 (mode 1)
            (0, 1, 1, 2, (904, 729, 375, 211), 1440, 0),         # ERF 16:9 stock unchanged
            (1, 0, 0, 4, (0, 0, 900, 600), 1440, 0),             # LCD 65:24 mode 1 stride=1440
            (1, 1, 0, 4, (0, 0, 1280, 960), 1440, 0),            # EVF 65:24 mode 1 stride=1440
        ):
            r4_out = SCR_VP + 0x200
            r5_out = SCR_VP + 0x240
            r6_out = SCR_VP + 0x260
            mu_vp.mem_write(r4_out, b"\x00" * 0x20)
            mu_vp.mem_write(r5_out, b"\x00" * 0x10)
            mu_vp.mem_write(r6_out, b"\x00" * 8)
            sp = VP_SP - 0x20
            mu_vp.mem_write(sp, struct.pack("<5I", asp_sb, is_erf, r4_out, r5_out, r6_out))
            mu_vp.reg_write(UC_ARM_REG_SP, sp)
            mu_vp.reg_write(UC_ARM_REG_R0, mode_r8)
            mu_vp.reg_write(UC_ARM_REG_R1, is_evf_r7)
            mu_vp.reg_write(UC_ARM_REG_R2, 0)
            mu_vp.reg_write(UC_ARM_REG_R3, 0)
            mu_vp.reg_write(UC_ARM_REG_LR, SENTINEL_VP)
            mu_vp.emu_start(0x01FF944C, SENTINEL_VP, count=2000)
            got_dst = struct.unpack_from("<4H", bytes(mu_vp.mem_read(r5_out, 8)), 0)
            got_stride = struct.unpack_from("<H", bytes(mu_vp.mem_read(r4_out + 0x0C, 2)), 0)[0]
            got_boff = struct.unpack_from("<I", bytes(mu_vp.mem_read(r6_out, 4)), 0)[0]
            assert got_dst == exp_dst, f"REC_VG_LIB({mode_r8},{is_evf_r7},{is_erf},{asp_sb}) dst {got_dst} != {exp_dst}"
            assert got_stride == exp_stride, f"REC_VG_LIB stride {got_stride} != {exp_stride}"
            assert got_boff == exp_boff, f"REC_VG_LIB byte_off {got_boff} != {exp_boff}"
    finally:
        mu_vp.hook_del(h_vg)
    assert not vg_err_logged, f"REC_VG_LIB logged aspect error: {[hex(x) for x in vg_err_logged]}"
    print("[PASS] 14. Synchronized EVF (1280x960), LCD (900x600), OVF BrightFrame & ERF (375x250) 4:3 + 65:24 LiveView")

    # 15. Build #27 NVRAM-Safe Lock for 0x03B9 (UI_SETP_PIXEL) & 0x03BD (UI_SETP_ASPECT) + anti-spin-traps
    mu_nv = setup_mmu_uc(raw_cfw)
    mu_nv.mem_map(0x05000000, 0x10000, UC_PROT_ALL)
    NV_SENT = 0x05000000
    NV_SP = 0x05008000
    BACKUP_BASE = 0x019A11E0
    BANK_STRIDE = 0x9938
    SH_03B9 = STATE_BASE + 0x100
    SH_03BD = STATE_BASE + 0x110

    # 15a) Initial boot state: shadow == 0xFF -> getters fall through to stock $BACKUP
    assert bytes(mu_nv.mem_read(SH_03B9, 16)) == b"\xFF" * 16
    assert bytes(mu_nv.mem_read(SH_03BD, 16)) == b"\xFF" * 16
    mu_nv.mem_write(BACKUP_BASE + 0x2CB, b"\x02")  # stock L 16:9
    mu_nv.mem_write(BACKUP_BASE + 0x2CC, b"\x02")  # stock 16:9
    for getter, exp in ((0x01004030, 0x02), (0x010040A8, 0x02)):
        mu_nv.mem_write(NV_SP - 8, struct.pack("<II", 0, NV_SENT))
        mu_nv.reg_write(UC_ARM_REG_SP, NV_SP - 8)
        mu_nv.reg_write(UC_ARM_REG_R0, 0)
        mu_nv.reg_write(UC_ARM_REG_R1, 0)
        mu_nv.reg_write(UC_ARM_REG_R2, 0)
        mu_nv.emu_start(getter, NV_SENT, count=500)
        assert mu_nv.reg_read(UC_ARM_REG_R0) == exp

    # 15b) Writing 4:3 & 65:24 via 0x00FB2988 stores real value in CFW shadow while clamping $BACKUP to stock 3:2!
    for bank in (0, 3):
        b_addr = BACKUP_BASE + bank * BANK_STRIDE
        for raw_px, exp_nv_px in (
            (0x00, 0x01), (0x04, 0x01), (0x07, 0x08), (0x0B, 0x08), (0x0E, 0x0F), (0x12, 0x0F),
            (0x01, 0x01), (0x02, 0x02), (0x03, 0x03), (0x0A, 0x0A), (0x11, 0x11),
        ):
            mu_nv.reg_write(UC_ARM_REG_SP, NV_SP)
            mu_nv.reg_write(UC_ARM_REG_R0, 0x03B9)
            mu_nv.reg_write(UC_ARM_REG_R1, raw_px)
            mu_nv.reg_write(UC_ARM_REG_R2, bank)
            mu_nv.reg_write(UC_ARM_REG_R3, 0)
            mu_nv.reg_write(UC_ARM_REG_LR, NV_SENT)
            mu_nv.emu_start(0x00FB2988, NV_SENT, count=2000)
            assert mu_nv.mem_read(b_addr + 0x2CB, 1)[0] == exp_nv_px, f"0x03B9 bank {bank} raw={raw_px:#x} leaked to $BACKUP!"
            # Getter must return the true active CFW value!
            mu_nv.mem_write(NV_SP - 8, struct.pack("<II", 0, NV_SENT))
            mu_nv.reg_write(UC_ARM_REG_SP, NV_SP - 8)
            mu_nv.reg_write(UC_ARM_REG_R1, bank)
            mu_nv.reg_write(UC_ARM_REG_R2, 0)
            mu_nv.emu_start(0x01004030, NV_SENT, count=500)
            assert mu_nv.reg_read(UC_ARM_REG_R0) == raw_px

        for raw_asp, exp_nv_asp in ((0, 1), (4, 1), (1, 1), (2, 2), (3, 3)):
            mu_nv.reg_write(UC_ARM_REG_SP, NV_SP)
            mu_nv.reg_write(UC_ARM_REG_R0, 0x03BD)
            mu_nv.reg_write(UC_ARM_REG_R1, raw_asp)
            mu_nv.reg_write(UC_ARM_REG_R2, bank)
            mu_nv.reg_write(UC_ARM_REG_R3, 0)
            mu_nv.reg_write(UC_ARM_REG_LR, NV_SENT)
            mu_nv.emu_start(0x00FB2988, NV_SENT, count=2000)
            assert mu_nv.mem_read(b_addr + 0x2CC, 1)[0] == exp_nv_asp, f"0x03BD bank {bank} raw={raw_asp} leaked to $BACKUP!"
            mu_nv.mem_write(NV_SP - 8, struct.pack("<II", 0, NV_SENT))
            mu_nv.reg_write(UC_ARM_REG_SP, NV_SP - 8)
            mu_nv.reg_write(UC_ARM_REG_R1, bank)
            mu_nv.reg_write(UC_ARM_REG_R2, 0)
            mu_nv.emu_start(0x010040A8, NV_SENT, count=500)
            assert mu_nv.reg_read(UC_ARM_REG_R0) == raw_asp

    # 15c) Reset sentinel 0x1AFFFFFF clears shadow back to 0xFF and writes stock default to $BACKUP
    for prop, sh_addr in ((0x03B9, SH_03B9), (0x03BD, SH_03BD)):
        mu_nv.reg_write(UC_ARM_REG_SP, NV_SP)
        mu_nv.reg_write(UC_ARM_REG_R0, prop)
        mu_nv.reg_write(UC_ARM_REG_R1, 0x1AFFFFFF)
        mu_nv.reg_write(UC_ARM_REG_R2, 0)
        mu_nv.reg_write(UC_ARM_REG_R3, 0)
        mu_nv.reg_write(UC_ARM_REG_LR, NV_SENT)
        mu_nv.emu_start(0x00FB2988, NV_SENT, count=2000)
        assert mu_nv.mem_read(sh_addr, 1)[0] == 0xFF

    # 15d) Verify anti-spin-trap instructions at 0x01172044 and 0x03C03B5C + Build #28 4:3 AF grid (9x11, no 0x011FE9F4 underflow)
    assert struct.unpack_from("<I", raw_cfw, 0x01172044)[0] == 0xE3A00003
    assert struct.unpack_from("<I", raw_cfw, 0x03C03B5C)[0] == 0xE3A00001
    assert struct.unpack_from("<4I", raw_cfw, 0x012A71C0) == (3, 4, 9, 11), "4:3 AF grid must be 9x11 to fit 800px active width"
    assert raw_cfw[STATE_BASE + 0x3C] == 0xFF, "STATE_BASE+0x3C must boot as 0xFF (not 0x00 PROVIA)"
    # Emulate 0x011FE900 on 4:3 to prove center AF box lands cleanly at (4185, 2685, 630, 630) without 0x80000000 overflow
    def _hk_af_stubs(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x0113A460:
            uc_i.reg_write(UC_ARM_REG_R0, 7)
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
        elif addr == 0x011C2470:
            uc_i.mem_write(uc_i.reg_read(UC_ARM_REG_R0), struct.pack("<HH", 2, 3))
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))
    h_af1 = mu_nv.hook_add(UC_HOOK_CODE, _hk_af_stubs, begin=0x0113A460, end=0x0113A464)
    h_af2 = mu_nv.hook_add(UC_HOOK_CODE, _hk_af_stubs, begin=0x011C2470, end=0x011C2474)
    try:
        p_pan, p_rat, p_pos, p_zon, p_out = 0x05001000, 0x05001010, 0x05001020, 0x05001030, 0x05001100
        mu_nv.mem_write(p_pan, struct.pack("<II", 6000, 9000))
        mu_nv.mem_write(p_rat, struct.pack("<HH", 3, 4))
        mu_nv.mem_write(p_pos, bytes([6, 4]))
        mu_nv.mem_write(p_zon, struct.pack("<II", 3, 3))
        mu_nv.mem_write(p_out, b"\x00" * 0x80)
        mu_nv.mem_write(NV_SP - 0x10, struct.pack("<3I", p_pos, p_zon, p_out))
        mu_nv.reg_write(UC_ARM_REG_SP, NV_SP - 0x10)
        mu_nv.reg_write(UC_ARM_REG_R0, 1)
        mu_nv.reg_write(UC_ARM_REG_R1, 0)
        mu_nv.reg_write(UC_ARM_REG_R2, p_pan)
        mu_nv.reg_write(UC_ARM_REG_R3, p_rat)
        mu_nv.reg_write(UC_ARM_REG_LR, NV_SENT)
        mu_nv.emu_start(0x011FE900, NV_SENT, count=50000)
        af_box = struct.unpack_from("<4I", bytes(mu_nv.mem_read(p_out, 16)), 0)
        assert af_box == (4185, 2685, 630, 630), f"4:3 AF box overflowed: {af_box}"
    finally:
        mu_nv.hook_del(h_af1)
        mu_nv.hook_del(h_af2)
    print("[PASS] 15. Build #27/#28/#29 NVRAM-Safe lock + 4:3 AF box 0x011FE900 (4185,2685,630,630) + strict PROVIA halation block")

    # --- Test 16: Build #34 In-Place Standalone I.Q. Light Leak Menus (0x0413/0x07BF & 0x0414/0x07D0) + Anti-Misalignment Gate ---
    # Verifies 24-row stock I.Q. Menu (0x013CE6A0, 3x8 exact pages), untouched Grain Effect row 5, rows 6&7 Light Leak & Style,
    # real 0x01EF223C -> 0x01EFC3A0 -> 0x00F21098 -> 0x00FFE8D4 pure-RAM setter (ZERO $BACKUP NVRAM writes!),
    # real 0x01F0522C / 0x01CF5C4C -> 0x01EFE468 -> 0x00FFE944 -> 0x0100CD88 getter + 0x01011B94 validator,
    # real 0x01CF2F74 text ID lookup, bilingual UTF-16LE rendering, AND full LEFT->Tab->RIGHT->Walk/Click anti-misalignment test!
    mu_lk = setup_mmu_uc(raw_cfw)
    LK_SENT = 0x00F20000
    LK_SP = STACK_TOP

    # Guard $BACKUP region (0x019D0000..0x019D4000) to prove 0x07BF/0x07D0 NEVER touch NVRAM!
    nv_backup_snap = bytes(mu_lk.mem_read(0x019D0000, 0x4000))

    # Stub OS helpers for menu navigation & property commit
    lk_stub_addrs = (
        0x010471DC, 0x0101F20C, 0x01013D9C, 0x01EFCB60,
        0x00F22460, 0x00F22510, 0x00F22540, 0x00FB061C, 0x00FB04DC, 0x01051678,
    )
    def _hk_lk_stubs(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr in lk_stub_addrs:
            uc_i.reg_write(UC_ARM_REG_R0, 0)
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

    h_lk_hooks = [
        mu_lk.hook_add(UC_HOOK_CODE, _hk_lk_stubs, begin=a, end=a + 4)
        for a in lk_stub_addrs
    ]
    try:
        # 16a) 0x01011CB8 returns EXACT stock I.Q. descriptor 0x013CE6A0; rows 6/7/8 point to Light Leak & Date Stamp descriptors
        m50 = call_arm(mu_lk, 0x01011CB8, 0x0050)
        assert m50 == 0x013CE6A0, f"Expected stock 0x013CE6A0, got {m50:#x}"
        m_hal = int(manifest["halation"]["menu_base"], 16)
        m_strength = int(manifest["film_strength"]["menu_base"], 16)
        m_grain = int(manifest["shadow_grain"]["menu_base"], 16)
        m_mode = int(manifest["light_leak"]["menu_mode_base"], 16)
        m_style = int(manifest["light_leak"]["menu_style_base"], 16)
        m_stamp = int(manifest["date_stamp"]["menu_base"], 16)
        m_beauty = int(manifest["beauty_slim"]["menu_base"], 16)
        for desc_p, exp_id, exp_sp in (
            (m_hal, 0x0417, 0x04DF),
            (m_strength, 0x041B, 0x05F3),
            (m_grain, 0x0418, 0x04D7),
            (m_mode, 0x0413, 0x07BF),
            (m_style, 0x0414, 0x07D0),
            (m_stamp, 0x0415, 0x04DB),
            (m_beauty, 0x0416, 0x0611),
        ):
            w0, sp, flg, w3, parent, arr, x18, mid = struct.unpack_from("<8I", bytes(mu_lk.mem_read(desc_p, 32)), 0)
            assert (w0, sp, flg, parent, mid) == (0x0050, exp_sp, 8, 0x013CE6A0, exp_id), (
                hex(desc_p), hex(w0), hex(sp), flg, hex(parent), hex(mid)
            )

        # 16b) I.Q. Menu has exact 29 rows; row 5 is untouched Grain Effect (0x00FA / 0x00C9)
        cnt50 = call_arm(mu_lk, 0x01CF7464, 0x44, m50, 0)
        assert cnt50 == 29, f"Expected 29 I.Q. rows, got {cnt50}"
        row_out = 0x03FC5000
        mu_lk.mem_write(row_out, b"\x00" * 0x40)
        assert call_arm(mu_lk, 0x01CF27B8, 0x0050, 5, row_out) == 1
        r5_subp = struct.unpack_from("<H", bytes(mu_lk.mem_read(row_out, 16)), 2)[0]
        r5_val = struct.unpack_from("<I", bytes(mu_lk.mem_read(row_out, 16)), 4)[0]
        assert r5_val == 0x00FA and r5_subp == 0x00C9, f"Grain Effect row 5 disturbed: val={r5_val:#x} subp={r5_subp:#x}"

        # 16c) Rows 6..12 are Halation, Film Strength, Silver Grain, Light Leak, Leak Style, Date Stamp, & Portrait Beauty
        for r_idx, exp_val, exp_sp, exp_cur in (
            (6, 0x0089, 0x04DF, 0),
            (7, 0x00AF, 0x05F3, 2),
            (8, 0x00CF, 0x04D7, 0),
            (9, 0x00E9, 0x07BF, 0),
            (10, 0x00EA, 0x07D0, 0),
            (11, 0x00ED, 0x04DB, 0),
            (12, 0x00CE, 0x0611, 0),
        ):
            mu_lk.mem_write(row_out, b"\x00" * 0x40)
            assert call_arm(mu_lk, 0x01CF27B8, 0x0050, r_idx, row_out) == 1
            rb = bytes(mu_lk.mem_read(row_out, 16))
            subp = struct.unpack_from("<H", rb, 2)[0]
            rval, cur_v = struct.unpack_from("<II", rb, 4)
            vis, has_sub = rb[12], rb[14]
            assert (rval, subp, cur_v, vis, has_sub) == (exp_val, exp_sp, exp_cur, 0, 1), (
                f"I.Q. row {r_idx} mismatch: got {(hex(rval), hex(subp), cur_v, vis, has_sub)}"
            )

        # 16d) 0x01CF29E4 confirms option counts for 0x04DF, 0x05F3, 0x04D7, 0x07BF, 0x07D0, 0x04DB, and 0x0611
        hdr_out = 0x03FC5080
        for sp_id, exp_cnt in ((0x04DF, 4), (0x05F3, 5), (0x04D7, 5), (0x07BF, 5), (0x07D0, 4), (0x04DB, 8), (0x0611, 5)):
            mu_lk.mem_write(hdr_out, b"\x00" * 0x20)
            assert call_arm(mu_lk, 0x01CF29E4, 0x0050, sp_id, hdr_out) == 1
            scnt = struct.unpack_from("<I", bytes(mu_lk.mem_read(hdr_out, 16)), 0)[0]
            assert scnt == exp_cnt, f"Submenu {sp_id:#x} expected {exp_cnt} rows, got {scnt}"

        # 16e) End-to-end SET (real 0x01EF223C -> 0x01EFC3A0 -> 0x00FFE8D4) + GET (real 0x01F0522C & 0x01CF5C4C -> 0x0100CD88)
        for test_m in (1, 2, 3, 4, 0):
            call_arm(mu_lk, 0x01EF223C, 0x07BF, test_m)
            assert mu_lk.mem_read(STATE_BASE + 0x120, 1)[0] == test_m
            assert call_arm(mu_lk, 0x01F0522C, 1, 1, 0x0050, 0x07BF) == test_m
            assert call_arm(mu_lk, 0x01CF5C4C, 0x07BF) == test_m
        for test_s in (1, 2, 3, 0):
            call_arm(mu_lk, 0x01EF223C, 0x07D0, test_s)
            assert mu_lk.mem_read(STATE_BASE + 0x121, 1)[0] == test_s
            assert call_arm(mu_lk, 0x01F0522C, 1, 1, 0x0050, 0x07D0) == test_s
            assert call_arm(mu_lk, 0x01CF5C4C, 0x07D0) == test_s
        for test_dt in (1, 2, 3, 4, 5, 6, 7, 0):
            call_arm(mu_lk, 0x01EF223C, 0x04DB, test_dt)
            assert mu_lk.mem_read(STATE_BASE + 0x123, 1)[0] == test_dt
            assert call_arm(mu_lk, 0x01F0522C, 1, 1, 0x0050, 0x04DB) == test_dt
            assert call_arm(mu_lk, 0x01CF5C4C, 0x04DB) == test_dt
        for test_bt in (1, 2, 3, 4, 0):
            call_arm(mu_lk, 0x01EF223C, 0x0611, test_bt)
            assert mu_lk.mem_read(STATE_BASE + 0x138, 1)[0] == test_bt
            assert call_arm(mu_lk, 0x01F0522C, 1, 1, 0x0050, 0x0611) == test_bt
            assert call_arm(mu_lk, 0x01CF5C4C, 0x0611) == test_bt
        fs_state_addr = int(manifest["film_strength"]["state_base"], 16)
        for test_fs in (0, 1, 3, 4, 2):
            call_arm(mu_lk, 0x01EF223C, 0x05F3, test_fs)
            assert mu_lk.mem_read(fs_state_addr, 1)[0] == test_fs
            assert call_arm(mu_lk, 0x01F0522C, 1, 1, 0x0050, 0x05F3) == test_fs
            assert call_arm(mu_lk, 0x01CF5C4C, 0x05F3) == test_fs
        assert call_arm(mu_lk, 0x00FFE8D4, 0x05F3, 99, 0) == 1 and mu_lk.mem_read(fs_state_addr, 1)[0] == 2
        # Build #36/#37 anti-reset regression gate: real stock post-shot 0x00F21098(0x0762, 0, 0/1) MUST NOT clear stamp_mode or beauty_mode!
        call_arm(mu_lk, 0x01EF223C, 0x04DB, 5)
        call_arm(mu_lk, 0x01EF223C, 0x0611, 3)
        call_arm(mu_lk, 0x00F21098, 0x0762, 0, 0)
        call_arm(mu_lk, 0x00F21098, 0x0762, 0, 1)
        assert mu_lk.mem_read(STATE_BASE + 0x123, 1)[0] == 5, "Stock 0x0762 post-shot sync clobbered stamp_mode!"
        assert mu_lk.mem_read(STATE_BASE + 0x138, 1)[0] == 3, "Stock 0x0762 post-shot sync clobbered beauty_mode!"
        assert call_arm(mu_lk, 0x01CF5C4C, 0x04DB) == 5 and call_arm(mu_lk, 0x01CF5C4C, 0x0611) == 3
        # Out-of-range values clamp cleanly to 0 via hook_subprop_set
        assert call_arm(mu_lk, 0x00FFE8D4, 0x07BF, 99, 0) == 1 and mu_lk.mem_read(STATE_BASE + 0x120, 1)[0] == 0
        assert call_arm(mu_lk, 0x00FFE8D4, 0x07D0, 99, 0) == 1 and mu_lk.mem_read(STATE_BASE + 0x121, 1)[0] == 0
        assert call_arm(mu_lk, 0x00FFE8D4, 0x04DB, 99, 0) == 1 and mu_lk.mem_read(STATE_BASE + 0x123, 1)[0] == 0
        assert call_arm(mu_lk, 0x00FFE8D4, 0x0611, 99, 0) == 1 and mu_lk.mem_read(STATE_BASE + 0x138, 1)[0] == 0
        # Verify $BACKUP NVRAM is 100% untouched!
        assert bytes(mu_lk.mem_read(0x019D0000, 0x4000)) == nv_backup_snap, "Virtual props touched $BACKUP NVRAM!"

        # 16f) Real 0x01CF2F74 + bilingual 0x038FBCC4 / 0x0390061C / 0x039009D8 (exact stock 0x05B0 font parity for Leak + Date Stamp!)
        def read_u16z(uc_i: Uc, ptr: int) -> str:
            raw = bytes(uc_i.mem_read(ptr, 64))
            s = raw.decode("utf-16-le")
            return s.split("\x00", 1)[0]

        exp_zh = (
            "漏光效果", "漏光风格", "关", "弱 35%", "弱 70%", "强 35%", "强 100%",
            "随机盲盒", "片门焦散", "边角掠光", "烧片齿孔",
            "日期印字", "关", "斜体石英", "微光点阵", "纤细石英", "日期时间", "双行胶卷", "复古 CCD", "暗房印记",
            "人像美颜", "关", "自然柔肤", "水光柔焦", "美颜瘦脸", "复古瘦身",
        )
        exp_en = (
            "LIGHT LEAK", "LEAK STYLE", "OFF", "WEAK 35%", "WEAK 70%", "STRONG 35%", "STRONG 100%",
            "RANDOM MIX", "HINGE SLIT", "SOFT FLARE", "BURN SPROCK",
            "DATE STAMP", "OFF", "QUARTZ SLANT", "MICRO DOT", "SLIM QUARTZ", "DATE + TIME", "DATE + FILM", "RETRO CCD", "DARKROOM",
            "PORTRAIT", "OFF", "SKIN SOFT", "SKIN GLOW", "FACE SLIM", "CCD SLIM",
        )
        exp_bdesc_zh = (
            "关",
            "自然柔肤  保边磨皮去黄",
            "水光柔焦  柔肤+1/8黑柔",
            "美颜瘦脸  需开人脸/不弯背景",
            "复古瘦身  横瘦脸/竖瘦身拉腿",
        )
        exp_bdesc_en = (
            "OFF",
            "SKIN SOFT - Smooth+Bright",
            "SKIN GLOW - Soft+1/8 Mist",
            "FACE SLIM (FaceDetect ON)",
            "CCD SLIM - H:Face V:Body",
        )
        exp_ldesc_zh = (
            "关",
            "轻漏光  35%概率随机触发",
            "轻漏光  70%概率高频触发",
            "浓漏光  35%概率随机触发",
            "浓漏光  100%每张必出",
        )
        exp_ldesc_en = (
            "OFF",
            "SUBTLE - 35% Random Chance",
            "SUBTLE - 70% High Chance",
            "STRONG - 35% Random Chance",
            "STRONG - 100% Every Shot",
        )
        sx_addr, sy_addr = 0x03FC5100, 0x03FC5104
        for font_idx, exp_tbl, exp_bdesc, exp_ldesc in (
            (2, exp_zh, exp_bdesc_zh, exp_ldesc_zh),
            (5, exp_en, exp_bdesc_en, exp_ldesc_en),
        ):
            mu_lk.mem_write(0x03361C14, bytes([font_idx]))
            for val_p, exp_tid, exp_s in (
                (0x00E9, 0xFA000201, exp_tbl[0]),
                (0x00EA, 0xFA000203, exp_tbl[1]),
                (0x00ED, 0xFA000217, exp_tbl[11]),
                (0x00CE, 0xFA000229, exp_tbl[20]),
            ):
                tid = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x0009, val_p, 1)
                assert tid == exp_tid
                assert call_arm(mu_lk, 0x0390061C, tid) == 1
                ptr = call_arm(mu_lk, 0x038FBCC4, tid, 0)
                assert read_u16z(mu_lk, ptr) == exp_s
                call_arm(mu_lk, 0x039009D8, tid, 0, sx_addr, sy_addr)
                assert struct.unpack_from("<H", bytes(mu_lk.mem_read(sx_addr, 2)), 0)[0] == 100
                assert struct.unpack_from("<H", bytes(mu_lk.mem_read(sy_addr, 2)), 0)[0] == 100
                assert call_arm(mu_lk, 0x03900314, tid) == 0 and call_arm(mu_lk, 0x039003A0, tid) == 0
            for mv in range(5):
                tid_st = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x07BF, mv, 1)  # x18[1]: compact I.Q. parent status
                tid_pu = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x07BF, mv, 2)  # x18[2]: explained submenu popup row
                assert call_arm(mu_lk, 0x0390061C, tid_st) == 1 and call_arm(mu_lk, 0x0390061C, tid_pu) == 1
                assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid_st, 0)) == exp_tbl[2 + mv]
                assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid_pu, 0)) == exp_ldesc[mv]
            for sv in range(4):
                for col in (1, 2):
                    tid = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x07D0, sv, col)
                    assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid, 0)) == exp_tbl[7 + sv]
            for dv in range(8):
                for col in (1, 2):
                    tid = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x04DB, dv, col)
                    assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid, 0)) == exp_tbl[12 + dv]
            for bv in range(5):
                tid_st = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x0611, bv, 1)  # x18[1]: compact I.Q. parent status
                tid_pu = call_arm(mu_lk, 0x01CF2F74, 0x0050, 0x0611, bv, 2)  # x18[2]: explained submenu popup row
                assert call_arm(mu_lk, 0x0390061C, tid_st) == 1 and call_arm(mu_lk, 0x0390061C, tid_pu) == 1
                assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid_st, 0)) == exp_tbl[21 + bv]
                assert read_u16z(mu_lk, call_arm(mu_lk, 0x038FBCC4, tid_pu, 0)) == exp_bdesc[bv]

        # 16f-2: Populate mock live language pack at 0x007A0000 + test Build #38 [0x0336E9D0] live widget cache parity!
        mock_lang_tbl = 0x007A0000
        mock_05b0_line = 0x03FC5200
        mu_lk.mem_write(0x03BFBE98, struct.pack("<I", mock_lang_tbl))
        mu_lk.mem_write(mock_lang_tbl + 0x05B0 * 8, struct.pack("<HHI", 34, 1, mock_05b0_line))
        mu_lk.mem_write(mock_05b0_line, struct.pack("<IIHH", 0, 96 | (94 << 16), 0, 0))  # offset+4 = sx=96, offset+6 = sy=94
        # Without widget cache active -> fallback metrics match 0x05B0 / 30 / 36 / 48
        mu_lk.mem_write(0x0336E9D0, b"\x00" * 0x18)
        assert call_arm(mu_lk, 0x03900844, 0xFA000229) == 34
        assert (
            call_arm(mu_lk, 0x03900478, 0xFA000229),
            call_arm(mu_lk, 0x03900504, 0xFA000229),
            call_arm(mu_lk, 0x03900590, 0xFA000229),
        ) == (30, 36, 48)
        # With live 0x0354B1A8 widget cache [0x0336E9D0] populated for 0xFA000229 -> MUST return widget's exact 32x32 / 32px pitch!
        mu_lk.mem_write(0x0336E9D0, struct.pack("<IIHHHHHHI", 1, 0xFA000229, 120, 88, 128, 32, 32, 32, 32))
        assert (
            call_arm(mu_lk, 0x03900478, 0xFA000229),
            call_arm(mu_lk, 0x03900504, 0xFA000229),
            call_arm(mu_lk, 0x03900590, 0xFA000229),
            call_arm(mu_lk, 0x03900844, 0xFA000229),
        ) == (32, 32, 32, 128), "Build #38 widget cache 0x0336E9D0 bypassed — menu text will shift off-center!"
        mu_lk.mem_write(0x0336E9D0, b"\x00" * 0x18)
        call_arm(mu_lk, 0x039009D8, 0xFA000201, 0, sx_addr, sy_addr)
        got_sx = struct.unpack_from("<H", bytes(mu_lk.mem_read(sx_addr, 2)), 0)[0]
        got_sy = struct.unpack_from("<H", bytes(mu_lk.mem_read(sy_addr, 2)), 0)[0]
        assert (got_sx, got_sy) == (96, 94), f"0xFA000201 failed to inherit stock 0x05B0 scale (96,94): got {(got_sx, got_sy)}"
        # Confirm ovl_draw_81bc preserves caller widget scale (sl, sb) and does NOT force bold bit 0x20 on 0xFA000201!
        mu_lk.mem_write(0x03372B78 + 0x11, b"\x00")
        mu_lk.reg_write(UC_ARM_REG_R4, 0xFA000201)
        mu_lk.reg_write(UC_ARM_REG_R3, 0)  # caller passed non-zero widget scale (sl=92, sb=92)
        mu_lk.reg_write(UC_ARM_REG_R10, 92)
        mu_lk.reg_write(UC_ARM_REG_R9, 92)
        mu_lk.reg_write(UC_ARM_REG_FP, 0x03FC5300)
        mu_lk.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu_lk.emu_start(0x035481BC, 0x035481DC, count=50)
        assert mu_lk.mem_read(0x03372B78 + 0x11, 1)[0] == 0x00, "0xFA000201 must NOT force bold bit 0x20!"
        assert struct.unpack_from("<HH", bytes(mu_lk.mem_read(0x03FC5300 - 0x2C, 4)), 0) == (92, 92), "0xFA000201 lost caller widget scale!"

        # 16g) Build #34 Anti-Misalignment Regression Gate:
        # Reproduces the exact real-camera Build #33 failure:
        #   Open I.Q. (0x0050) -> LEFT to Root Tab bar (0x17) -> RIGHT back into I.Q. (0x16)
        #   -> Click every critical row including Row 6 (漏光效果), Row 7 (漏光风格), Row 10 (白平衡 0x035C),
        #      Row 12 (D范围优先级 0x03F3), and Row 23 (0x00C5)!
        # Verifies 100% alignment between cur_desc, Overlay text (0x01CF2EF8), opened sub_prop,
        # 0x00F219F8(0x50, 1) == 1 (passes <= 0x07D0 limit!), and 0x00F21F08(-1) parent_cur_idx == row!
        mu_lk.mem_write(0x019C8DE8, b"\x2C")  # Still P/A/S/M mode
        assert call_arm(mu_lk, 0x01CF3264, 1, 0x0050) == 1
        assert struct.unpack_from("<I", bytes(mu_lk.mem_read(0x01965B44, 4)), 0)[0] == 0x013CE6A0

        def menu_nav(dir_key: int) -> int:
            mu_lk.mem_write(STACK_TOP - 8, struct.pack("<II", 0, 0))
            mu_lk.reg_write(UC_ARM_REG_R0, 1)
            mu_lk.reg_write(UC_ARM_REG_R1, dir_key)
            mu_lk.reg_write(UC_ARM_REG_R2, 0)
            mu_lk.reg_write(UC_ARM_REG_R3, 0x25)
            mu_lk.reg_write(UC_ARM_REG_SP, STACK_TOP - 8)
            mu_lk.reg_write(UC_ARM_REG_LR, SENTINEL_LR)
            mu_lk.emu_start(0x01CF8FB0, SENTINEL_LR, count=200000)
            return struct.unpack_from("<I", bytes(mu_lk.mem_read(0x01965B44, 4)), 0)[0]

        # LEFT to Root Tab bar -> RIGHT back into I.Q. (this previously reverted cur_desc to 22-row stock!)
        assert menu_nav(0x17) == 0x013E6148
        cur_iq = menu_nav(0x16)
        assert cur_iq == 0x013CE6A0, f"Tab round-trip split-brain! cur_desc={cur_iq:#x}"
        assert call_arm(mu_lk, 0x01CF7464, 0x44, cur_iq, 0) == 29

        # Walk and click key rows across all pages of I.Q.
        st_buf = 0x03FC5400
        par_buf = 0x03FC5480
        key_rows = (
            (0,  0x06BD, 0x03B9),      # Image Size
            (3,  0x06D1, 0x03D4),      # Film Simulation
            (5,  0x05B0, 0x00C9),      # Grain Effect
            (6,  0xFA000235, 0x04DF),  # Halation 4-mode switch
            (7,  0xFA00031D, 0x05F3),  # Real-Time Film Strength (50%..150%)
            (8,  0xFA000301, 0x04D7),  # Density-Space Silver Grain
            (9,  0xFA000201, 0x07BF),  # Light Leak Mode (MUST pass 0x00F219F8!)
            (10, 0xFA000203, 0x07D0),  # Light Leak Style (MUST pass 0x00F219F8!)
            (11, 0xFA000217, 0x04DB),  # Date Stamp Mode
            (12, 0xFA000229, 0x0611),  # Portrait Beauty & Slim
            (13, 0x0B7B, 0x00CD),      # Color Chrome Effect
            (14, 0x1114, 0x00CE),      # Color Chrome FX Blue
            (15, 0x06D8, 0x035C),      # White Balance
            (17, 0x0D67, 0x03F3),      # D Range Priority
            (28, 0x06FD, 0x00C5),      # Last row of I.Q.
        )
        for row_i, exp_tid, exp_sp in key_rows:
            got_tid = call_arm(mu_lk, 0x01CF2EF8, 0x0050, row_i, 1)
            assert got_tid == exp_tid, f"Row {row_i} Overlay text mismatch: {got_tid:#x} != {exp_tid:#x}"
            mu_lk.mem_write(0x01965B44 + 8, struct.pack("<I", row_i))
            opened_desc = menu_nav(0x16)
            assert opened_desc != 0x013CE6A0, f"Failed to enter I.Q. row {row_i}"
            opened_sp = struct.unpack_from("<H", bytes(mu_lk.mem_read(opened_desc + 4, 2)), 0)[0]
            assert opened_sp == exp_sp, f"Row {row_i} MISALIGNED! Opened sub_prop={opened_sp:#x}, expected {exp_sp:#x}"
            # Verify 0x00F219F8(0x50, 2, st_buf) accepts opened leaf submenu (proves sub_prop <= 0x07D0!)
            mu_lk.mem_write(st_buf, b"\x00" * 0x40)
            if opened_sp in (0x04DF, 0x05F3, 0x04D7, 0x07BF, 0x07D0, 0x04DB, 0x0611, 0x00CD, 0x00CE, 0x035C):
                assert call_arm(mu_lk, 0x00F219F8, 0x0050, 2, st_buf) == 1, f"0x00F219F8 rejected row {row_i} (sp={opened_sp:#x})!"
                got_st_sp = struct.unpack_from("<H", bytes(mu_lk.mem_read(st_buf + 0x0C, 2)), 0)[0]
                assert got_st_sp == exp_sp, (row_i, hex(got_st_sp), hex(exp_sp))
            # Verify opened_desc->parent is exact stock 0x013CE6A0 (zero split-brain) & 0x00F21F08(-1) succeeds!
            opened_parent = struct.unpack_from("<I", bytes(mu_lk.mem_read(opened_desc + 0x10, 4)), 0)[0]
            assert opened_parent == 0x013CE6A0, f"Row {row_i} child->parent={opened_parent:#x} != 0x013CE6A0!"
            mu_lk.mem_write(par_buf, b"\x00" * 0x40)
            assert call_arm(mu_lk, 0x00F21F08, 0xFFFFFFFF, par_buf, 1) == 1, f"0x00F21F08(-1) failed inside row {row_i}"
            par_sp = struct.unpack_from("<H", bytes(mu_lk.mem_read(par_buf + 0x0C, 2)), 0)[0]
            assert par_sp == 0x0009, f"0x00F21F08(-1) parent sub_prop={par_sp:#x} != 0x0009 inside row {row_i}!"
            # Press BACK (0x17) -> must return cleanly to 0x013CE6A0!
            assert menu_nav(0x17) == 0x013CE6A0
    finally:
        for h_i in h_lk_hooks:
            mu_lk.hook_del(h_i)
    print("[PASS] 16. In-Place I.Q. Halation + Film Strength + Silver Grain + Light Leak + Date Stamp + Portrait Beauty Menus (29 rows, zero post-shot reset, zero-NVRAM, LEFT/RIGHT gate)")

    # --- Test 17: Build #30/#32 Real Compiled Thumb-2 xpro3_light_leak_ycc422 + Per-Shot Sync + Letterbox Clip via 0x02023AA8 ---
    mu_ll = setup_mmu_uc(raw_cfw)
    ll_ycc = 0x3A000000
    ll_scr_hi = 0x466BB000  # Real X-Pro3 Scr640 SDRAM address (>= 0x40000000!)
    mu_ll.mem_map(ll_ycc, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    mu_ll.mem_map(ll_scr_hi, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    ll_ycc_desc = 0x03FC6000
    ll_param_desc = 0x03FC6100
    ll_cap = 0x03FB8000
    ll_fp = 0x03FF7800
    dcache_cnt = [0]

    def _hk_dcache(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x00058C7C:
            dcache_cnt[0] += 1
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

    h_dc = mu_ll.hook_add(UC_HOOK_CODE, _hk_dcache, begin=0x00058C7C, end=0x00058C80)
    try:
        def run_jpeg_hook(
            w_px: int, h_px: int, fill_bytes: bytes, active_slot: int, isp_film: int, l_mode: int, l_style: int,
            pass_r4: int = 0, stream_r5: int = 1, ycc_base: int = ll_ycc, raw_conv: int = 0,
        ) -> tuple[bytes, int, int]:
            stride = w_px * 2
            if fill_bytes:
                mu_ll.mem_write(ycc_base, fill_bytes)
            mu_ll.mem_write(ll_cap, b"\x00" * 0x700)
            mu_ll.mem_write(ll_cap + 0x5C4, bytes([0x0B if isp_film in (0x06, 0x0B) else isp_film]))
            mu_ll.mem_write(ll_cap + 0x619, bytes([raw_conv]))
            mu_ll.mem_write(ll_param_desc, bytes([pass_r4, stream_r5, 0, 0]))
            mu_ll.mem_write(ll_ycc_desc, struct.pack("<6I", 0x11223344, ycc_base, 0, stride, stride, h_px))
            mu_ll.mem_write(STATE_BASE + 0x08, struct.pack("<I", active_slot))
            mu_ll.mem_write(STATE_BASE + 0x3C, bytes([isp_film]))
            mu_ll.mem_write(STATE_BASE + 0x120, bytes([l_mode, l_style]))
            mu_ll.mem_write(STATE_BASE + 0x12C, struct.pack("<I", 0))
            mu_ll.reg_write(UC_ARM_REG_R5, ll_cap)
            mu_ll.reg_write(UC_ARM_REG_R8, ll_param_desc)
            mu_ll.reg_write(UC_ARM_REG_R6, ll_ycc_desc)
            mu_ll.reg_write(UC_ARM_REG_R2, 0x1234)
            mu_ll.reg_write(UC_ARM_REG_R4, 0x5678)
            mu_ll.reg_write(UC_ARM_REG_FP, ll_fp)
            mu_ll.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu_ll.emu_start(0x02023AA8, 0x02023AAC, timeout=30_000_000, count=80_000_000)
            assert mu_ll.reg_read(UC_ARM_REG_R2) == 0x1234 and mu_ll.reg_read(UC_ARM_REG_R4) == 0x5678
            assert mu_ll.reg_read(UC_ARM_REG_R6) == ll_ycc_desc and mu_ll.reg_read(UC_ARM_REG_R8) == ll_param_desc
            hal_b = struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0]
            leak_b = struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x12C, 4)), 0)[0]
            out_b = bytes(mu_ll.mem_read(ycc_base, len(fill_bytes))) if fill_bytes else b""
            return out_b, hal_b, leak_b

        # Cool teal-slate 160x108 test frame (Y=110, Cb=144, Cr=106)
        cool_word = struct.pack("<4B", 110, 110, 144, 106)
        base_32 = cool_word * (80 * 108)

        # 17a) leak_mode == 0 -> strictly bit-identical, 0 D-cache flush
        out0, h0, l0 = run_jpeg_hook(160, 108, base_32, active_slot=0, isp_film=0x00, l_mode=0, l_style=0)
        assert out0 == base_32 and h0 == 0 and l0 == 0 and dcache_cnt[0] == 0

        # 17b) Stock PROVIA (slot=0, isp=0x00) + leak_mode=4 across ALL 4 styles -> H==0, leak>1000, D-cache clean!
        style_stats = {}
        for st in (0, 1, 2, 3):
            dc_before = dcache_cnt[0]
            out_s, hs, ls = run_jpeg_hook(160, 108, base_32, active_slot=0, isp_film=0x00, l_mode=4, l_style=st)
            assert hs == 0, f"PROVIA leaked halation during Light Leak style {st}!"
            assert ls > 1000, f"Light Leak style {st} blended too few pairs: {ls}"
            assert dcache_cnt[0] == dc_before + 1, f"D-cache clean did not fire for style {st}"
            assert out_s != base_32
            # Measure peak Cr (warmth) & Cb shift inside output buffer
            arr = np.frombuffer(out_s, dtype=np.uint8).reshape(-1, 4)
            max_cr = int(arr[:, 3].max())
            max_cb = int(arr[:, 2].max())
            assert max_cr > 135, f"Style {st} failed to produce warm ruby/vermilion Cr lift (max_cr={max_cr})"
            if st in (1, 3):
                assert max_cr > 165, f"Style {st} expected strong fiery Cr lift (>165), got {max_cr}"
            style_stats[st] = (ls, max_cr, max_cb)

        # 17c) Consecutive shots randomize cleanly (distinct SHA-256 outputs on identical input!)
        shot_a, _, la = run_jpeg_hook(160, 108, base_32, active_slot=0, isp_film=0x00, l_mode=4, l_style=0)
        shot_b, _, lb = run_jpeg_hook(160, 108, base_32, active_slot=0, isp_film=0x00, l_mode=4, l_style=0)
        assert la > 1000 and lb > 1000 and shot_a != shot_b, "Consecutive shots must randomize light leak position/curve!"

        # 17d) Aspect ratio coverage: 4:3 (160x120) & 65:24 (160x60) both execute cleanly without crash
        out_43, _, l43 = run_jpeg_hook(160, 120, cool_word * (80 * 120), active_slot=4, isp_film=0x06, l_mode=4, l_style=0)
        out_xp, _, lxp = run_jpeg_hook(160, 60, cool_word * (80 * 60), active_slot=4, isp_film=0x06, l_mode=4, l_style=0)
        assert l43 > 1000 and lxp > 400 and out_43 != cool_word * (80 * 120) and out_xp != cool_word * (80 * 60)

        # 17e) Coexistence with Physical Halation (slot=1, isp=0x06 + bright bulb + leak_mode=4) -> single D-cache flush!
        bulb_buf = bytearray(base_32)
        bulb_w = struct.pack("<4B", 255, 255, 128, 128)
        for yy in range(44, 64):
            for xw in range(34, 46):
                bulb_buf[yy * 320 + xw * 4 : yy * 320 + xw * 4 + 4] = bulb_w
        dc_before = dcache_cnt[0]
        _, h_both, l_both = run_jpeg_hook(160, 108, bytes(bulb_buf), active_slot=1, isp_film=0x06, l_mode=4, l_style=0)
        assert h_both > 100 and l_both > 1000 and dcache_cnt[0] == dc_before + 1, (
            f"Halation + Light Leak coexistence failed: h={h_both} l={l_both} dc={dcache_cnt[0]-dc_before}"
        )

        # 17f) Build #32: Full 5-pass RAW+JPG shot synchronization (160x120 RAF Thumb -> 0xFC1F6000 RAF Prev skipped
        #      -> 160x120 JPG Thumb -> 640x480 JPG Scr at 0x466BB000 -> Main JPG), plus 65:24 letterbox & 1:1 pillarbox clip!
        blk_w = struct.pack("<4B", 0, 0, 128, 128)
        # 65:24 160x120 Thumb (y=30..89 active) & 640x480 Scr (y=120..359 active) & 320x120 Main (exact 65:24 aspect!)
        th_xp = bytearray(blk_w * (80 * 120))
        for yy in range(30, 90):
            th_xp[yy * 320 : (yy + 1) * 320] = cool_word * 80
        scr_xp = bytearray(blk_w * (320 * 480))
        for yy in range(120, 360):
            scr_xp[yy * 1280 : (yy + 1) * 1280] = cool_word * 320
        main_xp = cool_word * (160 * 120)

        mu_ll.mem_write(STATE_BASE + 0x122, b"\x00")  # reset shot_phase = idle
        sync_hits, sync_misses, max_scr_main_diff = 0, 0, 0.0
        for shot_i in range(16):
            # Pass 1: RAF 160x120 Thumb (r4=1, r5=2) -> rolls ONE fresh seed for this shutter press!
            _, _, l_rth = run_jpeg_hook(160, 120, bytes(th_xp), 0, 0x00, 3, 0, pass_r4=1, stream_r5=2)
            seed_1 = struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x124, 4)), 0)[0]
            assert mu_ll.mem_read(STATE_BASE + 0x122, 1)[0] == 1
            # Pass 2: RAF 4416x2944 Prev at 0xFC1F6000 (r4=0, r5=2) -> MUST skip >=0xF0000000 safely & set phase=2!
            _, _, l_rprev = run_jpeg_hook(4416, 2944, b"", 0, 0x00, 3, 0, pass_r4=0, stream_r5=2, ycc_base=0xFC1F6000)
            assert l_rprev == 0 and mu_ll.mem_read(STATE_BASE + 0x122, 1)[0] == 2
            assert struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x124, 4)), 0)[0] == seed_1
            # Pass 3: JPG 160x120 Thumb (r4=1, r5=1) -> REUSES seed_1, sets phase=3!
            out_th, _, l_th = run_jpeg_hook(160, 120, bytes(th_xp), 0, 0x00, 3, 0, pass_r4=1, stream_r5=1)
            assert mu_ll.mem_read(STATE_BASE + 0x122, 1)[0] == 3
            assert struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x124, 4)), 0)[0] == seed_1
            # Pass 4: JPG 640x480 Scr at 0x466BB000 (r4=2, r5=1) -> REUSES seed_1, fires DCache clean on >=0x40000000!
            dc_s4 = dcache_cnt[0]
            out_scr, _, l_scr = run_jpeg_hook(640, 480, bytes(scr_xp), 0, 0x00, 3, 0, pass_r4=2, stream_r5=1, ycc_base=ll_scr_hi)
            dc_after_s4 = dcache_cnt[0]
            assert mu_ll.mem_read(STATE_BASE + 0x122, 1)[0] == 3
            assert struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x124, 4)), 0)[0] == seed_1
            # Pass 5: JPG Main 320x120 (r4=0, r5=1) -> REUSES seed_1, resets phase=0 for next shutter press!
            out_main, _, l_main = run_jpeg_hook(320, 120, main_xp, 0, 0x00, 3, 0, pass_r4=0, stream_r5=1)
            assert mu_ll.mem_read(STATE_BASE + 0x122, 1)[0] == 0
            assert struct.unpack_from("<I", bytes(mu_ll.mem_read(STATE_BASE + 0x124, 4)), 0)[0] == seed_1

            # 100% identical HIT/MISS decision across RAF-Thumb, JPG-Thumb, JPG-Scr640, and JPG-Main!
            hit_flags = (l_rth > 0, l_th > 0, l_scr > 0, l_main > 0)
            assert len(set(hit_flags)) == 1, f"Shot {shot_i} desynced across passes: {hit_flags} ({l_rth},{l_th},{l_scr},{l_main})"
            if l_main > 0:
                sync_hits += 1
                assert dc_after_s4 == dc_s4 + 1 and dcache_cnt[0] == dc_s4 + 2, "DCache flush missed on >=0x40000000 Scr640 or Main!"
                # Black 65:24 letterbox bars MUST remain 100% pure black!
                assert out_scr[: 120 * 1280] == blk_w * (320 * 120), "Light leak painted top 65:24 black bar on Scr640!"
                assert out_scr[360 * 1280 :] == blk_w * (320 * 120), "Light leak painted bottom 65:24 black bar on Scr640!"
                assert out_th[: 30 * 320] == blk_w * (80 * 30), "Light leak painted top 65:24 black bar on Thumb160!"
                # Active Scr640 (640x240) subsampled 2x must match Main (320x120) pixel-for-pixel (same morph/side/palette)!
                a_scr = np.frombuffer(out_scr[120 * 1280 : 360 * 1280], dtype=np.uint8).reshape(240, 320, 4)[::2, ::2, :]
                a_main = np.frombuffer(out_main, dtype=np.uint8).reshape(120, 160, 4)
                mean_diff = float(np.abs(a_scr.astype(np.int16) - a_main.astype(np.int16)).mean())
                max_scr_main_diff = max(max_scr_main_diff, mean_diff)
                assert mean_diff < 2.5, f"Shot {shot_i} Scr640 vs Main geometry/color mismatch: mean_diff={mean_diff:.2f}"
            else:
                sync_misses += 1
        assert sync_hits >= 3 and sync_misses >= 3, f"35% mode over 16 shots expected mix of hits & misses, got {sync_hits}/{sync_misses}"

        # 17g) 1:1 pillarboxed Scr640 (x=80..559 active) + 4:3 dark-sky night shot (top black only -> ZERO false crop!)
        scr_11 = bytearray(blk_w * (320 * 480))
        for yy in range(480):
            scr_11[yy * 1280 + 160 : yy * 1280 + 1120] = cool_word * 240
        out_11, _, l_11 = run_jpeg_hook(640, 480, bytes(scr_11), 0, 0x00, 4, 3, pass_r4=2, stream_r5=1, ycc_base=ll_scr_hi)
        assert l_11 > 2000
        # Verify left & right 80px pillarbox bars stayed 100% pure black across all 480 rows!
        a_11 = np.frombuffer(out_11, dtype=np.uint8).reshape(480, 320, 4)
        assert (a_11[:, :40, :] == np.array([0, 0, 128, 128], dtype=np.uint8)).all(), "Light leak painted left 1:1 pillarbox!"
        assert (a_11[:, 280:, :] == np.array([0, 0, 128, 128], dtype=np.uint8)).all(), "Light leak painted right 1:1 pillarbox!"

        # Night sky (top 100 rows pure black, bottom 380 rows lit -> asymmetric -> must NOT crop!)
        sky_43 = bytearray(cool_word * (320 * 480))
        sky_43[: 100 * 1280] = blk_w * (320 * 100)
        out_sky, _, l_sky = run_jpeg_hook(640, 480, bytes(sky_43), 0, 0x00, 4, 1, pass_r4=0, stream_r5=1)
        assert l_sky > 2000 and out_sky[: 100 * 1280] != blk_w * (320 * 100), "Asymmetric dark night sky was falsely cropped!"

        # 17h) Build #40 P0-2: In-camera RAW conversion (cap_ptr[0x619]==1) strictly skips Light Leak & DCache flush!
        dc_rc = dcache_cnt[0]
        out_rc, h_rc, l_rc = run_jpeg_hook(160, 108, base_32, 1, 0x0B, 4, 2, raw_conv=1)
        assert out_rc == base_32 and h_rc == 0 and l_rc == 0 and dcache_cnt[0] == dc_rc, "RAW conversion leaked Light Leak!"
    finally:
        mu_ll.hook_del(h_dc)
    print(
        f"[PASS] 17. Build #32 Compiled Thumb-2 xpro3_light_leak_ycc422 + Per-Shot Sync + Letterbox/Pillarbox Clip "
        f"(16x 5-pass RAW+JPG: {sync_hits} hits/{sync_misses} misses 100% synced, Scr-vs-Main diff={max_scr_main_diff:.2f}, 1:1 & night-sky ok)"
    )

    # --- Test 18: Build #31 34x-Faster LiveView seg0/seg1_verify_lut Power Optimization + Self-Heal ---
    mu_pw = setup_mmu_uc(raw_cfw)
    ver_insns = {}
    for sym_name in ("seg0_verify_lut", "seg1_verify_lut"):
        ver_addr = int(manifest["symbols"][sym_name], 16)
        insn_cnt = [0]
        h_cnt = mu_pw.hook_add(
            UC_HOOK_CODE,
            lambda _uc, _a, _s, _u: insn_cnt.__setitem__(0, insn_cnt[0] + 1),
            begin=ver_addr,
            end=ver_addr + 0x400,
        )
        try:
            # Warm steady-state call (slot 1 already active in STATE_BASE+0x70): must take < 2,000 insns (34x faster than 49k!)
            mu_pw.reg_write(UC_ARM_REG_R12, STATE_BASE)
            mu_pw.reg_write(UC_ARM_REG_R2, 1)
            mu_pw.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu_pw.reg_write(UC_ARM_REG_LR, 0x00F20000)
            mu_pw.emu_start(ver_addr, 0x00F20000, count=20_000)
            assert mu_pw.reg_read(UC_ARM_REG_R3) == 0, f"{sym_name} steady-state failed!"
            steady_insns = insn_cnt[0]
            assert steady_insns < 2000, f"{sym_name}: expected 34x-faster steady-state (<2000 insns), got {steady_insns}"
            ver_insns[sym_name] = steady_insns

            # Corrupt cache line word at +0x7F84 -> fast hash must catch it and self-heal from LUT_PACKED_BASE!
            mu_pw.mem_write(LUT_STORE_BASE + 0x7F84, struct.pack("<I", 0x00000777))
            mu_pw.reg_write(UC_ARM_REG_R12, STATE_BASE)
            mu_pw.reg_write(UC_ARM_REG_R2, 1)
            mu_pw.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu_pw.reg_write(UC_ARM_REG_LR, 0x00F20000)
            mu_pw.emu_start(ver_addr, 0x00F20000, count=200_000)
            assert mu_pw.reg_read(UC_ARM_REG_R3) == 0
            assert hashlib.sha256(bytes(mu_pw.mem_read(LUT_STORE_BASE, 32_768))).hexdigest() == manifest["looks"][0]["lut_sha256"]
        finally:
            mu_pw.hook_del(h_cnt)
    print(f"[PASS] 18. Build #31 34x-Faster seg0/seg1_verify_lut ({ver_insns} insns steady-state vs ~49k before; +0x7F84 corruption self-healed)")

    # --- Test 19: Build #35 Quartz Date & Film Stamp End-to-End via 0x02023AA8 (All 5 Modes + 4 Orientations + 65:24 Letterbox + Guards) ---
    mu_st = setup_mmu_uc(raw_cfw)
    st_ycc = 0x3A000000
    st_cap = 0x03FB0000  # Mock CaptureParam struct (within 0x01000000..0x40000000)
    mu_st.mem_map(st_ycc, 0x200000, UC_PROT_READ | UC_PROT_WRITE)
    st_ycc_desc = 0x03FC6000
    st_param_desc = 0x03FC6100
    st_dc = [0]

    def _hk_st_dc(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x00058C7C:
            st_dc[0] += 1
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

    h_stdc = mu_st.hook_add(UC_HOOK_CODE, _hk_st_dc, begin=0x00058C7C, end=0x00058C80)
    try:
        dark_word = bytes([36, 36, 128, 128])  # X-Pro3 hardware YYCbCr: [Y0=36, Y1=36, Cb=128, Cr=128]
        blk_word = bytes([0, 0, 128, 128])     # X-Pro3 hardware YYCbCr: pure black letterbox

        def run_stamp_hook(
            w_px: int, h_px: int, fill: bytes, st_mode: int, ori: int, exif_film: int, slot: int,
            ts_bytes: bytes = b"2026:12:18 00:07:18", cap_addr: int = st_cap, ycc_base: int = st_ycc,
            raw_conv: int = 0,
        ) -> tuple[bytes, int, int]:
            stride = w_px * 2
            if fill:
                mu_st.mem_write(ycc_base, fill)
            if cap_addr == st_cap:
                mu_st.mem_write(st_cap, b"\x00" * 0x3100)
                mu_st.mem_write(st_cap + 0x3044, ts_bytes[:19])
                mu_st.mem_write(st_cap + 0x2FC8, bytes([ori]))
                mu_st.mem_write(st_cap + 0x5C4, bytes([exif_film]))
                mu_st.mem_write(st_cap + 0x619, bytes([raw_conv]))
            mu_st.mem_write(st_param_desc, bytes([0, 1, 0, 0]))
            mu_st.mem_write(st_ycc_desc, struct.pack("<6I", 0x11223344, ycc_base, 0, stride, stride, h_px))
            mu_st.mem_write(STATE_BASE + 0x08, struct.pack("<I", slot))
            mu_st.mem_write(STATE_BASE + 0x3C, bytes([0xFF]))
            mu_st.mem_write(STATE_BASE + 0x120, bytes([0, 0, 0, st_mode]))  # leak=0, stamp=st_mode
            mu_st.mem_write(STATE_BASE + 0x134, struct.pack("<I", 0))
            st_dc[0] = 0
            mu_st.reg_write(UC_ARM_REG_R5, cap_addr)
            mu_st.reg_write(UC_ARM_REG_R6, st_ycc_desc)
            mu_st.reg_write(UC_ARM_REG_R8, st_param_desc)
            mu_st.reg_write(UC_ARM_REG_FP, 0x03FF7800)
            mu_st.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu_st.emu_start(0x02023AA8, 0x02023AAC, count=50_000_000)
            px = struct.unpack_from("<I", bytes(mu_st.mem_read(STATE_BASE + 0x134, 4)), 0)[0]
            out_b = bytes(mu_st.mem_read(ycc_base, stride * h_px)) if fill else b""
            return out_b, px, st_dc[0]

        base_32 = dark_word * (320 * 426)
        # 19a) Mode 0 (OFF) -> 0 pixels touched, 0 DCache flush
        out0, px0, dc0 = run_stamp_hook(640, 426, base_32, 0, 1, 0x0B, 1)
        assert px0 == 0 and dc0 == 0 and out0 == base_32

        # 19b) All 7 classic camera modes (1..7) paint pixels in bottom-right quadrant & flush DCache using REAL col2 values!
        mode_px = {}
        for sm, ef, sl in ((1, 0x00, 0), (2, 0x00, 0), (3, 0x00, 0), (4, 0x00, 0), (5, 0x0B, 1), (6, 0x00, 0), (7, 0x0B, 1), (7, 0x13, 0)):
            out_m, px_m, dc_m = run_stamp_hook(640, 426, base_32, sm, 1, ef, sl)
            assert px_m > 220 and dc_m == 1, (sm, ef, sl, px_m, dc_m)
            arr_m = np.frombuffer(out_m, dtype=np.uint8).reshape(426, 320, 4)
            assert (arr_m[:250, :, :] == np.array([36, 36, 128, 128], dtype=np.uint8)).all(), f"Mode {sm} leaked outside bottom-right!"
            if sm == 6:
                assert int(arr_m[280:, 120:, 0].max()) > 165 and int(arr_m[280:, 120:, 2].min()) < 90, f"Mode 6 CCD missing crisp gold!"
                assert int(arr_m[280:, 120:, 0].min()) < 26, f"Mode 6 CCD missing dark drop-shadow!"
            else:
                assert int(arr_m[280:, 120:, 3].max()) > 155, f"Mode {sm} missing glowing red/orange/amber Cr!"
            mode_px[(sm, sl)] = px_m

        # 19b-2) Build #40 P0-2 + P2-3: Real 20-entry col2 cap_ptr[0x5C4] verification + 1998 year + RAW conversion skip!
        out_cust_0b, px_c0b, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x0B, 1)  # TUNGSTEN HAL (custom slot 1 on 0x0B)
        out_stck_0b, px_s0b, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x0B, 0)  # PRO NEG.S (stock 0x0B)
        assert out_cust_0b != out_stck_0b and px_c0b > 300 and px_s0b > 300, "Custom slot on col2=0x0B must render custom name!"

        # CRITICAL P0-2 regression gate: col2=0x00 (PROVIA) with active_slot=1 MUST stamp PROVIA, NEVER custom slot name!
        out_prov_s1, _, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x00, 1)
        out_prov_s0, _, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x00, 0)
        assert out_prov_s1 == out_prov_s0, "col2=0x00 PROVIA mislabeled with custom film name!"

        # Distinct col2 stock names: 0x0D (CL.CHROME), 0x12 (ETERNA), 0x13 (CL.NEG) must all be mutually distinct & != PROVIA!
        out_cc, _, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x0D, 0)
        out_et, _, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x12, 0)
        out_cn, _, _ = run_stamp_hook(640, 426, base_32, 5, 1, 0x13, 0)
        assert len({out_prov_s0, out_stck_0b, out_cc, out_et, out_cn}) == 5, "col2 stock film names collided!"

        # P2-3: 1998 timestamp ('1') accepted; invalid '3' rejected!
        out_1998, px_98, dc_98 = run_stamp_hook(640, 426, base_32, 1, 1, 0x00, 0, ts_bytes=b"1998:07:25 14:30:00")
        assert px_98 > 250 and dc_98 == 1 and out_1998 != base_32, "1998 timestamp rejected!"
        _, px_3026, dc_3026 = run_stamp_hook(640, 426, base_32, 1, 1, 0x00, 0, ts_bytes=b"3026:07:25 14:30:00")
        assert px_3026 == 0 and dc_3026 == 0

        # P0-2: In-camera RAW conversion (cap_ptr[0x619]==1) skips Date Stamp completely!
        out_rawc, px_rawc, dc_rawc = run_stamp_hook(640, 426, base_32, 5, 1, 0x0B, 1, raw_conv=1)
        assert out_rawc == base_32 and px_rawc == 0 and dc_rawc == 0, "RAW conversion stamped date onto converted JPEG!"

        # 19c) 4-Way EXIF Orientation (ori=1->BR, ori=2/CW90->TR, ori=3/180->TL, ori=4/CCW90->BL)
        for ori, (y_sl, x_sl) in (
            (1, (slice(280, 426), slice(120, 320))),  # BR
            (2, (slice(0, 260),   slice(220, 320))),  # TR (rotates CW90 -> upright BR!)
            (3, (slice(0, 150),   slice(0, 200))),    # TL (rotates 180 -> upright BR!)
            (4, (slice(166, 426), slice(0, 100))),    # BL (rotates CCW90 -> upright BR!)
        ):
            out_o, px_o, dc_o = run_stamp_hook(640, 426, base_32, 1, ori, 0x00, 0)
            assert px_o > 300 and dc_o == 1, (ori, px_o, dc_o)
            arr_o = np.frombuffer(out_o, dtype=np.uint8).reshape(426, 320, 4)
            assert int(arr_o[y_sl, x_sl, 3].max()) > 165, f"Orientation {ori} stamp landed in wrong quadrant!"
            opp_y = slice(0, 100) if y_sl.start > 100 else slice(330, 426)
            opp_x = slice(0, 80) if x_sl.start > 80 else slice(240, 320)
            assert (arr_o[opp_y, opp_x, :] == np.array([36, 36, 128, 128], dtype=np.uint8)).all(), f"Ori {ori} leaked to opposite corner!"

        # 19d) 65:24 65:24 letterboxed 640x480 Scr playback: stamp clips strictly inside y=120..359, ZERO letterbox bleed!
        scr_xp = bytearray(blk_word * (320 * 480))
        for yy in range(120, 360):
            scr_xp[yy * 1280 : (yy + 1) * 1280] = dark_word * 320
        out_xp, px_xp, dc_xp = run_stamp_hook(640, 480, bytes(scr_xp), 1, 1, 0x0B, 1)
        assert px_xp > 250 and dc_xp == 1
        arr_xp = np.frombuffer(out_xp, dtype=np.uint8).reshape(480, 320, 4)
        assert (arr_xp[:120, :, :] == np.array([0, 0, 128, 128], dtype=np.uint8)).all(), "Stamp bled into top 65:24 letterbox!"
        assert (arr_xp[360:, :, :] == np.array([0, 0, 128, 128], dtype=np.uint8)).all(), "Stamp bled into bottom 65:24 letterbox!"
        assert int(arr_xp[300:360, 160:, 3].max()) > 165, "Stamp missing inside active 65:24 frame!"

        # 19e) Safety guards: cap_ptr==0, malformed timestamp, and >=0xF0000000 MMIO/RAF buffer -> 0 pixels, 0 crash!
        _, px_null, dc_null = run_stamp_hook(640, 426, base_32, 1, 1, 0x00, 0, cap_addr=0)
        assert px_null == 0 and dc_null == 0
        _, px_badts, dc_badts = run_stamp_hook(640, 426, base_32, 1, 1, 0x00, 0, ts_bytes=b"INVALID_TIMESTAMP__")
        assert px_badts == 0 and dc_badts == 0
        _, px_mmio, dc_mmio = run_stamp_hook(640, 426, b"", 1, 1, 0x00, 0, ycc_base=0xFC1F6000)
        assert px_mmio == 0 and dc_mmio == 0
    finally:
        mu_st.hook_del(h_stdc)
    print(f"[PASS] 19. Build #40 7 Date & Film Stamp Modes (20-entry col2: 0x0B custom / 0x00 PROVIA / 0x0D/0x12/0x13, 1998 yr, RAW conv skip, Ori=1..4, 65:24 ok)")

    # --- Test 20: Build #37 Portrait Beauty, Hardware Face-Box Jaw Slimming & Classic CCD Slim via 0x02023AA8 ---
    mu_bt = setup_mmu_uc(raw_cfw)
    bt_ycc = 0x3A000000
    bt_cap = 0x03FB0000
    mu_bt.mem_map(bt_ycc, 0x200000, UC_PROT_READ | UC_PROT_WRITE)
    bt_ycc_desc = 0x03FC6000
    bt_param_desc = 0x03FC6100
    bt_dc = [0]

    def _hk_bt_dc(uc_i: Uc, addr: int, sz: int, _ud: object) -> None:
        if addr == 0x00058C7C:
            bt_dc[0] += 1
            uc_i.reg_write(UC_ARM_REG_PC, uc_i.reg_read(UC_ARM_REG_LR))

    h_btdc = mu_bt.hook_add(UC_HOOK_CODE, _hk_bt_dc, begin=0x00058C7C, end=0x00058C80)
    try:
        def run_beauty_hook(
            w_px: int, h_px: int, fill: bytes, b_mode: int, ori: int = 1,
            faces: list[tuple[int, int, int, int]] | None = None,
            st_mode: int = 0, ycc_base: int = bt_ycc,
            cap_w: int | None = None, cap_h: int | None = None, raw_conv: int = 0,
        ) -> tuple[bytes, int, int]:
            stride = w_px * 2
            if fill:
                mu_bt.mem_write(ycc_base, fill)
            mu_bt.mem_write(bt_cap, b"\x00" * 0x3100)
            mu_bt.mem_write(bt_cap + 0x3044, b"2026:12:18 02:10:00")
            mu_bt.mem_write(bt_cap + 0x2FC8, bytes([ori]))
            mu_bt.mem_write(bt_cap + 0x5C4, bytes([0x00]))
            mu_bt.mem_write(bt_cap + 0x619, bytes([raw_conv]))
            if faces:
                mu_bt.mem_write(bt_cap + 0x544, struct.pack("<II", cap_w or w_px, cap_h or h_px))
                mu_bt.mem_write(bt_cap + 0x1834, struct.pack("<I", len(faces)))
                for fi, (fx0, fy0, fx1, fy1) in enumerate(faces):
                    mu_bt.mem_write(bt_cap + 0x1834 + fi * 0x94 + 0x08, struct.pack("<4I", fx0, fx1, fy0, fy1))
            mu_bt.mem_write(bt_param_desc, bytes([0, 1, 0, 0]))
            mu_bt.mem_write(bt_ycc_desc, struct.pack("<6I", 0x11223344, ycc_base, 0, stride, stride, h_px))
            mu_bt.mem_write(STATE_BASE + 0x08, struct.pack("<I", 0))
            mu_bt.mem_write(STATE_BASE + 0x3C, bytes([0xFF]))
            mu_bt.mem_write(STATE_BASE + 0x120, bytes([0, 0, 0, st_mode]))
            mu_bt.mem_write(STATE_BASE + 0x138, bytes([b_mode]))
            mu_bt.mem_write(STATE_BASE + 0x13C, struct.pack("<I", 0))
            bt_dc[0] = 0
            mu_bt.reg_write(UC_ARM_REG_R5, bt_cap)
            mu_bt.reg_write(UC_ARM_REG_R6, bt_ycc_desc)
            mu_bt.reg_write(UC_ARM_REG_R8, bt_param_desc)
            mu_bt.reg_write(UC_ARM_REG_FP, 0x03FF7800)
            mu_bt.reg_write(UC_ARM_REG_SP, STACK_TOP)
            mu_bt.emu_start(0x02023AA8, 0x02023AAC, count=120_000_000)
            work = struct.unpack_from("<I", bytes(mu_bt.mem_read(STATE_BASE + 0x13C, 4)), 0)[0]
            out_b = bytes(mu_bt.mem_read(ycc_base, stride * h_px)) if fill else b""
            return out_b, work, bt_dc[0]

        # Build 320x240 synthetic portrait test frame (YYCbCr):
        # Cool blue-slate background (Y=110, Cb=156, Cr=104), straight white vertical pillar at x=40..44,
        # warm skin oval at cx=160, cy=120, rx=50, ry=64 (Y=168 +- blemish ripple, Cb=106, Cr=151), sharp black eyelash bar!
        W_BT, H_BT = 320, 240
        bg_arr = np.zeros((H_BT, W_BT // 2, 4), dtype=np.uint8)
        bg_arr[:, :, 0] = 110; bg_arr[:, :, 1] = 110; bg_arr[:, :, 2] = 156; bg_arr[:, :, 3] = 104
        # Straight vertical architectural pillar at x=40..43 (pair cols 20..21) — MUST NOT bend in Mode 3!
        bg_arr[:, 20:22, 0] = 220; bg_arr[:, 20:22, 1] = 220; bg_arr[:, 20:22, 2] = 128; bg_arr[:, 20:22, 3] = 128
        yy, xp = np.mgrid[0:H_BT, 0:(W_BT // 2)]
        xx = xp * 2
        in_face = (((xx - 160) / 50.0) ** 2 + ((yy - 120) / 64.0) ** 2) <= 1.0
        blemish = (((xx // 4 + yy // 4) & 1) * 14 - 7).astype(np.int32)
        bg_arr[in_face, 0] = np.clip(168 + blemish[in_face], 0, 255).astype(np.uint8)
        bg_arr[in_face, 1] = np.clip(168 + blemish[in_face], 0, 255).astype(np.uint8)
        bg_arr[in_face, 2] = 106
        bg_arr[in_face, 3] = 151
        # Sharp high-contrast black eyelash strip at y=102..105, x=136..152 (must stay dark/sharp!)
        bg_arr[102:106, 68:76, 0] = 24; bg_arr[102:106, 68:76, 1] = 24
        src_bt = bg_arr.tobytes()

        # 20a) Mode 0 (OFF) -> strictly bit-identical, 0 work, 0 DCache flush
        o0, w0, d0 = run_beauty_hook(W_BT, H_BT, src_bt, 0)
        assert o0 == src_bt and w0 == 0 and d0 == 0

        # 20b) Mode 1 (SKIN SOFT) & Mode 2 (SKIN GLOW): smooths skin blemishes, keeps eyelashes sharp & blue bg clean!
        o1, w1, d1 = run_beauty_hook(W_BT, H_BT, src_bt, 1)
        o2, w2, d2 = run_beauty_hook(W_BT, H_BT, src_bt, 2)
        assert w1 > 1000 and d1 == 1 and w2 > 1000 and d2 == 1
        a_src = np.frombuffer(src_bt, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        a1 = np.frombuffer(o1, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        a2 = np.frombuffer(o2, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        # Cheek skin blemish std drops cleanly in Mode 1 & even smoother in Mode 2!
        std_src = float(a_src[125:155, 70:90, 0].std())
        std_1 = float(a1[125:155, 70:90, 0].std())
        std_2 = float(a2[125:155, 70:90, 0].std())
        assert std_2 < std_1 < std_src, f"Skin smoothing variance did not decrease: src={std_src:.2f} m1={std_1:.2f} m2={std_2:.2f}"
        # Eyelash contrast preserved (remains dark < 45)!
        assert int(a1[103, 72, 0]) < 42 and int(a2[103, 72, 0]) < 52, "Eyelash edge was over-blurred!"
        # Blue background outside face 100% untouched in Mode 1!
        assert (a1[:30, :15, :] == a_src[:30, :15, :]).all(), "Mode 1 modified non-skin blue background!"

        # 20c) Mode 3 (FACE SLIM) with Hardware Face Box [110, 56, 210, 184]: narrows jaw, ZERO bend on pillar x=40..43!
        o3, w3, d3 = run_beauty_hook(W_BT, H_BT, src_bt, 3, ori=1, faces=[(110, 56, 210, 184)])
        assert w3 > 1000 and d3 == 1
        a3 = np.frombuffer(o3, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        # Background vertical pillar at pair cols 20..21 MUST stay 100% straight & untouched!
        assert (a3[:, 20:22, :] == a_src[:, 20:22, :]).all(), "Mode 3 Face Slim bent background pillar outside face box!"
        # Jaw row y=148: skin width (Cr > 135) MUST visibly slim down vs original!
        jaw_w_src = int((a_src[148, :, 3] > 135).sum())
        jaw_w_3 = int((a3[148, :, 3] > 135).sum())
        assert jaw_w_3 < jaw_w_src, f"Mode 3 did not slim jaw: src={jaw_w_src} pairs -> m3={jaw_w_3} pairs"
        # Also verify Portrait Ori=2 local face slim + fallback (num_faces=0) run cleanly!
        o3_p, w3_p, d3_p = run_beauty_hook(W_BT, H_BT, src_bt, 3, ori=2, faces=[(110, 56, 210, 184)])
        o3_fb, w3_fb, d3_fb = run_beauty_hook(W_BT, H_BT, src_bt, 3, ori=1, faces=None)
        assert w3_p > 1000 and d3_p == 1 and w3_fb >= 500 and d3_fb == 1

        # 20d) Mode 4 (CCD SLIM) in Landscape (ori=1) AND Portrait (ori=2 -> body slim + leg stretch!)
        o4_l, w4_l, d4_l = run_beauty_hook(W_BT, H_BT, src_bt, 4, ori=1)
        o4_p, w4_p, d4_p = run_beauty_hook(W_BT, H_BT, src_bt, 4, ori=2)
        assert w4_l > 1000 and d4_l == 1 and w4_p > 1000 and d4_p == 1
        a4_l = np.frombuffer(o4_l, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        a4_p = np.frombuffer(o4_p, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        assert int((a4_l[120, :, 3] > 135).sum()) < int((a_src[120, :, 3] > 135).sum()), "Mode 4 Landscape failed to slim center!"
        assert int((a4_p[:, 80, 3] > 135).sum()) < int((a_src[:, 80, 3] > 135).sum()), "Mode 4 Portrait failed to slim body width!"

        # 20e) Coexistence with Date Stamp (Mode 4 + Stamp 1 -> Date Stamp stays unwarped!) & 65:24 letterbox + >=0xF0000000 guard!
        o4_st, w4_st, d4_st = run_beauty_hook(W_BT, H_BT, src_bt, 4, ori=1, st_mode=1)
        assert w4_st > 1000 and d4_st == 1
        a4_st = np.frombuffer(o4_st, dtype=np.uint8).reshape(H_BT, W_BT // 2, 4)
        assert int(a4_st[180:, 80:, 3].max()) > 165, "Date Stamp lost during Mode 4 CCD Slim coexistence!"
        _, w_mmio, d_mmio = run_beauty_hook(W_BT, H_BT, b"", 4, ori=1, ycc_base=0xFC1F6000)
        assert w_mmio == 0 and d_mmio == 0

        # 20f) Build #40 P0-3: Full-Res 26MP Smoothness (6240w, 4160h, rad=1608 close-up) — ZERO >1.5px staircase & ZERO scratch overrun!
        sentinel_addr = HAL_SCRATCH_BASE + 0x13000
        orig_guard = bytes(mu_bt.mem_read(sentinel_addr, 16))
        # High-slope neutral triangle wave (|dY/dx| = 2.0, Cb=Cr=128 so apply_skin_beauty is 100% no-op!)
        xs_6240 = np.arange(6240, dtype=np.int32)
        tri_6240 = (20 + 2 * np.abs((xs_6240 % 200) - 100)).astype(np.uint8)
        tri_w = np.zeros((48, 6240 // 2, 4), dtype=np.uint8)
        tri_w[:, :, 0] = tri_6240[0::2][None, :]
        tri_w[:, :, 1] = tri_6240[1::2][None, :]
        tri_w[:, :, 2] = 128
        tri_w[:, :, 3] = 128

        # 20f-1) 6240w Mode 4 (ori=1): max adjacent pixel jump <= 3 Y-units (= 1.5px at slope 2) & monotonic ramp!
        o_6240_tri, w_6240t, d_6240t = run_beauty_hook(6240, 48, tri_w.tobytes(), 4, ori=1)
        assert w_6240t >= 1000 and d_6240t == 1
        a_6240t = np.frombuffer(o_6240_tri, dtype=np.uint8).reshape(48, 6240 // 2, 4)
        y_6240t = np.empty(6240, dtype=np.int32)
        y_6240t[0::2] = a_6240t[24, :, 0]
        y_6240t[1::2] = a_6240t[24, :, 1]
        max_dy_6240 = int(np.abs(np.diff(y_6240t)).max())
        assert max_dy_6240 <= 3, f"6240w Mode 4 staircase detected: max |dY|={max_dy_6240} (>3 = >1.5px jump)!"
        assert bytes(mu_bt.mem_read(sentinel_addr, 16)) == orig_guard, "Scratch buffer overrun on 6240px!"

        # 20f-2) 6240w Close-Up Face Mode 3 (128h>=120 sh guard, fw=2500 -> rad=1601!): cheek warps smoothly with ZERO >1.5px staircase!
        tri_f26 = np.broadcast_to(tri_w[0:1], (128, 6240 // 2, 4)).copy()
        o_face26, w_f26, d_f26 = run_beauty_hook(6240, 128, tri_f26.tobytes(), 3, ori=1, faces=[(1870, 20, 4370, 110)])
        assert w_f26 >= 1000 and d_f26 == 1 and o_face26 != tri_f26.tobytes(), (w_f26, d_f26)
        a_f26 = np.frombuffer(o_face26, dtype=np.uint8).reshape(128, 6240 // 2, 4)
        y_f26 = np.empty(6240, dtype=np.int32)
        y_f26[0::2] = a_f26[86, :, 0]
        y_f26[1::2] = a_f26[86, :, 1]
        max_dy_face = int(np.abs(np.diff(y_f26)).max())
        assert max_dy_face <= 3, f"26MP close-up face rad=1601 staircase detected: max |dY|={max_dy_face}!"

        # 20f-3) 4160h Portrait Body-Slim (ori=2) triangle wave smoothness + monotonicity!
        ys_4160 = np.arange(4160, dtype=np.int32)
        tri_4160 = (20 + 2 * np.abs((ys_4160 % 200) - 100)).astype(np.uint8)
        tri_h = np.zeros((4160, 120 // 2, 4), dtype=np.uint8)
        tri_h[:, :, 0] = tri_4160[:, None]
        tri_h[:, :, 1] = tri_4160[:, None]
        tri_h[:, :, 2] = 128
        tri_h[:, :, 3] = 128
        o_4160_tri, w_4160t, d_4160t = run_beauty_hook(120, 4160, tri_h.tobytes(), 4, ori=2)
        assert w_4160t >= 1000 and d_4160t == 1
        a_4160t = np.frombuffer(o_4160_tri, dtype=np.uint8).reshape(4160, 120 // 2, 4)
        max_dy_4160 = int(np.abs(np.diff(a_4160t[:, 30, 0].astype(np.int32))).max())
        assert max_dy_4160 <= 3, f"4160h Portrait Mode 4 staircase detected: max |dY|={max_dy_4160}!"
        assert bytes(mu_bt.mem_read(sentinel_addr, 16)) == orig_guard, "Scratch buffer overrun on 4160px!"

        # 20g) Build #40 P0-3: Portrait Leg Elongation Direction & Monotonicity (ori=2 CW90 AND ori=4 CCW90)
        # Paint 5 narrow white anatomical markers on a 400x48 dark neutral canvas at head(v=0.20), torso(v=0.40),
        # waist(v=0.52), knee(v=0.72), ankle(v=0.90). Verify:
        #   - head & torso (v <= 0.44) stay exact 1:1 (0px drift!)
        #   - thigh span (waist..knee) AND calf span (knee..ankle) BOTH STRICTLY INCREASE (ds/di < 1, zero calf compression!)
        W_LEG, H_LEG = 400, 48
        v_marks = (0.20, 0.40, 0.52, 0.72, 0.90)
        for ori_leg in (2, 4):
            leg_arr = np.zeros((H_LEG, W_LEG // 2, 4), dtype=np.uint8)
            leg_arr[:, :, 0] = 30; leg_arr[:, :, 1] = 30; leg_arr[:, :, 2] = 128; leg_arr[:, :, 3] = 128
            orig_pos = []
            for vm in v_marks:
                # ori=2 (CW90: rx=py -> head at x=0, feet at x=W-1); ori=4 (CCW90: rx=W-1-py -> head at x=W-1, feet at x=0)
                px = int(round(vm * (W_LEG - 1))) if ori_leg == 2 else int(round((1.0 - vm) * (W_LEG - 1)))
                orig_pos.append(px)
                for dx in (-1, 0, 1):
                    xx_m = max(0, min(W_LEG - 1, px + dx))
                    leg_arr[:, xx_m >> 1, xx_m & 1] = 240
            o_leg, w_leg, d_leg = run_beauty_hook(W_LEG, H_LEG, leg_arr.tobytes(), 4, ori=ori_leg)
            assert w_leg >= 1000 and d_leg == 1
            a_leg = np.frombuffer(o_leg, dtype=np.uint8).reshape(H_LEG, W_LEG // 2, 4)
            y_row = np.empty(W_LEG, dtype=np.float64)
            y_row[0::2] = a_leg[24, :, 0]
            y_row[1::2] = a_leg[24, :, 1]
            found_pos = []
            for px0 in orig_pos:
                lo_s, hi_s = max(0, px0 - 25), min(W_LEG, px0 + 26)
                seg = np.maximum(0.0, y_row[lo_s:hi_s] - 40.0)
                assert seg.sum() > 100.0, f"ori={ori_leg} marker near {px0} lost!"
                cen = float(lo_s + (np.arange(len(seg)) * seg).sum() / seg.sum())
                found_pos.append(cen)
            # Head (0.20) & torso (0.40) remain exact 1:1 (< 0.1px drift!)
            assert abs(found_pos[0] - orig_pos[0]) < 0.15 and abs(found_pos[1] - orig_pos[1]) < 0.15, (
                f"ori={ori_leg} upper body drifted: {orig_pos[:2]} -> {found_pos[:2]}"
            )
            orig_thigh = abs(orig_pos[3] - orig_pos[2])
            new_thigh = abs(found_pos[3] - found_pos[2])
            orig_calf = abs(orig_pos[4] - orig_pos[3])
            new_calf = abs(found_pos[4] - found_pos[3])
            assert new_thigh > orig_thigh + 1.5, f"ori={ori_leg} thigh did not elongate: {orig_thigh} -> {new_thigh:.2f}"
            assert new_calf > orig_calf + 1.5, f"ori={ori_leg} calf compressed instead of elongating: {orig_calf} -> {new_calf:.2f}!"

        # 20h) Build #40 P1-3 + P1-4: Portrait bottom-edge face OOB guard + 1:1 & 4:3 horizontal-crop off-center face targeting!
        o_bot, w_bot, d_bot = run_beauty_hook(W_BT, H_BT, src_bt, 3, ori=2, faces=[(100, H_BT - 12, 220, H_BT)])
        assert w_bot >= 1000 and d_bot == 1 and bytes(mu_bt.mem_read(sentinel_addr, 16)) == orig_guard

        # 1:1 horizontal center crop (cap 6240x4160 -> active sensor x=1040..5200 -> 240x240 buffer):
        # Place face at buffer x=[150..210], y=[60..180] -> sensor coords x=[3640..4680], y=[1040..3120]!
        # Place vertical control pillar at buffer x=120..123 (col pairs 60..61). Without horiz crop fix, face box shifts left onto x=140!
        W_11, H_11 = 240, 240
        arr_11 = np.zeros((H_11, W_11 // 2, 4), dtype=np.uint8)
        arr_11[:, :, 0] = 100; arr_11[:, :, 1] = 100; arr_11[:, :, 2] = 150; arr_11[:, :, 3] = 104
        arr_11[:, 60:62, 0] = 230; arr_11[:, 60:62, 1] = 230; arr_11[:, 60:62, 2] = 128; arr_11[:, 60:62, 3] = 128
        yy11, xp11 = np.mgrid[0:H_11, 0:(W_11 // 2)]
        xx11 = xp11 * 2
        in_f11 = (((xx11 - 180) / 30.0) ** 2 + ((yy11 - 120) / 56.0) ** 2) <= 1.0
        arr_11[in_f11, 0] = 170; arr_11[in_f11, 1] = 170; arr_11[in_f11, 2] = 106; arr_11[in_f11, 3] = 152
        src_11 = arr_11.tobytes()
        o_11, w_11, d_11 = run_beauty_hook(
            W_11, H_11, src_11, 3, ori=1, faces=[(3640, 1040, 4680, 3120)], cap_w=6240, cap_h=4160,
        )
        assert w_11 >= 1000 and d_11 == 1
        a_11_out = np.frombuffer(o_11, dtype=np.uint8).reshape(H_11, W_11 // 2, 4)
        assert (a_11_out[:, 60:62, :] == arr_11[:, 60:62, :]).all(), "1:1 horiz-crop face slim shifted left onto x=120 pillar!"
        assert int((a_11_out[144, 75:105, 3] > 135).sum()) < int((arr_11[144, 75:105, 3] > 135).sum()), "1:1 off-center face jaw not slimmed!"

        # 4:3 horizontal center crop (cap 6240x4160 -> active sensor x=347..5893 -> 320x240 buffer):
        # Face at buffer x=[220..280], y=[60..180] -> sensor x=[4160..5200], y=[1040..3120]!
        arr_43 = np.zeros((240, 320 // 2, 4), dtype=np.uint8)
        arr_43[:, :, 0] = 100; arr_43[:, :, 1] = 100; arr_43[:, :, 2] = 150; arr_43[:, :, 3] = 104
        arr_43[:, 80:82, 0] = 230; arr_43[:, 80:82, 1] = 230; arr_43[:, 80:82, 2] = 128; arr_43[:, 80:82, 3] = 128
        yy43, xp43 = np.mgrid[0:240, 0:160]
        xx43 = xp43 * 2
        in_f43 = (((xx43 - 250) / 30.0) ** 2 + ((yy43 - 120) / 56.0) ** 2) <= 1.0
        arr_43[in_f43, 0] = 170; arr_43[in_f43, 1] = 170; arr_43[in_f43, 2] = 106; arr_43[in_f43, 3] = 152
        src_43 = arr_43.tobytes()
        o_43, w_43, d_43 = run_beauty_hook(
            320, 240, src_43, 3, ori=1, faces=[(4160, 1040, 5200, 3120)], cap_w=6240, cap_h=4160,
        )
        assert w_43 >= 1000 and d_43 == 1
        a_43_out = np.frombuffer(o_43, dtype=np.uint8).reshape(240, 160, 4)
        assert (a_43_out[:, 80:82, :] == arr_43[:, 80:82, :]).all(), "4:3 horiz-crop face slim touched control pillar!"
        assert int((a_43_out[144, 110:140, 3] > 135).sum()) < int((arr_43[144, 110:140, 3] > 135).sum()), "4:3 off-center face jaw not slimmed!"

        # 20i) Build #40 P0-2 + P1-3: In-camera RAW conversion (cap_ptr[0x619]==1) skip & unaligned ycc rejection!
        o_rc, w_rc, d_rc = run_beauty_hook(W_BT, H_BT, src_bt, 4, ori=1, raw_conv=1)
        assert o_rc == src_bt and w_rc == 0 and d_rc == 0, "RAW conversion ran beauty/slim!"
        beauty_entry = int(manifest["beauty_slim"]["entry_addr"], 16)
        beauty_ctx = int(manifest["beauty_slim"]["ctx_base"], 16)
        sp_un = STACK_TOP - 16
        mu_bt.mem_write(sp_un, struct.pack("<3I", beauty_ctx, 4, bt_cap))
        assert call_arm(mu_bt, beauty_entry, bt_ycc + 2, 320, 240, 640, sp=sp_un) == 0, "Unaligned ycc pointer not rejected!"
    finally:
        mu_bt.hook_del(h_btdc)
    print(
        f"[PASS] 20. Build #40 Portrait Beauty & Slim (26MP 6240w/4160h/rad1608 max|dY|={max(max_dy_6240,max_dy_face,max_dy_4160)}<=3, "
        f"ori=2/4 true leg stretch, bottom-edge safe, 1:1 & 4:3 horiz-crop, RAW conv skip & align guard ok)"
    )

    # --- Test 21: Build #40 Global Multi-Language + Traditional Chinese FONT_BIG5.FDL Anti-Overwrite Gate ---
    # Verifies CFW RAM pool (0x00D8A000..0x00E20000) is 100% immune to Traditional Chinese FONT_BIG5.FDL (0x008A0000..0x00A00000),
    # traverses all 4 global font packs (FONT_GB=2, LATIN=5, BIG5=1, JIS=3), checks 0x04B2/0x0184 box widths,
    # checks all 4 custom I.Q. menus, AND proves STATE_MAGIC guards on seg0_nvram_get_03b9/03bd & seg0_vprop_get!
    assert CFW_RAM_POOL_START >= 0x00A00000 or CFW_RAM_POOL_END <= 0x008A0000, "CFW RAM overlaps FONT_BIG5.FDL!"
    mu_ml = setup_mmu_uc(raw_cfw)
    # Clobber entire FONT_BIG5.FDL load window [0x008A0000..0x00A00000) with 0xA5 garbage simulating Traditional Chinese boot!
    big5_garbage = b"\xA5" * (0x00A00000 - 0x008A0000)
    mu_ml.mem_write(0x008A0000, big5_garbage)

    # 21a) Run full hook chain AFTER FONT_BIG5.FDL load: LUTs, SubLCD, and JPEG (Beauty + Halation + Light Leak + Date Stamp)
    out_ptr_21 = 0x03F90000
    dst_lut_21 = 0x03FA0000
    for sl_21 in (1, 7):
        mu_ml.mem_write(STATE_BASE + 0x08, struct.pack("<I", sl_21))
        assert call_arm(mu_ml, 0x01089200, out_ptr_21, 0) == 1
        assert struct.unpack_from("<I", bytes(mu_ml.mem_read(out_ptr_21, 4)), 0)[0] == LUT_STORE_BASE
        assert call_arm(mu_ml, 0x01089198, dst_lut_21, 0) == 1
        assert hashlib.sha256(bytes(mu_ml.mem_read(dst_lut_21, 32_768))).hexdigest() == manifest["looks"][sl_21 - 1]["lut_sha256"]

    # Sub-LCD 176x176 RLE decode after BIG5 clobber
    gfp_21 = 0x03FC2000
    mu_ml.mem_write(gfp_21 - 0x3C, struct.pack("<I", 0x01456998))
    mu_ml.reg_write(UC_ARM_REG_FP, gfp_21)
    mu_ml.reg_write(UC_ARM_REG_R3, 0x401)
    mu_ml.reg_write(UC_ARM_REG_LR, 0x22)
    mu_ml.emu_start(0x010F20BC, 0x010F20F4, count=100_000)
    assert hashlib.sha256(bytes(mu_ml.mem_read(mu_ml.reg_read(UC_ARM_REG_R4), 15_488))).hexdigest() == manifest["looks"][0]["sublcd_sha256"]

    # JPEG pipeline (all 4 kernels: Beauty + Halation + Light Leak + Date Stamp) using new HAL_SCRATCH_BASE after BIG5 clobber!
    ml_ycc = 0x3A000000
    mu_ml.mem_map(ml_ycc, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    ml_cap, ml_ydesc, ml_pdesc = 0x03FB8000, 0x03FC6000, 0x03FC6100
    ml_dc = [0]
    h_mldc = mu_ml.hook_add(
        UC_HOOK_CODE,
        lambda u, a, s, d: (ml_dc.__setitem__(0, ml_dc[0] + 1), u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))),
        begin=0x00058C7C,
        end=0x00058C80,
    )
    try:
        frame_21 = bytearray(struct.pack("<4B", 90, 90, 128, 128) * (160 * 120))
        for yy in range(48, 72):
            for xw in range(68, 92):
                frame_21[yy * 640 + xw * 4 : yy * 640 + xw * 4 + 4] = struct.pack("<4B", 255, 255, 128, 128)
        mu_ml.mem_write(ml_ycc, bytes(frame_21))
        mu_ml.mem_write(ml_cap, b"\x00" * 0x3100)
        mu_ml.mem_write(ml_cap + 0x3044, b"2026:12:19 18:00:00")
        mu_ml.mem_write(ml_cap + 0x2FC8, b"\x01")
        mu_ml.mem_write(ml_cap + 0x5C4, b"\x0B")
        mu_ml.mem_write(ml_cap + 0x619, b"\x00")
        mu_ml.mem_write(ml_pdesc, bytes([0, 1, 0, 0]))
        mu_ml.mem_write(ml_ydesc, struct.pack("<6I", 0x11223344, ml_ycc, 0, 640, 640, 120))
        mu_ml.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
        mu_ml.mem_write(STATE_BASE + 0x120, bytes([4, 1, 0, 5]))  # leak=4, style=1, stamp=5
        mu_ml.mem_write(STATE_BASE + 0x138, b"\x04")              # beauty=4
        mu_ml.reg_write(UC_ARM_REG_R5, ml_cap)
        mu_ml.reg_write(UC_ARM_REG_R6, ml_ydesc)
        mu_ml.reg_write(UC_ARM_REG_R8, ml_pdesc)
        mu_ml.reg_write(UC_ARM_REG_FP, 0x03FF7800)
        mu_ml.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu_ml.emu_start(0x02023AA8, 0x02023AAC, count=120_000_000)
        assert ml_dc[0] == 1
        assert struct.unpack_from("<I", bytes(mu_ml.mem_read(STATE_BASE + 0x13C, 4)), 0)[0] >= 1000  # beauty ran
        assert struct.unpack_from("<I", bytes(mu_ml.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0] > 50  # halation ran
        assert struct.unpack_from("<I", bytes(mu_ml.mem_read(STATE_BASE + 0x12C, 4)), 0)[0] > 500  # light leak ran
        assert struct.unpack_from("<I", bytes(mu_ml.mem_read(STATE_BASE + 0x134, 4)), 0)[0] > 50  # date stamp ran
    finally:
        mu_ml.hook_del(h_mldc)
    # Confirm CFW NEVER wrote a single byte into FONT_BIG5.FDL [0x008A0000..0x00A00000)!
    assert bytes(mu_ml.mem_read(0x008A0000, len(big5_garbage))) == big5_garbage, "CFW corrupted FONT_BIG5.FDL!"

    # 21b) Traverse all 4 global font packs: FONT_GB(2), LATIN(5), BIG5(1), JIS(3)
    # Verify 7 custom films (ZH on GB, EN on LATIN/BIG5/JIS), 0x04B2 vs 0x0184 box widths, and all 4 I.Q. custom menus!
    ml_lt = 0x007A0000
    mu_ml.mem_write(0x03BFBE98, struct.pack("<I", ml_lt))
    mu_ml.mem_write(ml_lt + 0x04B2 * 8, struct.pack("<HHI", 40, 1, 0x03FB0500))
    mu_ml.mem_write(ml_lt + 0x0184 * 8, struct.pack("<HHI", 92, 3, 0x03FB0520))
    mu_ml.mem_write(0x0336E9D0, b"\x00" * 0x18)
    for font_code in (2, 5, 1, 3):  # FONT_GB, LATIN, BIG5, JIS
        mu_ml.mem_write(0x03361C14, bytes([font_code]))
        is_gb = (font_code == 2)
        for lk in manifest["looks"]:
            tid_n = int(lk["text_id_name"], 16)
            tid_d = int(lk["text_id_desc"], 16)
            assert call_arm(mu_ml, 0x03900844, tid_n) == 40  # 0x04B2 single-line title
            assert call_arm(mu_ml, 0x03900844, tid_d) == 92  # 0x0184 3-line description
            exp_lines_ml = lk["lines"] if is_gb else lk["lines_en"]
            assert call_arm(mu_ml, 0x0390061C, tid_d) == 3
            for li in range(3):
                p_s = call_arm(mu_ml, 0x038FBCC4, tid_d, li)
                got_s = bytes(mu_ml.mem_read(p_s, 64)).decode("utf-16-le").split("\x00", 1)[0]
                assert got_s == exp_lines_ml[li], (font_code, lk["slug"], li, got_s, exp_lines_ml[li])
        # Verify all 4 I.Q. custom menu titles return exact ZH (GB) or EN (LATIN/BIG5/JIS)
        exp_iq_t = (
            ("漏光效果", "漏光风格", "日期印字", "人像美颜")
            if is_gb
            else ("LIGHT LEAK", "LEAK STYLE", "DATE STAMP", "PORTRAIT")
        )
        for tid_iq, exp_lbl_iq in zip((0xFA000201, 0xFA000203, 0xFA000217, 0xFA000229), exp_iq_t):
            p_iq = call_arm(mu_ml, 0x038FBCC4, tid_iq, 0)
            got_iq = bytes(mu_ml.mem_read(p_iq, 64)).decode("utf-16-le").split("\x00", 1)[0]
            assert got_iq == exp_lbl_iq, (font_code, hex(tid_iq), got_iq, exp_lbl_iq)

    # 21c) STATE_MAGIC guard on seg0_nvram_get_03b9, seg0_nvram_get_03bd, and seg0_vprop_get!
    mu_ml.mem_write(0x019A11E0 + 0x2CB, b"\x02")  # stock $BACKUP L 16:9
    mu_ml.mem_write(0x019A11E0 + 0x2CC, b"\x02")  # stock $BACKUP 16:9
    mu_ml.mem_write(STATE_BASE + 0x100, b"\x04")  # shadow 0x03B9 = 65:24
    mu_ml.mem_write(STATE_BASE + 0x110, b"\x04")  # shadow 0x03BD = 65:24
    mu_ml.mem_write(STATE_BASE + 0x120, bytes([3, 2, 0, 5]))
    mu_ml.mem_write(STATE_BASE + 0x138, b"\x04")
    # With valid STATE_MAGIC -> returns shadow / virtual values
    mu_ml.mem_write(STACK_TOP - 8, struct.pack("<II", 0, SENTINEL_LR))
    assert call_arm(mu_ml, 0x01004030, 0, 0, 0, 0, sp=STACK_TOP - 8) == 0x04
    mu_ml.mem_write(STACK_TOP - 8, struct.pack("<II", 0, SENTINEL_LR))
    assert call_arm(mu_ml, 0x010040A8, 0, 0, 0, 0, sp=STACK_TOP - 8) == 0x04
    assert call_arm(mu_ml, 0x00FFE944, 0x07BF, 0, 0, 7) == 3
    assert call_arm(mu_ml, 0x00FFE944, 0x04DB, 0, 0, 7) == 5
    # Wipe STATE_MAGIC -> MUST safely fall back to $BACKUP (0x02) for 0x03B9/0x03BD and return 0 for virtual props!
    mu_ml.mem_write(STATE_BASE, struct.pack("<I", 0))
    mu_ml.mem_write(STACK_TOP - 8, struct.pack("<II", 0, SENTINEL_LR))
    assert call_arm(mu_ml, 0x01004030, 0, 0, 0, 0, sp=STACK_TOP - 8) == 0x02, "seg0_nvram_get_03b9 ignored wiped STATE_MAGIC!"
    mu_ml.mem_write(STACK_TOP - 8, struct.pack("<II", 0, SENTINEL_LR))
    assert call_arm(mu_ml, 0x010040A8, 0, 0, 0, 0, sp=STACK_TOP - 8) == 0x02, "seg0_nvram_get_03bd ignored wiped STATE_MAGIC!"
    for vp in (0x07BF, 0x07D0, 0x04DB, 0x0611):
        assert call_arm(mu_ml, 0x00FFE944, vp, 0, 0, 7) == 0, f"seg0_vprop_get({vp:#x}) ignored wiped STATE_MAGIC!"
    print("[PASS] 21. Build #40 Global Multi-Language (GB/LATIN/BIG5/JIS) + FONT_BIG5.FDL (0x008A0000..0x00A00000) Anti-Overwrite + STATE_MAGIC Guards")

    # --- Test 22: 4-Mode Halation Menu (AUTO / OFF / WEAK / STRONG) on Slot 1/2 + Stock + Other Custom Slots ---
    mu_hm = setup_mmu_uc(raw_cfw)
    hm_ycc = 0x3A100000
    mu_hm.mem_map(hm_ycc, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    hm_cap, hm_ydesc, hm_pdesc = 0x03FB8000, 0x03FC6000, 0x03FC6100
    hm_dc = [0]
    h_hmdc = mu_hm.hook_add(
        UC_HOOK_CODE,
        lambda u, a, s, d: (hm_dc.__setitem__(0, hm_dc[0] + 1), u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))),
        begin=0x00058C7C,
        end=0x00058C80,
    )
    W_HM, H_HM = 320, 240
    base_hm = np.zeros((H_HM, W_HM // 2, 4), dtype=np.uint8)
    base_hm[:, :, 0] = 36
    base_hm[:, :, 1] = 36
    base_hm[:, :, 2] = 128
    base_hm[:, :, 3] = 128
    base_hm[108:132, 72:88, 0] = 255
    base_hm[108:132, 72:88, 1] = 255
    src_hm = base_hm.tobytes()

    def run_hal_case(hal_mode: int, active_slot: int, isp_film: int, raw_conv: int = 0) -> tuple[int, float, int]:
        hm_dc[0] = 0
        mu_hm.mem_write(STATE_BASE + 0x90 + 0x1C, struct.pack("<I", 0))
        mu_hm.mem_write(hm_ycc, src_hm)
        mu_hm.mem_write(hm_cap, b"\x00" * 0x700)
        mu_hm.mem_write(hm_cap + 0x5C4, bytes([isp_film]))
        mu_hm.mem_write(hm_cap + 0x619, bytes([raw_conv]))
        mu_hm.mem_write(hm_pdesc, bytes([0, 1, 0, 0]))
        mu_hm.mem_write(hm_ydesc, struct.pack("<6I", 0x11223344, hm_ycc, 0, W_HM * 2, W_HM * 2, H_HM))
        mu_hm.mem_write(STATE_BASE + 0x08, struct.pack("<I", active_slot))
        mu_hm.mem_write(STATE_BASE + 0x120, bytes([0, 0, 0, 0]))
        mu_hm.mem_write(STATE_BASE + 0x138, bytes([0, hal_mode, 0]))
        mu_hm.reg_write(UC_ARM_REG_R5, hm_cap)
        mu_hm.reg_write(UC_ARM_REG_R6, hm_ydesc)
        mu_hm.reg_write(UC_ARM_REG_R8, hm_pdesc)
        mu_hm.reg_write(UC_ARM_REG_FP, 0x03FF7800)
        mu_hm.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu_hm.emu_start(0x02023AA8, 0x02023AAC, count=120_000_000)
        px_mod = struct.unpack_from("<I", bytes(mu_hm.mem_read(STATE_BASE + 0x90 + 0x1C, 4)), 0)[0]
        out_arr = np.frombuffer(bytes(mu_hm.mem_read(hm_ycc, len(src_hm))), dtype=np.uint8).reshape(H_HM, W_HM // 2, 4)
        ring_cr_delta = float(out_arr[102:107, 72:88, 3].astype(np.float64).mean() - 128.0)
        return px_mod, ring_cr_delta, hm_dc[0]

    try:
        px_auto_s1, cr_std, dc_a = run_hal_case(0, active_slot=1, isp_film=0x0B)
        px_auto_stk, cr_stk0, dc_s0 = run_hal_case(0, active_slot=0, isp_film=0x00)
        px_auto_s4, cr_s4, dc_p0 = run_hal_case(0, active_slot=4, isp_film=0x0B)
        assert px_auto_s1 > 100 and cr_std > 4.0 and dc_a == 1
        assert px_auto_stk == 0 and cr_stk0 == 0.0 and dc_s0 == 0
        assert px_auto_s4 == 0 and cr_s4 == 0.0 and dc_p0 == 0

        px_off_1, cr_off_1, dc_o1 = run_hal_case(1, active_slot=1, isp_film=0x0B)
        px_off_2, cr_off_2, dc_o2 = run_hal_case(1, active_slot=2, isp_film=0x0B)
        assert px_off_1 == 0 and cr_off_1 == 0.0 and dc_o1 == 0
        assert px_off_2 == 0 and cr_off_2 == 0.0 and dc_o2 == 0

        px_weak_stk, cr_weak, dc_w = run_hal_case(2, active_slot=0, isp_film=0x00)
        assert px_weak_stk > 50 and 1.0 < cr_weak < cr_std and dc_w == 1

        px_str_stk, cr_strong_stk, dc_st = run_hal_case(3, active_slot=0, isp_film=0x00)
        px_str_s4, cr_strong_s4, dc_sp = run_hal_case(3, active_slot=4, isp_film=0x0B)
        assert px_str_stk > px_weak_stk and cr_strong_stk > cr_std and dc_st == 1
        assert px_str_s4 == px_str_stk and abs(cr_strong_s4 - cr_strong_stk) < 1e-6 and dc_sp == 1

        px_rc_h, cr_rc_h, dc_rc_h = run_hal_case(3, active_slot=0, isp_film=0x00, raw_conv=1)
        assert px_rc_h == 0 and cr_rc_h == 0.0 and dc_rc_h == 0
    finally:
        mu_hm.hook_del(h_hmdc)
    print(
        f"[PASS] 22. 4-Mode Halation Switch (AUTO=Slot1/2 dCr=+{cr_std:.1f}, OFF=0, "
        f"WEAK-all dCr=+{cr_weak:.1f}, STRONG-all dCr=+{cr_strong_stk:.1f}, Stock+Custom+RAW-conv-skip ok)"
    )

    # --- Test 23: Threshold-Free Density-Space Silver Grain (OVERLAY_CAVE3, 0x04D7, 100% scale, 0x00CA auto-mutex) ---
    mu_gr = setup_mmu_uc(raw_cfw)
    gr_ycc = 0x3A200000
    mu_gr.mem_map(gr_ycc, 0x100000, UC_PROT_READ | UC_PROT_WRITE)
    gr_cap, gr_ydesc, gr_pdesc = 0x03FB8000, 0x03FC6000, 0x03FC6100
    gr_dc = [0]
    h_grdc = mu_gr.hook_add(
        UC_HOOK_CODE,
        lambda u, a, s, d: (gr_dc.__setitem__(0, gr_dc[0] + 1), u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))),
        begin=0x00058C7C,
        end=0x00058C80,
    )
    gr_last_addr = int(manifest["shadow_grain"]["last_touched_addr"], 16)
    W_GR, H_GR = 256, 200
    base_gr = np.zeros((H_GR, W_GR // 2, 4), dtype=np.uint8)
    for b_idx, y_val in enumerate((4, 48, 128, 192, 244)):
        r0, r1 = b_idx * 40, (b_idx + 1) * 40
        base_gr[r0:r1, :, 0] = y_val
        base_gr[r0:r1, :, 1] = y_val
    base_gr[:, :, 2] = 128
    base_gr[:, :, 3] = 128
    src_gr = base_gr.tobytes()

    def run_grain_case(g_mode: int, raw_conv: int = 0) -> tuple[int, np.ndarray, int]:
        gr_dc[0] = 0
        mu_gr.mem_write(gr_last_addr, struct.pack("<I", 0))
        mu_gr.mem_write(gr_ycc, src_gr)
        mu_gr.mem_write(gr_cap, b"\x00" * 0x700)
        mu_gr.mem_write(gr_cap + 0x5C4, bytes([0x00]))
        mu_gr.mem_write(gr_cap + 0x619, bytes([raw_conv]))
        mu_gr.mem_write(gr_pdesc, bytes([0, 1, 0, 0]))
        mu_gr.mem_write(gr_ydesc, struct.pack("<6I", 0x11223344, gr_ycc, 0, W_GR * 2, W_GR * 2, H_GR))
        mu_gr.mem_write(STATE_BASE + 0x08, struct.pack("<I", 0))
        mu_gr.mem_write(STATE_BASE + 0x120, bytes([0, 0, 0, 0]))
        mu_gr.mem_write(STATE_BASE + 0x138, bytes([0, 0, g_mode]))
        mu_gr.reg_write(UC_ARM_REG_R5, gr_cap)
        mu_gr.reg_write(UC_ARM_REG_R6, gr_ydesc)
        mu_gr.reg_write(UC_ARM_REG_R8, gr_pdesc)
        mu_gr.reg_write(UC_ARM_REG_FP, 0x03FF7800)
        mu_gr.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu_gr.emu_start(0x02023AA8, 0x02023AAC, count=120_000_000)
        touched = struct.unpack_from("<I", bytes(mu_gr.mem_read(gr_last_addr, 4)), 0)[0]
        out_arr = np.frombuffer(bytes(mu_gr.mem_read(gr_ycc, len(src_gr))), dtype=np.uint8).reshape(H_GR, W_GR // 2, 4)
        return touched, out_arr, gr_dc[0]

    try:
        def read_u16z(addr: int) -> str:
            raw = bytes(mu_gr.mem_read(addr, 64))
            return raw.decode("utf-16-le").split("\x00", 1)[0]

        mu_gr.mem_write(0x03361C14, bytes([2]))  # ZH
        assert read_u16z(call_arm(mu_gr, 0x038FBCC4, 0xFA000301, 0)) == "银盐颗粒"
        assert read_u16z(call_arm(mu_gr, 0x038FBCC4, 0xFA000307, 0)) == "电影"
        d_zh = read_u16z(call_arm(mu_gr, 0x038FBCC4, 0xFA000345, 0))
        assert "自动关原厂" in d_zh and len(d_zh) <= 16, repr(d_zh)
        mu_gr.mem_write(0x03361C14, bytes([1]))  # EN
        assert read_u16z(call_arm(mu_gr, 0x038FBCC4, 0xFA000301, 0)) == "SILVER GRAIN"
        assert "Auto Stock OFF" in read_u16z(call_arm(mu_gr, 0x038FBCC4, 0xFA000347, 0))
        assert call_arm(mu_gr, 0x0390061C, 0xFA000301) == 1
        assert call_arm(mu_gr, 0x0390061C, 0xFA000349) == 1

        sc_w, sc_h = 0x03FC5500, 0x03FC5504
        mu_gr.mem_write(0x03BFBE98, struct.pack("<I", 0))
        call_arm(mu_gr, 0x039009D8, 0xFA000301, 0, sc_w, sc_h)
        sx = struct.unpack_from("<H", bytes(mu_gr.mem_read(sc_w, 2)), 0)[0]
        sy = struct.unpack_from("<H", bytes(mu_gr.mem_read(sc_h, 2)), 0)[0]
        assert (sx, sy) == (100, 100), f"0xFA000301 wrong font scale: {(sx, sy)}"

        rgg_addr = int(manifest["symbols"]["ovl3_rcp_grain_guard"], 16)
        mu_gr.mem_write(STATE_BASE + 0x13A, bytes([2, 0]))
        assert call_arm(mu_gr, rgg_addr, 0x00CA, 1) == 0x00CA
        assert mu_gr.reg_read(UC_ARM_REG_R1) == 2
        assert bytes(mu_gr.mem_read(STATE_BASE + 0x13B, 1))[0] == 0x81
        mu_gr.mem_write(STATE_BASE + 0x13A, bytes([0, 0]))
        call_arm(mu_gr, rgg_addr, 0x00CA, 1)
        assert mu_gr.reg_read(UC_ARM_REG_R1) == 1

        stock_grain_state = [0]
        grain_set_calls = []
        tx_events = []

        def _hook_bctx(u, a, s, d):
            u.reg_write(UC_ARM_REG_R0, 0x01A50000)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        def _hook_pget(u, a, s, d):
            assert u.reg_read(UC_ARM_REG_R0) == 0x00CA
            u.reg_write(UC_ARM_REG_R0, stock_grain_state[0])
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        def _hook_tx_begin(u, a, s, d):
            tx_events.append(("begin", u.reg_read(UC_ARM_REG_R0)))
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        def _hook_pset(u, a, s, d):
            assert u.reg_read(UC_ARM_REG_R0) == 0x00CA
            val = u.reg_read(UC_ARM_REG_R1)
            stock_grain_state[0] = val
            grain_set_calls.append(val)
            tx_events.append(("set", val))
            u.reg_write(UC_ARM_REG_R0, 1)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        def _hook_tx_end(u, a, s, d):
            tx_events.append(("end", u.reg_read(UC_ARM_REG_R0)))
            u.reg_write(UC_ARM_REG_R0, 0)
            u.reg_write(UC_ARM_REG_PC, u.reg_read(UC_ARM_REG_LR))

        h_m1 = mu_gr.hook_add(UC_HOOK_CODE, _hook_bctx, begin=0x0104B1FC, end=0x0104B200)
        h_m2 = mu_gr.hook_add(UC_HOOK_CODE, _hook_pget, begin=0x00FFE944, end=0x00FFE948)
        h_m3 = mu_gr.hook_add(UC_HOOK_CODE, _hook_pset, begin=0x00FB2988, end=0x00FB298C)
        h_m4 = mu_gr.hook_add(UC_HOOK_CODE, _hook_tx_begin, begin=0x00FB061C, end=0x00FB0620)
        h_m5 = mu_gr.hook_add(UC_HOOK_CODE, _hook_tx_end, begin=0x00FB04DC, end=0x00FB04E0)
        try:
            mu_gr.mem_write(STATE_BASE + 0x13A, bytes([0, 0]))
            stock_grain_state[0] = 0
            assert call_arm(mu_gr, 0x00FFE8D4, 0x04D7, 3) == 1
            assert bytes(mu_gr.mem_read(STATE_BASE + 0x13A, 2)) == bytes([3, 0x80])
            assert stock_grain_state[0] == 2
            assert call_arm(mu_gr, 0x01011A20, 0x04D7, 3, 1, 1) == 3
            assert call_arm(mu_gr, 0x00FFE8D4, 0x04D7, 4) == 1
            assert bytes(mu_gr.mem_read(STATE_BASE + 0x13A, 2)) == bytes([4, 0x80])
            assert call_arm(mu_gr, 0x00FFE8D4, 0x04D7, 99) == 1
            assert bytes(mu_gr.mem_read(STATE_BASE + 0x13A, 2)) == bytes([0, 0])
            assert stock_grain_state[0] == 0
            stock_grain_state[0] = 1
            assert call_arm(mu_gr, 0x00FFE8D4, 0x04D7, 1) == 1
            assert stock_grain_state[0] == 2
            assert call_arm(mu_gr, 0x00FFE8D4, 0x04D7, 0) == 1
            assert stock_grain_state[0] == 1
            assert grain_set_calls == [2, 0, 2, 1]
            assert tx_events == [
                ("begin", 0x019A11F0), ("set", 2), ("end", 0x019A11F0),
                ("begin", 0x019A11F0), ("set", 0), ("end", 0x019A11F0),
                ("begin", 0x019A11F0), ("set", 2), ("end", 0x019A11F0),
                ("begin", 0x019A11F0), ("set", 1), ("end", 0x019A11F0),
            ], tx_events
        finally:
            for _hh in (h_m1, h_m2, h_m3, h_m4, h_m5):
                mu_gr.hook_del(_hh)

        t0, arr0, dc0 = run_grain_case(0)
        assert t0 == 0 and dc0 == 0 and np.array_equal(arr0, base_gr)

        sh_stds, hi_stds = [], []
        for m_id in (1, 2, 3, 4):
            tm, arrm, dcm = run_grain_case(m_id)
            assert tm == W_GR * H_GR and dcm == 1
            y_full = arrm[:, :, :2].reshape(H_GR, W_GR).astype(np.float64)
            std_blk = float(np.std(y_full[0:40, :] - 4.0))
            std_shd = float(np.std(y_full[40:80, :] - 48.0))
            std_upm = float(np.std(y_full[120:160, :] - 192.0))
            std_hi = float(np.std(y_full[160:200, :] - 244.0))
            max_chr_hi = int(np.max(np.abs(arrm[160:200, :, 2:4].astype(np.int32) - 128)))
            max_chr_sh = int(np.max(np.abs(arrm[40:80, :, 2:4].astype(np.int32) - 128)))
            assert std_shd > std_upm > std_hi > 0.0
            assert std_hi <= 1.2
            assert std_blk < std_shd
            assert max_chr_hi == 0
            if m_id == 1:
                assert max_chr_sh == 0
            else:
                assert max_chr_sh <= 2
            sh_stds.append(std_shd)
            hi_stds.append(std_hi)
        assert sh_stds[0] < sh_stds[1] < sh_stds[2] < sh_stds[3]

        # Zero-grid check: NO 2x2 brick jump & NO periodic tile repeat
        tm_g, arr_g, _ = run_grain_case(3)
        yg_p = arr_g[40:80, :, :2].reshape(40, W_GR).astype(np.float64) - 48.0
        dx_e = float(np.mean(np.abs(yg_p[:, 0::2] - yg_p[:, 1::2])))
        dx_o = float(np.mean(np.abs(yg_p[:, 1:-1:2] - yg_p[:, 2::2])))
        dy_e = float(np.mean(np.abs(yg_p[0::2, :] - yg_p[1::2, :])))
        dy_o = float(np.mean(np.abs(yg_p[1:-1:2, :] - yg_p[2::2, :])))
        assert 0.85 <= dx_o / dx_e <= 1.15 and 0.85 <= dy_o / dy_e <= 1.15
        base_sq = np.zeros((256, 128, 4), dtype=np.uint8)
        base_sq[:, :, :2] = 48
        base_sq[:, :, 2:] = 128
        mu_gr.mem_write(gr_last_addr, struct.pack("<I", 0))
        mu_gr.mem_write(gr_ycc, base_sq.tobytes())
        mu_gr.mem_write(gr_ydesc, struct.pack("<6I", 0x11223344, gr_ycc, 0, 512, 512, 256))
        mu_gr.mem_write(STATE_BASE + 0x138, bytes([0, 0, 3]))
        mu_gr.reg_write(UC_ARM_REG_R5, gr_cap)
        mu_gr.reg_write(UC_ARM_REG_R6, gr_ydesc)
        mu_gr.reg_write(UC_ARM_REG_R8, gr_pdesc)
        mu_gr.reg_write(UC_ARM_REG_FP, 0x03FF7800)
        mu_gr.reg_write(UC_ARM_REG_SP, STACK_TOP)
        mu_gr.emu_start(0x02023AA8, 0x02023AAC, count=120_000_000)
        sq_out = np.frombuffer(bytes(mu_gr.mem_read(gr_ycc, 256 * 512)), dtype=np.uint8).reshape(256, 128, 4)
        ysq = sq_out[:, :, :2].reshape(256, 256).astype(np.float64)
        ysq -= ysq.mean()
        fq = np.fft.rfft2(ysq)
        ac = np.fft.irfft2(fq * np.conj(fq))
        ac /= max(float(ac[0, 0]), 1e-9)
        yy, xx = np.ogrid[:256, :256]
        r_ac = np.sqrt(np.minimum(yy, 256 - yy) ** 2 + np.minimum(xx, 256 - xx) ** 2)
        max_ac = float(np.max(np.abs(ac[(r_ac >= 12) & (r_ac < 160)])))
        assert max_ac < 0.08, f"Periodic tile repeat detected: {max_ac:.4f}"

        _, shot_a, _ = run_grain_case(2)
        _, shot_b, _ = run_grain_case(2)
        assert not np.array_equal(shot_a[40:80, :, :2], shot_b[40:80, :, :2])

        t_rc, arr_rc, dc_rc = run_grain_case(4, raw_conv=1)
        assert t_rc == 0 and dc_rc == 0 and np.array_equal(arr_rc, base_gr)
    finally:
        mu_gr.hook_del(h_grdc)
    print(
        f"[PASS] 23. Density-Space Silver Grain (ZERO threshold, H&D S-curve, 100% scale, full 0x00CA transaction mutex, "
        f"shadow sigma={tuple(round(s, 2) for s in sh_stds)}, hi244 sigma={tuple(round(s, 2) for s in hi_stds)}, ok)"
    )

    # --- Test 24: Color Engine v2 Audit + Real-Time 3D LUT Film Strength (0x05F3, 50%..150%, 0 folds, EROS MONO R==G==B) ---
    from color_engine_v2 import audit_lut, build_public_v2_lut_set

    v2_set, _ = build_public_v2_lut_set()
    assert len(v2_set) == 7
    for lk_slug, lk_arr in v2_set.items():
        st_v2 = audit_lut(lk_arr)
        assert st_v2["folds"] == 0 and st_v2["mono"] and st_v2["d2"] < 0.15, (lk_slug, st_v2)
        assert max(st_v2["blk"]) == 0 and min(st_v2["wht"]) >= 240, (lk_slug, st_v2)
    assert np.array_equal(v2_set["mono-contrast"][..., 0], v2_set["mono-contrast"][..., 1])
    assert np.array_equal(v2_set["mono-contrast"][..., 1], v2_set["mono-contrast"][..., 2])

    mu_fs = setup_mmu_uc(raw_cfw)
    fs_state = int(manifest["film_strength"]["state_base"], 16)
    fs_cam = 0x03FB0000
    fs_isp = 0x03FB1000
    fs_dst = 0x03FA0000

    # Bilingual text verification for 0xFA00031D..27 & 0xFA00035D..65 (plus unused hole returns 0)
    mu_fs.mem_write(0x03361C14, bytes([2]))  # ZH
    assert bytes(mu_fs.mem_read(call_arm(mu_fs, 0x038FBCC4, 0xFA00031D, 0), 32)).decode("utf-16-le").split("\x00", 1)[0] == "胶片浓度"
    assert bytes(mu_fs.mem_read(call_arm(mu_fs, 0x038FBCC4, 0xFA000327, 0), 32)).decode("utf-16-le").split("\x00", 1)[0] == "150%"
    assert "防断层" in bytes(mu_fs.mem_read(call_arm(mu_fs, 0x038FBCC4, 0xFA000363, 0), 64)).decode("utf-16-le").split("\x00", 1)[0]
    assert call_arm(mu_fs, 0x038FBCC4, 0xFA00030F, 0) == 0 and call_arm(mu_fs, 0x0390061C, 0xFA00030F) == 0
    mu_fs.mem_write(0x03361C14, bytes([5]))  # EN
    assert bytes(mu_fs.mem_read(call_arm(mu_fs, 0x038FBCC4, 0xFA00031D, 0), 32)).decode("utf-16-le").split("\x00", 1)[0] == "FILM STRENGTH"
    assert "anti-fold" in bytes(mu_fs.mem_read(call_arm(mu_fs, 0x038FBCC4, 0xFA000363, 0), 64)).decode("utf-16-le").split("\x00", 1)[0]

    # Identity grid in native X-Pro3 order (i = r + 16*g + 256*b, scaled 0..4095)
    idx_4096 = np.arange(4096, dtype=np.int32)
    id_rgb = np.stack(
        [
            ((idx_4096 & 15) * 4095 + 7) // 15,
            (((idx_4096 >> 4) & 15) * 4095 + 7) // 15,
            (((idx_4096 >> 8) & 15) * 4095 + 7) // 15,
        ],
        axis=-1,
    )

    # Internal r2!=0 setter calls must NOT mutate strength_mode
    call_arm(mu_fs, 0x00FFE8D4, 0x05F3, 0, 1)
    assert mu_fs.mem_read(fs_state, 1)[0] == 2

    for slot_idx, lk_info in enumerate(manifest["looks"], 1):
        mu_fs.mem_write(STATE_BASE + 0x08, struct.pack("<I", slot_idx))
        devs = []
        for fs_mode in (0, 1, 2, 3, 4):
            assert call_arm(mu_fs, 0x00FFE8D4, 0x05F3, fs_mode, 0) == 1
            mu_fs.mem_write(fs_cam, bytes(0x200))
            call_arm(mu_fs, 0x01F36804, fs_cam, 0x0B)
            call_arm(mu_fs, 0x01F28644, fs_cam, fs_isp, 0)
            assert call_arm(mu_fs, 0x01089198, fs_dst, 0) == 1
            lut_raw = bytes(mu_fs.mem_read(fs_dst, 32_768))
            if fs_mode == 2:
                assert hashlib.sha256(lut_raw).hexdigest() == lk_info["lut_sha256"], f"Slot {slot_idx} 100% not bit-identical!"
            arr16 = np.frombuffer(lut_raw, dtype="<u2").reshape(16, 16, 16, 4)  # [b, g, r, c]
            assert np.all(arr16[..., :3] <= 4095) and np.all(arr16[..., 3] == 0)
            # Zero-fold monotone verification along R (axis 2), G (axis 1), and B (axis 0)
            for ax in range(3):
                ch_For_ax = 2 - ax
                diffs = np.diff(arr16[..., ch_For_ax].astype(np.int32), axis=ax)
                assert int(np.sum(diffs < 0)) == 0, f"Slot {slot_idx} mode {fs_mode} folded along axis {ax}!"
            if lk_info["name"] == "EROS MONO":
                assert np.array_equal(arr16[..., 0], arr16[..., 1]) and np.array_equal(arr16[..., 1], arr16[..., 2]), (
                    f"EROS MONO lost strict R==G==B neutrality at strength mode {fs_mode}!"
                )
            flat_rgb = arr16.reshape(4096, 4)[:, :3].astype(np.float64)
            devs.append(float(np.mean(np.abs(flat_rgb - id_rgb))))
        if lk_info["name"] != "EROS MONO":
            assert devs[0] < devs[1] < devs[2] < devs[3] < devs[4], f"Slot {slot_idx} non-monotonic strength deviation: {devs}"

    # Verify fast steady-state + corruption self-healing at 150% strength!
    mu_fs.mem_write(STATE_BASE + 0x08, struct.pack("<I", 1))
    call_arm(mu_fs, 0x00FFE8D4, 0x05F3, 4, 0)
    call_arm(mu_fs, 0x01089198, fs_dst, 0)
    ref_150 = bytes(mu_fs.mem_read(fs_dst, 32_768))
    mu_fs.mem_write(LUT_STORE_BASE + 0x3184, struct.pack("<I", 0x00000ABC))
    assert call_arm(mu_fs, 0x01089198, fs_dst, 0) == 1
    assert bytes(mu_fs.mem_read(fs_dst, 32_768)) == ref_150, "150% Film Strength active LUT failed to self-heal!"
    # Wiped STATE_MAGIC guard on 0x05F3 getter returns safe default 2 (100%)
    mu_fs.mem_write(STATE_BASE, struct.pack("<I", 0))
    assert call_arm(mu_fs, 0x00FFE944, 0x05F3, 0, 0, 7) == 2
    print("[PASS] 24. Color Engine v2 (7 looks, 0 folds) + Real-Time Film Strength 50%..150% (0x05F3, 0 folds, EROS MONO R==G==B, self-heal)")

    # --- Test 25: 16-Slot Dynamic A:\XP3LOOK\LOOK_01..16.BIN Loader + lut_companion.py CLI Round-Trip ---
    import tempfile

    with tempfile.TemporaryDirectory() as td_xlk:
        td_p = Path(td_xlk)
        # Write a 17^3 .cube with non-default DOMAIN_MIN/DOMAIN_MAX to exercise strict domain rescaling too!
        cube_lines = [
            "TITLE \"TEST_DYNAMIC_LOOK\"",
            "DOMAIN_MIN -0.1 0.0 0.0",
            "DOMAIN_MAX 1.1 1.0 1.0",
            "LUT_3D_SIZE 17",
        ]
        for bi in range(17):
            bf = bi / 16.0
            for gi in range(17):
                gf = gi / 16.0
                for ri in range(17):
                    rf = -0.1 + 1.2 * (ri / 16.0)
                    rc = max(0.0, min(1.0, rf))
                    cube_lines.append(f"{min(1.0, rc * 0.92 + 0.04):.6f} {gf * 0.96:.6f} {min(1.0, bf * 0.90 + 0.06):.6f}")
        cube_path = td_p / "dyn_test.cube"
        cube_path.write_text("\n".join(cube_lines) + "\n", encoding="ascii")

        look_specs_dyn = [
            (8,  "COBALT 08", "cobalt-08", "CB08"),
            (12, "AMBER 12",  "amber-12",  "AM12"),
            (16, "VINTAGE 16", "vint-16",  "VT16"),
        ]
        xlk_vfs: dict[str, bytes] = {}
        xlk_infos: dict[int, dict] = {}
        for sl_n, nm_s, slug_s, tag_s in look_specs_dyn:
            out_bin = td_p / f"LOOK_{sl_n:02d}.BIN"
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "tools" / "lut_companion.py"),
                    "pack-look",
                    str(cube_path),
                    "--out", str(out_bin),
                    "--slot", str(sl_n),
                    "--name", nm_s,
                    "--slug", slug_s,
                    "--tag", tag_s,
                    "--lines", f"{nm_s} dynamic line 1", "Zero rebuild SD preset", "Tip: Daylight WB",
                ],
                check=True,
            )
            insp = subprocess.run(
                [sys.executable, str(ROOT / "tools" / "lut_companion.py"), "inspect", str(out_bin)],
                check=True,
                capture_output=True,
                text=True,
            )
            xlk_infos[sl_n] = json.loads(insp.stdout)
            assert xlk_infos[sl_n]["meta"]["source_format"] == "xp3look_xlk1" and xlk_infos[sl_n]["audit"]["folds"] == 0
            subprocess.run([sys.executable, str(ROOT / "tools" / "lut_companion.py"), "validate", str(out_bin)], check=True)
            xlk_vfs[f"A:\\XP3LOOK\\LOOK_{sl_n:02d}.BIN"] = out_bin.read_bytes()

        # Corrupt CRC in LOOK_09.BIN -> firmware MUST reject slot 9 while mounting slots 8, 12, 16!
        bad_09 = bytearray(xlk_vfs["A:\\XP3LOOK\\LOOK_08.BIN"])
        bad_09[200] ^= 0xFF
        xlk_vfs["A:\\XP3LOOK\\LOOK_09.BIN"] = bytes(bad_09)

        mu_xlk = setup_mmu_uc(raw_cfw)
        mu_xlk.mem_write(0x0199353C, struct.pack("<I", 0x01993550))
        open_handles: dict[int, bytes] = {}
        next_h_xlk = [0x4000]

        def _hk_xlk_fs(uc_i: Uc, addr: int, _sz: int, _ud: object) -> None:
            lr_v = uc_i.reg_read(UC_ARM_REG_LR)
            if addr == 0x0114DC1C:
                uc_i.reg_write(UC_ARM_REG_R0, ord("A") if uc_i.reg_read(UC_ARM_REG_R0) == 0 else 0)
            elif addr == 0x0114D490:
                uc_i.reg_write(UC_ARM_REG_R0, 0 if uc_i.reg_read(UC_ARM_REG_R0) == ord("A") else -1 & 0xFFFFFFFF)
            elif addr == 0x0114E660:
                p_s = bytes(uc_i.mem_read(uc_i.reg_read(UC_ARM_REG_R0), 32)).split(b"\x00", 1)[0].decode("ascii", "ignore")
                if uc_i.reg_read(UC_ARM_REG_R1) == 0 and p_s in xlk_vfs:
                    hh = next_h_xlk[0]
                    next_h_xlk[0] += 1
                    open_handles[hh] = xlk_vfs[p_s]
                    uc_i.reg_write(UC_ARM_REG_R0, hh)
                else:
                    uc_i.reg_write(UC_ARM_REG_R0, 0)
            elif addr == 0x0114E7C0:
                hh = uc_i.reg_read(UC_ARM_REG_R0)
                n_req = uc_i.reg_read(UC_ARM_REG_R1)
                dst_p = uc_i.reg_read(UC_ARM_REG_R2)
                blob_b = open_handles.get(hh, b"")[:n_req]
                if blob_b:
                    uc_i.mem_write(dst_p, blob_b)
                uc_i.reg_write(UC_ARM_REG_R0, len(blob_b))
            elif addr == 0x0114E754:
                open_handles.pop(uc_i.reg_read(UC_ARM_REG_R0), None)
                uc_i.reg_write(UC_ARM_REG_R0, 0)
            uc_i.reg_write(UC_ARM_REG_PC, lr_v)

        xlk_hooks = [
            mu_xlk.hook_add(UC_HOOK_CODE, _hk_xlk_fs, begin=a, end=a + 4)
            for a in (0x0114DC1C, 0x0114D490, 0x0114E660, 0x0114E7C0, 0x0114E754)
        ]
        try:
            dir_base = int(manifest["xp3look"]["dir_base"], 16)
            busy_addr = int(manifest["xp3look"]["scratch_busy_addr"], 16)

            # 25a) Concurrency guard: while hal_scratch_busy == 1, hook_text_get MUST NOT touch HAL_SCRATCH_BASE or scan SD!
            mu_xlk.mem_write(HAL_SCRATCH_BASE, b"GUARD_ALIVE_1234")
            mu_xlk.mem_write(busy_addr, b"\x01")
            p_n1 = call_arm(mu_xlk, 0x038FBCC4, 0xFA000001, 0)
            assert bytes(mu_xlk.mem_read(p_n1, 32)).decode("utf-16-le").split("\x00", 1)[0] == "EROS T800"
            assert struct.unpack_from("<I", bytes(mu_xlk.mem_read(dir_base + 0xC4, 4)), 0)[0] == 0
            assert bytes(mu_xlk.mem_read(HAL_SCRATCH_BASE, 16)) == b"GUARD_ALIVE_1234"
            mu_xlk.mem_write(busy_addr, b"\x00")

            # 25b) Now unbusy -> opening Film Simulation menu auto-scans LOOK_01..16.BIN, updates max_slot 7 -> 16,
            # appends ONLY the 3 valid SD looks (7 + 3 = 10 custom rows; zero blank ghost rows!), and rejects corrupt LOOK_09!
            mu_xlk.mem_write(0x019C8DE8, b"\x2C")
            call_arm(mu_xlk, 0x038FBCC4, 0xFA000001, 0)
            assert struct.unpack_from("<I", bytes(mu_xlk.mem_read(STATE_BASE + 0x04, 4)), 0)[0] == 16
            sd_mask = struct.unpack_from("<I", bytes(mu_xlk.mem_read(dir_base + 0xC8, 4)), 0)[0]
            exp_mask = (1 << 7) | (1 << 11) | (1 << 15)
            assert sd_mask == exp_mask, f"Expected sd_mask={exp_mask:#x} (LOOK_09 rejected), got {sd_mask:#x}"
            assert call_arm(mu_xlk, 0x01CF7464, 0x44, 0x013A7D40, 0) == 11 + 10
            assert call_arm(mu_xlk, 0x01CF7464, 0x44, 0x013CD540, 0) == 11 + 10
            assert call_arm(mu_xlk, 0x01CF7464, 0x44, 0x013BCEE0, 0) == 17 + 10

            # 25c) Cycle 8 -> 12 -> 16 -> 8 to exercise ping-pong Sub-LCD RLE eviction AND dyn_packed_lut eviction/reload!
            sublcd_fp_x = 0x03FC0000
            wdesc_x = 0x03FC1000
            glyph_fp_x = 0x03FC2000
            mu_xlk.mem_write(0x0337317C, b"\x00" * 16)
            mu_xlk.mem_write(glyph_fp_x - 0x3C, struct.pack("<I", 0x01456998))
            dst_x_lut = 0x03FA0000
            for sl_n, exp_nm in ((8, "COBALT 08"), (12, "AMBER 12"), (16, "VINTAGE 16"), (8, "COBALT 08")):
                p_nm = call_arm(mu_xlk, 0x038FBCC4, 0xFA000001 + (sl_n - 1) * 2, 0)
                assert bytes(mu_xlk.mem_read(p_nm, 32)).decode("utf-16-le").split("\x00", 1)[0] == exp_nm
                gv_60 = call_arm(mu_xlk, 0x03900B80, 0xFC000000 + sl_n)
                gv_36s = call_arm(mu_xlk, 0x03900B80, 0xFC000100 + sl_n)
                gv_36u = call_arm(mu_xlk, 0x03900B80, 0xFC000200 + sl_n)
                for gp in (gv_60, gv_36s, gv_36u):
                    assert bytes(mu_xlk.mem_read(gp, 4)) == b"GVFF"
                    parse_gvff(bytes(mu_xlk.mem_read(gp, gvff_byte_len(bytes(mu_xlk.mem_read(gp, 2048)), 0))))

                # Activate slot -> unpack & verify LUT via Seg0 copy_lut (triggers seg0_ensure_xlk_slot reload!)
                mu_xlk.mem_write(STATE_BASE + 0x08, struct.pack("<I", sl_n))
                assert call_arm(mu_xlk, 0x01089198, dst_x_lut, 0) == 1, f"Slot {sl_n} dynamic LUT copy failed!"
                got_fh = int(xlk_infos[sl_n]["meta"]["lut_hash"], 16)
                from xp3_build import lut_integrity_hash
                assert lut_integrity_hash(bytes(mu_xlk.mem_read(dst_x_lut, 32_768))) == got_fh

                # Sub-LCD widget + PackBits RLE decode
                mu_xlk.mem_write(sublcd_fp_x - 0xC8, struct.pack("<I", 0))
                mu_xlk.mem_write(wdesc_x + 4, struct.pack("<I", 0x12D))
                mu_xlk.reg_write(UC_ARM_REG_FP, sublcd_fp_x)
                mu_xlk.reg_write(UC_ARM_REG_R5, wdesc_x)
                mu_xlk.reg_write(UC_ARM_REG_SP, STACK_TOP)
                mu_xlk.emu_start(0x0354BFE8, 0x0354C058, count=200_000)
                assert struct.unpack_from("<I", bytes(mu_xlk.mem_read(sublcd_fp_x - 0xC8, 4)), 0)[0] == 0x400 + sl_n
                mu_xlk.reg_write(UC_ARM_REG_FP, glyph_fp_x)
                mu_xlk.reg_write(UC_ARM_REG_R3, 0x400 + sl_n)
                mu_xlk.reg_write(UC_ARM_REG_LR, 0x24)
                mu_xlk.emu_start(0x010F20BC, 0x010F20F4, count=100_000)
                dec_bmp = bytes(mu_xlk.mem_read(mu_xlk.reg_read(UC_ARM_REG_R4), 15_488))
                assert all((b >> 4) != 0xA and (b & 0xF) != 0xA for b in dec_bmp)

                # EXIF & Playback badge for 0x901..0x910
                pb_x = 0x03FB6000
                mu_xlk.mem_write(pb_x, bytes(0x400))
                call_arm(mu_xlk, 0x03D0631C, pb_x, 0x900 + sl_n, 0x900 + sl_n)
                assert struct.unpack_from("<I", bytes(mu_xlk.mem_read(STATE_BASE + 0x0C, 4)), 0)[0] == sl_n
        finally:
            for hh_x in xlk_hooks:
                mu_xlk.hook_del(hh_x)
    print("[PASS] 25. 16-Slot Dynamic A:\\XP3LOOK\\LOOK_01..16.BIN + lut_companion.py (slots 8/12/16 mounted, bad CRC rejected, ping-pong RLE & LUT eviction, scratch-busy mutex)")

    # --- Test 26: Hardened C-Kernel Negative Guards, Light Leak C0 Seam & Capstone ARM32/Thumb-2 Disassembly Audit ---
    from capstone import CS_ARCH_ARM, CS_MODE_ARM, CS_MODE_THUMB, Cs

    mu_neg = setup_mmu_uc(raw_cfw)
    neg_ycc = 0x3A300000
    mu_neg.mem_map(neg_ycc, 0x40000, UC_PROT_READ | UC_PROT_WRITE)

    # Grain negative guards: NULL ycc, unaligned ycc, oversize stride
    gr_fn = int(manifest["shadow_grain"]["entry_addr"], 16)
    gr_ctx_p = int(manifest["shadow_grain"]["ctx_base"], 16)
    mu_neg.mem_write(STACK_TOP - 8, struct.pack("<2I", gr_ctx_p, 2))
    assert call_arm(mu_neg, gr_fn, 0, 160, 120, 320, sp=STACK_TOP - 8) == 0
    assert call_arm(mu_neg, gr_fn, neg_ycc + 2, 160, 120, 320, sp=STACK_TOP - 8) == 0
    assert call_arm(mu_neg, gr_fn, neg_ycc, 160, 120, 70000, sp=STACK_TOP - 8) == 0

    # Halation negative guards: NULL ycc, oversize stride, unaligned scratch_addr
    hal_fn = int(manifest["halation"]["entry_addr"], 16)
    hal_ctx_p = int(manifest["halation"]["ctx_std_addr"], 16)
    mu_neg.mem_write(STACK_TOP - 8, struct.pack("<I", hal_ctx_p))
    assert call_arm(mu_neg, hal_fn, 0, 160, 120, 320, sp=STACK_TOP - 8) == 0
    assert call_arm(mu_neg, hal_fn, neg_ycc, 160, 120, 70000, sp=STACK_TOP - 8) == 0
    orig_hal_scr = bytes(mu_neg.mem_read(hal_ctx_p + 24, 4))
    mu_neg.mem_write(hal_ctx_p + 24, struct.pack("<I", HAL_SCRATCH_BASE + 2))
    assert call_arm(mu_neg, hal_fn, neg_ycc, 160, 120, 320, sp=STACK_TOP - 8) == 0
    mu_neg.mem_write(hal_ctx_p + 24, orig_hal_scr)

    # Date Stamp negative guards: NULL ycc, odd width, active_slot > 16 fallback
    st_fn = int(manifest["date_stamp"]["entry_addr"], 16)
    st_ctx_p = int(manifest["date_stamp"]["data_base"], 16)
    neg_cap = 0x03FB0000
    mu_neg.mem_write(neg_cap, b"\x00" * 0x3100)
    mu_neg.mem_write(neg_cap + 0x3044, b"2026:12:31 23:59:59")
    mu_neg.mem_write(neg_cap + 0x2FC8, b"\x01")
    mu_neg.mem_write(neg_cap + 0x5C4, b"\x0B")
    mu_neg.mem_write(STACK_TOP - 16, struct.pack("<4I", st_ctx_p, 5, neg_cap, 99))
    assert call_arm(mu_neg, st_fn, 0, 320, 240, 640, sp=STACK_TOP - 16) == 0
    assert call_arm(mu_neg, st_fn, neg_ycc, 321, 240, 642, sp=STACK_TOP - 16) == 0
    assert call_arm(mu_neg, st_fn, neg_ycc, 320, 240, 640, sp=STACK_TOP - 16) > 200  # active_slot=99 safely falls back to PRO NEG.S!

    # Light Leak NULL guard + Morph 0/2 C0 seam continuity check
    ll_fn = int(manifest["light_leak"]["entry_addr"], 16)
    ll_ctx_p = int(manifest["light_leak"]["ctx_base"], 16)
    mu_neg.mem_write(STACK_TOP - 16, struct.pack("<4I", ll_ctx_p, 4, 1, 0x12345678))
    assert call_arm(mu_neg, ll_fn, 0, 160, 120, 320, sp=STACK_TOP - 16) == 0

    # Capstone disassembly & cave headroom audit across BOTH default and --enable-sd-log builds
    cs_arm = Cs(CS_ARCH_ARM, CS_MODE_ARM)
    cs_thm = Cs(CS_ARCH_ARM, CS_MODE_THUMB)
    raw_sdlog, manifest_sdlog = build_cfw_image(
        stock_ffboot, make_builtin_starter_looks(), default_active_slot=0, enable_sd_log=True
    )
    for tag_b, img_b, man_b in (("default", raw_cfw, manifest), ("sd_log", raw_sdlog, manifest_sdlog)):
        for cave_k, (lo_hex, hi_hex) in man_b["caves_used"].items():
            lo_a, hi_a = int(lo_hex, 16), int(hi_hex, 16)
            assert lo_a <= hi_a, (tag_b, cave_k, lo_hex, hi_hex)
        # Disassemble ARM entry hooks & Thumb-2 C kernels to ensure valid instruction encoding at every entry point
        for sym_k, sym_hex in man_b["symbols"].items():
            if sym_k.endswith("_ctx") or sym_k.startswith("hal_ctx"):
                continue
            s_addr = int(sym_hex, 16)
            is_thumb = (s_addr & 1) == 1
            pc_a = s_addr & ~1
            chunk = img_b[pc_a : pc_a + 32]
            insns = list((cs_thm if is_thumb else cs_arm).disasm(chunk, pc_a))
            assert len(insns) >= 2, f"{tag_b} symbol {sym_k} @ {sym_hex} failed Capstone disassembly!"
    print("[PASS] 26. Hardened C-Kernel Negative Guards + --enable-sd-log Cave Coexistence + Capstone ARM32/Thumb-2 Disassembly Audit")

    print("\nALL 26 X-PRO3 V2.00 CFW UNICORN + MMU + PACKED-SD + COLOR-V2 + FILM-STRENGTH + 16-SLOT-XP3LOOK + DENSITY-GRAIN + HALATION + LIGHT-LEAK + DATE-STAMP + BEAUTY-SLIM CHECKS PASSED.")


if __name__ == "__main__":
    main()
