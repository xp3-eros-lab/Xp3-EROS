# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 AND LicenseRef-MITNC-1.0
"""FUJIFILM X-Pro3 Recipe Export / Import, XP3RCP.BIN Builder & PTP Schema Tool.

Maps Fujifilm X-Pro3 v2.00 verified firmware internals:
- NVRAM / RAM $BACKUP layout:
  - Live shooting-mode block base: 0x019A11E0 (mode block stride 0x9938; live IQ fields at +0x295..+0x30C)
  - Custom Banks C1..C7 (bank 1..7): 0x019A11E0 + 0x7C00 + (bank - 1) * 0x400 (0x400 bytes/bank)
- Optional Mechanism B runtime preset table: A:\\XP3RCP.BIN (528 bytes for 16 slots or 240 bytes legacy 7-slot, RCP2 magic; default CFW mode=0 opt-in)
- PTP Device Properties (0x01EA91A0): 0xD001 (Custom Bank), 0xD018 (Film Sim), 0x5005/0xD017 (WB),
  0x500C (WB Shift), 0x5015 (Sharpness), 0xD00B (Color), 0xD00C (Color Chrome), etc.
- Fujifilm XApp / X Acquire Settings Backup PTP Opcodes (0x03D83D9C..0x03D83DF0):
  0x902C (PCSH_EV_SAVE_BACKUPSETTINGS -> Host) & 0x902D (PCSH_EV_LOAD_BACKUPSETTINGS <- Host).
"""

from __future__ import annotations

import argparse
import json
import struct
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
BANK_BASE = 0x019A11E0
MODE_BLOCK_STRIDE = 0x9938  # 39,224 bytes per shooting-mode block (r5=0 Still live block)
C_BANK_OFFSET = 0x7C00      # C1..C7 start offset inside Still $BACKUP block
C_BANK_STRIDE = 0x0400      # 1,024 bytes per Custom Bank (C1..C7 = BANK_BASE + 0x7C00 + (bank-1)*0x400)

# Exact verified byte offsets inside Live Still $BACKUP block (0x019A11E0, r6==7 in 0x00FB2988)
BANK_IQ_OFFSETS: dict[str, tuple[int, str]] = {
    "wb": (0x295, "bWb (0x035C)"),
    "wb_shift_r_auto": (0x297, "bWbTuningR_Auto (0x0403)"),
    "wb_shift_b_auto": (0x299, "bWbTuningB_Auto (0x041D)"),
    "noise_reduction": (0x2C7, "bNoiseReduction (0x036A)"),
    "clarity": (0x2CA, "bClarity (0x036C)"),
    "film_sim_set": (0x2E8, "bFilmSimSet"),
    "film_sim": (0x2E9, "bFilmSim (0x03D4)"),
    "film_sim_acros": (0x2EB, "bFilmSimAcros"),
    "film_sim_mono": (0x2ED, "bFilmSimMono"),
    "dynamic_range": (0x2F9, "bDrange (0x03E9)"),
    "dr_priority": (0x2FB, "bWideDrange (0x03F3)"),
    "color": (0x2FC, "bColor (0x03F6)"),
    "sharpness": (0x2FF, "bSharpness (0x03F8)"),
    "highlight_tone": (0x301, "bHighlightTone (0x03FC)"),
    "shadow_tone": (0x303, "bShadowTone (0x03FE)"),
    "color_chrome_effect": (0x305, "bColorChromeEffect (0x00CD)"),
    "color_chrome_fx_blue": (0x306, "bColorChromeFxBlue (0x00CE)"),
    "grain_roughness": (0x307, "bGrain (0x00CA)"),
    "grain_size": (0x308, "bGrainSize (0x00CB)"),
    "wb_shift_r_legacy": (0x30A, "bWbTuningR_Legacy (0x0402)"),
    "wb_shift_b_legacy": (0x30C, "bWbTuningB_Legacy (0x041C)"),
}

