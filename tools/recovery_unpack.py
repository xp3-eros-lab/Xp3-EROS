#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Offline X-Pro3 v2.00 SD recovery card builder (Python port of fujimod-sd-card).

Replicates `fujimod-sd-card sd-card-recovery-build xpro3-200` using the
declarative catalog and prebuilt loader assets from `fujimod/`.

Safety:
- Runs strictly offline; never writes internal flash, SD cards, or `.DAT` modifiers.
- Copies the official `FWUP0021.DAT` unchanged after verifying size and SHA-256.
- Produces RAM-bootable `ffboot.bin` and `ffinit.bin` verified against `assets/loader/xpro3-200-recipe.json`.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import zlib
from pathlib import Path
from typing import Any

FLASH_APERTURE_BYTES = 0x08000000
INVERT_TABLE = bytes(range(255, -1, -1))

FUJIMOD_PINNED_SHA256: dict[str, str] = {
    "sd-boot-v1-xp4-loader.generated.bin": (
        "23f7d63ce004af625c3923b4bef5b1df356e08bb594743ba6a53cc0bc5fe1e36"
    ),
    "sd-boot-v1-xp4-sd-card-fast-read.generated.bin": (
        "c2dc087045808e9c91c3e285550c1d99be07924d8c901d3b84b7e008d2e7bafd"
    ),
}


def resolve_fujimod_asset(
    filename: str,
    fujimod_dir: Path | None = None,
    repo_root: Path | None = None,
) -> bytes:
    """Locate an externally supplied upstream FujiMod template binary and verify its SHA-256."""
    root = repo_root or Path(__file__).resolve().parents[1]
    candidates: list[Path] = []
    if fujimod_dir is not None:
        base = Path(fujimod_dir)
        candidates.extend([base / filename, base / "crates" / "recovery" / "assets" / filename])
    env_dir = os.environ.get("XP3_FUJIMOD_DIR")
    if env_dir:
        base = Path(env_dir)
        candidates.extend([base / filename, base / "crates" / "recovery" / "assets" / filename])
    candidates.extend(
        [
            root / "inputs" / "fujimod" / filename,
            root / "assets" / "loader" / "fujimod" / filename,
        ]
    )

    found: Path | None = None
    for cand in candidates:
        if cand.is_file():
            found = cand
            break

    if found is None:
        searched = ", ".join(str(p) for p in candidates)
        raise FileNotFoundError(
            f"Missing upstream FujiMod loader template '{filename}'. "
            f"For GPL-2.0 Corresponding Source compliance, precompiled FujiMod .generated.bin "
            f"files are not bundled in this repository. Supply --fujimod-dir <path/to/fujimod> "
            f"(or set XP3_FUJIMOD_DIR, or place the file under inputs/fujimod/). "
            f"See assets/loader/fujimod/README.md. Searched: {searched}"
        )

    data = found.read_bytes()
    expected = FUJIMOD_PINNED_SHA256.get(filename)
    if expected is not None:
        check_hash(data, expected, f"{filename} ({found})")
    return data


def sha256(data: bytes | bytearray | memoryview) -> str:
    return hashlib.sha256(data).hexdigest()


def invert(data: bytes) -> bytes:
    return data.translate(INVERT_TABLE)


def extent(data: bytes | bytearray, at: int, size: int) -> bytes:
    if at < 0 or size < 0 or at + size > len(data):
        raise ValueError(f"Extent out of bounds: at={at:#x}, size={size:#x}, len={len(data):#x}")
    return bytes(data[at : at + size])


def word(data: bytes | bytearray, at: int) -> int:
    if at < 0 or at + 4 > len(data):
        raise ValueError(f"Word read out of bounds at {at:#x}")
    return struct.unpack_from("<I", data, at)[0]


def put_word(data: bytearray, at: int, value: int) -> None:
    if at < 0 or at + 4 > len(data):
        raise ValueError(f"Word write out of bounds at {at:#x}")
    struct.pack_into("<I", data, at, value & 0xFFFFFFFF)


