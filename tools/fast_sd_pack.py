# SPDX-License-Identifier: GPL-2.0-only
"""Build a verified X-Pro3 v2.00 Fast-Read + Packed-Stage SD boot pair (RAM-only).

Combines:
- Upstream FujiMod XP4 FFINIT + Fast-Read loader templates (supplied externally
  via --fujimod-dir / XP3_FUJIMOD_DIR / inputs/fujimod/ for GPL-2.0 compliance;
  see assets/loader/fujimod/README.md),
- Clean-room GPL-2.0 early-LED ARM initializer assembled from source
  (assets/loader/early_led_arm.S), and
- gfx100s-fireware's GPL-2.0 packed-stage unpacker
  (assets/loader/gfx100s-fireware/packed_stage.S + packed-stage.bin).
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import zlib

from recovery_unpack import invert, read_source, resolve_fujimod_asset  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FUJIMOD_ASSETS = ROOT / "assets" / "loader" / "fujimod"
EARLY_LED_SRC = ROOT / "assets" / "loader" / "early_led_arm.S"
EARLY_LED_CATALOG = ROOT / "assets" / "loader" / "xpro3-200-green-led.json"
PACKED_STAGE_BIN = ROOT / "assets" / "loader" / "gfx100s-fireware" / "packed-stage.bin"
PACKED_STAGE_JSON = ROOT / "assets" / "loader" / "gfx100s-fireware" / "packed-stage.json"
FUJIMOD_RECIPE = ROOT / "assets" / "loader" / "xpro3-200-recipe.json"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_xpro3_config() -> dict:
    return json.loads(FUJIMOD_RECIPE.read_text("utf-8"))


def load_and_verify_dat(dat_path: Path, cfg: dict) -> bytes:
    """Strictly verify official X-Pro3 v2.00 FWUP0021.DAT size and SHA-256 before inverting."""
    raw_dat = dat_path.read_bytes()
    exp_size = cfg["source_size"]
    if len(raw_dat) != exp_size:
        raise ValueError(f"{dat_path.name} size mismatch: expected {exp_size} B, got {len(raw_dat)} B")
    actual_sha = sha256_bytes(raw_dat)
    exp_sha = cfg["source_sha256"]
    if actual_sha != exp_sha:
        raise ValueError(f"{dat_path.name} SHA-256 mismatch: expected {exp_sha}, got {actual_sha}")
    return invert(raw_dat)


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


def _read_elf32_symbols(elf_bytes: bytes) -> dict[str, int]:
    """Minimal pure-Python ELF32 little-endian symbol table reader."""
    if elf_bytes[:4] != b"\x7fELF" or elf_bytes[4] != 1 or elf_bytes[5] != 1:
        raise ValueError("Expected little-endian ELF32 object")
    e_shoff = struct.unpack_from("<I", elf_bytes, 0x20)[0]
    e_shentsize, e_shnum = struct.unpack_from("<HH", elf_bytes, 0x2E)
    sections = []
    for idx in range(e_shnum):
        off = e_shoff + idx * e_shentsize
        sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, sh_link, sh_info, sh_align, sh_entsize = (
            struct.unpack_from("<10I", elf_bytes, off)
        )
        sections.append((sh_type, sh_offset, sh_size, sh_link, sh_entsize))

    syms: dict[str, int] = {}
    for sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        if sh_type != 2 or sh_entsize == 0:  # SHT_SYMTAB
            continue
        _, str_off, str_size, _, _ = sections[sh_link]
        strtab = elf_bytes[str_off : str_off + str_size]
        for pos in range(sh_offset, sh_offset + sh_size, sh_entsize):
            st_name, st_value, _st_size, _st_info, _st_other, _st_shndx = struct.unpack_from(
                "<IIIBBH", elf_bytes, pos
            )
            if st_name == 0 or st_name >= len(strtab):
                continue
            end = strtab.find(b"\x00", st_name)
            if end < 0:
                end = len(strtab)
            name = strtab[st_name:end].decode("ascii", errors="ignore")
            if name:
                syms[name] = st_value
    return syms


def assemble_early_led_arm() -> tuple[bytes, dict[str, int]]:
    """Assemble clean-room assets/loader/early_led_arm.S via Zig into raw ARM code."""
    if not EARLY_LED_SRC.is_file():
        raise FileNotFoundError(f"Missing clean-room early LED source: {EARLY_LED_SRC}")
    zig = find_zig_exe()
    with tempfile.TemporaryDirectory(prefix="xp3_early_led_") as td:
        tmp = Path(td)
        obj = tmp / "early_led_arm.o"
        elf = tmp / "early_led_arm.elf"
        raw = tmp / "early_led_arm.bin"
        subprocess.run(
            [
                zig,
                "cc",
                "-target",
                "arm-freestanding-eabi",
                "-mcpu=cortex_a7",
                "-marm",
                "-c",
                str(EARLY_LED_SRC),
                "-o",
                str(obj),
            ],
            check=True,
        )
        subprocess.run(
            [
                zig,
                "ld.lld",
                "--image-base=0",
                "-Ttext=0",
                "-e",
                "early_led_entry",
                str(obj),
                "-o",
                str(elf),
            ],
            check=True,
        )
        subprocess.run([zig, "objcopy", "-O", "binary", str(elf), str(raw)], check=True)
        syms = _read_elf32_symbols(elf.read_bytes())
        prog = raw.read_bytes()

    if syms.get("early_led_entry") != 0:
        raise ValueError(f"early_led_entry must be at offset 0, got {syms.get('early_led_entry')}")
    cfg_off = syms["early_led_config"]
    res_off = syms["early_led_resume_target"]
    return prog, {"config": cfg_off, "resume_target": res_off, "capacity": 24}


class Xp4SdLoader:
    def __init__(self, xpro3_cfg: dict, fujimod_dir: Path | None = None):
        self.cfg = xpro3_cfg
        self.fujimod_dir = fujimod_dir
        self.layout = json.loads(
            (FUJIMOD_ASSETS / "sd-boot-v1-xp4-loader.generated.json").read_text("utf-8")
        )["ffinit"]
        self.symbols = self.layout["symbols"]

    @staticmethod
    def immediate(word: int, value: int) -> int:
        return (word & ~0x000F0FFF) | ((value & 0xF000) << 4) | (value & 0xFFF)

    @staticmethod
    def branch(site: int, target: int, link: bool = False) -> int:
        return (0xEB000000 if link else 0xEA000000) | (((target - site - 8) // 4) & 0xFFFFFF)

    def build_rom_init(self, inverted_dat: bytes, payload: bytes) -> bytearray:
        setup, api = self.cfg["setup"], self.cfg["file_api"]
        template = resolve_fujimod_asset("sd-boot-v1-xp4-loader.generated.bin", self.fujimod_dir, ROOT)
        prefix = inverted_dat[setup["dat_offset"] : setup["dat_offset"] + setup["active_size"]]
        if sha256_bytes(prefix) != setup["active_sha256"]:
            raise ValueError("XP4 setup.active SHA-256 mismatch")
        code = prefix[setup["code_offset"] : setup["code_offset"] + setup["code_size"]]
        if sha256_bytes(code) != setup["code_sha256"]:
            raise ValueError("XP4 setup.code SHA-256 mismatch")
        data_start = setup["code_offset"] + setup["code_size"]
        data = bytearray(prefix[data_start : setup["continuation_offset"]])

        base = api["load_address"]
        region = base + 0x4000
        data_address = region + self.symbols["ffinit_setup_data"]
        source_data = setup["flash_aperture"] + data_start
        update_end = setup["flash_aperture"] + len(inverted_dat) - setup["dat_offset"]

        for at in range(0, len(data), 4):
            val = struct.unpack_from("<I", data, at)[0]
            if setup["flash_aperture"] <= val < update_end:
                struct.pack_into("<I", data, at, data_address + val - source_data)

        suffix = template[
            self.layout["suffix"]["offset"] : self.layout["suffix"]["offset"] + self.layout["suffix"]["size"]
        ]
        size = 0x4000 + self.symbols["ffinit_setup_data"] + len(data) + len(suffix)
        output = bytearray(((size + 3) & ~3) + 16)
        output[: len(code)] = code
        text = self.layout["text"]
        output[0x4000 : 0x4000 + text["size"]] = template[text["offset"] : text["offset"] + text["size"]]

        for index in range(256):
            val = index
            for _ in range(8):
                val = (val >> 1) ^ (0xEDB88320 if (val & 1) else 0)
            struct.pack_into("<I", output, 0x4000 + self.symbols["ffinit_crc_table"] + index * 4, val)

        workspace = (len(payload) + 0xFFFF) & ~0xFFFF
        struct.pack_into(
            "<9I",
            output,
            0x4000 + self.symbols["ffinit_config"],
            0,
            len(payload),
            zlib.crc32(payload),
            workspace,
            api["mount"],
            api["open"],
            api["read"],
            api["close"],
            data_address,
        )

        header = 0x4000 + self.symbols["ffinit_boot_header"]
        output[header : header + 0x800] = prefix[:0x800]
        data_offset = 0x4000 + self.symbols["ffinit_setup_data"]
        output[data_offset : data_offset + len(data)] = data
        output[data_offset + len(data) : data_offset + len(data) + len(suffix)] = suffix

        stack = api["workspace"] & ~0xFFF
        for at, kind, value in self.layout["fixups"]:
            if value == -1:
                address = stack
            elif value == -2:
                address = base + 4
            else:
                shifted = value + len(data) - 4 if value >= self.symbols["ffinit_setup_data"] + 4 else value
                address = region + shifted
            location = 0x4000 + at
            old = struct.unpack_from("<I", output, location)[0]
            new = address if kind == 2 else self.immediate(old, address if kind == 43 else address >> 16)
            struct.pack_into("<I", output, location, new)

        for at in range(0, len(code) - 4, 4):
            low, high = struct.unpack_from("<2I", code, at)
            if (
                low >> 28 == high >> 28
                and (low & 0x0FF00000) == 0x03000000
                and (high & 0x0FF00000) == 0x03400000
                and ((low >> 12) & 15) == ((high >> 12) & 15)
            ):
                val = ((low >> 4 & 0xF000) | (low & 0xFFF)) | (((high >> 4 & 0xF000) | (high & 0xFFF)) << 16)
                if setup["flash_aperture"] <= val < update_end:
                    relocated = data_address + val - source_data
                    struct.pack_into(
                        "<2I",
                        output,
                        at,
                        self.immediate(low, relocated),
                        self.immediate(high, relocated >> 16),
                    )

        struct.pack_into("<I", output, 0, self.branch(0, 0x4000 + self.symbols["ffinit_entry"]))
        struct.pack_into("<I", output, 0xA0, region + self.symbols["ffinit_dram_ready"])
        return output

    def install_fast_reader(self, init: bytearray, packed_stage: dict | None) -> bytearray:
        layout = json.loads(
            (FUJIMOD_ASSETS / "sd-boot-v1-xp4-sd-card-fast-read.generated.json").read_text("utf-8")
        )
        api = self.cfg["file_api"]
        base, offset = api["load_address"], 0x2000
        symbols = {key: base + offset + value for key, value in layout["symbols"].items()}
        program = bytearray(
            resolve_fujimod_asset("sd-boot-v1-xp4-sd-card-fast-read.generated.bin", self.fujimod_dir, ROOT)
        )

        for at in layout["fixups"]:
            val = struct.unpack_from("<I", program, at)[0]
            struct.pack_into("<I", program, at, base + offset + val)

        native = {key: base + 0x4000 + value for key, value in self.symbols.items()}
        config = layout["symbols"]["sd_card_fast_read_config"]
        cfg_off = 0x4000 + self.symbols["ffinit_config"]
        workspace = struct.unpack_from("<I", init, cfg_off + 12)[0]
        struct.pack_into("<I", init, cfg_off + 24, symbols["sd_card_fast_read"])
        struct.pack_into(
            "<5I",
            program,
            config,
            0xFFFC4000,
            api["read"],
            workspace + 0x1000,
            native["ffinit_crc_table"],
            native["ffinit_config"] + 8,
        )
        for name, target in [
            ("sd_card_fast_read_ffinit_load", "ffinit_load"),
            ("sd_card_fast_read_ffinit_enter_ram", "ffinit_enter_ram"),
        ]:
            struct.pack_into("<I", program, layout["symbols"][name], native[target])

        for start, stop, target, replacement, link in [
            ("ffinit_dram_ready", "ffinit_resume_setup", "ffinit_load", "sd_card_fast_read_entry", False),
            ("ffinit_load", "ffinit_entry", "ffinit_enter_ram", "sd_card_fast_read_enter_ram", True),
        ]:
            site = next(
                at
                for at in range(native[start] - base, native[stop] - base, 4)
                if struct.unpack_from("<I", init, at)[0] == self.branch(base + at, native[target], link)
            )
            struct.pack_into("<I", init, site, self.branch(base + site, symbols[replacement], link))

        site = native["ffinit_crc32"] - base
        struct.pack_into("<I", init, site, self.branch(base + site, symbols["sd_card_fast_read_crc32"]))
        if packed_stage:
            struct.pack_into(
                "<4I",
                program,
                config + 20,
                packed_stage["address"],
                packed_stage["header"],
                packed_stage["records"],
                packed_stage["size"],
            )
        init[offset : offset + len(program)] = program
        return init

    def install_early_led(self, init: bytearray, inverted_dat: bytes) -> bytearray:
        """Install clean-room early_led_arm.S into FFINIT so green LED turns on at t=0.05s."""
        binding = json.loads(EARLY_LED_CATALOG.read_text("utf-8"))
        proofs = []
        for p in binding["proofs"]:
            src = read_source(inverted_dat, p["source"], "early_led")
            span = src[p["offset"] : p["offset"] + p["size"]]
            if sha256_bytes(span) != p["sha256"]:
                raise ValueError("early_led proof SHA-256 mismatch")
            proofs.append(span)

        stride, id_at, gpio_base = 20, 4, 0xFFF41000
        pair = proofs[0]
        pads = []
        for off in (0, stride):
            row = pair[off : off + stride]
            ident, pol = struct.unpack_from("<II", row, id_at)
            pads.append((ident >> 16, ident & 0xFFFF, pol))

        port_map = {p["port"]: p["proof"] for p in binding["initialization"]["ports"]}
        writes: list[tuple[int, int, int]] = []
        for index in (1, 0):
            port, pin, pol = pads[index]
            fields = proofs[port_map[port]]
            ext, mux0, mux1, ctrl, drct, dval = struct.unpack_from("<6I", fields, 0)
            bit = 1 << pin
            mux_mask = 3 << (2 * (pin % 8))
            gpio = gpio_base + port * 64
            high = pol if index == 0 else 1 - pol
            writes.extend([
                (gpio + 24, 3 << (2 * pin), 0),
                (gpio + 12 + 4 * (pin // 8), 0, mux_mask << 16),
                (gpio + 8, 0, (bit << 16) | (ctrl & bit)),
                (gpio, 0, (bit << 16) | (high << pin)),
                (gpio + 4, 0, (bit << 16) | bit),
            ])

        api = self.cfg["file_api"]
        base = api["load_address"]
        start = 0x4000 + self.symbols["ffinit_entry"]
        stop = 0x4000 + self.symbols["ffinit_dram_ready"]
        prep = self.symbols["ffinit_prepare"]
        calls = []
        for site in range(start, stop, 4):
            w = struct.unpack_from("<I", init, site)[0]
            if (w >> 24) == 0xEA:
                delta = ((w & 0xFFFFFF) - (0x1000000 if (w & 0x800000) else 0)) << 2
                if (site - 0x4000) + 8 + delta == prep:
                    calls.append(site)
        if len(calls) != 1:
            raise ValueError(f"Expected 1 ffinit_prepare call, found {calls}")
        entry_site = calls[0]

        raw_prog, layout = assemble_early_led_arm()
        prog = bytearray(raw_prog)
        if len(writes) > layout["capacity"]:
            raise ValueError(f"early_led write count {len(writes)} exceeds capacity {layout['capacity']}")

        # Place early_led inside the unused 0x3438..0x4000 zero gap so FFINIT keeps exact 40,808 B (< 40 KiB)
        at = 0x3600
        if at + len(prog) > 0x4000 or any(init[at : at + len(prog)]):
            raise ValueError(f"early_led zero cave {at:#x}..{at + len(prog):#x} is occupied")

        cfg_off = layout["config"]
        struct.pack_into("<I", prog, cfg_off, len(writes))
        for i, (addr, clr, val) in enumerate(writes):
            struct.pack_into("<3I", prog, cfg_off + 4 + i * 12, addr, clr, val)
        struct.pack_into("<I", prog, layout["resume_target"], base + 0x4000 + prep)

        out = bytearray(init)
        out[at : at + len(prog)] = prog
        struct.pack_into("<I", out, entry_site, self.branch(base + entry_site, base + at))
        return out


def pack_ffboot_zero_pages(init: bytearray, raw: bytes, ffinit_cfg_symbol: int) -> tuple[bytearray, bytearray, dict]:
    program = PACKED_STAGE_BIN.read_bytes()
    layout = json.loads(PACKED_STAGE_JSON.read_text("utf-8"))
    image = raw + bytes((-len(raw)) % 4096)
    prefix = 0x40000
    count = (len(image) - prefix) // 4096

    def pages(span: tuple[int, int]) -> list[tuple[int, bool]]:
        return [(at, any(image[at : at + 4096])) for at in range(*span, 4096)]

    spans = [(prefix + count * i // 4 * 4096, prefix + count * (i + 1) // 4 * 4096) for i in range(4)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = list(pool.map(pages, spans))

    runs: list[list] = []
    for address, nonzero in (row for group in groups for row in group):
        if runs and runs[-1][2] == nonzero and runs[-1][0] + runs[-1][1] == address:
            runs[-1][1] += 4096
        else:
            runs.append([address, 4096, nonzero])

    packed = bytearray(image[:prefix])
    copies, zeros = [], []
    for address, size, nonzero in runs:
        if not nonzero:
            zeros.append((address, size))
            continue
        source = len(packed)
        packed.extend(image[address : address + size])
        delta = address - source
        if delta:
            end = size
            while end:
                chunk = min(end, delta)
                end -= chunk
                copies.append((address + end, source + end, chunk))
    copies.sort(reverse=True)

    header, records = layout["header"], layout["records"]
    stage = bytearray(program[:records])
    stage.extend(b"".join(struct.pack("<3I", *row) for row in copies))
    stage.extend(b"".join(struct.pack("<2I", *row) for row in zeros))
    stage.extend(bytes((-len(stage)) % 32))
    if len(stage) > 0x2000:
        raise ValueError(f"Packed stage exceeded 8 KiB ({len(stage)} B)")

    origin = next(at for at in range(0x1000, prefix - 0x2000, 0x1000) if not any(image[at : at + 0x2000]))
    continuation = struct.unpack_from("<I", raw, 0x20)[0]
    cfg_off = 0x4000 + ffinit_cfg_symbol
    workspace = struct.unpack_from("<I", init, cfg_off + 12)[0]
    struct.pack_into(
        "<8I",
        stage,
        header,
        workspace + 0x6000,
        len(stage),
        origin,
        continuation,
        0x20,
        continuation,
        len(copies),
        len(zeros),
    )
    packed[origin : origin + len(stage)] = stage
    struct.pack_into("<I", packed, 0x20, origin)
    struct.pack_into("<2I", init, cfg_off + 4, len(packed), zlib.crc32(packed))
    info = {
        "address": origin,
        "header": header,
        "records": records,
        "size": len(stage),
        "raw_bytes": len(raw),
        "packed_bytes": len(packed),
        "copy_records": len(copies),
        "zero_records": len(zeros),
        "continuation": continuation,
        "workspace_scratch": workspace + 0x6000,
    }
    return init, packed, info


def build_rom_pair(
    dat_path: Path,
    raw_ffboot: bytes,
    out_dir: Path,
    fujimod_dir: Path | None = None,
) -> dict:
    """Build X-Pro3 hardware-proven SdCardRead::Rom pair (uncompressed FFBOOT + pure Boot ROM FFINIT + early_led)."""
    cfg = load_xpro3_config()
    inverted = load_and_verify_dat(dat_path, cfg)
    loader = Xp4SdLoader(cfg, fujimod_dir=fujimod_dir)
    rom_init = loader.build_rom_init(inverted, raw_ffboot)
    rom_init = loader.install_early_led(rom_init, inverted)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "FFINIT.BIN").write_bytes(rom_init)
    (out_dir / "FFBOOT.BIN").write_bytes(raw_ffboot)
    manifest = {
        "model": "X-Pro3",
        "firmware": "2.00",
        "mode": "rom_ram_only",
        "early_led": True,
        "early_led_source": "assets/loader/early_led_arm.S",
        "ffinit_bytes": len(rom_init),
        "ffinit_sha256": sha256_bytes(bytes(rom_init)),
        "ffboot_bytes": len(raw_ffboot),
        "ffboot_sha256": sha256_bytes(raw_ffboot),
    }
    (out_dir / "fast_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def build_fast_pair(
    dat_path: Path,
    raw_ffboot: bytes,
    out_dir: Path,
    fujimod_dir: Path | None = None,
) -> dict:
    cfg = load_xpro3_config()
    inverted = load_and_verify_dat(dat_path, cfg)
    loader = Xp4SdLoader(cfg, fujimod_dir=fujimod_dir)
    rom_init = loader.build_rom_init(inverted, raw_ffboot)
    rom_hash = sha256_bytes(bytes(rom_init))

    init, packed_ffboot, stage_info = pack_ffboot_zero_pages(
        bytearray(rom_init), raw_ffboot, loader.symbols["ffinit_config"]
    )
    fast_init = loader.install_fast_reader(init, stage_info)
    fast_init = loader.install_early_led(fast_init, inverted)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "FFINIT.BIN").write_bytes(fast_init)
    (out_dir / "FFBOOT.BIN").write_bytes(packed_ffboot)
    manifest = {
        "model": "X-Pro3",
        "firmware": "2.00",
        "mode": "fast_packed_ram_only",
        "early_led": True,
        "early_led_source": "assets/loader/early_led_arm.S",
        "rom_init_bytes": len(rom_init),
        "rom_init_sha256": rom_hash,
        "ffinit_bytes": len(fast_init),
        "ffinit_sha256": sha256_bytes(bytes(fast_init)),
        "ffboot_bytes": len(packed_ffboot),
        "ffboot_sha256": sha256_bytes(bytes(packed_ffboot)),
        "packed_stage": stage_info,
    }
    (out_dir / "fast_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("fast", "rom"), default="fast", help="SD boot packing mode (fast or rom)")
    ap.add_argument("--dat", type=Path, default=ROOT / "inputs" / "FWUP0021.DAT")
    ap.add_argument("--base", type=Path, default=ROOT / "build" / "recovery-card" / "ffboot.bin")
    ap.add_argument("--out", type=Path, default=ROOT / "build" / "fast-stock-sd")
    ap.add_argument(
        "--fujimod-dir",
        type=Path,
        default=None,
        help="Path to upstream fujimod checkout or crates/recovery/assets directory (or set XP3_FUJIMOD_DIR)",
    )
    args = ap.parse_args()

    raw_ffboot = args.base.read_bytes()
    if args.mode == "rom":
        manifest = build_rom_pair(args.dat, raw_ffboot, args.out, fujimod_dir=args.fujimod_dir)
    else:
        manifest = build_fast_pair(args.dat, raw_ffboot, args.out, fujimod_dir=args.fujimod_dir)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