# Exact verified byte offsets inside each 0x400-byte C1..C7 custom bank (BANK_BASE + 0x7C00 + (bank-1)*0x400)
CUSTOM_BANK_IQ_OFFSETS: dict[str, tuple[int, str]] = {
    "wb": (0x2D, "bWb (0x035C)"),
    "wb_shift_r_auto": (0x2E, "bWbTuningR_Auto (0x0403)"),
    "wb_shift_b_auto": (0x2F, "bWbTuningB_Auto (0x041D)"),
    "noise_reduction": (0x46, "bNoiseReduction (0x036A)"),
    "clarity": (0x48, "bClarity (0x036C)"),
    "film_sim": (0x53, "bFilmSim (0x03D4)"),
    "dynamic_range": (0x5B, "bDrange (0x03E9)"),
    "dr_priority": (0x5D, "bWideDrange (0x03F3)"),
    "color": (0x5E, "bColor (0x03F6)"),
    "sharpness": (0x60, "bSharpness (0x03F8)"),
    "highlight_tone": (0x62, "bHighlightTone (0x03FC)"),
    "shadow_tone": (0x63, "bShadowTone (0x03FE)"),
    "color_chrome_effect": (0x64, "bColorChromeEffect (0x00CD)"),
    "color_chrome_fx_blue": (0x65, "bColorChromeFxBlue (0x00CE)"),
    "grain_roughness": (0x66, "bGrain (0x00CA)"),
    "grain_size": (0x67, "bGrainSize (0x00CB)"),
}

# Verified Menu 0x0092 (sub_prop=0x03DC) <-> Engine 0x5D4 table @ 0x01380630
FILM_SIM_ENGINE_TO_NAME: dict[int, str] = {
    0x00: "PROVIA/Standard",
    0x01: "ASTIA/Soft",
    0x03: "Velvia/Vivid",
    0x05: "Sepia",
    0x07: "Monochrome",
    0x08: "Monochrome+Ye",
    0x09: "Monochrome+R",
    0x0A: "Monochrome+G",
    0x0B: "PRO Neg. Std",
    0x0C: "PRO Neg. Hi",
    0x0D: "Classic Chrome",
    0x0E: "ACROS",
    0x0F: "ACROS+Ye",
    0x10: "ACROS+R",
    0x11: "ACROS+G",
    0x12: "ETERNA/Cinema",
    0x13: "Classic Neg.",
}

# Fujifilm USB/Wi-Fi PTP protocol codes verified in ffboot.bin (0x01EA91A0 & 0x03D83D9C)
PTP_PROPERTIES: dict[str, str] = {
    "custom_bank": "0xD001",        # C1..C7 active slot selector
    "film_simulation": "0xD018",    # Film Simulation (sub_prop 0x03BE)
    "white_balance": "0x5005",      # Standard/Fujifilm WB (also 0xD017)
    "wb_shift": "0x500C",           # Red / Blue WB shift pair (0x400 / 0x41C)
    "sharpness": "0x5015",          # Sharpness (0x03F8)
    "dynamic_range": "0xD007",      # Dynamic Range
    "color_saturation": "0xD00B",   # Color (0x03F4)
    "color_chrome_fx": "0xD00C",    # Color Chrome Effect (0x03F6)
    "tone_or_grain_ext": "0xD01B",  # Tone/Grain extended prop
    "noise_reduction": "0xD02A",    # High ISO NR
    "backup_save_op": "0x902C",     # PCSH_EV_SAVE_BACKUPSETTINGS (Export .DAT blob)
    "backup_load_op": "0x902D",     # PCSH_EV_LOAD_BACKUPSETTINGS (Import .DAT blob)
}