def check_hash(data: bytes | bytearray, expected: str, label: str = "data") -> None:
    actual = sha256(data)
    if actual != expected:
        raise ValueError(f"{label} SHA-256 mismatch: expected {expected}, got {actual}")


def decode_method4(source: bytes) -> bytes:
    """Decompress a de-inverted Fuji method-4 (FFLZ) stream."""
    if len(source) < 20:
        raise ValueError("Method-4 header truncated")
    unpacked, packed, pages, page_size, method = struct.unpack_from("<5I", source, 0)
    if page_size != 0x4000:
        raise ValueError(f"Unexpected method-4 page size: {page_size:#x}")
    if method != 4:
        raise ValueError(f"Unexpected compression method: {method}")
    if packed < 20 or packed > len(source):
        raise ValueError(f"Invalid packed size {packed} for source length {len(source)}")
    expected_pages = (packed + 0x3FFF) // 0x4000
    if pages != expected_pages:
        raise ValueError(f"Compressed page count mismatch: {pages} != {expected_pages}")

    body = memoryview(source)[20:packed]
    if unpacked > len(body) * 15:
        raise ValueError(f"Declared unpacked size {unpacked} exceeds 15x body bound")

    out = bytearray()
    pos = 0
    body_len = len(body)
    while pos < body_len:
        cmd = body[pos]
        pos += 1
        if cmd < 0x80:
            count = cmd
            if count == 0 or pos + count > body_len:
                raise ValueError(f"Invalid literal run at {pos + 19:#x}")
            if len(out) + count > unpacked:
                raise ValueError("Literal exceeds declared unpacked size")
            out.extend(body[pos : pos + count])
            pos += count
        else:
            if pos >= body_len:
                raise ValueError(f"Truncated back-reference at {pos + 19:#x}")
            second = body[pos]
            pos += 1
            distance = ((cmd & 0x7F) << 4) | (second >> 4)
            length = second & 0x0F
            if distance == 0 or distance > len(out) or length == 0:
                raise ValueError(f"Invalid match distance={distance} length={length} at {pos + 18:#x}")
            if len(out) + length > unpacked:
                raise ValueError("Match exceeds declared unpacked size")
            start = len(out) - distance
            if distance == 1:
                out.extend(bytes([out[start]]) * length)
            elif distance >= length:
                out.extend(out[start : start + length])
            else:
                for _ in range(length):
                    out.append(out[-distance])

    if len(out) != unpacked:
        raise ValueError(f"Decoded size {len(out)} != declared {unpacked}")
    return bytes(out)


def read_source(inverted: bytes, src: dict[str, Any], label: str = "source") -> bytes:
    raw = extent(inverted, src["dat_offset"], src["size"])
    comp = src["compression"]
    if comp == "raw":
        decoded = raw
    elif comp == "method4":
        decoded = decode_method4(raw)
    else:
        raise ValueError(f"Unsupported compression {comp!r}")
    if len(decoded) != src["decoded_size"]:
        raise ValueError(f"{label} decoded size {len(decoded)} != {src['decoded_size']}")
    check_hash(decoded, src["sha256"], label)
    prefix = src.get("initialized_prefix")
    if prefix is not None:
        psize = prefix["size"]
        check_hash(decoded[:psize], prefix["sha256"], f"{label}.prefix")
        if any(b != 0 for b in decoded[psize:]):
            raise ValueError(f"{label} initialized_prefix suffix is nonzero")
        decoded = decoded[:psize]
    return decoded


def mov_half(insn: int, register: int, top: bool) -> int | None:
    expected = (0xE3400000 if top else 0xE3000000) | (register << 12)
    if (insn & 0xFFF0F000) != expected:
        return None
    return ((insn >> 4) & 0xF000) | (insn & 0xFFF)


def encode_mov_imm(insn: int, value: int) -> int:
    return (insn & ~0x000F0FFF) | ((value & 0xF000) << 4) | (value & 0xFFF)