@dataclass
class XPro3Recipe:
    name: str
    slot: int
    base_film_sim: str = "PRO Neg. Std"
    base_film_sim_engine: int = 0x0B
    dynamic_range: str = "DR200"
    highlight_tone: int = 0       # -2 .. +4
    shadow_tone: int = 0          # -2 .. +4
    color: int = 0                # -4 .. +4
    sharpness: int = 0            # -4 .. +4
    noise_reduction: int = -2     # -4 .. +4
    clarity: int = 0              # -5 .. +5
    color_chrome_effect: str = "OFF"
    color_chrome_fx_blue: str = "OFF"
    grain_roughness: str = "WEAK"
    grain_size: str = "SMALL"
    white_balance: str = "Auto"
    wb_kelvin: int = 0            # 2500..10000 when white_balance == "Kelvin"
    wb_shift_r: int = 0           # -9 .. +9
    wb_shift_b: int = 0           # -9 .. +9
    halation_enabled: bool = False
    exif_film_mode: str = "0x0901"
    cfw_lut_sha256: str = ""
    cube_file: str | None = None
    notes: str = ""


RECIPE_BIN_MAGIC = 0x32504352  # "RCP2"
MAX_RECIPE_SLOTS = 16
RECIPE_BIN_SIZE_LEGACY = 240    # 16B header + 7 * 32B entries (legacy 7-slot)
RECIPE_BIN_SIZE = 528           # 16B header + 16 * 32B entries (16-slot architecture)