def decode_movw_movt(code: bytes, at: int, register: int) -> int | None:
    lo = mov_half(word(code, at), register, False)
    hi = mov_half(word(code, at + 4), register, True)
    if lo is None or hi is None:
        return None
    return lo | (hi << 16)


def decode_branch(code: bytes, at: int, opcode: int) -> int | None:
    w = word(code, at)
    if (w >> 24) != opcode:
        return None
    imm24 = w & 0xFFFFFF
    if imm24 & 0x800000:
        imm24 -= 0x1000000
    target = at + 8 + (imm24 << 2)
    if target < 0 or target >= len(code):
        return None
    return target


def find_worker(code: bytes, flag: int) -> dict[str, int]:
    found = []
    limit = max(0, len(code) - 40)
    for at in range(0, limit, 4):
        if (
            word(code, at + 8) != 0xE5933000
            or word(code, at + 12) != 0xE3530001
            or [word(code, at + 28), word(code, at + 32), word(code, at + 36)]
            != [0xE3A02000, 0xE583200C, 0xF57FF04F]
        ):
            continue
        pair_addr = decode_movw_movt(code, at, 3)
        if pair_addr != flag:
            continue
        target = decode_branch(code, at + 16, 0x0A)
        if target is None:
            continue
        entry = decode_branch(code, target, 0xEB)
        if entry is None:
            continue
        if decode_branch(code, target + 4, 0xEA) != at + 20:
            continue
        barrier = decode_movw_movt(code, at + 20, 3)
        if barrier is None:
            continue
        found.append(
            {
                "compare": at + 12,
                "call": target,
                "entry": entry,
                "join": at + 20,
                "barrier": barrier,
            }
        )
    if len(found) != 1:
        raise ValueError(f"Expected 1 XP4 worker decision, found {len(found)}")
    return found[0]


def make_cold_plan(inverted: bytes, plan: dict[str, Any], cold: dict[str, Any]) -> dict[str, Any]:
    regions = plan["regions"]
    if not regions or regions[0]["address"] != 0:
        raise ValueError("XP4 loader region must start at RAM address 0")
    loader_code = read_source(inverted, regions[0]["source"], "loader+sync")
    mode_flag = cold["mode_flag"]
    if word(loader_code, mode_flag) != 1:
        raise ValueError("XP4 cold reset flag differs")
    worker = find_worker(loader_code, mode_flag)

    mode_edits = [e for e in plan.get("edits", []) if e["address"] == mode_flag]
    if len(mode_edits) != 1 or mode_edits[0]["old"] != 1 or mode_edits[0]["new"] != 0:
        raise ValueError("Expected exactly one XP4 warm-mode edit")

    new_plan = json.loads(json.dumps(plan))
    new_plan["edits"] = [e for e in new_plan.get("edits", []) if e["address"] != mode_flag]
    mode_test = cold["mode_test"]
    for addr in (mode_test + 12, mode_test + 84, worker["compare"]):
        new_plan["edits"].append(
            {
                "address": addr,
                "old": 0xE3530001,
                "new": 0xE3530000,
                "what": "cold preloaded comparison",
            }
        )
    return new_plan


def apply_edits(image: bytearray, edits: list[dict[str, Any]]) -> None:
    seen: set[int] = set()
    for edit in edits:
        addr = edit["address"]
        if addr % 4 != 0 or addr in seen:
            raise ValueError(f"Unaligned or duplicate edit at {addr:#x}")
        seen.add(addr)
        actual = word(image, addr)
        if actual != edit["old"]:
            raise ValueError(
                f"{edit['what']}: expected old word {edit['old']:#x} at {addr:#x}, got {actual:#x}"
            )
    for edit in edits:
        put_word(image, edit["address"], edit["new"])