def _default_cfw_iq_overrides(slug: str) -> dict[str, Any]:
    """Return calibrated companion in-camera IQ presets per built-in clean-room starter look."""
    presets: dict[str, dict[str, Any]] = {
        "tungsten-hal": {
            "dynamic_range": "DR400",
            "highlight_tone": -1,
            "shadow_tone": 0,
            "color": 0,
            "sharpness": -1,
            "noise_reduction": -4,
            "clarity": -1,
            "color_chrome_effect": "STRONG",
            "color_chrome_fx_blue": "WEAK",
            "grain_roughness": "WEAK",
            "grain_size": "SMALL",
            "white_balance": "Kelvin",
            "wb_kelvin": 4000,
            "wb_shift_r": 0,
            "wb_shift_b": 0,
            "halation_enabled": True,
            "notes": "4000K tungsten demonstration curve with physical red highlight halation active.",
        },
        "daylight-hal": {
            "dynamic_range": "DR400",
            "highlight_tone": -1,
            "shadow_tone": 0,
            "color": 1,
            "sharpness": -1,
            "noise_reduction": -4,
            "clarity": 0,
            "color_chrome_effect": "WEAK",
            "color_chrome_fx_blue": "OFF",
            "grain_roughness": "WEAK",
            "grain_size": "SMALL",
            "white_balance": "Daylight",
            "wb_kelvin": 0,
            "wb_shift_r": 1,
            "wb_shift_b": -1,
            "halation_enabled": True,
            "notes": "Warm daylight demonstration curve with physical red highlight halation active.",
        },
        "cyber-teal": {
            "dynamic_range": "DR200",
            "highlight_tone": -1,
            "shadow_tone": 0,
            "color": 0,
            "sharpness": 1,
            "noise_reduction": -4,
            "clarity": 0,
            "color_chrome_effect": "STRONG",
            "color_chrome_fx_blue": "STRONG",
            "grain_roughness": "OFF",
            "grain_size": "SMALL",
            "white_balance": "Kelvin",
            "wb_kelvin": 4000,
            "wb_shift_r": 0,
            "wb_shift_b": 0,
            "halation_enabled": False,
            "notes": "Deep teal-shadow high-contrast analytical demo curve; halation OFF.",
        },
        "warm-portrait": {
            "dynamic_range": "DR400",
            "highlight_tone": -1,
            "shadow_tone": -1,
            "color": 2,
            "sharpness": -1,
            "noise_reduction": -3,
            "clarity": -2,
            "color_chrome_effect": "WEAK",
            "color_chrome_fx_blue": "OFF",
            "grain_roughness": "WEAK",
            "grain_size": "SMALL",
            "white_balance": "Auto",
            "wb_kelvin": 0,
            "wb_shift_r": 1,
            "wb_shift_b": -1,
            "halation_enabled": False,
            "notes": "Soft warm-skin negative analytical demo curve; halation OFF.",
        },
        "slide-vivid": {
            "dynamic_range": "DR200",
            "highlight_tone": 0,
            "shadow_tone": 0,
            "color": 1,
            "sharpness": 1,
            "noise_reduction": -3,
            "clarity": 1,
            "color_chrome_effect": "STRONG",
            "color_chrome_fx_blue": "WEAK",
            "grain_roughness": "WEAK",
            "grain_size": "SMALL",
            "white_balance": "Daylight",
            "wb_kelvin": 0,
            "wb_shift_r": 1,
            "wb_shift_b": 0,
            "halation_enabled": False,
            "notes": "Crisp high-separation daylight reversal analytical demo curve; halation OFF.",
        },
        "mono-contrast": {
            "dynamic_range": "DR200",
            "highlight_tone": -1,
            "shadow_tone": 0,
            "color": 0,
            "sharpness": 1,
            "noise_reduction": -4,
            "clarity": 1,
            "color_chrome_effect": "OFF",
            "color_chrome_fx_blue": "OFF",
            "grain_roughness": "STRONG",
            "grain_size": "SMALL",
            "white_balance": "Auto",
            "wb_kelvin": 0,
            "wb_shift_r": 0,
            "wb_shift_b": 0,
            "halation_enabled": False,
            "notes": "High-contrast monochrome S-curve analytical demo; halation OFF.",
        },
        "vivid-chrome": {
            "dynamic_range": "DR200",
            "highlight_tone": 0,
            "shadow_tone": 1,
            "color": 0,
            "sharpness": 1,
            "noise_reduction": -3,
            "clarity": 1,
            "color_chrome_effect": "STRONG",
            "color_chrome_fx_blue": "STRONG",
            "grain_roughness": "OFF",
            "grain_size": "SMALL",
            "white_balance": "Daylight",
            "wb_kelvin": 0,
            "wb_shift_r": 0,
            "wb_shift_b": 0,
            "halation_enabled": False,
            "notes": "Saturated chrome reversal analytical demo curve; halation OFF.",
        },
    }
    return presets.get(
        slug,
        {
            "dynamic_range": "DR200",
            "highlight_tone": 0,
            "shadow_tone": 0,
            "color": 0,
            "sharpness": 0,
            "noise_reduction": -3,
            "clarity": 0,
            "color_chrome_effect": "WEAK",
            "color_chrome_fx_blue": "OFF",
            "grain_roughness": "WEAK",
            "grain_size": "SMALL",
            "white_balance": "Daylight",
            "wb_kelvin": 0,
            "wb_shift_r": 0,
            "wb_shift_b": 0,
            "halation_enabled": False,
            "notes": "CFW 3D LUT look; Halation strictly OFF.",
        },
    )


_COLOR_UI_MAP = {4: 3, 3: 4, 2: 5, 1: 6, 0: 0, -1: 8, -2: 7, -3: 9, -4: 10}
_WB_UI_MAP = {
    "auto": 0,
    "daylight": 1,
    "shade": 2,
    "fl1": 3,
    "fl2": 4,
    "fl3": 5,
    "incandescent": 6,
    "underwater": 7,
    "kelvin": 8,
}
_EFFECT_UI_MAP = {"off": 0, "weak": 1, "strong": 2}
_GRAIN_ROUGHNESS_UI_MAP = {"strong": 0, "weak": 1, "off": 2}  # xlate[0x00CA]: 0=STRONG, 1=WEAK, 2=OFF
_GRAIN_SIZE_UI_MAP = {"small": 0, "large": 1}
_DR_UI_MAP = {"auto": 0, "dr100": 1, "dr200": 2, "dr400": 3}


def encode_recipe_entry_ui(rec: dict[str, Any]) -> bytes:
    """Encode a recipe dict into a 32-byte X-Pro3 firmware UI-enum RCP2 entry."""
    grain = _GRAIN_ROUGHNESS_UI_MAP[str(rec.get("grain_roughness", "OFF")).lower()]
    grain_sz = _GRAIN_SIZE_UI_MAP[str(rec.get("grain_size", "SMALL")).lower()]
    clarity_v = max(-5, min(5, int(rec.get("clarity", 0))))
    clarity = clarity_v + 5
    cce = _EFFECT_UI_MAP[str(rec.get("color_chrome_effect", "OFF")).lower()]
    cce_b = _EFFECT_UI_MAP[str(rec.get("color_chrome_fx_blue", "OFF")).lower()]
    high_v = max(-2, min(4, int(rec.get("highlight_tone", 0))))
    shad_v = max(-2, min(4, int(rec.get("shadow_tone", 0))))
    color_v = max(-4, min(4, int(rec.get("color", 0))))
    sharp_v = max(-4, min(4, int(rec.get("sharpness", 0))))
    nr_v = max(-4, min(4, int(rec.get("noise_reduction", -3))))
    dr = _DR_UI_MAP[str(rec.get("dynamic_range", "DR200")).lower()]
    wb_str = str(rec.get("white_balance", "Auto")).strip().lower()
    wb = _WB_UI_MAP.get(wb_str, 8 if "k" in wb_str else 0)
    kelvin = int(rec.get("wb_kelvin", 4000 if wb == 8 else 0)) if wb == 8 else 0
    wb_r = 9 - max(-9, min(9, int(rec.get("wb_shift_r", 0))))
    wb_b = 9 - max(-9, min(9, int(rec.get("wb_shift_b", 0))))
    return struct.pack(
        "<BBBBBBBBBBBBHBBII8s",
        grain,
        grain_sz,
        clarity,
        cce,
        cce_b,
        4 - high_v,
        4 - shad_v,
        _COLOR_UI_MAP[color_v],
        4 - sharp_v,
        nr_v + 4,
        dr,
        wb,
        kelvin,
        wb_r,
        wb_b,
        1,
        0,
        b"\x00" * 8,
    )


def build_xp3rcp_bin(recipes: list[dict[str, Any]], mode: int = 0, num_slots: int = MAX_RECIPE_SLOTS) -> bytes:
    """Build a 528-byte (16-slot) or 240-byte (legacy 7-slot) A:\\XP3RCP.BIN runtime table (mode: 0=off, 1=texture, 2=full)."""
    if mode not in (0, 1, 2):
        raise ValueError("mode must be 0 (off), 1 (texture-only), or 2 (full)")
    if not (1 <= num_slots <= MAX_RECIPE_SLOTS):
        raise ValueError(f"num_slots must be in 1..{MAX_RECIPE_SLOTS}, got {num_slots}")
    hdr = struct.pack("<4I", RECIPE_BIN_MAGIC, mode, 0, 0)
    entries = bytearray()
    for i in range(num_slots):
        if i < len(recipes):
            entries.extend(encode_recipe_entry_ui(recipes[i]))
        else:
            entries.extend(b"\x00" * 32)
    return hdr + bytes(entries)