def transform_image(inverted: bytes, plan: dict[str, Any]) -> bytearray:
    size = plan["size"]
    entry = plan["entry"]
    if size <= 0 or size > 0x40000000 or entry >= size:
        raise ValueError("Invalid RAM image size or entry")

    output = bytearray(size)
    spans: list[tuple[int, int]] = []
    for region in plan["regions"]:
        data = read_source(inverted, region["source"], region["name"])
        start = region["address"]
        end = start + len(data)
        if end > size:
            raise ValueError(f"Region {region['name']} exceeds image size")
        if any(s < end and start < e for s, e in spans):
            raise ValueError(f"Overlapping initialized region {region['name']}")
        output[start:end] = data
        spans.append((start, end))

    for edit in plan.get("edits", []):
        addr = edit["address"]
        if not any(s <= addr and addr + 4 <= e for s, e in spans):
            raise ValueError(f"Word edit at {addr:#x} outside initialized regions")

    for bss in plan.get("bss", []):
        start = bss["address"]
        end = start + bss["size"]
        if end > size:
            raise ValueError(f"BSS {bss['name']} exceeds image size")
        if any(s < end and start < e for s, e in spans):
            raise ValueError(f"BSS {bss['name']} overlaps another region")
        spans.append((start, end))

    apply_edits(output, plan.get("edits", []))
    return output