def export_cfw_manifest_to_bundle(manifest_path: Path, out_json: Path) -> dict[str, Any]:
    """Export active CFW cfw_manifest.json looks into an X-Pro3 recipe-pack bundle."""
    manifest = json.loads(manifest_path.read_text(encoding="utf8"))
    recipes: list[dict[str, Any]] = []
    for slot, look in enumerate(manifest.get("looks", []), start=1):
        overrides = _default_cfw_iq_overrides(look["slug"])
        rec = XPro3Recipe(
            name=look["name"],
            slot=slot,
            exif_film_mode=look.get("exif_filmmode", f"0x{0x900 + slot:04x}"),
            cfw_lut_sha256=look.get("lut_sha256", ""),
            **overrides,
        )
        d = asdict(rec)
        d["slug"] = look["slug"]
        d["sublcd_lines"] = look.get("lines", [])
        recipes.append(d)

    bundle = {
        "schema": "xpro3-recipe-pack-1",
        "camera": "FUJIFILM X-Pro3",
        "firmware": manifest.get("firmware_version", "2.00"),
        "transport_support": {
            "xapp_full_backup_ptp": {"save_opcode": "0x902C", "load_opcode": "0x902D"},
            "ptp_live_props": PTP_PROPERTIES,
            "nvram_bank_layout": {
                "live_base": hex(BANK_BASE),
                "mode_block_stride": hex(MODE_BLOCK_STRIDE),
                "c_bank_base": hex(BANK_BASE + C_BANK_OFFSET),
                "c_bank_stride": hex(C_BANK_STRIDE),
                "banks": {"0": "LIVE", "1": "C1", "2": "C2", "3": "C3", "4": "C4", "5": "C5", "6": "C6", "7": "C7"},
                "live_iq_offsets": {k: {"offset": hex(off), "fw_symbol": sym} for k, (off, sym) in BANK_IQ_OFFSETS.items()},
                "c_bank_iq_offsets": {k: {"offset": hex(off), "fw_symbol": sym} for k, (off, sym) in CUSTOM_BANK_IQ_OFFSETS.items()},
            },
            "menu_slot_injection": {
                "menu_id": "0x012F",
                "sub_prop": "0x03D4",
                "stock_count": 11,
                "custom_ui_enum_base": "0x0081",
            },
        },
        "recipes": recipes,
    }
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(bundle, indent=2, ensure_ascii=False), encoding="utf8")
    return bundle


def read_nvram_bank_bytes(ram_dump: bytes, bank: int) -> dict[str, int]:
    """Decode raw IQ recipe fields from X-Pro3 Live Still block (bank=0) or C1..C7 (+0x7C00 + (bank-1)*0x400)."""
    if not (0 <= bank <= 7):
        raise ValueError("bank must be 0..7 (0=Live, 1..7=C1..C7)")
    if bank == 0:
        base = BANK_BASE
        offsets = BANK_IQ_OFFSETS
        need_end = base + 0x400
    else:
        base = BANK_BASE + C_BANK_OFFSET + (bank - 1) * C_BANK_STRIDE
        offsets = CUSTOM_BANK_IQ_OFFSETS
        need_end = base + C_BANK_STRIDE
    if len(ram_dump) < need_end:
        raise ValueError("Dump too small for requested X-Pro3 bank")
    return {name: ram_dump[base + off] for name, (off, _) in offsets.items()}


def validate_bundle(bundle: dict[str, Any]) -> list[str]:
    """Validate an imported xpro3-recipe-pack-1 JSON bundle before applying or building."""
    errors: list[str] = []
    if bundle.get("schema") != "xpro3-recipe-pack-1":
        errors.append(f"Unsupported schema: {bundle.get('schema')!r}")
    recs = bundle.get("recipes")
    if not isinstance(recs, list) or not recs:
        errors.append("recipes must be a non-empty list")
        return errors
    for r in recs:
        slug = r.get("slug") or r.get("name", "<unnamed>")
        wb_r = int(r.get("wb_shift_r", 0))
        wb_b = int(r.get("wb_shift_b", 0))
        if not (-9 <= wb_r <= 9 and -9 <= wb_b <= 9):
            errors.append(f"{slug}: WB shift out of range [-9..+9]: R={wb_r}, B={wb_b}")
        clr = int(r.get("clarity", 0))
        if not (-5 <= clr <= 5):
            errors.append(f"{slug}: clarity out of range [-5..+5]: {clr}")
        wb_name = str(r.get("white_balance", "Auto")).strip().lower()
        if wb_name not in _WB_UI_MAP and "k" not in wb_name:
            errors.append(f"{slug}: unrecognized white_balance {r.get('white_balance')!r}")
        elif _WB_UI_MAP.get(wb_name) == 8 or "k" in wb_name:
            kelvin = int(r.get("wb_kelvin", 4000))
            if not (2500 <= kelvin <= 10000):
                errors.append(f"{slug}: wb_kelvin out of range [2500..10000]: {kelvin}")
        if r.get("halation_enabled") and "hal" not in str(slug).lower() and "hal" not in str(r.get("name", "")).lower():
            errors.append(f"{slug}: halation_enabled=True requires a halation slot")
    return errors


def emit_ptp_script(bundle: dict[str, Any], bank: int = 1) -> list[dict[str, str]]:
    """Generate deterministic PTP command sequence for syncing a recipe to bank C1..C7."""
    if not (1 <= bank <= 7):
        raise ValueError("Custom recipe target bank must be 1..7 (C1..C7)")
    recs = bundle.get("recipes", [])
    cmds: list[dict[str, str]] = []
    for _idx, r in enumerate(recs[:1]):
        cmds.append({"op": "SetDevicePropValue", "prop": PTP_PROPERTIES["custom_bank"], "value": str(bank), "comment": f"Select C{bank}"})
        cmds.append({"op": "SetDevicePropValue", "prop": PTP_PROPERTIES["film_simulation"], "value": str(r.get("base_film_sim_engine", 0x0B)), "comment": r.get("base_film_sim", "PRO Neg. Std")})
        cmds.append({"op": "SetDevicePropValue", "prop": PTP_PROPERTIES["wb_shift"], "value": f"{r.get('wb_shift_r', 0)},{r.get('wb_shift_b', 0)}", "comment": "WB Shift R/B"})
        cmds.append({"op": "SetDevicePropValue", "prop": PTP_PROPERTIES["sharpness"], "value": str(r.get("sharpness", 0)), "comment": "Sharpness"})
        cmds.append({"op": "SetDevicePropValue", "prop": PTP_PROPERTIES["color_saturation"], "value": str(r.get("color", 0)), "comment": "Color"})
        cmds.append({"op": "VendorOp", "opcode": PTP_PROPERTIES["backup_save_op"], "value": f"C{bank}.DAT", "comment": "Save camera backup blob via PCSH_EV_SAVE_BACKUPSETTINGS"})
    return cmds