def preserve_loader_green(
    recipe: dict[str, Any],
    inverted: bytes,
    green_binding: dict[str, Any],
    ram: bytearray,
) -> tuple[int, int, int]:
    """Verify green-LED GPIO proofs and assert green lamp in the loader GPIO table."""
    if recipe["generation"] != "xp4":
        raise ValueError("Only XP4 generation supported")

    verified_proofs: list[bytes] = []
    for i, proof in enumerate(green_binding["proofs"]):
        src_bytes = read_source(inverted, proof["source"], f"green_proof[{i}]")
        span = extent(src_bytes, proof["offset"], proof["size"])
        check_hash(span, proof["sha256"], f"green_proof[{i}]")
        verified_proofs.append(span)

    init = green_binding["initialization"]
    if init["kind"] != "stock_gpio":
        raise ValueError(f"Unexpected green LED initialization kind: {init['kind']}")
    ports = init["ports"]

    stride, id_at, gpio_base, expected_kind = 20, 4, 0xFFF41000, 0
    pair = verified_proofs[0]
    if len(pair) != stride * 2:
        raise ValueError("Invalid LED descriptor pair length")

    pads: list[tuple[int, int, int]] = []
    for offset in (0, stride):
        row = pair[offset : offset + stride]
        if word(row, id_at - 4) != expected_kind or any(b != 0 for b in row[id_at + 8 :]):
            raise ValueError("Invalid direct LED descriptor")
        ident = word(row, id_at)
        polarity = word(row, id_at + 4)
        port_idx, pin = ident >> 16, ident & 0xFFFF
        if port_idx >= 16 or pin >= 16 or polarity > 1:
            raise ValueError("Invalid LED pin or polarity")
        pads.append((port_idx, pin, polarity))

    if pads[0][:2] == pads[1][:2]:
        raise ValueError("LED outputs share a pin")

    needed_ports = {p[0] for p in pads}
    port_map = {p["port"]: p["proof"] for p in ports}
    if len(ports) != len(needed_ports) or set(port_map.keys()) != needed_ports:
        raise ValueError("Missing or duplicate LED port initialization")

    for port_idx, pin, _polarity in pads:
        proof_idx = port_map[port_idx]
        if proof_idx <= 0 or proof_idx >= len(verified_proofs):
            raise ValueError("Invalid GPIO table proof index")
        fields = verified_proofs[proof_idx]
        if len(fields) != 28:
            raise ValueError("Invalid GPIO table record length")
        bit = 1 << pin
        mux_mask = 3 << (2 * (pin % 8))
        extended = word(fields, 0)
        mux = word(fields, 4 * (1 + pin // 8))
        control = word(fields, 12)
        direction = word(fields, 16)
        data = word(fields, 20)
        if ((mux >> 16) & mux_mask) != mux_mask or not all(
            ((v >> 16) & bit) == bit for v in (control, direction, data)
        ):
            raise ValueError("Stock GPIO table leaves an LED field unspecified")
        if (extended & (3 << (2 * pin))) != 0 or (mux & mux_mask) != 0 or (direction & bit) != bit:
            raise ValueError("Stock LED pin is not a direct GPIO output")

    # Apply the stock loader GPIO table patch for pad 0 (green LED)
    ident = word(pair, id_at)
    polarity = word(pair, id_at + 4)
    port_idx = ident >> 16
    pin = ident & 0xFFFF
    target_proof = green_binding["proofs"][port_map[port_idx]]

    matching_regions = [
        r
        for r in recipe["plan"]["regions"]
        if r["source"]["dat_offset"] == target_proof["source"]["dat_offset"]
        and r["source"]["sha256"] == target_proof["source"]["sha256"]
    ]
    if len(matching_regions) != 1 or matching_regions[0]["address"] != 0:
        raise ValueError("Green GPIO table is not in the RAM loader region")

    at = matching_regions[0]["address"] + target_proof["offset"] + 20
    old = word(verified_proofs[port_map[port_idx]], 20)
    bit = 1 << pin
    new = (old & ~bit) | (polarity << pin)
    if word(ram, at) != old:
        raise ValueError("Green loader GPIO default differs")
    put_word(ram, at, new)
    return at, old, new


def build_ffinit(
    inverted: bytes,
    setup: dict[str, Any],
    api: dict[str, Any],
    payload: bytes | bytearray,
    loader_bin: bytes,
    loader_layout: dict[str, Any],
) -> bytes:
    ffinit_meta = loader_layout["ffinit"]
    symbols = ffinit_meta["symbols"]
    text_seg = ffinit_meta["text"]
    suffix_seg = ffinit_meta["suffix"]
    text = loader_bin[text_seg["offset"] : text_seg["offset"] + text_seg["size"]]
    suffix_bytes = loader_bin[suffix_seg["offset"] : suffix_seg["offset"] + suffix_seg["size"]]

    prefix = extent(inverted, setup["dat_offset"], setup["active_size"])
    check_hash(prefix, setup["active_sha256"], "setup.active")

    flash_aperture = setup["flash_aperture"]
    slot_size = setup["slot_size"]
    flash_end = flash_aperture + FLASH_APERTURE_BYTES
    if not (0 < slot_size <= FLASH_APERTURE_BYTES and setup["active_size"] <= slot_size and flash_end <= (1 << 32)):
        raise ValueError("Invalid XP4 setup flash extent")

    update_end = flash_aperture + min(len(inverted) - setup["dat_offset"], FLASH_APERTURE_BYTES)

    def is_update_storage(val: int) -> bool:
        return flash_aperture <= val < update_end

    header_count = word(prefix, 0x14)
    if header_count > 0xFD:
        raise ValueError("Invalid XP4 header operation count")
    for idx in range(header_count):
        encoded = word(prefix, 0x18 + idx * 8)
        if (encoded & 3) != 3 and is_update_storage(encoded & ~3):
            raise ValueError("XP4 header operation accesses internal storage")

    code = extent(prefix, setup["code_offset"], setup["code_size"])
    check_hash(code, setup["code_sha256"], "setup.code")

    data_start = setup["code_offset"] + setup["code_size"]
    cont_off = setup["continuation_offset"]
    if data_start >= cont_off or (data_start % 4) != 0 or (cont_off % 4) != 0:
        raise ValueError("Invalid DDR data extent")
    original_data = extent(prefix, data_start, cont_off - data_start)

    base = api["load_address"]
    if base != setup["linked_sram_base"]:
        raise ValueError("File ABI and DDR setup link disagree")

    stack_offset = api["workspace"] - setup["linked_sram_base"]
    if stack_offset < 0:
        raise ValueError("ROM workspace precedes setup")
    stack = (base + stack_offset) & ~0xFFF
    region = base + 0x4000
    if len(code) + 0x1400 >= 0x4000 or stack <= region + 0x1000:
        raise ValueError("DDR setup or stack overlaps loader")

    data_address = region + symbols["ffinit_setup_data"]
    source_data = flash_aperture + data_start
    data_end = flash_aperture + cont_off

    def relocate(val: int) -> int:
        if not (source_data <= val < data_end):
            raise ValueError(f"DDR flash reference {val:#x} outside extracted data")
        return data_address + (val - source_data)

    data = bytearray(original_data)
    for at in range(0, len(data), 4):
        val = word(data, at)
        if not is_update_storage(val):
            continue
        relocated = relocate(val)
        if at < 4:
            raise ValueError("Unbounded DDR table pointer")
        count = word(data, at - 4)
        offset = val - source_data
        if count == 0 or count > 0x400 or offset + count * 8 > len(data):
            raise ValueError("DDR pointer is not a bounded register table")
        for row in range(count):
            reg_addr = word(original_data, offset + row * 8)
            if not (0xF0000000 <= reg_addr < 0xFFFFF000):
                raise ValueError(f"Invalid DDR register address {reg_addr:#x}")
        put_word(data, at, relocated)

    raw_len = 0x4000 + symbols["ffinit_setup_data"] + len(data) + len(suffix_bytes)
    final_size = ((raw_len + 3) & ~3) + 16
    output = bytearray(final_size)
    if base + len(output) > stack - 0x1000:
        raise ValueError("FFINIT overlaps ROM workspace or stack")

    output[: len(code)] = code
    output[0x4000 : 0x4000 + len(text)] = text

    # Build CRC32 table at ffinit_crc_table
    crc_table_off = 0x4000 + symbols["ffinit_crc_table"]
    for index in range(256):
        v = index
        for _ in range(8):
            v = (v >> 1) ^ (0xEDB88320 if (v & 1) else 0)
        put_word(output, crc_table_off + index * 4, v)

    workspace = (len(payload) + 0xFFFF) & ~0xFFFF
    payload_crc = zlib.crc32(payload) & 0xFFFFFFFF
    config_vals = [
        0,
        len(payload),
        payload_crc,
        workspace,
        api["mount"],
        api["open"],
        api["read"],
        api["close"],
        data_address,
    ]
    cfg_off = 0x4000 + symbols["ffinit_config"]
    for idx, val in enumerate(config_vals):
        put_word(output, cfg_off + idx * 4, val)

    hdr_off = 0x4000 + symbols["ffinit_boot_header"]
    output[hdr_off : hdr_off + 0x800] = extent(prefix, 0, 0x800)

    setup_data_off = 0x4000 + symbols["ffinit_setup_data"]
    output[setup_data_off : setup_data_off + len(data)] = data
    sfx_off = setup_data_off + len(data)
    output[sfx_off : sfx_off + len(suffix_bytes)] = suffix_bytes

    for at, kind, val in ffinit_meta["fixups"]:
        if val == -1:
            address = stack
        elif val == -2:
            address = base + 4
        else:
            offset = val
            shifted = (offset + len(data) - 4) if offset >= symbols["ffinit_setup_data"] + 4 else offset
            address = region + shifted
        target_at = 0x4000 + at
        old_w = word(output, target_at)
        if kind == 2:
            new_w = address
        elif kind == 43:
            new_w = encode_mov_imm(old_w, address)
        elif kind == 44:
            new_w = encode_mov_imm(old_w, address >> 16)
        else:
            raise ValueError(f"Unsupported fixup kind {kind}")
        put_word(output, target_at, new_w)

    references = 0
    literals: list[tuple[int, int]] = []
    for at in range(0, len(code), 4):
        low = word(code, at)
        if flash_aperture <= low < flash_aperture + slot_size:
            literals.append((at, low))
        if (low >> 28) != 15 and (low & 0x0F7F0000) == 0x051F0000:
            disp = low & 0xFFF
            literal = at + 8 + (disp if (low & 0x00800000) else -disp)
            if literal < 0 or literal + 4 > len(code) or (literal % 4) != 0:
                raise ValueError("DDR literal load outside extracted code")
            lit_val = word(code, literal)
            if is_update_storage(lit_val) and not (
                literal == 0xA0 and lit_val == setup["continuation_address"]
            ):
                raise ValueError("DDR literal load refers to internal storage")
        if at + 8 > len(code):
            continue
        high = word(code, at + 4)
        if (low >> 28) != (high >> 28):
            continue
        reg = (low >> 12) & 15
        lo = mov_half((low & 0x0FFFFFFF) | 0xE0000000, reg, False)
        hi = mov_half((high & 0x0FFFFFFF) | 0xE0000000, reg, True)
        if lo is not None and hi is not None:
            combined = lo | (hi << 16)
            if is_update_storage(combined):
                new_val = relocate(combined)
                put_word(output, at, encode_mov_imm(low, new_val))
                put_word(output, at + 4, encode_mov_imm(high, new_val >> 16))
                references += 1

    if references == 0 or literals != [(0xA0, setup["continuation_address"])]:
        raise ValueError("DDR setup has unexpected flash literals or missing data references")
    if word(output, 0) != 0xF1010000:
        raise ValueError("DDR entry differs from expected SETEND")

    destination = 0x4000 + symbols["ffinit_entry"]
    put_word(output, 0, 0xEA000000 | (((destination - 8) >> 2) & 0xFFFFFF))
    put_word(output, 0xA0, region + symbols["ffinit_dram_ready"])
    return bytes(output)


def unpack_streams(
    inverted: bytes,
    recipe: dict[str, Any],
    unpack_dir: Path,
    ref_unpacked_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Unpack X-Pro3 2.00 streams and regions cleanly into `unpack_dir`."""
    unpack_dir.mkdir(parents=True, exist_ok=True)
    regions_dir = unpack_dir / "regions"
    regions_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict[str, Any]] = []
    # Map compressed streams to open-camera-firmware naming as well
    stream_names = {
        2490996: "stream_00_0x260274.bin",
        5767796: "stream_01_0x580274.bin",
    }

    for region in recipe["plan"]["regions"]:
        src = region["source"]
        data = read_source(inverted, src, region["name"])
        safe_name = region["name"].replace(" ", "_").replace("+", "_")
        region_path = regions_dir / f"{safe_name}.bin"
        region_path.write_bytes(data)
        info: dict[str, Any] = {
            "name": region["name"],
            "ram_address": hex(region["address"]),
            "dat_offset": hex(src["dat_offset"]),
            "compression": src["compression"],
            "size": len(data),
            "sha256": sha256(data),
            "file": str(region_path.relative_to(unpack_dir)),
        }
        if src["dat_offset"] in stream_names:
            sname = stream_names[src["dat_offset"]]
            stream_path = unpack_dir / sname
            stream_path.write_bytes(data)
            info["stream_file"] = sname
            if ref_unpacked_dir is not None and (ref_unpacked_dir / sname).is_file():
                ref_bytes = (ref_unpacked_dir / sname).read_bytes()
                if ref_bytes != data:
                    raise ValueError(f"Unpacked {sname} differs from reference {ref_unpacked_dir / sname}")
                info["matches_reference"] = True
        results.append(info)

    if ref_unpacked_dir is not None and (ref_unpacked_dir / "manifest.json").is_file():
        shutil.copy2(ref_unpacked_dir / "manifest.json", unpack_dir / "manifest.json")

    (unpack_dir / "regions_manifest.json").write_text(
        json.dumps({"firmware_id": recipe["firmware_id"], "regions": results}, indent=2) + "\n",
        encoding="utf-8",
    )
    return results


def unpack_stock_ffboot(dat_path: Path, assets_root: Path | None = None) -> bytes:
    """Verify official FWUP0021.DAT (v2.00) by SHA-256 and reconstruct stock RAM image locally."""
    root = assets_root or Path(__file__).resolve().parents[1]
    recipe = json.loads((root / "assets" / "loader" / "xpro3-200-recipe.json").read_text(encoding="utf-8"))
    green_binding = json.loads((root / "assets" / "loader" / "xpro3-200-green-led.json").read_text(encoding="utf-8"))
    source = dat_path.read_bytes()
    if len(source) != recipe["source_size"]:
        raise ValueError(f"Update size {len(source)} != expected {recipe['source_size']}")
    check_hash(source, recipe["source_sha256"], dat_path.name)
    inverted = invert(source)
    cold_plan = make_cold_plan(inverted, recipe["plan"], recipe["cold_start"])
    ram = transform_image(inverted, cold_plan)
    preserve_loader_green(recipe, inverted, green_binding, ram)
    return bytes(ram)


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dat",
        type=Path,
        default=root / "inputs" / "FWUP0021.DAT",
        help="Path to official FWUP0021.DAT",
    )
    parser.add_argument(
        "--assets",
        type=Path,
        default=root / "assets" / "loader",
        help="Path to clean-room loader assets",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=root / "build" / "recovery-card",
        help="Output directory for ffboot.bin and ffinit.bin",
    )
    parser.add_argument(
        "--fujimod-dir",
        type=Path,
        default=None,
        help="Path to upstream fujimod checkout or crates/recovery/assets directory (or set XP3_FUJIMOD_DIR)",
    )
    parser.add_argument(
        "--unpack-dir",
        type=Path,
        default=None,
        help="Optional output directory for unpacked firmware streams and regions",
    )
    parser.add_argument(
        "--unpack-stock-only",
        type=Path,
        default=None,
        help="Only verify FWUP0021.DAT and write unpacked stock RAM ffboot.bin to this path (no FFINIT build)",
    )
    args = parser.parse_args()

    if args.unpack_stock_only is not None:
        ram_bytes = unpack_stock_ffboot(args.dat, args.assets.parent.parent if args.assets.name == "loader" else root)
        args.unpack_stock_only.parent.mkdir(parents=True, exist_ok=True)
        args.unpack_stock_only.write_bytes(ram_bytes)
        print(json.dumps({"name": args.unpack_stock_only.name, "size": len(ram_bytes), "sha256": sha256(ram_bytes)}, indent=2))
        return

    recipe = json.loads((args.assets / "xpro3-200-recipe.json").read_text(encoding="utf-8"))
    if recipe.get("missing"):
        raise ValueError(f"Recipe has missing facts: {recipe['missing']}")

    green_binding = json.loads((args.assets / "xpro3-200-green-led.json").read_text(encoding="utf-8"))

    assets_dir = args.assets / "fujimod"
    loader_bin = resolve_fujimod_asset("sd-boot-v1-xp4-loader.generated.bin", args.fujimod_dir, root)
    loader_layout = json.loads(
        (assets_dir / "sd-boot-v1-xp4-loader.generated.json").read_text(encoding="utf-8")
    )

    source = args.dat.read_bytes()
    if len(source) != recipe["source_size"]:
        raise ValueError(f"Update size {len(source)} != expected {recipe['source_size']}")
    check_hash(source, recipe["source_sha256"], "FWUP0021.DAT")

    inverted = invert(source)
    cold_plan = make_cold_plan(inverted, recipe["plan"], recipe["cold_start"])
    ram = transform_image(inverted, cold_plan)
    preserve_loader_green(recipe, inverted, green_binding, ram)
    ram_bytes = bytes(ram)

    ffinit_bytes = build_ffinit(
        inverted,
        recipe["setup"],
        recipe["file_api"],
        ram_bytes,
        loader_bin,
        loader_layout,
    )

    args.output.mkdir(parents=True, exist_ok=True)
    out_files = [
        ("ffinit.bin", ffinit_bytes),
        ("ffboot.bin", ram_bytes),
    ]
    report = []
    for name, content in out_files:
        dest = args.output / name
        dest.write_bytes(content)
        report.append({"name": name, "size": len(content), "sha256": sha256(content)})

    if args.unpack_dir is not None:
        unpack_streams(inverted, recipe, args.unpack_dir, None)

    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