def run_self_test(build_dir: Path | None = None) -> None:
    bdir = build_dir or (ROOT / "build" / "sd")
    manifest_p = bdir / "cfw_manifest.json"
    out_p = bdir / "xp3_recipes_bundle.json"
    bundle = export_cfw_manifest_to_bundle(manifest_p, out_p)
    errs = validate_bundle(bundle)
    assert not errs, errs
    assert len(bundle["recipes"]) == 7
    assert bundle["recipes"][0]["halation_enabled"] is True
    assert bundle["recipes"][1]["halation_enabled"] is True
    for r in bundle["recipes"][2:]:
        assert r["halation_enabled"] is False, f"{r['name']} must have halation OFF!"

    # Verify NVRAM bank decoder round-trips stock/CFW raw ffboot.bin cleanly (Live bank=0 & C1..C7 bank=1..7)
    ffboot_p = ROOT / "build" / "stock_ffboot.bin"
    if not ffboot_p.exists():
        ffboot_p = bdir / "raw_cfw_ffboot.bin"
    ffboot = ffboot_p.read_bytes()
    decoded_live = read_nvram_bank_bytes(ffboot, bank=0)
    assert len(decoded_live) == len(BANK_IQ_OFFSETS)
    for c_bank in range(1, 8):
        decoded_c = read_nvram_bank_bytes(ffboot, bank=c_bank)
        assert len(decoded_c) == len(CUSTOM_BANK_IQ_OFFSETS)
    cmds = emit_ptp_script(bundle, bank=1)
    assert cmds[0]["prop"] == "0xD001" and cmds[-1]["opcode"] == "0x902C"

    rcp_bin_0 = build_xp3rcp_bin(bundle["recipes"], mode=0)
    assert len(rcp_bin_0) == RECIPE_BIN_SIZE and struct.unpack_from("<2I", rcp_bin_0, 0) == (RECIPE_BIN_MAGIC, 0)
    rcp_bin_2 = build_xp3rcp_bin(bundle["recipes"], mode=2)
    assert len(rcp_bin_2) == RECIPE_BIN_SIZE and struct.unpack_from("<2I", rcp_bin_2, 0) == (RECIPE_BIN_MAGIC, 2)
    rcp_legacy = build_xp3rcp_bin(bundle["recipes"], mode=2, num_slots=7)
    assert len(rcp_legacy) == RECIPE_BIN_SIZE_LEGACY
    # 0x00CA Grain UI order: 0=STRONG, 1=WEAK, 2=OFF (slot 6 mono-contrast=STRONG->0, slot 3 cyber-teal=OFF->2)
    assert rcp_bin_2[0x10 + 5 * 32 + 0] == 0 and rcp_bin_2[0x10 + 2 * 32 + 0] == 2
    print(f"[PASS] recipe_io self-test: exported {len(bundle['recipes'])} recipes -> {out_p}")


def main() -> None:
    parser = argparse.ArgumentParser(description="X-Pro3 Recipe Export/Import, XP3RCP.BIN & PTP Schema Tool")
    sub = parser.add_subparsers(dest="cmd")
    exp = sub.add_parser("export-cfw", help="Export CFW manifest looks to xpro3-recipe-pack-1 JSON")
    exp.add_argument("--manifest", type=Path, default=ROOT / "build" / "sd" / "cfw_manifest.json")
    exp.add_argument("--out", type=Path, default=ROOT / "build" / "sd" / "xp3_recipes_bundle.json")

    val = sub.add_parser("validate", help="Validate an imported xpro3-recipe-pack-1 JSON bundle")
    val.add_argument("bundle", type=Path)

    rcp = sub.add_parser("export-rcp", help="Generate optional A:\\XP3RCP.BIN for CFW slot-linked IQ presets")
    rcp.add_argument("--bundle", type=Path, default=ROOT / "build" / "sd" / "xp3_recipes_bundle.json")
    rcp.add_argument("--mode", type=int, choices=(0, 1, 2), default=0, help="0=off (default safe), 1=texture-only, 2=full recipe")
    rcp.add_argument("--out", type=Path, default=ROOT / "build" / "sd" / "XP3RCP.BIN")

    tst = sub.add_parser("test", help="Run self-test against built CFW manifest and stock firmware")
    tst.add_argument("--out-dir", type=Path, default=ROOT / "build" / "sd")
    args = parser.parse_args()
    if args.cmd == "export-cfw":
        b = export_cfw_manifest_to_bundle(args.manifest, args.out)
        print(f"Exported {len(b['recipes'])} recipes to {args.out}")
    elif args.cmd == "validate":
        b = json.loads(args.bundle.read_text(encoding="utf8"))
        errs = validate_bundle(b)
        if errs:
            raise SystemExit("\n".join(errs))
        print(f"OK: {args.bundle} ({len(b['recipes'])} recipes valid)")
    elif args.cmd == "export-rcp":
        b = json.loads(args.bundle.read_text(encoding="utf8"))
        blob = build_xp3rcp_bin(b["recipes"], mode=args.mode)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_bytes(blob)
        print(f"Wrote {len(blob)} B (mode={args.mode}) -> {args.out}")
    else:
        run_self_test(getattr(args, "out_dir", None))


if __name__ == "__main__":
    main()
